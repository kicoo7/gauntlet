"""The story plan in `.gauntlet/plan.md`, a local file that is never committed: its branch, its
Problem, Scenarios and Tasks sections, the scenarios in its fenced gherkin blocks and the tasks
of each part."""

import hashlib
import json
import re
from collections.abc import Iterable, Iterator, Sequence
from dataclasses import astuple, dataclass, field, replace
from pathlib import Path

from gauntlet.core.errors import UsageError

PLAN_FILE = ".gauntlet/plan.md"
PASSES_ON_BASE = "@passes-on-base"
SECTIONS = ("problem", "scenarios", "tasks")

_FENCE = re.compile(r"^\s*```\s*(\w*)")
_SCENARIO = re.compile(r"^\s*Scenario(?: Outline)?:\s*(.*)$")
_ID = re.compile(r"(S\d+)\b")
_BRANCH = re.compile(r"\*\*Branch:\*\*\s*`([^`]+)`")
_HEADING = re.compile(r"^(#{1,2})\s+(?:\d+[.)]?\s*)?(.*)$")
_STARTS = (
    ("problem", "problem"),
    ("gherkin", "scenarios"),
    ("scenario", "scenarios"),
    ("task", "tasks"),
    ("external boundaries", "boundaries"),
    ("plan review ledger", "ledger"),
)
_HASHED = ("scenarios", "tasks", "boundaries", "ledger")
_PART = re.compile(r"^#{3,6}\s*Part\s+(\d+)\b(?:\s*of\s+\d+)?(.*)$", re.IGNORECASE)
_TASK = re.compile(
    r"<summary>\s*<strong>\s*(TASK-\d+)\s*</strong>(.*?)(?:</summary>.*)?$", re.IGNORECASE
)
_TASK_END = "</details>"
_BRACKETS = re.compile(r"\[([^\]]*)\]")
_LABEL_END = r"(?::\*\*|\*\*:)(.*)$"
_CHANGE = re.compile(r"\*\*(?:Change|Modify\s*/\s*Create Files)" + _LABEL_END, re.IGNORECASE)
_READ = re.compile(r"\*\*Read(?:\s+Directories\s*/\s*Reference Files)?" + _LABEL_END, re.IGNORECASE)
_PATH = re.compile(r"`([^`]+)`")
_NEW = "(new)"
_SEPARATORS = " \t·—\N{EN DASH}-:|"


@dataclass(frozen=True)
class Scenario:
    """One scenario of a story plan. `id` is empty when its title does not start with one."""

    id: str
    title: str
    passes_on_base: bool


@dataclass(frozen=True)
class Part:
    """One part of a plan, the work of one pull request: the number in its header and the
    scenario ids the header names."""

    number: int
    title: str
    scenarios: tuple[str, ...] = ()


@dataclass(frozen=True)
class Task:
    """One task of a plan. `scenarios` are the ids in the square brackets of its summary,
    `change` and `read` the paths its body names in backticks, and `part` is the number of the
    part header it stands under, None for a task above the first header or in a plan without
    one."""

    id: str
    title: str
    scenarios: tuple[str, ...] = ()
    change: tuple[str, ...] = ()
    read: tuple[str, ...] = ()
    part: int | None = None


@dataclass(frozen=True)
class Plan:
    """A story plan. `branch` is the branch its header names, `sections` holds which of
    `SECTIONS` it has, and `content_hash` covers its scenarios and its Tasks section, so the
    Problem text can be reworded without changing it."""

    branch: str | None
    sections: frozenset[str]
    scenarios: tuple[Scenario, ...]
    parts: tuple[Part, ...]
    tasks: tuple[Task, ...]
    content_hash: str
    boundaries: tuple[str, ...] = ()
    ledger: tuple[str, ...] = ()


@dataclass(frozen=True)
class Absent:
    """Why a checkout has no plan for its branch. `branch` is the branch the plan file names
    when it belongs to another branch, else None."""

    reason: str
    branch: str | None = field(default=None, compare=False)


def _fenced(text: str) -> Iterator[tuple[str, str]]:
    """Each line with where it stands: "gherkin" inside a fenced gherkin block, "code" inside
    any other fenced block and on every fence, "prose" everywhere else."""
    inside = ""
    for line in text.splitlines():
        fence = _FENCE.match(line)
        if not fence:
            yield inside or "prose", line
            continue
        opened = "gherkin" if fence[1].lower() == "gherkin" else "code"
        inside = "" if inside else opened
        yield "code", line


def _gherkin_lines(text: str) -> Iterator[str]:
    for where, line in _fenced(text):
        yield line if where == "gherkin" else ""


def _scenario(title: str, tags: set[str]) -> Scenario:
    found = _ID.match(title)
    return Scenario(found[1] if found else "", title.strip(), PASSES_ON_BASE in tags)


def scenarios(text: str) -> list[Scenario]:
    """The scenarios in the plan's fenced gherkin blocks, in the order they are written. A
    scenario carries the tags of the tag lines directly above it."""
    found: list[Scenario] = []
    tags: set[str] = set()
    for line in _gherkin_lines(text):
        heading = _SCENARIO.match(line)
        if heading:
            found.append(_scenario(heading[1], tags))
        tags = tags | set(line.split()) if line.lstrip().startswith("@") else set()
    return found


def scenario_problems(found: Sequence[Scenario]) -> list[str]:
    """What is wrong with the scenarios of a plan as a set: there is none, one has no id, or
    two share one."""
    if not found:
        return [f"{PLAN_FILE} has no scenario in a gherkin block"]
    unnamed = [
        f'the scenario "{scenario.title}" has no id, start its title with one like S1'
        for scenario in found
        if not scenario.id
    ]
    ids = [scenario.id for scenario in found if scenario.id]
    twice = [name for name in dict.fromkeys(ids) if ids.count(name) > 1]
    return [*unnamed, *(f"{name} names more than one scenario" for name in twice)]


def _section(heading: re.Match[str]) -> str:
    title = heading[2].lower()
    names = (name for start, name in _STARTS if title.startswith(start))
    return next(names, "") if heading[1] == "##" else ""


def _sectioned(text: str) -> Iterator[tuple[str, str, str]]:
    """(section, where, line) for each line: the section is "problem", "scenarios" or "tasks"
    below such a second-level heading, and empty below any other first or second-level
    heading. A heading inside a fenced block is none."""
    section = ""
    for where, line in _fenced(text):
        heading = _HEADING.match(line) if where == "prose" else None
        if heading:
            section = _section(heading)
        yield section, where, line


def _ids(listed: str) -> tuple[str, ...]:
    return tuple(name for item in listed.split(",") if (name := item.strip()))


def _part(found: re.Match[str]) -> Part:
    brackets = list(_BRACKETS.finditer(found[2]))
    if not brackets:
        return Part(int(found[1]), found[2].strip(_SEPARATORS))
    title = found[2][: brackets[-1].start()].strip(_SEPARATORS)
    return Part(int(found[1]), title, _ids(brackets[-1][1]))


def _task(found: re.Match[str], part: int | None) -> Task:
    brackets = _BRACKETS.search(found[2])
    if not brackets:
        return Task(found[1].upper(), found[2].strip(_SEPARATORS), part=part)
    title = found[2][brackets.end() :].strip(_SEPARATORS)
    return Task(found[1].upper(), title, _ids(brackets[1]), part=part)


def _paths(listed: str) -> tuple[str, ...]:
    names = (name.strip().removesuffix(_NEW).strip() for name in _PATH.findall(listed))
    return tuple(name.removeprefix("./") for name in names if name)


def _with_files(task: Task, line: str) -> Task:
    change, read = _CHANGE.search(line), _READ.search(line)
    if change:
        return replace(task, change=(*task.change, *_paths(change[1])))
    if read:
        return replace(task, read=(*task.read, *_paths(read[1])))
    return task


def _last_number(parts: Sequence[Part]) -> int | None:
    return parts[-1].number if parts else None


def _parts_and_tasks(lines: Iterable[str]) -> tuple[tuple[Part, ...], tuple[Task, ...]]:
    parts: list[Part] = []
    tasks: list[Task] = []
    open_task = False
    for line in lines:
        part, task = _PART.match(line), _TASK.search(line)
        if part:
            parts.append(_part(part))
        elif task:
            tasks.append(_task(task, _last_number(parts)))
        elif open_task and _TASK_END not in line.lower():
            tasks[-1] = _with_files(tasks[-1], line)
            continue
        open_task = bool(task) and not part
    return tuple(parts), tuple(tasks)


def _normalize(line: str) -> str:
    return " ".join(line.split())


def _section_body(lines: Sequence[tuple[str, str, str]], name: str) -> tuple[str, ...]:
    raw = [line for section, _, line in lines if section == name]
    return tuple(norm for line in raw[1:] if (norm := _normalize(line)))


def _hashed_lines(lines: Sequence[tuple[str, str, str]]) -> list[str]:
    return [
        norm
        for section, where, line in lines
        if (section in _HASHED or where == "gherkin") and (norm := _normalize(line))
    ]


def _hash(
    lines: Sequence[str],
    sections: frozenset[str],
    parsed: tuple[Sequence[Scenario], Sequence[Part], Sequence[Task]],
    loops: tuple[Sequence[str], Sequence[str]],
) -> str:
    found_scenarios, parts, tasks = parsed
    boundaries, ledger = loops
    payload = {
        "v": 2,
        "lines": list(lines),
        "plan": {
            "scenarios": [astuple(item) for item in found_scenarios],
            "parts": [astuple(item) for item in parts],
            "tasks": [astuple(item) for item in tasks],
            "sections": sorted(sections),
            "boundaries": list(boundaries),
            "ledger": list(ledger),
        },
    }
    encoded = json.dumps(payload, sort_keys=True).encode("utf-8", "surrogatepass")
    return hashlib.sha256(encoded).hexdigest()


def parse(text: str) -> Plan:
    """The plan the text holds. Tasks and part headers are read in the Tasks section only, and
    scenarios in every gherkin block. `content_hash` is hash v2 over the normalized hashed lines
    and parsed structure."""
    lines = list(_sectioned(text))
    branch = _BRANCH.search(text)
    sections = frozenset(section for section, _, _ in lines if section)
    found_scenarios = tuple(scenarios(text))
    parts, tasks = _parts_and_tasks(
        line for section, where, line in lines if section == "tasks" and where == "prose"
    )
    boundaries, ledger = _section_body(lines, "boundaries"), _section_body(lines, "ledger")
    digest = _hash(
        _hashed_lines(lines), sections, (found_scenarios, parts, tasks), (boundaries, ledger)
    )
    return Plan(
        branch[1].strip() if branch else None,
        sections,
        found_scenarios,
        parts,
        tasks,
        digest,
        boundaries,
        ledger,
    )


def read(root: Path, branch: str | None) -> Plan | Absent:
    """The plan of the checkout at `root`. It is absent when the file is missing and when its
    header names another branch than `branch`, the one HEAD is on: that plan belongs to another
    story. A plan that names no branch counts for every branch."""
    path = root / PLAN_FILE
    if not path.is_file():
        return Absent(f"no {PLAN_FILE}")
    found = parse(path.read_text(encoding="utf-8", errors="replace"))
    if found.branch is None or found.branch == branch:
        return found
    here = f"'{branch}'" if branch else "no branch"
    return Absent(
        f"{PLAN_FILE} is the plan of the branch '{found.branch}', and HEAD is on {here}",
        branch=found.branch,
    )


def part_numbers(plan: Plan) -> list[int]:
    """The numbers of the plan's parts in rising order. A plan without part headers is one
    part, number 1."""
    return sorted({part.number for part in plan.parts}) or [1]


def select_part(plan: Plan, number: int | None) -> int:
    """The part a gate run looks at: `number` when it is given, else the plan's first part."""
    numbers = part_numbers(plan)
    if number is None:
        return numbers[0]
    if number in numbers:
        return number
    known = ", ".join(str(known) for known in numbers)
    raise UsageError(
        f"{PLAN_FILE} has no part {number}, its parts are {known}",
        "pass --part with the number of a part of the plan, then run the same command again",
    )


def tasks_of(plan: Plan, number: int) -> tuple[Task, ...]:
    """The tasks of the part: every task in a plan without part headers."""
    return tuple(task for task in plan.tasks if not plan.parts or task.part == number)


def scenario_ids_of(plan: Plan, number: int) -> tuple[str, ...]:
    """The scenario ids of the part: the ones its header names, else the ones its tasks
    name."""
    named = [name for part in plan.parts if part.number == number for name in part.scenarios]
    served = [name for task in tasks_of(plan, number) for name in task.scenarios]
    return tuple(dict.fromkeys(named or served))
