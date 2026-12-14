import re
from collections.abc import Iterator
from dataclasses import dataclass

PLAN_FILE = ".gauntlet/plan.md"
PASSES_ON_BASE = "@passes-on-base"

_FENCE = re.compile(r"^\s*```\s*(\w*)")
_SCENARIO = re.compile(r"^\s*Scenario(?: Outline)?:\s*(.*)$")
_ID = re.compile(r"(S\d+)\b")


@dataclass(frozen=True)
class Scenario:
    """One scenario of a story plan. `id` is empty when its title does not start with one."""

    id: str
    title: str
    passes_on_base: bool


def _gherkin_lines(text: str) -> Iterator[str]:
    inside = False
    for line in text.splitlines():
        fence = _FENCE.match(line)
        if fence:
            inside = not inside and fence[1].lower() == "gherkin"
        yield line if inside and not fence else ""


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
