"""Strictly read-only role-scoped recall over `.gauntlet/memory/`."""

import re
import shlex
import sys
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

from gauntlet.core import git_ops
from gauntlet.core.errors import UsageError
from gauntlet.gate.protocol import plan as plan_file
from gauntlet.memory import episodes, repo_memory, story
from gauntlet.memory.repo_memory import ChurnAlert, CompactedEpisode

ROLES = ("planner", "plan-reviewer", "coder", "code-reviewer")
DEFAULT_ROLE = "planner"
DEFAULT_LIMIT = 3
CONTEXT_CAP = 8000
TAGS = ("[CHURN-ALERT]", "[ARCHITECTURE]", "[CONSTRAINT]", "[PITFALL]", "[GRADUATED]")
ROLE_SECTIONS: dict[str, tuple[str, ...]] = {
    "planner": ("[CHURN-ALERT]", "[ARCHITECTURE]", "[CONSTRAINT]", "[PITFALL]"),
    "plan-reviewer": ("[CHURN-ALERT]", "[ARCHITECTURE]", "[CONSTRAINT]", "[PITFALL]"),
    "coder": ("[PITFALL]", "[CONSTRAINT]"),
    "code-reviewer": ("[PITFALL]", "[CONSTRAINT]"),
}
INCLUDE_EPISODES = frozenset({"planner", "plan-reviewer", "coder"})
INCLUDE_ALERTS = frozenset({"planner", "plan-reviewer"})
_STOPWORDS = frozenset(
    {"src", "tests", "test", "unit", "init", "index", "json", "yml", "yaml", "toml"}
)
_TOKEN_RE = re.compile(r"[a-z0-9]+")


@dataclass(frozen=True)
class RecallResult:
    role: str
    sections: tuple[tuple[str, str], ...]
    episodes: tuple[CompactedEpisode, ...]
    alerts: tuple[ChurnAlert, ...]
    lessons_chars: int
    max_chars: int
    over_cap: bool

    def to_dict(self) -> dict[str, object]:
        return {
            "role": self.role,
            "sections": dict(self.sections),
            "episodes": [ep.to_dict() for ep in self.episodes],
            "alerts": [alert.to_dict() for alert in self.alerts],
            "lessonsChars": self.lessons_chars,
            "maxChars": self.max_chars,
            "overCap": self.over_cap,
        }


def _heading_tag(line: str) -> str | None:
    return next((tag for tag in TAGS if tag in line), None)


def parse_lessons(text: str) -> dict[str, str]:
    groups: dict[str, list[str]] = {}
    current: str | None = None
    for line in text.splitlines():
        if line.startswith("## "):
            current = _heading_tag(line)
        if current is not None:
            groups.setdefault(current, []).append(line)
    return {tag: "\n".join(lines).strip() for tag, lines in groups.items()}


def _norm(path: str) -> str:
    return path.replace("\\", "/").removeprefix("./")


def _is_prefix(base: str, target: str) -> bool:
    prefix = base.rstrip("/")
    return bool(prefix) and target.startswith(prefix + "/")


def _matches_prefix(a: str, b: str) -> bool:
    return _is_prefix(a, b) or _is_prefix(b, a)


def _stem(path: str) -> str | None:
    if path.endswith("/"):
        return None
    stem = Path(path).stem.lower()
    return None if stem in ("", "__init__", "index") else stem


def _path_tier(query: str, candidate: str) -> int:
    if query == candidate:
        return 3
    if _matches_prefix(query, candidate):
        return 2
    q_stem = _stem(query)
    return 1 if q_stem and q_stem == _stem(candidate) else 0


def _tokens(texts: Sequence[str]) -> set[str]:
    return {
        tok
        for text in texts
        for tok in _TOKEN_RE.findall(text.lower())
        if len(tok) >= 3 and tok not in _STOPWORDS
    }


def _episode_tokens(ep: CompactedEpisode) -> set[str]:
    return _tokens((*ep.files, ep.branch, ep.task_type, *ep.lessons))


def _episode_score(
    ep: CompactedEpisode, queries: Sequence[str], q_tokens: set[str]
) -> tuple[int, int]:
    files = tuple(_norm(f) for f in ep.files)
    tier = max((_path_tier(q, f) for q in queries for f in files), default=0)
    if tier > 0:
        return tier, 0
    return 0, len(q_tokens & _episode_tokens(ep))


def _norm_queries(paths: Sequence[str]) -> tuple[str, ...]:
    return tuple(_norm(p) for p in paths if p.strip())


def match_episodes(
    items: Sequence[CompactedEpisode],
    paths: Sequence[str] = (),
    *,
    limit: int = DEFAULT_LIMIT,
) -> tuple[CompactedEpisode, ...]:
    queries = _norm_queries(paths)
    if not queries:
        return tuple(reversed(items))[:limit]
    q_tokens = _tokens(queries)
    scored = [
        (score, idx, ep)
        for idx, ep in enumerate(items)
        if (score := _episode_score(ep, queries, q_tokens)) > (0, 0)
    ]
    scored.sort(key=lambda row: (-row[0][0], -row[0][1], -row[1]))
    return tuple(ep for _, _, ep in scored[:limit])


def _read_lessons(root: Path) -> str:
    path = repo_memory.lessons_file(root)
    try:
        return path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return ""
    except (OSError, UnicodeDecodeError) as err:
        raise UsageError(f"cannot read '{path}': {err}") from err


def _role_sections(parsed: dict[str, str], role: str) -> tuple[tuple[str, str], ...]:
    return tuple((tag, parsed[tag]) for tag in ROLE_SECTIONS[role] if tag in parsed)


def recall(
    root: Path,
    *,
    role: str = DEFAULT_ROLE,
    paths: Sequence[str] = (),
    max_chars: int = repo_memory.DEFAULT_MAX_CHARS,
) -> RecallResult:
    if role not in ROLE_SECTIONS:
        raise UsageError(f"unknown recall role '{role}'", f"choose one of: {', '.join(ROLES)}")
    all_episodes = repo_memory.read_compacted(root)
    lessons_text = _read_lessons(root)
    sections = _role_sections(parse_lessons(lessons_text), role)
    matched = match_episodes(all_episodes, paths) if role in INCLUDE_EPISODES else ()
    alerts = repo_memory.churn_alerts(all_episodes) if role in INCLUDE_ALERTS else ()
    chars = len(lessons_text)
    return RecallResult(role, sections, matched, alerts, chars, max_chars, chars > max_chars)


def _format_episode(ep: CompactedEpisode) -> str:
    files = ", ".join(ep.files) if ep.files else "-"
    lessons = "; ".join(ep.lessons) if ep.lessons else "-"
    return (
        f"- {ep.branch} part {ep.part} ({ep.task_type}, {ep.outcome}, "
        f"raw={ep.episodes_raw}, changes={ep.changes}) [{files}]: {lessons}"
    )


def _alerts_block(alerts: Sequence[ChurnAlert]) -> str:
    return "\n".join(alert.message for alert in alerts)


def _episodes_block(items: Sequence[CompactedEpisode]) -> str:
    return "## Matching Episodes\n" + "\n".join(_format_episode(ep) for ep in items)


def format_recall(result: RecallResult) -> str:
    blocks: list[str] = []
    if result.alerts:
        blocks.append(_alerts_block(result.alerts))
    blocks.extend(body for _, body in result.sections)
    if result.episodes:
        blocks.append(_episodes_block(result.episodes))
    return "\n\n".join(blocks)


def _story_branch(root: Path) -> str | None:
    try:
        return story.key(root)[0]
    except UsageError:
        return git_ops.current_branch(root)


def _plan_change_files(root: Path, branch: str | None) -> tuple[str, ...]:
    found = plan_file.read(root, branch)
    if not isinstance(found, plan_file.Plan):
        return ()
    return tuple(dict.fromkeys(path for task in found.tasks for path in task.change))


def _effective_paths(
    root: Path, role: str, paths: Sequence[str] | None, branch: str | None
) -> tuple[str, ...]:
    if role not in INCLUDE_EPISODES:
        return ()
    given = _norm_queries(paths) if paths else ()
    return given or _plan_change_files(root, branch)


def _branch_items(root: Path, branch: str) -> list[episodes.Entry]:
    return [item for item in episodes.read_all(root) if item.branch == branch]


def _story_units(root: Path, role: str, branch: str | None) -> list[tuple[str, str]]:
    if role not in INCLUDE_EPISODES or branch is None:
        return []
    lines = episodes.digest(_branch_items(root, branch), sys.maxsize)
    return _block_units(lines, "## Story Episodes")


def _block_units(lines: Sequence[str], heading: str | None = None) -> list[tuple[str, str]]:
    if not lines:
        return []
    first = f"{heading}\n{lines[0]}" if heading else lines[0]
    return [("\n\n", first), *(("\n", line) for line in lines[1:])]


def _append_unit(out: str, sep: str, text: str) -> str:
    return f"{out}{sep}{text}" if out else text


def _join_units(units: Sequence[tuple[str, str]]) -> str:
    out = ""
    for sep, text in units:
        out = _append_unit(out, sep, text)
    return out


def _fit_prefix(units: Sequence[tuple[str, str]], budget: int) -> str:
    out = ""
    for sep, text in units:
        cand = _append_unit(out, sep, text)
        if len(cand) > budget:
            break
        out = cand
    return out


def _more_line(role: str, paths: Sequence[str]) -> str:
    cmd = shlex.join(["gauntlet-next", "memory", "recall", "--role", role, *paths, "--context"])
    return f"(more: {cmd})"


def _pack(units: Sequence[tuple[str, str]], limit: int, more: str) -> str:
    whole = _join_units(units)
    if len(whole) <= limit:
        return whole
    out = _fit_prefix(units, limit - len(more) - 2)
    if out:
        return f"{out}\n\n{more}"
    return more if len(more) <= limit else ""


def for_role(
    root: Path,
    role: str,
    paths: Sequence[str] | None = None,
    *,
    limit: int = CONTEXT_CAP,
) -> str:
    branch = _story_branch(root)
    used_paths = _effective_paths(root, role, paths, branch)
    result = recall(root, role=role, paths=used_paths)
    units: list[tuple[str, str]] = [("\n\n", body) for _, body in result.sections]
    units.extend(_block_units([alert.message for alert in result.alerts]))
    units.extend(
        _block_units([_format_episode(ep) for ep in result.episodes], "## Matching Episodes")
    )
    units.extend(_story_units(root, role, branch))
    return _pack(units, limit, _more_line(role, used_paths))
