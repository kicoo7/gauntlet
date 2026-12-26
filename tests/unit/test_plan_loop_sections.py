import pytest

from gauntlet.gate.protocol.plan import parse
from tests.conftest import Repo, RunCli
from tests.stories import BRANCH, approve, only, plan_text, write_plan

TWO_PART_PLAN = """\
# Plan: Discount codes

- **Branch:** `feat/cart` · **Base:** `origin/main`

## 1. Problem & Goal
A cart has no discount codes. Add them without changing prices.

## 2. Gherkin Scenarios
```gherkin
Feature: Discount codes

  Scenario: S1 — applies discount
    Given a cart of 100
    Then the total is 90

  @passes-on-base
  Scenario: S2 — keeps total
    Given a cart of 100
    Then the total is 100
```

## 3. Tasks

### Part 1 of 2 · Cart · [S1, S2]

<details>
<summary><strong>TASK-01</strong> · [S1, S2] · Commit failing tests</summary>

- **Read:** `src/cart.ts`
- **Change:** `tests/discount.test.ts`
- **Steps:**
  1. Write the failing tests.
  2. Commit the test file alone.

</details>

<details>
<summary><strong>TASK-02</strong> · [S1] · Apply discount</summary>

- **Read:** `tests/discount.test.ts`
- **Change:** `src/cart.ts`
- **Steps:**
  1. Implement the discount.
  2. Commit the task.

</details>

### Part 2 of 2 · Checkout · [S2]

<details>
<summary><strong>TASK-03</strong> · [S2] · Commit checkout tests</summary>

- **Read:** `src/cart.ts`
- **Change:** `tests/checkout.test.ts`
- **Steps:**
  1. Write the checkout tests.

</details>
"""

SINGLE_SCENARIO = "  Scenario: S1 — applies discount\n    Then the total is 90\n"
VALID_BOUNDARIES = (
    "| Trigger | Boundary | Spike |\n|---|---|---|\n| 1 | Hook schema | `probe-hook` |"
)
VALID_LEDGER = (
    "| ID | Reviewer | Issue | Status | Resolution |\n"
    "|---|---|---|---|---|\n"
    "| R1-1 | reviewer-1 | Missing check | ADDRESSED | Added check |"
)


def _plan_with_sections(boundaries_body: str | None = None, ledger_body: str | None = None) -> str:
    base = plan_text(SINGLE_SCENARIO, ["tests/discount.test.ts"], ["src/cart.ts"])
    if boundaries_body is not None:
        section = f"## External Boundaries & Spike Check\n{boundaries_body}\n\n"
        base = base.replace("## 2. Gherkin Scenarios", section + "## 2. Gherkin Scenarios", 1)
    if ledger_body is not None:
        base = f"{base}\n## Plan Review Ledger\n{ledger_body}\n"
    return base


def test_s500_joining_read_onto_change_changes_plan_hash() -> None:
    target = "- **Read:** `src/cart.ts`\n- **Change:** `tests/discount.test.ts`"
    joined = TWO_PART_PLAN.replace(
        target,
        "- **Read:** `src/cart.ts` - **Change:** `tests/discount.test.ts`",
        1,
    )

    assert joined != TWO_PART_PLAN
    assert parse(joined).content_hash != parse(TWO_PART_PLAN).content_hash


def test_s501_indenting_or_joining_part_header_changes_plan_hash() -> None:
    indented = TWO_PART_PLAN.replace(
        "\n### Part 2 of 2 · Checkout · [S2]",
        "\n ### Part 2 of 2 · Checkout · [S2]",
        1,
    )
    joined = TWO_PART_PLAN.replace(
        "</details>\n\n### Part 2 of 2 · Checkout · [S2]",
        "</details> ### Part 2 of 2 · Checkout · [S2]",
        1,
    )

    base_hash = parse(TWO_PART_PLAN).content_hash
    assert indented != TWO_PART_PLAN
    assert joined != TWO_PART_PLAN
    assert parse(indented).content_hash != base_hash
    assert parse(joined).content_hash != base_hash
    assert parse(indented).content_hash != parse(joined).content_hash


def test_s502_detaching_passes_on_base_tag_changes_plan_hash() -> None:
    detached = TWO_PART_PLAN.replace(
        "  @passes-on-base\n  Scenario: S2",
        "  @passes-on-base\n\n  Scenario: S2",
        1,
    )

    assert detached != TWO_PART_PLAN
    assert parse(detached).content_hash != parse(TWO_PART_PLAN).content_hash


def test_s503_spacing_blank_lines_and_problem_wording_keep_plan_hash() -> None:
    respaced = TWO_PART_PLAN.replace(
        "  1. Write the failing tests.", "  1. Write   the   failing   tests.", 1
    ).replace("</details>\n\n<details>", "</details>\n\n\n\n<details>", 1)
    reworded = TWO_PART_PLAN.replace(
        "A cart has no discount codes. Add them without changing prices.",
        "Carts lack discount codes today. Keep existing prices untouched.",
        1,
    )
    retitled = TWO_PART_PLAN.replace("# Plan: Discount codes", "# Plan: Cart discounts", 1)

    assert respaced != TWO_PART_PLAN
    assert parse(respaced).content_hash == parse(TWO_PART_PLAN).content_hash
    assert parse(reworded).content_hash != parse(TWO_PART_PLAN).content_hash
    assert parse(retitled).content_hash != parse(TWO_PART_PLAN).content_hash


def test_s504_editing_loop_section_after_approval_fails_plan_unchanged(
    js_repo: Repo, run_cli: RunCli
) -> None:
    js_repo.story_branch(BRANCH)
    original = _plan_with_sections(VALID_BOUNDARIES, VALID_LEDGER)
    write_plan(js_repo, original)
    approve(js_repo, planHash=parse(original).content_hash)

    assert only(run_cli, js_repo, "plan-unchanged").code == 0

    write_plan(js_repo, original.replace("Added check", "Deferred check", 1))
    ledger_edit = only(run_cli, js_repo, "plan-unchanged")
    assert ledger_edit.code == 1
    assert ledger_edit.out.startswith("FAIL plan-unchanged")

    write_plan(js_repo, original.replace("probe-hook", "probe-other", 1))
    boundary_edit = only(run_cli, js_repo, "plan-unchanged")
    assert boundary_edit.code == 1
    assert boundary_edit.out.startswith("FAIL plan-unchanged")


@pytest.mark.parametrize(
    ("ledger_body", "expected_tokens"),
    [
        (
            "| ID | Reviewer | Issue | Status | Resolution |\n"
            "|---|---|---|---|---|\n"
            "| R1-1 | reviewer-1 | Missing check | OPEN | Pending |",
            ("R1-1", "OPEN"),
        ),
        (
            "| ID | Reviewer | Issue | Status | Resolution |\n"
            "|---|---|---|---|---|\n"
            "| R1-1 | reviewer-1 | Missing check | ADDRESSED |   |",
            ("R1-1", "Resolution"),
        ),
        (
            "| ID | Reviewer | Issue | Status | Resolution |\n"
            "|---|---|---|---|---|\n"
            "| BAD-1 | reviewer-1 | Missing check | ADDRESSED | Fixed |",
            ("BAD-1", "ID"),
        ),
        (
            "| ID | Reviewer | Issue | Status | Resolution |\n"
            "|---|---|---|---|---|\n"
            "| R1-1 | reviewer-3 | Missing check | ADDRESSED | Fixed |",
            ("R1-1", "Reviewer"),
        ),
        (
            "| ID | Reviewer | Issue | Status | Resolution |\n"
            "|---|---|---|---|---|\n"
            "| R1-1 | reviewer-1 | First issue | ADDRESSED | Fixed 1 |\n"
            "| R1-1 | reviewer-2 | Second issue | CLOSED | Fixed 2 |",
            ("R1-1", "ID"),
        ),
        (
            "| ID | Reviewer | Issue | Status | Resolution |\n"
            "|---|---|---|---|---|\n"
            "Free prose inside ledger",
            ("Free prose inside ledger", "table row"),
        ),
        (
            "| ID | Reviewer | Issue | Status | Resolution |\n"
            "|---|---|---|---|---|\n"
            "```text\nhidden note\n```",
            ("```text", "fenced"),
        ),
        (
            "| ID | Reviewer | Issue | Status | Resolution |\n"
            "|---|---|---|---|---|\n"
            "## Plan Review Ledger\n"
            "| R1-1 | reviewer-1 | Hidden | ADDRESSED | Fixed |",
            ("## Plan Review Ledger", "heading"),
        ),
    ],
    ids=[
        "open_status",
        "empty_resolution",
        "malformed_id",
        "unknown_reviewer",
        "repeated_id",
        "non_table_line",
        "fenced_block",
        "second_heading",
    ],
)
def test_s505_plan_gate_fails_closed_on_bad_ledger(
    js_repo: Repo,
    run_cli: RunCli,
    ledger_body: str,
    expected_tokens: tuple[str, ...],
) -> None:
    js_repo.story_branch(BRANCH)
    write_plan(js_repo, _plan_with_sections(ledger_body=ledger_body))

    result = only(run_cli, js_repo, "plan")

    assert result.code == 1
    assert result.out.startswith("FAIL plan:")
    assert "Plan Review Ledger" in result.out
    for token in expected_tokens:
        assert token in result.out


@pytest.mark.parametrize(
    ("boundaries_body", "expected_tokens"),
    [
        ("", ("empty",)),
        (
            "None — internal repo only\n| 1 | Hook schema | `probe-hook` |",
            ("None — internal repo only", "| 1 | Hook schema | `probe-hook` |"),
        ),
        (
            "| Trigger | Boundary | Spike |\n"
            "|---|---|---|\n"
            "| 1 | Hook schema | `probe-hook` |\n"
            "```text\nhidden\n```",
            ("```text", "fenced"),
        ),
        (
            "None — internal repo only\n## External Boundaries & Spike Check",
            ("## External Boundaries & Spike Check", "heading"),
        ),
        (
            "| Trigger | Boundary | Spike |\n|---|---|---|\n| 6 | Hook schema | `probe-hook` |",
            ("6", "trigger"),
        ),
        (
            "| Trigger | Boundary | Spike |\n|---|---|---|\n| 1 |   | `probe-hook` |",
            ("Boundary", "empty"),
        ),
        (
            "| Trigger | Boundary | Spike |\n|---|---|---|\n| 1 | Hook schema | `Bad_Slug!` |",
            ("Bad_Slug!", "slug"),
        ),
        (
            "| Trigger | Boundary | Spike |\n|---|---|---|\n| 1 | Hook schema | `probe-hook |",
            ("`probe-hook", "slug"),
        ),
    ],
    ids=[
        "empty_section",
        "mixes_none_with_row",
        "fenced_block",
        "second_heading",
        "trigger_out_of_range",
        "empty_boundary",
        "invalid_spike_slug",
        "unmatched_backtick_slug",
    ],
)
def test_s506_plan_gate_fails_closed_on_bad_boundaries(
    js_repo: Repo,
    run_cli: RunCli,
    boundaries_body: str,
    expected_tokens: tuple[str, ...],
) -> None:
    js_repo.story_branch(BRANCH)
    write_plan(js_repo, _plan_with_sections(boundaries_body=boundaries_body))

    result = only(run_cli, js_repo, "plan")

    assert result.code == 1
    assert result.out.startswith("FAIL plan:")
    assert "External Boundaries & Spike Check" in result.out
    for token in expected_tokens:
        assert token in result.out


def test_s507_plan_without_or_with_valid_loop_sections_passes_with_same_detail(
    js_repo: Repo, run_cli: RunCli
) -> None:
    js_repo.story_branch(BRANCH)
    plain = _plan_with_sections()
    with_sections = _plan_with_sections(
        boundaries_body="None — internal repo only",
        ledger_body="| ID | Reviewer | Issue | Status | Resolution |\n|---|---|---|---|---|",
    )

    write_plan(js_repo, plain)
    plain_result = only(run_cli, js_repo, "plan")
    write_plan(js_repo, with_sections)
    sections_result = only(run_cli, js_repo, "plan")

    expected = "PASS plan: 1 scenario, 2 tasks in 1 part\n"
    assert (plain_result.code, plain_result.out) == (0, expected)
    assert (sections_result.code, sections_result.out) == (0, expected)
