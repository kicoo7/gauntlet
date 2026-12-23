import pytest

from gauntlet.gate.protocol.plan import parse
from gauntlet.gate.protocol.plan_sections import (
    NONE,
    TRIGGERS,
    Boundary,
    Row,
    boundaries,
    ledger,
    missing,
    problems,
)

BASE = (
    "# Plan: Sample\n\n"
    "## 1. Problem & Goal\nText.\n\n"
    "## 2. Gherkin Scenarios\n```gherkin\nScenario: S1 — one\n```\n\n"
    "## 3. Tasks\n<details>\n<summary><strong>TASK-01</strong> · [S1] · Do</summary>\n"
    "- **Change:** `tests/a.py`\n</details>\n"
)


def _with_boundaries(body: str) -> str:
    return f"{BASE}\n## External Boundaries & Spike Check\n{body}\n"


def _with_ledger(body: str) -> str:
    return f"{BASE}\n## Plan Review Ledger\n{body}\n"


def test_triggers_and_none_constants() -> None:
    assert NONE == "None — internal repo only"
    assert TRIGGERS == {
        1: "host or agent hook or JSON schema",
        2: "third-party CLI flags, stdout or exit codes",
        3: "OS or git plumbing",
        4: "external API or packaging build",
        5: "performance or concurrency claim",
    }


def test_boundaries_parses_valid_rows_and_exposes_every_attribute() -> None:
    plan = parse(
        _with_boundaries(
            "| Trigger | Boundary | Spike |\n"
            "|:---|---:|:---:|\n"
            "| 1 | Hook payload schema | `probe-hook` |\n"
            "| 2 | CLI stdout contract | cli-out |\n"
            "| 3 | Git worktree plumbing | `git_plumb` |\n"
            "| 4 | Packaging wheel build | `pkg-build` |\n"
            "| 5 | Concurrency budget | `perf-1` |"
        )
    )

    found = boundaries(plan)

    assert problems(plan) == []
    assert found == (
        Boundary(1, "Hook payload schema", "probe-hook"),
        Boundary(2, "CLI stdout contract", "cli-out"),
        Boundary(3, "Git worktree plumbing", "git_plumb"),
        Boundary(4, "Packaging wheel build", "pkg-build"),
        Boundary(5, "Concurrency budget", "perf-1"),
    )
    assert [(b.trigger, b.text, b.spike) for b in found] == [
        (1, "Hook payload schema", "probe-hook"),
        (2, "CLI stdout contract", "cli-out"),
        (3, "Git worktree plumbing", "git_plumb"),
        (4, "Packaging wheel build", "pkg-build"),
        (5, "Concurrency budget", "perf-1"),
    ]


def test_boundaries_accepts_none_and_returns_empty_tuple() -> None:
    plan = parse(_with_boundaries(NONE))

    assert boundaries(plan) == ()
    assert problems(plan) == []


def test_boundaries_returns_empty_or_skips_invalid_rows() -> None:
    assert boundaries(parse(BASE)) == ()
    assert boundaries(parse(_with_boundaries("| Trigger | Boundary | Spike |"))) == ()
    assert boundaries(parse(_with_boundaries("| Wrong | Header | Here |\n|---|---|---|"))) == ()
    assert (
        boundaries(parse(_with_boundaries("| Trigger | Boundary | Spike |\n| x | y | z |"))) == ()
    )

    mixed = parse(
        _with_boundaries(
            "| Trigger | Boundary | Spike |\n"
            "|---|---|---|\n"
            "not a row\n"
            "| 1 | Only two cols |\n"
            "| 0 | Zero trigger | `ok` |\n"
            "| 6 | High trigger | `ok` |\n"
            "| 1 |   | `ok` |\n"
            "| 1 | Bad slug | `Bad!` |\n"
            "| 1 | Unmatched tick | `probe |\n"
            "| 1 | Double ticks | ``probe`` |\n"
            "| 1 | Valid row | `good-slug` |"
        )
    )
    assert boundaries(mixed) == (Boundary(1, "Valid row", "good-slug"),)


@pytest.mark.parametrize(
    ("body", "expected"),
    [
        ("", ("External Boundaries & Spike Check", "empty")),
        (
            f"{NONE}\n| 1 | Extra | `slug` |",
            ("External Boundaries & Spike Check", NONE, "| 1 | Extra | `slug` |"),
        ),
        (
            f"{NONE}\n```text\nhidden\n```",
            ("External Boundaries & Spike Check", "```text", "fenced"),
        ),
        (
            f"{NONE}\n## External Boundaries & Spike Check",
            ("External Boundaries & Spike Check", "heading"),
        ),
        (
            "```text\n| 1 | Hidden | `slug` |\n```",
            ("External Boundaries & Spike Check", "```text", "fenced"),
        ),
        (
            "## External Boundaries & Spike Check",
            ("External Boundaries & Spike Check", "heading"),
        ),
        (
            "Random prose",
            ("External Boundaries & Spike Check", "Random prose", "| Trigger | Boundary | Spike |"),
        ),
        (
            "| Trigger | Boundary | Spike |",
            ("External Boundaries & Spike Check", "separator", "no rows"),
        ),
        (
            "| Trigger | Boundary | Spike |\n|---|---|---|",
            ("External Boundaries & Spike Check", "no rows"),
        ),
        (
            "| Trigger | Boundary | Spike |\n| x | y | z |\n| 1 | Ok | `slug` |",
            ("External Boundaries & Spike Check", "separator"),
        ),
        (
            "| Trigger | Boundary | Spike |\n|---|---|---|\n| 1 | Only two |",
            ("External Boundaries & Spike Check", "3-column table row"),
        ),
        (
            "| Trigger | Boundary | Spike |\n|---|---|---|\n| 0 | Low | `slug` |",
            ("External Boundaries & Spike Check", "trigger", "0"),
        ),
        (
            "| Trigger | Boundary | Spike |\n|---|---|---|\n| 01 | Leading zero | `slug` |",
            ("External Boundaries & Spike Check", "trigger", "01"),
        ),
        (
            "| Trigger | Boundary | Spike |\n|---|---|---|\n| 1 |   | `slug` |",
            ("External Boundaries & Spike Check", "empty Boundary"),
        ),
        (
            "| Trigger | Boundary | Spike |\n|---|---|---|\n| 1 | Bad | `Bad!` |",
            ("External Boundaries & Spike Check", "invalid spike slug", "`Bad!`"),
        ),
        (
            "| Trigger | Boundary | Spike |\n|---|---|---|\n| 1 | Bad | `unmatched |",
            ("External Boundaries & Spike Check", "invalid spike slug", "`unmatched"),
        ),
        (
            "| Trigger | Boundary | Spike |\n|---|---|---|\n| 1 | Bad | unmatched` |",
            ("External Boundaries & Spike Check", "invalid spike slug", "unmatched`"),
        ),
        (
            "| Trigger | Boundary | Spike |\n|---|---|---|\n| 1 | Bad | ``double`` |",
            ("External Boundaries & Spike Check", "invalid spike slug", "``double``"),
        ),
        (
            "| Trigger | Boundary | Spike |\n|---|---|---|\n| 1 | Bad | `` |",
            ("External Boundaries & Spike Check", "invalid spike slug"),
        ),
        (
            "| Trigger | Boundary | Spike |\n|---|---|---|\n| 1 | Bad | ` |",
            ("External Boundaries & Spike Check", "invalid spike slug"),
        ),
    ],
)
def test_boundaries_problems_reports_every_invalid_form(
    body: str, expected: tuple[str, ...]
) -> None:
    found = "; ".join(problems(parse(_with_boundaries(body))))

    assert found
    for token in expected:
        assert token in found


def test_ledger_parses_valid_rows_and_exposes_every_attribute() -> None:
    plan = parse(
        _with_ledger(
            "| ID | Reviewer | Issue | Status | Resolution |\n"
            "|:---|---|---|---:|---|\n"
            "| R1-1 | reviewer-1 | Gap in D1 | ADDRESSED | Fixed in D1 |\n"
            "| R2-10 | reviewer-2 | Edge case | CLOSED | Tested |"
        )
    )

    found = ledger(plan)

    assert problems(plan) == []
    assert found == (
        Row("R1-1", 1, "reviewer-1", "Gap in D1", "ADDRESSED", "Fixed in D1"),
        Row("R2-10", 2, "reviewer-2", "Edge case", "CLOSED", "Tested"),
    )
    assert [(r.id, r.round, r.reviewer, r.issue, r.status, r.resolution) for r in found] == [
        ("R1-1", 1, "reviewer-1", "Gap in D1", "ADDRESSED", "Fixed in D1"),
        ("R2-10", 2, "reviewer-2", "Edge case", "CLOSED", "Tested"),
    ]


def test_ledger_empty_table_is_valid() -> None:
    plan = parse(
        _with_ledger("| ID | Reviewer | Issue | Status | Resolution |\n|---|---|---|---|---|")
    )

    assert ledger(plan) == ()
    assert problems(plan) == []


def test_ledger_returns_empty_or_skips_invalid_rows() -> None:
    assert ledger(parse(BASE)) == ()
    assert ledger(parse(_with_ledger("| ID | Reviewer | Issue | Status | Resolution |"))) == ()
    assert ledger(parse(_with_ledger("| Wrong | H | I | S | R |\n|---|---|---|---|---|"))) == ()

    mixed = parse(
        _with_ledger(
            "| ID | Reviewer | Issue | Status | Resolution |\n"
            "|---|---|---|---|---|\n"
            "prose line\n"
            "| R1-1 | reviewer-1 | Too short | ADDRESSED |\n"
            "| R0-1 | reviewer-1 | Zero round | ADDRESSED | Fixed |\n"
            "| R1-0 | reviewer-1 | Zero num | ADDRESSED | Fixed |\n"
            "| R1-1 | reviewer-3 | Bad rev | ADDRESSED | Fixed |\n"
            "| R1-1 | reviewer-1 |   | ADDRESSED | Fixed |\n"
            "| R1-1 | reviewer-1 | Open | OPEN | Pending |\n"
            "| R1-1 | reviewer-1 | Empty res | ADDRESSED |   |\n"
            "| R1-2 | reviewer-2 | Real | CLOSED | Done |"
        )
    )
    assert ledger(mixed) == (Row("R1-2", 1, "reviewer-2", "Real", "CLOSED", "Done"),)


@pytest.mark.parametrize(
    ("body", "expected"),
    [
        ("", ("Plan Review Ledger", "empty")),
        (
            "```text\nhidden\n```",
            ("Plan Review Ledger", "```text", "fenced"),
        ),
        (
            "## Plan Review Ledger",
            ("Plan Review Ledger", "heading"),
        ),
        (
            "Not a header",
            ("Plan Review Ledger", "| ID | Reviewer | Issue | Status | Resolution |"),
        ),
        (
            "| ID | Reviewer | Issue | Status | Resolution |",
            ("Plan Review Ledger", "separator"),
        ),
        (
            "| ID | Reviewer | Issue | Status | Resolution |\n| a | b | c | d | e |",
            ("Plan Review Ledger", "separator"),
        ),
        (
            "| ID | Reviewer | Issue | Status | Resolution |\n"
            "|---|---|---|---|---|\n"
            "| R1-1 | bad |",
            ("Plan Review Ledger", "5-column table row"),
        ),
        (
            "| ID | Reviewer | Issue | Status | Resolution |\n"
            "|---|---|---|---|---|\n"
            "|   | reviewer-1 | Issue | ADDRESSED | Fixed |",
            ("Plan Review Ledger", "malformed ID"),
        ),
        (
            "| ID | Reviewer | Issue | Status | Resolution |\n"
            "|---|---|---|---|---|\n"
            "| R0-1 | reviewer-1 | Issue | ADDRESSED | Fixed |",
            ("Plan Review Ledger", "R0-1", "malformed ID"),
        ),
        (
            "| ID | Reviewer | Issue | Status | Resolution |\n"
            "|---|---|---|---|---|\n"
            "| R1-0 | reviewer-1 | Issue | ADDRESSED | Fixed |",
            ("Plan Review Ledger", "R1-0", "malformed ID"),
        ),
        (
            "| ID | Reviewer | Issue | Status | Resolution |\n"
            "|---|---|---|---|---|\n"
            "| R1-1 | reviewer-1 | First | ADDRESSED | Fixed |\n"
            "| R1-1 | reviewer-2 | Second | CLOSED | Done |",
            ("Plan Review Ledger", "R1-1", "repeats an earlier ID"),
        ),
        (
            "| ID | Reviewer | Issue | Status | Resolution |\n"
            "|---|---|---|---|---|\n"
            "| R1-1 | reviewer-3 | Issue | ADDRESSED | Fixed |",
            ("Plan Review Ledger", "R1-1", "unknown Reviewer"),
        ),
        (
            "| ID | Reviewer | Issue | Status | Resolution |\n"
            "|---|---|---|---|---|\n"
            "| R1-1 | reviewer-1 |   | ADDRESSED | Fixed |",
            ("Plan Review Ledger", "R1-1", "empty Issue"),
        ),
        (
            "| ID | Reviewer | Issue | Status | Resolution |\n"
            "|---|---|---|---|---|\n"
            "| R1-1 | reviewer-1 | Issue | OPEN | Pending |",
            ("Plan Review Ledger", "R1-1", "OPEN"),
        ),
        (
            "| ID | Reviewer | Issue | Status | Resolution |\n"
            "|---|---|---|---|---|\n"
            "| R1-1 | reviewer-1 | Issue | WAIVED | Fixed |",
            ("Plan Review Ledger", "R1-1", "invalid Status", "WAIVED"),
        ),
        (
            "| ID | Reviewer | Issue | Status | Resolution |\n"
            "|---|---|---|---|---|\n"
            "| R1-1 | reviewer-1 | Issue | ADDRESSED |   |",
            ("Plan Review Ledger", "R1-1", "empty Resolution"),
        ),
    ],
)
def test_ledger_problems_reports_every_invalid_form(body: str, expected: tuple[str, ...]) -> None:
    found = "; ".join(problems(parse(_with_ledger(body))))

    assert found
    for token in expected:
        assert token in found


def test_missing_and_problems_on_absent_and_present_sections() -> None:
    plain = parse(BASE)
    assert problems(plain) == []
    assert missing(plain) == [
        "the External Boundaries & Spike Check section is missing, add a heading like "
        "'## External Boundaries & Spike Check'",
        "the Plan Review Ledger section is missing, add a heading like '## Plan Review Ledger'",
    ]

    only_b = parse(_with_boundaries(NONE))
    assert missing(only_b) == [
        "the Plan Review Ledger section is missing, add a heading like '## Plan Review Ledger'"
    ]

    only_l = parse(
        _with_ledger("| ID | Reviewer | Issue | Status | Resolution |\n|---|---|---|---|---|")
    )
    assert missing(only_l) == [
        "the External Boundaries & Spike Check section is missing, add a heading like "
        "'## External Boundaries & Spike Check'"
    ]

    both = parse(
        _with_boundaries(NONE)
        + "\n## Plan Review Ledger\n| ID | Reviewer | Issue | Status | Resolution |\n"
        "|---|---|---|---|---|\n"
    )
    assert missing(both) == []
    assert problems(both) == []


def test_single_row_boundaries_table_has_no_problems() -> None:
    plan = parse(
        _with_boundaries(
            "| Trigger | Boundary | Spike |\n|---|---|---|\n| 1 | Hook schema | `probe-hook` |"
        )
    )

    assert problems(plan) == []
    assert boundaries(plan) == (Boundary(1, "Hook schema", "probe-hook"),)


def test_table_rows_rejects_bad_header_or_bad_separator_even_with_valid_rows() -> None:
    bad_b_header = parse(
        _with_boundaries(
            "| Wrong | Header | Here |\n|---|---|---|\n| 1 | Hook schema | `probe-hook` |"
        )
    )
    bad_b_sep = parse(
        _with_boundaries(
            "| Trigger | Boundary | Spike |\n| x | y | z |\n| 1 | Hook schema | `probe-hook` |"
        )
    )
    bad_l_header = parse(
        _with_ledger(
            "| Wrong | H | I | S | R |\n|---|---|---|---|---|\n"
            "| R1-1 | reviewer-1 | Gap | ADDRESSED | Fixed |"
        )
    )
    bad_l_sep = parse(
        _with_ledger(
            "| ID | Reviewer | Issue | Status | Resolution |\n| a | b | c | d | e |\n"
            "| R1-1 | reviewer-1 | Gap | ADDRESSED | Fixed |"
        )
    )

    assert boundaries(bad_b_header) == ()
    assert boundaries(bad_b_sep) == ()
    assert ledger(bad_l_header) == ()
    assert ledger(bad_l_sep) == ()


@pytest.mark.parametrize(
    "broken_row",
    [
        "| 1 | Hook schema | `probe-hook`x",
        "x1 | Hook schema | `probe-hook` |",
    ],
)
def test_cells_requires_both_leading_and_trailing_pipes(broken_row: str) -> None:
    plan = parse(_with_boundaries(f"| Trigger | Boundary | Spike |\n|---|---|---|\n{broken_row}"))

    assert boundaries(plan) == ()
    assert problems(plan) == [
        f"External Boundaries & Spike Check line '{broken_row}' is not a 3-column table row"
    ]


def test_ledger_row_label_uses_id_when_present_and_quoted_line_when_empty() -> None:
    with_id = parse(
        _with_ledger(
            "| ID | Reviewer | Issue | Status | Resolution |\n"
            "|---|---|---|---|---|\n"
            "| R1-1 | reviewer-3 | Issue | ADDRESSED | Fixed |"
        )
    )
    without_id = parse(
        _with_ledger(
            "| ID | Reviewer | Issue | Status | Resolution |\n"
            "|---|---|---|---|---|\n"
            "|   | reviewer-1 | Issue | ADDRESSED | Fixed |"
        )
    )

    assert problems(with_id) == ["Plan Review Ledger row R1-1 has unknown Reviewer 'reviewer-3'"]
    assert problems(without_id) == [
        "Plan Review Ledger row '| | reviewer-1 | Issue | ADDRESSED | Fixed |' "
        "has malformed ID '': must match R<round>-<n>"
    ]


@pytest.mark.parametrize("bad_id", ["R1-1\u0660", "R\u0661-1"])
def test_ledger_rejects_non_ascii_digits_in_row_id(bad_id: str) -> None:
    plan = parse(
        _with_ledger(
            "| ID | Reviewer | Issue | Status | Resolution |\n"
            "|---|---|---|---|---|\n"
            f"| {bad_id} | reviewer-1 | Issue | ADDRESSED | Fixed |"
        )
    )

    assert ledger(plan) == ()
    assert problems(plan) == [
        f"Plan Review Ledger row {bad_id} has malformed ID '{bad_id}': must match R<round>-<n>"
    ]
