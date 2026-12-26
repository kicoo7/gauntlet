import hashlib
import json
from dataclasses import astuple
from pathlib import Path

import pytest

from gauntlet.core.errors import UsageError
from gauntlet.gate.protocol.plan import (
    PLAN_FILE,
    Absent,
    Part,
    Scenario,
    Task,
    parse,
    part_numbers,
    read,
    scenario_ids_of,
    scenario_problems,
    scenarios,
    select_part,
    tasks_of,
)

SKILLS = Path(__file__).parents[2] / "skills"

LONG_PLAN = """\
# Plan: Discount codes

- **Branch:** `feat/discount-codes` · **Base:** `origin/main` · **Risk Tier:** `Tier 1`

## 1. Problem & Goal
A cart has no discount codes. Add them to the cart and to checkout. Prices stay as they are.

## 2. Gherkin Scenarios
```gherkin
Feature: Discount codes

  Scenario: S1 — applies discount
    Given a cart of 100
    When the code SAVE10 is applied
    Then the total is 90

  Scenario: S2 — keeps the code at checkout
    Given a cart with the code SAVE10
    When the buyer checks out
    Then the order holds the code

  @passes-on-base
  Scenario: S3 — a cart without a code keeps its total
    Given a cart of 100
    Then the total is 100
```

## 3. Tasks (ASD-STE100)

### Part 1 of 2 · Discount codes on the cart · [S1, S3]

<details>
<summary><strong>TASK-01</strong> · [S1, S3] · \
Commit failing scenario tests and regression test</summary>

- **Read Directories / Reference Files:** `src/api/routes/orders.ts`, `tests/acceptance/`
- **Modify / Create Files:** `tests/acceptance/discount.test.ts` (new)
- **Steps (ASD-STE100):**
  1. Write failing acceptance test `S1 — applies discount` in `tests/acceptance/discount.test.ts`.
  2. Commit the test file alone so the gate locks the scenario tests.

</details>

<details>
<summary><strong>TASK-02</strong> · [S1] · \
Implement discount schema, calculation, and route</summary>

- **Read Directories / Reference Files:** `src/api/routes/orders.ts`, `src/services/pricing/`
- **Modify / Create Files:** `src/schemas/discount.ts` (new), \
`src/services/pricing/discount.ts`, `src/api/routes/cart.ts`
- **Steps (ASD-STE100):**
  1. Define `DiscountRequestSchema` in `src/schemas/discount.ts`.
  2. Make acceptance test `S1` pass without changing it.
  3. Commit the task.

</details>

### Part 2 · Discount codes at checkout · [S2]

<details>
<summary><strong>TASK-03</strong> · [S2] · Commit failing checkout test</summary>

- **Modify / Create Files:** `tests/acceptance/checkout.test.ts` (new)
- **Steps (ASD-STE100):**
  1. Write failing acceptance test `S2 — keeps the code at checkout`.

</details>
"""

PLAN = """\
# Discounts

## 2. Gherkin Scenarios
```gherkin
Feature: Discounts

  Scenario: S1 — applies the discount
    Given a cart of 100
    Then the total is 90

  @regression @passes-on-base
  Scenario: S2 — adds the prices
    Then the total is the sum

  @slow
  @passes-on-base
  Scenario Outline: S10: rounds <amount>
    Then it is rounded
```
"""


def test_scenarios_are_read_with_their_ids_and_tags() -> None:
    assert scenarios(PLAN) == [
        Scenario("S1", "S1 — applies the discount", False),
        Scenario("S2", "S2 — adds the prices", True),
        Scenario("S10", "S10: rounds <amount>", True),
    ]


def test_a_tag_counts_only_directly_above_its_scenario() -> None:
    plan = (
        "```gherkin\n"
        "@passes-on-base\n"
        "\n"
        "Scenario: S1 a blank line in between\n"
        "@passes-on-base\n"
        "Scenario: S2 tagged\n"
        "Scenario: S3 the tag above is used up\n"
        "@passes-on-base-later\n"
        "Scenario: S4 another tag\n"
        "```\n"
    )

    assert [(found.id, found.passes_on_base) for found in scenarios(plan)] == [
        ("S1", False),
        ("S2", True),
        ("S3", False),
        ("S4", False),
    ]


def test_only_gherkin_blocks_are_read() -> None:
    plan = (
        "Scenario: S1 in the prose\n"
        "```\n"
        "Scenario: S2 in a block without a language\n"
        "```\n"
        "```ts\n"
        "Scenario: S3 in a code block\n"
        "```\n"
        "  ```Gherkin\n"
        "  Scenario: S4 indented block\n"
        "  @passes-on-base\n"
        "  ```\n"
        "Scenario: S5 after the block\n"
        "``` gherkin\n"
        "Scenario: S6 second block, untouched by the tag that ended the first\n"
        "```\n"
    )

    assert [(found.id, found.passes_on_base) for found in scenarios(plan)] == [
        ("S4", False),
        ("S6", False),
    ]


def test_a_title_that_does_not_start_with_an_id_gives_an_empty_id() -> None:
    plan = (
        "```gherkin\n"
        "Scenario: applies the discount\n"
        "Scenario: S1a almost an id\n"
        "Scenario: see S2\n"
        "Scenario:S3\n"
        "```\n"
    )

    assert [found.id for found in scenarios(plan)] == ["", "", "", "S3"]


def test_a_plan_without_a_gherkin_block_has_no_scenario() -> None:
    assert scenarios("# Plan\n\nNothing yet.\n") == []


def test_the_format_the_planner_skill_writes_is_read_whole() -> None:
    skill = (SKILLS / "gauntlet-plan" / "SKILL.md").read_text(encoding="utf-8")
    written = skill.split("````markdown\n")[1].split("````")[0]

    found = parse(written)

    assert found.branch == "<prefix>/<slug>"
    assert found.sections - {"boundaries", "ledger"} == {"problem", "scenarios", "tasks"}
    assert found.scenarios == (Scenario("S1", "S1 — <happy path>", False),)
    assert found.parts == (Part(1, "<what this pull request delivers>", ("S1",)),)
    assert found.tasks == (
        Task(
            "TASK-01",
            "Commit failing scenario tests",
            ("S1",),
            change=("<test files only>",),
            read=("<files>",),
            part=1,
        ),
    )


def test_the_longer_format_with_its_other_labels_is_read_whole() -> None:
    found = parse(LONG_PLAN)

    assert found.branch == "feat/discount-codes"
    assert found.sections == {"problem", "scenarios", "tasks"}
    assert [(scenario.id, scenario.passes_on_base) for scenario in found.scenarios] == [
        ("S1", False),
        ("S2", False),
        ("S3", True),
    ]
    assert found.parts == (
        Part(1, "Discount codes on the cart", ("S1", "S3")),
        Part(2, "Discount codes at checkout", ("S2",)),
    )
    assert found.tasks == (
        Task(
            "TASK-01",
            "Commit failing scenario tests and regression test",
            ("S1", "S3"),
            change=("tests/acceptance/discount.test.ts",),
            read=("src/api/routes/orders.ts", "tests/acceptance/"),
            part=1,
        ),
        Task(
            "TASK-02",
            "Implement discount schema, calculation, and route",
            ("S1",),
            change=(
                "src/schemas/discount.ts",
                "src/services/pricing/discount.ts",
                "src/api/routes/cart.ts",
            ),
            read=("src/api/routes/orders.ts", "src/services/pricing/"),
            part=1,
        ),
        Task(
            "TASK-03",
            "Commit failing checkout test",
            ("S2",),
            change=("tests/acceptance/checkout.test.ts",),
            read=(),
            part=2,
        ),
    )


def test_a_plan_without_part_headers_is_one_part() -> None:
    found = parse(LONG_PLAN.replace("### Part 1 of 2", "Part one").replace("### Part 2", "Two"))

    assert found.parts == ()
    assert [task.part for task in found.tasks] == [None, None, None]
    assert part_numbers(found) == [1]
    assert [task.id for task in tasks_of(found, 1)] == ["TASK-01", "TASK-02", "TASK-03"]
    assert scenario_ids_of(found, 1) == ("S1", "S3", "S2")


def test_the_tasks_and_scenarios_of_a_part_come_from_its_header() -> None:
    found = parse(LONG_PLAN)

    assert part_numbers(found) == [1, 2]
    assert [task.id for task in tasks_of(found, 1)] == ["TASK-01", "TASK-02"]
    assert [task.id for task in tasks_of(found, 2)] == ["TASK-03"]
    assert scenario_ids_of(found, 1) == ("S1", "S3")
    assert scenario_ids_of(found, 2) == ("S2",)


def test_a_part_header_without_ids_has_the_scenarios_of_its_tasks() -> None:
    found = parse(LONG_PLAN.replace(" · [S1, S3]\n", "\n", 1))

    assert found.parts[0] == Part(1, "Discount codes on the cart", ())
    assert scenario_ids_of(found, 1) == ("S1", "S3")


@pytest.mark.parametrize(
    ("header", "part"),
    [
        (
            "### Part 2 of 3 · Fix [cart] totals · [S1, S2]",
            Part(2, "Fix [cart] totals", ("S1", "S2")),
        ),
        ("#### part 12 — Checkout", Part(12, "Checkout", ())),
        ("### Part 3", Part(3, "", ())),
        ("###Part 4 of 9: Totals [S4]", Part(4, "Totals", ("S4",))),
    ],
)
def test_a_part_header_gives_its_number_its_title_and_the_ids_in_its_last_brackets(
    header: str, part: Part
) -> None:
    assert parse(f"## 3. Tasks\n{header}\n").parts == (part,)


@pytest.mark.parametrize(
    "header", ["## Part 1 · Too high", "### Parts 1", "### Partial 1", "Part 1"]
)
def test_a_line_that_is_no_part_header_starts_no_part(header: str) -> None:
    assert parse(f"## 3. Tasks\n{header}\n").parts == ()


def test_the_scenarios_of_a_part_are_the_ones_its_header_names_not_the_ones_of_its_tasks() -> None:
    found = parse(LONG_PLAN.replace("· [S1, S3]\n\n<details>", "· [S3]\n\n<details>", 1))

    assert found.parts[0].scenarios == ("S3",)
    assert scenario_ids_of(found, 1) == ("S3",)


def test_a_task_above_the_first_part_header_stands_in_no_part() -> None:
    stray = (
        "## 3. Tasks\n\n<details>\n<summary><strong>TASK-00</strong> · [S1] · Stray</summary>\n"
        "- **Change:** `a.test.ts`\n</details>\n"
    )

    found = parse(LONG_PLAN.replace("## 3. Tasks (ASD-STE100)\n", stray))

    assert [(task.id, task.part) for task in found.tasks][:2] == [("TASK-00", None), ("TASK-01", 1)]
    assert tasks_of(found, 1)[0].id == "TASK-01"


@pytest.mark.parametrize(
    ("summary", "expected"),
    [
        (
            "<strong>TASK-07</strong> · [S1,S2 , S3] · Title",
            ("TASK-07", "Title", ("S1", "S2", "S3")),
        ),
        ("<strong>task-07</strong> [S1] Title", ("TASK-07", "Title", ("S1",))),
        ("<strong>TASK-07</strong> · Title without ids", ("TASK-07", "Title without ids", ())),
        ("<strong>TASK-07</strong> · [] · Title", ("TASK-07", "Title", ())),
        (
            "<strong> TASK-07 </strong> — [S2] — Uses [brackets] too",
            ("TASK-07", "Uses [brackets] too", ("S2",)),
        ),
    ],
)
def test_a_task_summary_gives_its_id_its_scenario_ids_and_its_title(
    summary: str, expected: tuple[str, str, tuple[str, ...]]
) -> None:
    found = parse(f"## 3. Tasks\n<details>\n<summary>{summary}</summary>\n</details>\n")

    assert [(task.id, task.title, task.scenarios) for task in found.tasks] == [expected]


@pytest.mark.parametrize(
    ("line", "change", "read"),
    [
        ("- **Change:** `a.ts`, `b/c.ts` (new), `./d.ts`", ("a.ts", "b/c.ts", "d.ts"), ()),
        ("- **Modify / Create Files:** `a.ts`", ("a.ts",), ()),
        ("- **Modify/Create Files:** `a.ts (new)`", ("a.ts",), ()),
        ("* **change**: `a.ts`", ("a.ts",), ()),
        ("- **Read:** `a.ts`, `src/`", (), ("a.ts", "src/")),
        ("- **Read Directories / Reference Files:** `a.ts`", (), ("a.ts",)),
        ("- **Change:** a.ts without backticks, ` `", (), ()),
        ("- **Steps:** change `a.ts`", (), ()),
        ("- **Changed:** `a.ts`", (), ()),
    ],
)
def test_the_files_of_a_task_are_the_paths_in_backticks_after_its_labels(
    line: str, change: tuple[str, ...], read: tuple[str, ...]
) -> None:
    task = f"<details>\n<summary><strong>TASK-01</strong> · [S1] · One</summary>\n\n{line}\n"

    found = parse(f"## 3. Tasks\n{task}</details>\n")

    assert (found.tasks[0].change, found.tasks[0].read) == (change, read)


def test_the_file_lines_of_a_task_end_with_its_details_block() -> None:
    text = (
        "## 3. Tasks\n"
        "- **Change:** `before.ts`\n"
        "<details>\n<summary><strong>TASK-01</strong> · [S1] · One</summary>\n"
        "- **Change:** `one.ts`\n"
        "- **Change:** `more.ts`\n"
        "</details>\n"
        "- **Change:** `after.ts`\n"
        "<details>\n<summary><strong>TASK-02</strong> · [S1] · Two</summary>\n"
        "- **Read:** `two.ts`\n"
        "### Part 2 · Later\n"
        "- **Change:** `under-the-header.ts`\n"
    )

    found = parse(text)

    assert [(task.id, task.change, task.read) for task in found.tasks] == [
        ("TASK-01", ("one.ts", "more.ts"), ()),
        ("TASK-02", (), ("two.ts",)),
    ]


def test_tasks_and_part_headers_count_only_in_the_tasks_section_and_outside_code_blocks() -> None:
    task = "<details>\n<summary><strong>{}</strong> · [S1] · One</summary>\n</details>\n"
    text = (
        f"## 1. Problem & Goal\n### Part 7 · In the problem\n{task.format('TASK-01')}"
        f"## 3. Tasks\n```html\n### Part 8 · In a code block\n{task.format('TASK-02')}```\n"
        f"### Part 1 · Real\n{task.format('TASK-03')}"
        f"## 4. Notes\n### Part 9 · In the notes\n{task.format('TASK-04')}"
    )

    found = parse(text)

    assert found.parts == (Part(1, "Real"),)
    assert [task.id for task in found.tasks] == ["TASK-03"]


@pytest.mark.parametrize(
    ("heading", "section"),
    [
        ("## 1. Problem & Goal", "problem"),
        ("## Problem", "problem"),
        ("## 2. Gherkin Scenarios", "scenarios"),
        ("## Scenarios", "scenarios"),
        ("## 3. Tasks", "tasks"),
        ("## 3) Tasks (ASD-STE100)", "tasks"),
        ("## tasks", "tasks"),
        ("# Tasks", None),
        ("### Tasks", None),
        ("## Notes on the tasks", None),
        ("##Tasks", None),
        ("```\n## 3. Tasks\n```", None),
    ],
)
def test_a_section_is_a_second_level_heading_that_starts_with_its_name(
    heading: str, section: str | None
) -> None:
    assert parse(f"# Plan\n\n{heading}\ntext\n").sections == ({section} if section else set())


def test_a_first_or_second_level_heading_ends_a_section() -> None:
    task = "<details>\n<summary><strong>{}</strong> · [S1] · One</summary>\n</details>\n"
    text = f"## 3. Tasks\n{task.format('TASK-01')}# Appendix\n{task.format('TASK-02')}"

    assert [found.id for found in parse(text).tasks] == ["TASK-01"]


@pytest.mark.parametrize(
    ("header", "branch"),
    [
        ("- **Branch:** `feat/cart` · **Base:** `origin/main`", "feat/cart"),
        ("**Branch:**`fix/a-b_c.1`", "fix/a-b_c.1"),
        ("- **Branch:** ` feat/cart `", "feat/cart"),
        ("- **Branch:** `one`\n- **Branch:** `two`", "one"),
        ("- **Branch:** feat/cart", None),
        ("- Branch: `feat/cart`", None),
        ("- **Base:** `origin/main`", None),
    ],
)
def test_the_branch_is_the_first_one_the_plan_names_in_backticks(
    header: str, branch: str | None
) -> None:
    assert parse(f"# Plan\n\n{header}\n").branch == branch


def test_the_hash_ignores_the_problem_text_the_title_and_how_whitespace_runs() -> None:
    reworded = LONG_PLAN.replace("A cart has no discount codes.", "Carts lack discount codes!")
    retitled = LONG_PLAN.replace("# Plan: Discount codes", "# Plan: Codes")
    respaced = (
        LONG_PLAN.replace("</details>\n", "</details>\n\n\n")
        .replace("  Scenario:", "\tScenario:   ")
        .replace("  1. ", "   1.   ")
    )

    assert reworded != LONG_PLAN
    assert len(parse(LONG_PLAN).content_hash) == 64
    assert parse(respaced).content_hash == parse(LONG_PLAN).content_hash
    assert parse(reworded).content_hash != parse(LONG_PLAN).content_hash
    assert parse(retitled).content_hash != parse(LONG_PLAN).content_hash


@pytest.mark.parametrize(
    ("old", "new"),
    [
        ("Then the total is 90", "Then the total is 80"),
        ("Scenario: S2", "Scenario: S4"),
        ("  @passes-on-base\n", ""),
        ("[S1, S3] · Commit", "[S1] · Commit"),
        ("`src/api/routes/cart.ts`", "`src/api/routes/cart.ts`, `src/auth.ts`"),
        ("Make acceptance test `S1` pass without changing it.", "Change test `S1`."),
        ("### Part 2 · Discount codes at checkout · [S2]", "### Part 2 · Checkout · [S2, S3]"),
        ("totalis", "total is"),
    ],
)
def test_the_hash_changes_with_any_change_to_a_scenario_or_a_task(old: str, new: str) -> None:
    plan = LONG_PLAN.replace("Then the total is 100", "Then the totalis 100")
    assert old in plan

    assert parse(plan.replace(old, new)).content_hash != parse(plan).content_hash


def test_the_hash_covers_a_gherkin_block_outside_the_scenarios_section() -> None:
    block = "```gherkin\nScenario: S9 — slipped into the problem\n```\n"
    plan = LONG_PLAN.replace("## 2. Gherkin Scenarios", f"{block}\n## 2. Gherkin Scenarios")

    assert [scenario.id for scenario in parse(plan).scenarios] == ["S9", "S1", "S2", "S3"]
    assert parse(plan).content_hash != parse(LONG_PLAN).content_hash
    assert parse(plan.replace("S9", "S8")).content_hash != parse(plan).content_hash


def test_a_missing_plan_file_is_absent(tmp_path: Path) -> None:
    assert read(tmp_path, "feat/cart") == Absent("no .gauntlet/plan.md")


@pytest.mark.parametrize(
    ("branch", "reason"),
    [
        (
            "feat/cart",
            ".gauntlet/plan.md is the plan of the branch 'feat/discount-codes', and HEAD is on "
            "'feat/cart'",
        ),
        (
            None,
            ".gauntlet/plan.md is the plan of the branch 'feat/discount-codes', and HEAD is on "
            "no branch",
        ),
    ],
)
def test_the_plan_of_another_branch_is_absent(
    tmp_path: Path, branch: str | None, reason: str
) -> None:
    (tmp_path / ".gauntlet").mkdir()
    (tmp_path / PLAN_FILE).write_text(LONG_PLAN, encoding="utf-8")

    assert read(tmp_path, branch) == Absent(reason)


@pytest.mark.parametrize("branch", ["feat/discount-codes", "feat/cart", None])
def test_the_plan_of_this_branch_and_a_plan_that_names_none_are_read(
    tmp_path: Path, branch: str | None
) -> None:
    (tmp_path / ".gauntlet").mkdir()
    text = LONG_PLAN if branch == "feat/discount-codes" else LONG_PLAN.replace("**Branch:**", "")
    (tmp_path / PLAN_FILE).write_text(text, encoding="utf-8")

    assert read(tmp_path, branch) == parse(text)


def test_the_part_of_a_run_is_the_one_it_names_or_the_first() -> None:
    found = parse(LONG_PLAN.replace("### Part 1 of 2", "### Part 3 of 3"))

    assert part_numbers(found) == [2, 3]
    assert select_part(found, None) == 2
    assert select_part(found, 3) == 3
    with pytest.raises(UsageError, match=r"\.gauntlet/plan\.md has no part 1, its parts are 2, 3"):
        select_part(found, 1)


def test_scenario_problems_name_every_scenario_without_an_id_of_its_own() -> None:
    found = scenarios(
        "```gherkin\nScenario: one\nScenario: S1 a\nScenario: two\nScenario: S1 b\n"
        "Scenario: S2 c\nScenario: S2 d\nScenario: S3 e\n```\n"
    )

    assert scenario_problems(found) == [
        'the scenario "one" has no id, start its title with one like S1',
        'the scenario "two" has no id, start its title with one like S1',
        "S1 names more than one scenario",
        "S2 names more than one scenario",
    ]
    assert scenario_problems([]) == [".gauntlet/plan.md has no scenario in a gherkin block"]
    assert scenario_problems(found[-1:]) == []


def test_loop_sections_collect_every_non_blank_line_after_first_heading() -> None:
    text = (
        "# Plan: Loop\n\n"
        "## External Boundaries & Spike Check\n"
        "\n"
        "| Trigger | Boundary | Spike |\n"
        "```text\n"
        "fenced   line\n"
        "```\n"
        "## External Boundaries & Spike Check\n"
        "None — internal repo only\n\n"
        "## 2. Gherkin Scenarios\n"
        "```gherkin\nScenario: S1 — one\n```\n\n"
        "## Plan Review Ledger\n"
        "```gherkin\nScenario: S2 — hidden\n```\n"
        "## Plan Review Ledger\n"
        "| R1-1 | reviewer-1 | Issue | ADDRESSED | Fixed |\n"
    )

    found = parse(text)

    assert {"boundaries", "ledger"} <= found.sections
    assert found.boundaries == (
        "| Trigger | Boundary | Spike |",
        "```text",
        "fenced line",
        "```",
        "## External Boundaries & Spike Check",
        "None — internal repo only",
    )
    assert found.ledger == (
        "```gherkin",
        "Scenario: S2 — hidden",
        "```",
        "## Plan Review Ledger",
        "| R1-1 | reviewer-1 | Issue | ADDRESSED | Fixed |",
    )


def test_absent_loop_sections_yield_empty_tuples() -> None:
    found = parse(LONG_PLAN)

    assert found.boundaries == ()
    assert found.ledger == ()
    assert "boundaries" not in found.sections
    assert "ledger" not in found.sections


def test_empty_loop_section_is_in_sections_with_empty_body() -> None:
    text = "## External Boundaries & Spike Check\n\n## Plan Review Ledger\n   \n"

    found = parse(text)

    assert found.sections == {"boundaries", "ledger"}
    assert found.boundaries == ()
    assert found.ledger == ()


def test_hash_v2_changes_when_boundary_or_ledger_text_changes() -> None:
    base = (
        LONG_PLAN
        + "\n## External Boundaries & Spike Check\nNone — internal repo only\n"
        + "\n## Plan Review Ledger\n| ID | Reviewer | Issue | Status | Resolution |\n"
        + "|---|---|---|---|---|\n"
        + "| R1-1 | reviewer-1 | Gap | ADDRESSED | Fixed |\n"
    )

    assert parse(base).content_hash != parse(LONG_PLAN).content_hash
    assert parse(base.replace("Fixed", "Patched")).content_hash != parse(base).content_hash
    assert (
        parse(base.replace("internal repo only", "local only")).content_hash
        != parse(base).content_hash
    )


def test_hash_v2_matches_sorted_canonical_json_payload() -> None:
    text = (
        "# Plan: Canonical\n\n"
        "- **Branch:** `feat/canonical`\n\n"
        "## 1. Problem & Goal\nIncluded.\n\n"
        "## 2. Gherkin Scenarios\n"
        "```gherkin\nScenario: S1 — works\n```\n\n"
        "## 3. Tasks\n"
        "<details>\n<summary><strong>TASK-01</strong> · [S1] · Do</summary>\n"
        "- **Change:** `tests/a.py`\n</details>\n"
    )
    found = parse(text)
    expected_lines = [
        "# Plan: Canonical",
        "- **Branch:** `feat/canonical`",
        "## 1. Problem & Goal",
        "Included.",
        "## 2. Gherkin Scenarios",
        "```gherkin",
        "Scenario: S1 — works",
        "```",
        "## 3. Tasks",
        "<details>",
        "<summary><strong>TASK-01</strong> · [S1] · Do</summary>",
        "- **Change:** `tests/a.py`",
        "</details>",
    ]
    payload = {
        "v": 3,
        "lines": expected_lines,
        "plan": {
            "branch": found.branch,
            "scenarios": [astuple(item) for item in found.scenarios],
            "parts": [astuple(item) for item in found.parts],
            "tasks": [astuple(item) for item in found.tasks],
            "sections": sorted(found.sections),
            "boundaries": list(found.boundaries),
            "ledger": list(found.ledger),
        },
    }
    expected = hashlib.sha256(json.dumps(payload, sort_keys=True).encode("utf-8")).hexdigest()

    assert found.content_hash == expected


def test_hash_v2_changes_when_ledger_heading_is_indented_into_tasks() -> None:
    base = (
        LONG_PLAN
        + "\n## Plan Review Ledger\n"
        + "| ID | Reviewer | Issue | Status | Resolution |\n"
        + "|---|---|---|---|---|\n"
        + "| R1-1 | reviewer-1 | Gap | ADDRESSED | Fixed |\n"
    )
    indented = base.replace("\n## Plan Review Ledger\n", "\n ## Plan Review Ledger\n", 1)

    orig, forged = parse(base), parse(indented)

    assert "ledger" in orig.sections
    assert "ledger" not in forged.sections
    assert forged.ledger == ()
    assert forged.content_hash != orig.content_hash


def test_hash_v2_changes_when_ledger_lines_move_into_gherkin_fence_under_notes() -> None:
    ledger_lines = (
        "## Plan Review Ledger\n"
        "| ID | Reviewer | Issue | Status | Resolution |\n"
        "|---|---|---|---|---|\n"
        "| R1-1 | reviewer-1 | Gap | ADDRESSED | Fixed |\n"
    )
    base = LONG_PLAN + "\n" + ledger_lines
    fenced = LONG_PLAN + "\n## Notes\n```gherkin\n" + ledger_lines + "```\n"

    orig, forged = parse(base), parse(fenced)

    assert "ledger" in orig.sections
    assert "ledger" not in forged.sections
    assert forged.ledger == ()
    assert forged.content_hash != orig.content_hash


def test_s600_whole_file_hash_v3_changes_on_semantic_edits_and_handles_bom(
    tmp_path: Path,
) -> None:
    base = parse(LONG_PLAN)
    title_edit = LONG_PLAN.replace("# Plan: Discount codes", "# Plan: Promo codes", 1)
    branch_edit = LONG_PLAN.replace("`feat/discount-codes`", "`feat/promo-codes`", 1)
    problem_edit = LONG_PLAN.replace("A cart has no discount codes.", "Carts need promo codes.", 1)
    extra_heading = LONG_PLAN + "\n## Safety Requirements\nNever drop cart items.\n"
    extra_heading_edit = extra_heading.replace("Never drop", "Always keep", 1)

    for variant in (title_edit, branch_edit, problem_edit, extra_heading, extra_heading_edit):
        assert parse(variant).content_hash != base.content_hash
    assert parse(extra_heading_edit).content_hash != parse(extra_heading).content_hash

    respaced = (
        LONG_PLAN.replace(
            "A cart has no discount codes.", "A   cart\thas  no  discount codes.  ", 1
        )
        .replace("  1. Write failing", "\t1.   Write   failing", 1)
        .replace("</details>\n", "</details>\n\n\n")
    )
    assert parse(respaced).content_hash == base.content_hash

    bom_direct = parse("\ufeff" + LONG_PLAN)
    assert bom_direct == base
    bom_heading = "\ufeff## 1. Problem & Goal\nText.\n"
    assert parse(bom_heading).sections == {"problem"}
    assert parse(bom_heading).content_hash == parse(bom_heading[1:]).content_hash

    (tmp_path / ".gauntlet").mkdir()
    (tmp_path / PLAN_FILE).write_bytes(b"\xef\xbb\xbf" + LONG_PLAN.encode("utf-8"))
    from_disk = read(tmp_path, "feat/discount-codes")
    assert from_disk == base


def _structural_signature(text: str) -> tuple[object, ...]:
    found = parse(text)
    normalized_lines = tuple(
        norm
        for line in text.removeprefix("\ufeff").splitlines()
        if (norm := " ".join(line.split()))
    )
    return (
        found.branch,
        found.sections,
        found.scenarios,
        found.parts,
        found.tasks,
        found.boundaries,
        found.ledger,
        normalized_lines,
    )


def test_s601_metamorphic_injectivity_across_adversarial_plan_mutations() -> None:
    rich_base = (
        LONG_PLAN
        + "\n## External Boundaries & Spike Check\n"
        + "| Trigger | Boundary | Spike |\n"
        + "|---|---|---|\n"
        + "| 1 | Hook schema | `probe-hook` |\n"
        + "\n## Plan Review Ledger\n"
        + "| ID | Reviewer | Issue | Status | Resolution |\n"
        + "|---|---|---|---|---|\n"
        + "| R1-1 | reviewer-1 | Gap | ADDRESSED | Fixed |\n"
        + "\n## Notes\nInitial note.\n"
    )
    variants: list[tuple[str, str]] = [
        ("base", rich_base),
        ("title", rich_base.replace("# Plan: Discount codes", "# Plan: Checkout codes", 1)),
        ("branch", rich_base.replace("`feat/discount-codes`", "`feat/checkout-codes`", 1)),
        (
            "branch_space_a",
            rich_base.replace("`feat/discount-codes`", "`feat/discount codes`", 1),
        ),
        (
            "branch_space_b",
            rich_base.replace("`feat/discount-codes`", "`feat/discount  codes`", 1),
        ),
        ("problem_prose", rich_base.replace("Prices stay as they are.", "Keep prices intact.", 1)),
        ("problem_split", rich_base.replace("Add them to", "Add them\nto", 1)),
        ("notes_prose", rich_base.replace("Initial note.", "Revised note.", 1)),
        ("extra_section", rich_base + "\n## Rollout\nShip behind flag.\n"),
        (
            "indent_problem",
            rich_base.replace("## 1. Problem & Goal", " ## 1. Problem & Goal", 1),
        ),
        (
            "indent_boundaries",
            rich_base.replace(
                "## External Boundaries & Spike Check",
                " ## External Boundaries & Spike Check",
                1,
            ),
        ),
        (
            "indent_ledger",
            rich_base.replace("## Plan Review Ledger", " ## Plan Review Ledger", 1),
        ),
        ("indent_part2", rich_base.replace("### Part 2", " ### Part 2", 1)),
        (
            "join_details_part2",
            rich_base.replace("</details>\n\n### Part 2", "</details> ### Part 2", 1),
        ),
        (
            "join_read_change",
            rich_base.replace(
                "- **Read Directories / Reference Files:** `src/api/routes/orders.ts`, "
                "`tests/acceptance/`\n- **Modify / Create Files:**",
                "- **Read Directories / Reference Files:** `src/api/routes/orders.ts`, "
                "`tests/acceptance/` - **Modify / Create Files:**",
                1,
            ),
        ),
        (
            "detach_passes_on_base",
            rich_base.replace(
                "  @passes-on-base\n  Scenario: S3", "  @passes-on-base\n\n  Scenario: S3", 1
            ),
        ),
        (
            "scenario_inner_space",
            rich_base.replace("S1 — applies discount", "S1 — applies  discount", 1),
        ),
        ("scenario_step", rich_base.replace("Then the total is 90", "Then the total is 85", 1)),
        ("fence_language", rich_base.replace("```gherkin", "```text", 1)),
        (
            "empty_fence_problem",
            rich_base.replace("Prices stay as they are.", "Prices stay.\n```\n```", 1),
        ),
        (
            "ledger_in_gherkin_fence",
            rich_base.replace(
                "\n## Plan Review Ledger\n",
                "\n## Notes\n```gherkin\n## Plan Review Ledger\n",
                1,
            )
            + "```\n",
        ),
        (
            "boundary_none",
            rich_base.replace(
                "| Trigger | Boundary | Spike |\n|---|---|---|\n| 1 | Hook schema | `probe-hook` |",
                "None — internal repo only",
                1,
            ),
        ),
        ("boundary_edit", rich_base.replace("`probe-hook`", "`probe-other`", 1)),
        ("ledger_edit", rich_base.replace("ADDRESSED | Fixed", "CLOSED | Verified", 1)),
        (
            "task_title_space",
            rich_base.replace("Commit failing checkout test", "Commit  failing checkout test", 1),
        ),
        (
            "part_title_space",
            rich_base.replace("Discount codes at checkout", "Discount  codes at checkout", 1),
        ),
        ("task_change_file", rich_base.replace("`src/api/routes/cart.ts`", "`src/api/cart.ts`", 1)),
    ]

    parsed_variants = [(name, parse(body), _structural_signature(body)) for name, body in variants]
    same_lines_diff_struct = 0
    same_struct_diff_lines = 0

    for i, (name_a, plan_a, sig_a) in enumerate(parsed_variants):
        for name_b, plan_b, sig_b in parsed_variants[i + 1 :]:
            if sig_a != sig_b:
                assert plan_a.content_hash != plan_b.content_hash, (
                    f"Hash collision between {name_a} and {name_b}"
                )
            if sig_a[-1] == sig_b[-1] and sig_a[:-1] != sig_b[:-1]:
                same_lines_diff_struct += 1
            if sig_a[:-1] == sig_b[:-1] and sig_a[-1] != sig_b[-1]:
                same_struct_diff_lines += 1

    assert same_lines_diff_struct >= 5
    assert same_struct_diff_lines >= 5
