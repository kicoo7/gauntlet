"""Git-trackable two-layer repo memory under `.gauntlet/memory/`: schema-v1 compacted
episodes (`episodes.jsonl`), size-capped lessons (`lessons.md`), validation, and
deterministic cross-PR `[CHURN-ALERT]` detection."""

import json
import math
from collections import Counter
from collections.abc import Sequence
from dataclasses import asdict, dataclass, replace
from pathlib import Path
from typing import Self, cast

from gauntlet.core import atomic, caps, git_ops, state
from gauntlet.core.errors import UsageError
from gauntlet.memory import episodes, story
from gauntlet.memory.episodes import Entry, Episode, Handoff, bad, req_obj

MEMORY_REL = Path(".gauntlet", "memory")
EPISODES_FILE, LESSONS_FILE, LOCK_FILE = "episodes.jsonl", "lessons.md", "repo-memory.lock"
SCHEMA_VERSION, DEFAULT_MAX_CHARS = 1, 6000
CHURN_WINDOW, FILE_CHURN_MIN, BRANCH_EPISODES_MAX, BRANCH_CHANGES_MAX = 15, 3, 15, 3


def episodes_file(root: Path) -> Path:
    return root / MEMORY_REL / EPISODES_FILE


def lessons_file(root: Path) -> Path:
    return root / MEMORY_REL / LESSONS_FILE


def _req_str(val: object, k: str, w: str) -> str:
    if not isinstance(val, str) or not val:
        raise bad(w, f"field '{k}' must be a non-empty string")
    return val


def _req_int(val: object, minimum: int, k: str, w: str) -> int:
    if isinstance(val, bool) or not isinstance(val, int) or val < minimum:
        raise bad(w, f"field '{k}' must be an int >= {minimum}")
    return val


def _req_opt_num(val: object, k: str, w: str) -> float | None:
    if val is None:
        return None
    if isinstance(val, bool) or not isinstance(val, int | float) or not math.isfinite(val):
        raise bad(w, f"field '{k}' invalid number")
    return float(val)


def _req_strs(val: object, k: str, w: str) -> tuple[str, ...]:
    if not isinstance(val, list | tuple):
        raise bad(w, f"field '{k}' must be a list of strings")
    return tuple(_req_str(x, k, w) for x in cast(Sequence[object], val))


def _req_prs(val: object, w: str) -> tuple[int, ...]:
    if not isinstance(val, list | tuple):
        raise bad(w, "field 'prs' must be a list of ints >= 1")
    return tuple(_req_int(x, 1, "prs", w) for x in cast(Sequence[object], val))


@dataclass(frozen=True)
class CompactedEpisode:
    branch: str
    part: int
    task_type: str
    files: tuple[str, ...]
    outcome: str
    episodes_raw: int
    changes: int
    lessons: tuple[str, ...]
    prs: tuple[int, ...] = ()
    at: float | None = None

    def __post_init__(self) -> None:
        w = "compacted episode"
        for k in ("branch", "task_type", "outcome"):
            _req_str(getattr(self, k), k, w)
        for k, minimum in (("part", 1), ("episodes_raw", 0), ("changes", 0)):
            _req_int(getattr(self, k), minimum, k, w)
        _req_strs(self.files, "files", w)
        _req_strs(self.lessons, "lessons", w)
        _req_prs(self.prs, w)
        _req_opt_num(self.at, "at", w)

    def to_dict(self) -> dict[str, object]:
        d = {
            **asdict(self),
            "files": list(self.files),
            "lessons": list(self.lessons),
            "prs": list(self.prs),
        }
        if d["at"] is None:
            d.pop("at")
        return {"v": SCHEMA_VERSION, **d}

    @classmethod
    def from_dict(cls, value: object, w: str) -> Self:
        o = req_obj(value, w)
        if isinstance(v := o.get("v"), bool) or not isinstance(v, int) or v != SCHEMA_VERSION:
            raise bad(w, f"field 'v' must be {SCHEMA_VERSION}")
        b, tt, oc = (_req_str(o.get(k), k, w) for k in ("branch", "task_type", "outcome"))
        p = _req_int(o.get("part"), 1, "part", w)
        er, ch = (_req_int(o.get(k), 0, k, w) for k in ("episodes_raw", "changes"))
        fs, ls = _req_strs(o.get("files"), "files", w), _req_strs(o.get("lessons"), "lessons", w)
        prs, at = _req_prs(o.get("prs", ()), w), _req_opt_num(o.get("at"), "at", w)
        return cls(b, p, tt, fs, oc, er, ch, ls, prs, at)


@dataclass(frozen=True)
class ChurnAlert:
    kind: str
    subject: str
    count: int
    message: str

    def to_dict(self) -> dict[str, object]:
        return asdict(self)


@dataclass(frozen=True)
class CheckResult:
    ok: bool
    episodes_count: int
    chars: int
    max_chars: int
    problems: tuple[str, ...] = ()

    def to_dict(self) -> dict[str, object]:
        d = {"ok": self.ok, "episodesCount": self.episodes_count, "chars": self.chars}
        return {**d, "maxChars": self.max_chars, "problems": list(self.problems)}


def _try_read(path: Path) -> tuple[str | None, str | None]:
    try:
        return path.read_text(encoding="utf-8"), None
    except FileNotFoundError:
        return None, None
    except (OSError, UnicodeDecodeError) as err:
        return None, f"cannot read: {err}"


def _parse_line(line: str, w: str) -> CompactedEpisode:
    try:
        raw = cast(object, json.loads(line))
    except ValueError as err:
        raise bad(w, f"invalid JSON: {err}") from err
    return CompactedEpisode.from_dict(raw, w)


def parse_compacted(text: str, w: str) -> list[CompactedEpisode]:
    return [_parse_line(ln, f"{w}:{i}") for i, ln in enumerate(text.splitlines(), 1) if ln.strip()]


def read_compacted(root: Path) -> list[CompactedEpisode]:
    path = episodes_file(root)
    text, err = _try_read(path)
    if err is not None:
        raise bad(str(path), err)
    return parse_compacted(text or "", str(path))


_KINDS = {
    "fix": "bugfix",
    "bugfix": "bugfix",
    "refactor": "refactor",
    "docs": "chore",
    "chore": "chore",
}


def infer_task_type(b: str) -> str:
    return _KINDS.get(b.partition("/")[0], "feature") if "/" in b else "feature"


def _find_existing(xs: Sequence[CompactedEpisode], b: str, p: int) -> CompactedEpisode | None:
    return next((x for x in xs if (x.branch, x.part) == (b, p)), None)


def _replace_or_append(
    items: Sequence[CompactedEpisode], ep: CompactedEpisode
) -> list[CompactedEpisode]:
    key = (ep.branch, ep.part)
    idx = next((i for i, x in enumerate(items) if (x.branch, x.part) == key), len(items))
    kept = [x for x in items if (x.branch, x.part) != key]
    kept.insert(idx, ep)
    return kept


def upsert_compacted(root: Path, episode: CompactedEpisode) -> CompactedEpisode:
    with atomic.exclusive(git_ops.state_dir(root) / LOCK_FILE):
        items = read_compacted(root)
        prev = _find_existing(items, episode.branch, episode.part)
        saved = prev if prev and replace(prev, at=None) == replace(episode, at=None) else episode
        kept = _replace_or_append(items, saved)
        text = "".join(json.dumps(ep.to_dict(), sort_keys=True) + "\n" for ep in kept)
        atomic.write(episodes_file(root), text)
    return saved


def _resolve_target(root: Path, branch: str | None, part: int | None) -> tuple[str, int]:
    if part is not None:
        _req_int(part, 1, "part", "compact")
    if branch is None:
        return story.key(root, part)
    return _req_str(branch, "branch", "compact"), part or 1


def _counted_file(path: str) -> bool:
    return (
        not git_ops.is_local_path(path)
        and not git_ops.is_gauntlet_artifact(path)
        and not path.startswith(".gauntlet/memory/")
    )


def _changed_files(root: Path) -> tuple[str, ...]:
    if (base := caps.committed(root).base) is None:
        return ()
    present, deleted = git_ops.changed_files(root, base)
    return tuple(sorted(p for p in (*present, *deleted) if _counted_file(p)))


def _derive_outcome(items: Sequence[Entry]) -> str:
    handoffs = [x for x in items if isinstance(x, Handoff)]
    if not handoffs:
        return "pass"
    return "pass" if (v := handoffs[-1].verdict) in ("approved", "done") else v


def _is_ignored_episode(x: Entry) -> bool:
    return (
        isinstance(x, Episode) and (x.role, x.task) == ("orchestrator", "retro")
    ) or episodes.is_gate_failure(x)


def _story_entries(root: Path, b: str, p: int) -> list[Entry]:
    return [
        x
        for x in episodes.read_all(root)
        if (x.branch, x.part) == (b, p) and not _is_ignored_episode(x)
    ]


def _raw_stats(root: Path, b: str, p: int) -> tuple[int, int, str]:
    raw = _story_entries(root, b, p)
    changes = sum(isinstance(x, Handoff) and x.verdict == "changes" for x in episodes.verified(raw))
    return len(raw), changes, _derive_outcome(raw)


def _pick_task_type(prev: CompactedEpisode | None, b: str, tt: str | None) -> str:
    return (prev.task_type if prev else infer_task_type(b)) if tt is None else tt


def _pick_curated(
    prev: CompactedEpisode | None, ls: Sequence[str], ps: Sequence[int]
) -> tuple[tuple[str, ...], tuple[int, ...]]:
    lt, pt = tuple(ls), tuple(ps)
    return (lt, pt) if prev is None else (lt or prev.lessons, pt or prev.prs)


_EP_DIFF = ("diff-tree", "--root", "--no-commit-id", "--no-renames", "--ignore-submodules=none")
_EP_MODES = (["100644"], ["100755"])
_EP_PATH = ".gauntlet/memory/episodes.jsonl"


def _is_ep_diff(out: str) -> bool:
    p = out.rstrip("\0").split("\0")
    return len(p) == 2 and p[1] == _EP_PATH and p[0].split()[1:2] in _EP_MODES


def episodes_parent(root: Path, sha: str) -> str | None:
    out = git_ops.try_git(*_EP_DIFF, "--raw", "-z", "-r", sha, cwd=root)
    if not out or not _is_ep_diff(out):
        return None
    ps = (git_ops.try_git("rev-list", "--parents", "-n", "1", sha, cwd=root) or "").split()[1:]
    return ps[0] if len(ps) == 1 else None


def is_episodes_tail(root: Path, older: str, newer: str) -> bool:
    cur = newer
    while cur != older and (parent := episodes_parent(root, cur)) is not None:
        cur = parent
    return cur == older


def tail_chain(root: Path, base: str, head: str) -> tuple[str, ...]:
    if not head:
        return ()
    cur, chain = head, [head]
    while base and cur != base and (parent := episodes_parent(root, cur)) is not None:
        cur = parent
        chain.append(cur)
    return tuple(chain)


def compact(
    root: Path,
    *,
    branch: str | None = None,
    part: int | None = None,
    task_type: str | None = None,
    outcome: str | None = None,
    files: Sequence[str] | None = None,
    lessons: Sequence[str] = (),
    prs: Sequence[int] = (),
    merge_existing: bool = False,
) -> CompactedEpisode:
    b, p = _resolve_target(root, branch, part)
    prev = _find_existing(read_compacted(root), b, p) if merge_existing else None
    raw_n, changes, derived = _raw_stats(root, b, p)
    fs = _changed_files(root) if files is None else tuple(files)
    oc = derived if outcome is None else outcome
    tt = _pick_task_type(prev, b, task_type)
    ls, ps = _pick_curated(prev, lessons, prs)
    ep = CompactedEpisode(b, p, tt, fs, oc, raw_n, changes, ls, ps, state.now())
    return upsert_compacted(root, ep)


def _parse_or_problem(line: str, w: str) -> str | None:
    try:
        _parse_line(line, w)
    except UsageError as err:
        return str(err)
    return None


def _scan_lines(lines: Sequence[str], path: Path) -> tuple[int, list[str]]:
    rows = [(i, ln) for i, ln in enumerate(lines, 1) if ln.strip()]
    probs = [p for i, ln in rows if (p := _parse_or_problem(ln, f"{path}:{i}"))]
    return len(rows) - len(probs), probs


def _check_episodes(path: Path) -> tuple[int, list[str]]:
    text, err = _try_read(path)
    return (
        (0, [f"{path}: {err}"] if err else [])
        if text is None
        else _scan_lines(text.splitlines(), path)
    )


def _check_lessons(path: Path, max_chars: int) -> tuple[int, list[str]]:
    text, err = _try_read(path)
    if text is None:
        return 0, [f"{path}: {err}"] if err else []
    chars = len(text)
    msg = f"{path}: {chars} chars exceeds max_chars {max_chars}"
    return chars, [msg] if chars > max_chars else []


def check_memory(root: Path, max_chars: int = DEFAULT_MAX_CHARS) -> CheckResult:
    _req_int(max_chars, 1, "max_chars", "memory check")
    ep_count, ep_problems = _check_episodes(episodes_file(root))
    chars, lesson_problems = _check_lessons(lessons_file(root), max_chars)
    problems = tuple(ep_problems + lesson_problems)
    return CheckResult(not problems, ep_count, chars, max_chars, problems)


def _is_fix(task_type: str) -> bool:
    return "fix" in task_type.lower() or "hardening" in task_type.lower()


def _file_alerts(recent: Sequence[CompactedEpisode], window: int) -> list[ChurnAlert]:
    counts: Counter[str] = Counter()
    for ep in recent:
        if _is_fix(ep.task_type):
            counts.update(set(ep.files))
    msg = "[CHURN-ALERT] {} touched in {} fix/hardening episodes (last {})"
    alerts = [
        ChurnAlert("file", p, n, msg.format(p, n, window))
        for p, n in counts.items()
        if n >= FILE_CHURN_MIN
    ]
    return sorted(alerts, key=lambda a: (-a.count, a.subject))


def _branch_alerts(recent: Sequence[CompactedEpisode]) -> list[ChurnAlert]:
    msg = "[CHURN-ALERT] {} part {} had {} raw episodes and {} change rounds"
    alerts = [
        ChurnAlert(
            "branch",
            f"{e.branch} part {e.part}",
            max(e.episodes_raw, e.changes),
            msg.format(e.branch, e.part, e.episodes_raw, e.changes),
        )
        for e in recent
        if e.episodes_raw > BRANCH_EPISODES_MAX or e.changes > BRANCH_CHANGES_MAX
    ]
    return sorted(alerts, key=lambda a: (-a.count, a.subject))


def churn_alerts(
    items: Sequence[CompactedEpisode], *, window: int = CHURN_WINDOW
) -> tuple[ChurnAlert, ...]:
    _req_int(window, 1, "window", "churn_alerts")
    recent = tuple(items[-window:])
    return tuple(_file_alerts(recent, window) + _branch_alerts(recent))


def churn_alerts_for(root: Path) -> tuple[ChurnAlert, ...]:
    return churn_alerts(read_compacted(root))
