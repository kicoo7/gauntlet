"""Parsing and validation for `External Boundaries & Spike Check` and `Plan Review Ledger`."""

import re
from collections.abc import Callable, Sequence
from dataclasses import dataclass

from gauntlet.core import spike
from gauntlet.core.errors import UsageError
from gauntlet.gate.protocol.plan import Plan

NONE = "None — internal repo only"
TRIGGERS: dict[int, str] = {
    1: "host or agent hook or JSON schema",
    2: "third-party CLI flags, stdout or exit codes",
    3: "OS or git plumbing",
    4: "external API or packaging build",
    5: "performance or concurrency claim",
}
_B_NAME, _L_NAME = "External Boundaries & Spike Check", "Plan Review Ledger"
_LOOP = (("boundaries", _B_NAME, f"## {_B_NAME}"), ("ledger", _L_NAME, f"## {_L_NAME}"))
_B_HEAD = ("Trigger", "Boundary", "Spike")
_L_HEAD = ("ID", "Reviewer", "Issue", "Status", "Resolution")
_TRIG = {str(k): k for k in TRIGGERS}
_SEP = re.compile(r"^:?-+:?$")
_ROW_ID = re.compile(r"^R([1-9][0-9]*)-([1-9][0-9]*)$")
_REVIEWERS = frozenset(("reviewer-1", "reviewer-2"))
_STATUSES = frozenset(("ADDRESSED", "CLOSED"))


@dataclass(frozen=True)
class Boundary:
    trigger: int
    text: str
    spike: str


@dataclass(frozen=True)
class Row:
    id: str
    round: int
    reviewer: str
    issue: str
    status: str
    resolution: str


def _cells(line: str) -> tuple[str, ...] | None:
    if not (line.startswith("|") and line.endswith("|")):
        return None
    return tuple(cell.strip() for cell in line[1:-1].split("|"))


def _row_cells(line: str, width: int) -> tuple[str, ...] | None:
    cells = _cells(line)
    return cells if cells is not None and len(cells) == width else None


def _is_sep(line: str, width: int) -> bool:
    cells = _row_cells(line, width)
    return cells is not None and all(_SEP.fullmatch(cell) is not None for cell in cells)


def _table_rows(lines: Sequence[str], header: tuple[str, ...]) -> Sequence[str]:
    if len(lines) < 3 or _cells(lines[0]) != header or not _is_sep(lines[1], len(header)):
        return ()
    return lines[2:]


def _valid_spike(raw: str) -> str | None:
    cell = raw.strip()
    if cell.startswith("`") and cell.endswith("`"):
        cell = cell[1:-1]
    try:
        return spike.validate_slug(cell)
    except UsageError:
        return None


def _bad_line(section: str, line: str, rule: str) -> str:
    if line.startswith("```"):
        return f"{section} line '{line}' is a fenced block: remove fences"
    if line.startswith("#"):
        return f"{section} line '{line}' is a repeated heading: keep one section heading"
    return f"{section} line '{line}' {rule}"


def _sep_problems(section: str, lines: Sequence[str], width: int) -> list[str]:
    if len(lines) < 2:
        return [f"{section} is missing its table separator row"]
    if not _is_sep(lines[1], width):
        return [_bad_line(section, lines[1], f"must be a {width}-column table separator row")]
    return []


def _table_problems(
    section: str,
    lines: Sequence[str],
    header: tuple[str, ...],
    check_row: Callable[[str], list[str]],
) -> list[str]:
    if _cells(lines[0]) != header:
        expect = f"must start with '| {' | '.join(header)} |'"
        return [_bad_line(section, line, expect) for line in lines]
    head = _sep_problems(section, lines, len(header))
    return [*head, *(msg for line in lines[2:] for msg in check_row(line))]


def _parse_boundary(line: str) -> Boundary | None:
    cells = _row_cells(line, 3)
    if cells is None:
        return None
    trig, text, slug = _TRIG.get(cells[0]), cells[1], _valid_spike(cells[2])
    return Boundary(trig, text, slug) if trig and text and slug else None


def _boundary_row(line: str) -> list[str]:
    cells = _row_cells(line, 3)
    if cells is None:
        return [_bad_line(_B_NAME, line, "is not a 3-column table row")]
    checks = (
        (cells[0] not in _TRIG, f"has invalid trigger '{cells[0]}': must be 1 to 5"),
        (not cells[1], "has an empty Boundary"),
        (_valid_spike(cells[2]) is None, f"has invalid spike slug '{cells[2]}'"),
    )
    return [f"{_B_NAME} row '{line}' {msg}" for wrong, msg in checks if wrong]


def _boundaries_table(lines: Sequence[str]) -> list[str]:
    found = _table_problems(_B_NAME, lines, _B_HEAD, _boundary_row)
    if _cells(lines[0]) == _B_HEAD and len(lines) < 3:
        found.append(f"{_B_NAME} table has no rows: add a row or '{NONE}'")
    return found


def _boundaries_problems(lines: Sequence[str]) -> list[str]:
    if not lines:
        return [f"{_B_NAME} is empty: write '{NONE}' or a boundary table"]
    if lines[0] == NONE:
        rule = f"mixes '{NONE}' with extra content"
        return [_bad_line(_B_NAME, line, rule) for line in lines[1:]]
    return _boundaries_table(lines)


def _valid_row(cells: tuple[str, ...]) -> bool:
    return cells[1] in _REVIEWERS and cells[3] in _STATUSES and bool(cells[2]) and bool(cells[4])


def _parse_row(line: str) -> Row | None:
    cells = _row_cells(line, 5)
    if cells is None:
        return None
    match = _ROW_ID.fullmatch(cells[0])
    if match is None or not _valid_row(cells):
        return None
    return Row(cells[0], int(match[1]), cells[1], cells[2], cells[3], cells[4])


def _id_problem(row_id: str, seen: set[str]) -> tuple[str, ...]:
    if _ROW_ID.fullmatch(row_id) is None:
        return (f"has malformed ID '{row_id}': must match R<round>-<n>",)
    if row_id in seen:
        return ("repeats an earlier ID: each ID must be unique",)
    seen.add(row_id)
    return ()


def _status_problem(status: str) -> tuple[str, ...]:
    if status == "OPEN":
        return ("has status OPEN: resolve it before approving",)
    if status not in _STATUSES:
        return (f"has invalid Status '{status}': must be ADDRESSED or CLOSED",)
    return ()


def _ledger_msgs(cells: tuple[str, ...], seen: set[str]) -> list[str]:
    checks = (
        (cells[1] not in _REVIEWERS, f"has unknown Reviewer '{cells[1]}'"),
        (not cells[2], "has an empty Issue"),
        (not cells[4], "has an empty Resolution"),
    )
    return [
        *_id_problem(cells[0], seen),
        *_status_problem(cells[3]),
        *(msg for wrong, msg in checks if wrong),
    ]


def _ledger_row(line: str, seen: set[str]) -> list[str]:
    cells = _row_cells(line, 5)
    if cells is None:
        return [_bad_line(_L_NAME, line, "is not a 5-column table row")]
    label = cells[0] or f"'{line}'"
    return [f"{_L_NAME} row {label} {msg}" for msg in _ledger_msgs(cells, seen)]


def _ledger_problems(lines: Sequence[str]) -> list[str]:
    if not lines:
        return [f"{_L_NAME} is empty: add the ledger table header"]
    seen: set[str] = set()
    return _table_problems(_L_NAME, lines, _L_HEAD, lambda line: _ledger_row(line, seen))


def boundaries(plan: Plan) -> tuple[Boundary, ...]:
    """Valid rows of `External Boundaries & Spike Check`, or `()` when absent or `NONE`."""
    return tuple(
        item for line in _table_rows(plan.boundaries, _B_HEAD) if (item := _parse_boundary(line))
    )


def ledger(plan: Plan) -> tuple[Row, ...]:
    """Valid rows of `Plan Review Ledger`, or `()` when absent or empty."""
    return tuple(item for line in _table_rows(plan.ledger, _L_HEAD) if (item := _parse_row(line)))


def missing(plan: Plan) -> list[str]:
    """Return one message per loop section absent from `plan`."""
    return [
        f"the {title} section is missing, add a heading like '{heading}'"
        for key, title, heading in _LOOP
        if key not in plan.sections
    ]


def problems(plan: Plan) -> list[str]:
    """Validation errors for each loop section present in `plan`."""
    b = _boundaries_problems(plan.boundaries) if "boundaries" in plan.sections else []
    lg = _ledger_problems(plan.ledger) if "ledger" in plan.sections else []
    return [*b, *lg]
