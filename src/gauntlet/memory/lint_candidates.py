"""Metric 11 of the retro, advisory: the lint rules that would have caught what kept failing.
It reads the failed or blocked episodes and the code reviewer's rejections of every branch,
finds the `ruff` codes, `oxlint` rule ids and known patterns they name, and ranks the rules no
linter config of the repository lists yet. A Review the Verifier answered counts through the
Verifier's receipt only (`episodes.verified`). It reads those configs and writes nothing, starts
no program and asks no model: only the user decides which rule, if any, to add."""

import re
import tomllib
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, replace
from pathlib import Path
from typing import NamedTuple, cast

from gauntlet.core.config import Config
from gauntlet.core.errors import UsageError
from gauntlet.gate.static import rules
from gauntlet.memory.episodes import Entry, Episode, Handoff, is_gate_failure, verified

TOOL_ORDER = ("ruff", "oxlint", "ast-grep")
MIN_EVIDENCE, MAX_CANDIDATES = 2, 10
REVIEW_WEIGHT, CHECK_WEIGHT, FAIL_WEIGHT = 3, 2, 1
_CHECK_WORDS = ("lint", "rules", "types")
_CHECK = re.compile(rf"\b({'|'.join(_CHECK_WORDS)})\b", re.IGNORECASE)
_RUFF = re.compile(
    r"(?<![A-Za-z0-9_./-])(?:E|W|F|B|S|N|D|I|C|T|UP|PT|SIM|RUF|TRY|DTZ|PTH|RET|ARG|ERA|ANN|PLC"
    r"|PLE|PLR|PLW|PERF|FURB)[0-9]{3,4}(?![A-Za-z0-9_])"
)
_OX_PAREN = re.compile(
    r"(?<![A-Za-z0-9_./-])(eslint|typescript-eslint|oxc|eslint-plugin-(?:unicorn|react"
    r"|react-hooks|import|jest|vitest|jsx-a11y|promise|node|next))\(([a-z][a-z0-9]*(?:-[a-z0-9]+)*)\)"
)
_OX_SLASH = re.compile(
    r"(?<![A-Za-z0-9_./@-])(eslint|typescript|unicorn|react|react-hooks|import|jest|vitest"
    r"|jsx-a11y|promise|node|nextjs|oxc)/((?:no|prefer|require|consistent|jsx|ban|valid|expect"
    r"|rules-of|exhaustive)-[a-z0-9]+(?:-[a-z0-9]+)*)(?![A-Za-z0-9_/-]|\.[A-Za-z0-9])"
)
# The receipt form `ratchet: <tool>:<rule>` of the Code Reviewer, read for every valid id of the
# three tools; `ast` stands for `ast-grep`.
_RATCHET_TAG = re.compile(
    r"(?<![A-Za-z0-9_./-])ratchet: (?:ruff:(?P<ruff>[A-Z]{1,6}[0-9]{3,4})"
    r"|oxlint:(?P<oxlint>[a-z][a-z0-9]*(?:-[a-z0-9]+)*/[a-z][a-z0-9]*(?:-[a-z0-9]+)*)"
    r"|ast-grep:(?P<ast>gauntlet-[a-z0-9]+(?:-[a-z0-9]+)*))(?![A-Za-z0-9_/-]|\.[A-Za-z0-9])"
)
_TAG_TOOLS = {"ruff": "ruff", "oxlint": "oxlint", "ast": "ast-grep"}
TAG_SUMMARY = "anti-pattern the Code Reviewer tagged"
# The plugin of a diagnostic as `oxlint` configs name it: `eslint-plugin-next` is `nextjs`.
_PLUGINS = {"typescript-eslint": "typescript", "eslint-plugin-next": "nextjs"}
_PATTERNS: tuple[tuple[re.Pattern[str], str, str, str], ...] = tuple(
    (re.compile(pattern, re.IGNORECASE), tool, rule_id, summary)
    for pattern, tool, rule_id, summary in (
        (r"\bbare except\b|\bexcept\s*:", "ruff", "E722", "bare `except:`"),
        (r"\bmutable default\b", "ruff", "B006", "mutable default argument"),
        (r"\bunused imports?\b", "ruff", "F401", "unused import"),
        (r"\bprint\(|\bprint statements?\b", "ruff", "T201", "`print` left in code"),
        (r"\bshell=True\b", "ruff", "S602", "subprocess with `shell=True`"),
        (r"\bdatetime\.now\(\)", "ruff", "DTZ005", "`datetime.now()` without a timezone"),
        (r"\bconsole\.log\b", "oxlint", "eslint/no-console", "`console.log` left in code"),
        (r"\bdebugger\b", "oxlint", "eslint/no-debugger", "`debugger` statement"),
        (r"\bexplicit any\b|\bas any\b", "oxlint", "typescript/no-explicit-any", "explicit `any`"),
        (
            r"\b(?:it|test|describe)\.only\b",
            "oxlint",
            "jest/no-focused-tests",
            "focused test left in",
        ),
        (
            r"\btime\.sleep\b",
            "ast-grep",
            "gauntlet-no-sleep-in-tests",
            "`time.sleep($SECONDS)` in a test file",
        ),
        (
            r"\bpytest\.mark\.skip\b|\bunittest\.skip\b",
            "ast-grep",
            "gauntlet-no-skipped-tests",
            "`@pytest.mark.skip` / `@unittest.skip` left on a test",
        ),
    )
)
_SUMMARIES = {(tool, rule_id): summary for _, tool, rule_id, summary in _PATTERNS}
# Each ruff config file, with the path of the table that holds its settings and `lint` table.
_RUFF_FILES = {"ruff.toml": (), ".ruff.toml": (), "pyproject.toml": ("tool", "ruff")}
_RUFF_KEYS = ("select", "extend-select", "ignore", "extend-ignore")
_RULE_ID = re.compile(r"^[ \t]*id:[ \t]*[\"']?([^\s\"']+)[\"']?[ \t]*$", re.MULTILINE)


@dataclass(frozen=True)
class Evidence:
    count: int
    stories: tuple[str, ...]
    checks: tuple[str, ...]


@dataclass(frozen=True)
class Candidate:
    """A lint rule for the user to approve or decline, with the evidence that points at it."""

    rank: int
    tool: str
    rule_id: str
    summary: str
    score: int
    evidence: Evidence
    rationale: str
    tool_enabled: bool

    def to_dict(self) -> dict[str, object]:
        e = self.evidence
        return {
            "rank": self.rank,
            "tool": self.tool,
            "ruleId": self.rule_id,
            "summary": self.summary,
            "score": self.score,
            "evidence": {"count": e.count, "stories": list(e.stories), "checks": list(e.checks)},
            "rationale": self.rationale,
            "toolEnabled": self.tool_enabled,
        }


class _Item(NamedTuple):
    text: str
    weight: int
    story: str
    checks: frozenset[str]


def _weight(text: str) -> int:
    return CHECK_WEIGHT if _CHECK.search(text) else FAIL_WEIGHT


def _episode_evidence(x: Episode) -> tuple[str, int] | None:
    if x.outcome not in ("fail", "blocked") or is_gate_failure(x):
        return None
    text = f"{x.tried}\n{x.reason}"
    return text, _weight(text)


def _evidence(x: Entry) -> tuple[str, int] | None:
    if isinstance(x, Handoff) and (x.role, x.verdict) == ("code-reviewer", "changes"):
        return x.summary, REVIEW_WEIGHT
    if isinstance(x, Episode):
        return _episode_evidence(x)
    return None


def _item(x: Entry) -> _Item | None:
    """A code-reviewer rejection or a failed or blocked episode, as evidence; else None."""
    found = _evidence(x)
    if found is None:
        return None
    text, weight = found
    checks = frozenset(word.lower() for word in _CHECK.findall(text))
    return _Item(text, weight, f"{x.branch}#p{x.part}", checks)


def _summary(tool: str, rule_id: str) -> str:
    return _SUMMARIES.get((tool, rule_id), f"{tool} rule {rule_id}")


def _plugin(diagnostic: str) -> str:
    return _PLUGINS.get(diagnostic, diagnostic.removeprefix("eslint-plugin-"))


def _named(text: str) -> set[tuple[str, str]]:
    """(tool, rule id) of each `ruff` code and `oxlint` rule id the text spells out."""
    found = {("ruff", m[0]) for m in _RUFF.finditer(text)}
    found |= {("oxlint", f"{_plugin(m[1])}/{m[2]}") for m in _OX_PAREN.finditer(text)}
    return found | {("oxlint", f"{m[1]}/{m[2]}") for m in _OX_SLASH.finditer(text)}


def _tag(match: re.Match[str]) -> tuple[str, str, str]:
    """(tool, rule id, summary) of a ratchet tag: the summary of its `_PATTERNS` row, if any."""
    group = str(match.lastgroup)
    tool, rule_id = _TAG_TOOLS[group], match[group]
    return tool, rule_id, _SUMMARIES.get((tool, rule_id), TAG_SUMMARY)


def _hits(text: str) -> set[tuple[str, str, str]]:
    """(tool, rule id, summary) of each rule the text names, once per (tool, rule id): a ratchet
    tag counts only for a rule nothing else in the text named."""
    found = {(tool, rule_id) for pattern, tool, rule_id, _ in _PATTERNS if pattern.search(text)}
    found |= _named(text)
    hits = {(tool, rule_id, _summary(tool, rule_id)) for tool, rule_id in found}
    return hits | {t for t in map(_tag, _RATCHET_TAG.finditer(text)) if t[:2] not in found}


class _Unreadable(Exception):
    """A config or rule file that could not be read or parsed; the message names it and says
    which."""

    def __init__(self, name: str, problem: str = "could not be read") -> None:
        super().__init__(f"{name} {problem}")


def _text(root: Path, names: Iterable[str]) -> str:
    """The text of each of the files that exists, read only."""
    texts: list[str] = []
    for name in (n for n in names if (root / n).exists()):
        try:
            texts.append((root / name).read_text(encoding="utf-8", errors="replace"))
        except OSError as error:
            raise _Unreadable(name) from error
    return "\n".join(texts)


def _selects(selector: str, code: str) -> bool:
    """As ruff matches: `ALL`, the code itself, a prefix of it that only digits follow, or `PL`
    for its groups `PLC`, `PLE`, `PLR` and `PLW`."""
    if selector in ("ALL", code):
        return True
    if selector == "PL":
        return code.startswith("PL")
    return code.startswith(selector) and code[len(selector) :].isdigit()


def _table(data: Mapping[str, object], *keys: str) -> Mapping[str, object]:
    """The table at `keys`: an empty one where a step is not a table."""
    for key in keys:
        value = data.get(key)
        data = cast(dict[str, object], value) if isinstance(value, dict) else {}
    return data


def _selectors(table: Mapping[str, object]) -> set[str]:
    """The `str` entries of the lists the four selector keys of a table hold."""
    entries: list[object] = []
    for value in map(table.get, _RUFF_KEYS):
        if isinstance(value, list):
            entries.extend(cast(list[object], value))
    return {s for s in entries if isinstance(s, str)}


def _ruff_selectors(root: Path, name: str) -> set[str]:
    """The selectors of a ruff config file, in its settings table and their `lint` table."""
    try:
        data = tomllib.loads(_text(root, [name]).removeprefix("\ufeff"))
    except tomllib.TOMLDecodeError as error:
        raise _Unreadable(name, "is not valid TOML") from error
    settings = _table(data, *_RUFF_FILES[name])
    return _selectors(settings) | _selectors(_table(settings, "lint"))


def _oxlint_has(text: str, rule_id: str) -> bool:
    plugin, rule = rule_id.split("/", 1)
    names = (rule_id, rule) if plugin == "eslint" else (rule_id,)
    return any(f"{q}{name}{q}" in text for name in names for q in "\"'")


def _ruff(root: Path) -> Callable[[str], bool]:
    """A code is configured when a selector of a ruff config file selects it."""
    selectors = set[str]().union(*(_ruff_selectors(root, name) for name in _RUFF_FILES))
    return lambda code: any(_selects(s, code) for s in selectors)


def _oxlint(root: Path) -> Callable[[str], bool]:
    names = [
        ".oxlintrc.json",
        ".oxlintrc.jsonc",
        *sorted(p.name for p in root.glob("oxlint.config.*")),
    ]
    text = _text(root, names)
    return lambda rule_id: _oxlint_has(text, rule_id)


def _is_yaml(path: Path) -> bool:
    return path.suffix in (".yml", ".yaml") and path.is_file()


def _rule_files(root: Path) -> list[Path]:
    """The YAML files below the rule folders `rules.folders` names."""
    try:
        folders = rules.folders(root)
    except UsageError as error:
        raise _Unreadable(rules.CONFIG_FILE) from error
    found = (p for folder in folders for p in (root / folder).rglob("*"))
    return sorted(filter(_is_yaml, found))


def _ast_grep(root: Path) -> Callable[[str], bool]:
    """A rule is configured when a YAML file of a rule folder is named after it or holds the
    line `id: <rule id>`."""
    files = _rule_files(root)
    text = _text(root, (p.relative_to(root).as_posix() for p in files))
    return frozenset({p.stem for p in files} | set(_RULE_ID.findall(text))).__contains__


_READERS: Mapping[str, Callable[[Path], Callable[[str], bool]]] = {
    "ruff": _ruff,
    "oxlint": _oxlint,
    "ast-grep": _ast_grep,
}


@dataclass(frozen=True)
class _Configured:
    """`has[tool](rule id)` for each tool whose configs could be read, and one note per tool
    left out because they could not."""

    has: Mapping[str, Callable[[str], bool]]
    notes: tuple[str, ...]

    def proposes(self, tool: str, rule_id: str) -> bool:
        return tool in self.has and not self.has[tool](rule_id)


def _configured(root: Path) -> _Configured:
    has: dict[str, Callable[[str], bool]] = {}
    notes: list[str] = []
    for tool, read in _READERS.items():
        try:
            has[tool] = read(root)
        except _Unreadable as stop:
            notes.append(f"{stop}; {tool} candidates left out")
    return _Configured(has, tuple(notes))


class _Group(NamedTuple):
    tool: str
    rule_id: str
    items: list[_Item]
    summaries: set[str]


def _candidate(group: _Group, settings: Config) -> Candidate:
    tool, rule_id, items, summaries = group
    stories = tuple(sorted({i.story for i in items}))
    checks = tuple(sorted(frozenset[str]().union(*(i.checks for i in items))))
    count, n = len(items), len(stories)
    rationale = (
        f"{count} failed episodes or review rejections across {n} stories point at {rule_id}; "
        f"a {tool} rule would catch it before review"
    )
    score = count * max(i.weight for i in items)
    evidence = Evidence(count, stories, checks)
    # The canonical summary wins over the tag's fallback, whatever the order of the history.
    summary = _summary(tool, rule_id) if summaries - {TAG_SUMMARY} else TAG_SUMMARY
    enabled = tool in settings.linters
    return Candidate(0, tool, rule_id, summary, score, evidence, rationale, enabled)


def _order(c: Candidate) -> tuple[int, int, int, int, str]:
    return (
        -c.score,
        -len(c.evidence.stories),
        -c.evidence.count,
        TOOL_ORDER.index(c.tool),
        c.rule_id,
    )


def _groups(history: Iterable[Entry]) -> list[_Group]:
    """The evidence items and hit summaries of each (tool, rule id) that `MIN_EVIDENCE` items or
    more name."""
    groups: dict[tuple[str, str], _Group] = {}
    for item in filter(None, map(_item, verified(history))):
        for tool, rule_id, summary in _hits(item.text):
            group = groups.setdefault((tool, rule_id), _Group(tool, rule_id, [], set()))
            group.items.append(item)
            group.summaries.add(summary)
    return [g for g in groups.values() if len(g.items) >= MIN_EVIDENCE]


def rank(
    root: Path, settings: Config, history: Iterable[Entry]
) -> tuple[tuple[Candidate, ...], tuple[str, ...]]:
    """(the ranked candidates, the notes on configs that could not be read). A rule needs
    `MIN_EVIDENCE` items and must be listed in no config of its tool."""
    kept = _groups(history)
    if not kept:
        return (), ()
    configured = _configured(root)
    found = [_candidate(g, settings) for g in kept if configured.proposes(g.tool, g.rule_id)]
    top = sorted(found, key=_order)[:MAX_CANDIDATES]
    return tuple(replace(c, rank=i) for i, c in enumerate(top, 1)), configured.notes
