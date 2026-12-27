import json
from pathlib import Path

import pytest

from gauntlet.core.config import Memory
from gauntlet.gate import gate
from gauntlet.gate.protocol import plan_checks
from gauntlet.gate.protocol.plan import parse
from gauntlet.memory import episodes
from gauntlet.memory.episodes import Handoff
from tests.conftest import JS_FILES, Repo, Result, RunCli, check_lines
from tests.stories import (
    BRANCH,
    approve,
    caps_line,
    checks,
    failed,
    only,
    publish,
    story,
    used,
    used_json,
    write_plan,
)

CART = JS_FILES["src/cart.ts"]
TEST = "tests/discount.test.ts"
MODULE = "src/discount.ts"
NAMES = ["plan", "plan-unchanged", "plan-drift", "part-size", "scenario-tests-locked"]

SKILL_PLAN = """\
# Plan: Discount codes

- **Branch:** `feat/cart` · **Base:** `origin/main`

## 1. Problem & Goal
A cart has no discount. Add a discount code to the cart. The sum of the prices stays as it is.

## 2. Gherkin Scenarios
```gherkin
Feature: Discount codes

  Scenario: S1 — applies discount
    Given a cart of 100
    When the code SAVE10 is applied
    Then the total is 90

  @passes-on-base
  Scenario: S2 — adds the prices
    Given a cart of 1 and 2
    Then the total is 3
```

## 3. Tasks

### Part 1 of 1 · Discount codes on the cart · [S1, S2]

<details>
<summary><strong>TASK-01</strong> · [S1, S2] · Commit failing scenario tests</summary>

- **Read:** `src/cart.ts`
- **Change:** `tests/discount.test.ts`
- **Steps:**
  1. Write failing test `S1 — applies discount` in `tests/discount.test.ts`.
  2. Commit the test file alone.

</details>

<details>
<summary><strong>TASK-02</strong> · [S1] · Apply the discount</summary>

- **Read:** `src/cart.ts`
- **Change:** `src/discount.ts`, `src/cart.ts`
- **Steps:**
  1. Write `discount` in `src/discount.ts`.
  2. Call it in `src/cart.ts`.

</details>
"""

HEADER = (
    "# Plan: Discount codes\n\n- **Branch:** `feat/cart` · **Base:** `origin/main`\n\n"
    "## 1. Problem & Goal\nA cart has no discount.\n\n"
)
SCENARIOS = (
    "## 2. Gherkin Scenarios\n```gherkin\n"
    "Scenario: S1 — applies discount\n\nScenario: S2 — adds the prices\n\n"
    "Scenario: S3 — keeps the code\n```\n\n"
)


def task(name: str, ids: str, *change: str) -> str:
    files = ", ".join(f"`{path}`" for path in change)
    return (
        f"<details>\n<summary><strong>{name}</strong> · {ids} · Work</summary>\n\n"
        f"- **Change:** {files}\n\n</details>\n\n"
    )


def tasks(*written: str) -> str:
    return "## 3. Tasks\n\n" + "".join(written)


TWO_PARTS = (
    HEADER
    + SCENARIOS
    + tasks(
        "### Part 1 of 2 · On the cart · [S1, S2]\n\n",
        task("TASK-01", "[S1, S2]", TEST),
        task("TASK-02", "[S1]", MODULE, "src/cart.ts"),
        "### Part 2 of 2 · At checkout · [S3]\n\n",
        task("TASK-03", "[S3]", "tests/checkout.test.ts"),
        task("TASK-04", "[S3]", "src/checkout.ts"),
    )
)


def discount_story(repo: Repo, plan: str | None = SKILL_PLAN, **files: str) -> None:
    """A story branch that commits the scenario test alone and then the discount module with
    whatever else `files` holds. The plan stays a local file."""
    repo.story_branch(BRANCH)
    repo.write(TEST, 'test("S1 — applies discount", () => {});\n')
    repo.commit("Add the scenario tests")
    for name, text in {MODULE: "export {};\n", **files}.items():
        repo.write(name, text)
    repo.commit("Change the shop")
    if plan is not None:
        write_plan(repo, plan)


def line(run_cli: RunCli, repo: Repo, check: str, *options: str) -> str:
    return only(run_cli, repo, check, *options).out.rstrip("\n")


def test_a_story_that_keeps_to_its_plan_passes_every_plan_check_in_gate_order(
    js_repo: Repo, run_cli: RunCli
) -> None:
    discount_story(js_repo, **{"src/cart.ts": CART + "// uses the discount\n"})
    plan_hash = parse(SKILL_PLAN).content_hash
    head = js_repo.head()
    episodes.add_handoff(
        js_repo.root,
        Handoff(1.0, BRANCH, 1, "planner", "done", "p1", "plan", head, plan_hash, None),
        Memory(),
    )
    episodes.add_handoff(
        js_repo.root,
        Handoff(2.0, BRANCH, 1, "plan-reviewer", "approved", "r1", "ok", head, plan_hash, None),
        Memory(),
    )
    episodes.add_handoff(
        js_repo.root,
        Handoff(3.0, BRANCH, 1, "plan-reviewer", "approved", "r2", "ok", head, plan_hash, None),
        Memory(),
    )
    approve(js_repo, planHash=plan_hash)

    result = run_cli("gate", cwd=js_repo.root)

    shown = check_lines(result)
    assert result.code == 0
    assert shown[9:14] == [
        "PASS plan: 2 scenarios, 2 tasks in 1 part",
        "PASS plan-unchanged: the scenarios and tasks are as the user approved",
        "PASS plan-drift: 3 changed files, each one listed by a task of part 1 or a new test file",
        "PASS part-size: 2 changed lines in 2 non-test files, 400 allowed (maxDiffLines)",
        "PASS scenario-tests-locked: 1 scenario test as locked",
    ]
    assert [name.split(":")[0].split()[1] for name in shown] == list(gate.CHECKS)


def test_the_plan_checks_are_named_in_the_order_the_gate_runs_them() -> None:
    assert plan_checks.NAMES == ("plan", "plan-unchanged", "plan-drift", "part-size")
    assert gate.CHECKS[9:14] == tuple(NAMES)
    assert gate.CHECKS[14] == "repo-memory"
    assert gate.ONLY[:-2] == gate.CHECKS
    assert gate.ONLY[-2:] == ("review-quotes", "review-receipt")


@pytest.mark.parametrize("name", NAMES)
def test_without_a_plan_file_every_plan_check_is_skipped(
    js_repo: Repo, run_cli: RunCli, name: str
) -> None:
    discount_story(js_repo, plan=None)

    result = only(run_cli, js_repo, name)

    assert (result.code, result.out) == (0, f"SKIP {name}: no .gauntlet/plan.md\n")


@pytest.mark.parametrize("name", [*NAMES, "scenarios"])
def test_the_plan_of_another_branch_skips_every_check_that_reads_it_and_names_both_branches(
    js_repo: Repo, run_cli: RunCli, name: str
) -> None:
    discount_story(js_repo, plan=SKILL_PLAN.replace("`feat/cart`", "`feat/checkout`"))

    result = only(run_cli, js_repo, name)

    assert (result.code, result.out) == (
        0,
        f"SKIP {name}: .gauntlet/plan.md is the plan of the branch 'feat/checkout', and HEAD is "
        "on 'feat/cart'\n",
    )


def test_a_plan_that_names_no_branch_counts_for_the_branch_at_hand(
    js_repo: Repo, run_cli: RunCli
) -> None:
    discount_story(js_repo, plan=SKILL_PLAN.replace("- **Branch:** `feat/cart` · ", "- "))

    assert line(run_cli, js_repo, "plan") == "PASS plan: 2 scenarios, 2 tasks in 1 part"


def test_plan_passes_when_git_tracks_the_plan_file(js_repo: Repo, run_cli: RunCli) -> None:
    discount_story(js_repo, plan=None)
    js_repo.write(".gauntlet/plan.md", SKILL_PLAN)
    js_repo.git("add", "--", ".gauntlet/plan.md")
    js_repo.git("commit", "--only", "--message", "Commit the plan", "--", ".gauntlet/plan.md")

    result = only(run_cli, js_repo, "plan")

    assert result.code == 0
    assert result.out == "PASS plan: 2 scenarios, 2 tasks in 1 part\n"
    assert result.next_lines == [
        "next: run gauntlet-next gate without --only, the 'plan' check alone is not the whole gate"
    ]


def test_a_tracked_plan_of_another_branch_skips_plan_and_plan_drift(
    js_repo: Repo, run_cli: RunCli
) -> None:
    discount_story(js_repo, plan=None)
    js_repo.write(".gauntlet/plan.md", SKILL_PLAN.replace("`feat/cart`", "`feat/checkout`"))
    js_repo.git("add", "--", ".gauntlet/plan.md")
    js_repo.git("commit", "--only", "--message", "Commit the plan", "--", ".gauntlet/plan.md")

    assert line(run_cli, js_repo, "plan").startswith("SKIP plan: .gauntlet/plan.md is")
    assert line(run_cli, js_repo, "plan-drift").startswith("SKIP plan-drift: .gauntlet/plan.md is")


@pytest.mark.parametrize(
    ("old", "new", "problem"),
    [
        (
            "## 1. Problem & Goal",
            "## 1. Why",
            "the Problem section is missing, add a heading like '## 1. Problem & Goal'",
        ),
        (
            "## 2. Gherkin Scenarios",
            "Scenarios:",
            "the Scenarios section is missing, add a heading like '## 2. Gherkin Scenarios'",
        ),
        (
            "Scenario: S3 — keeps the code",
            "Scenario: keeps the code",
            'the scenario "keeps the code" has no id, start its title with one like S1; '
            "TASK-03 names the unknown scenario S3; TASK-04 names the unknown scenario S3; "
            "part 2 names the unknown scenario S3",
        ),
        (
            "Scenario: S2 — adds the prices",
            "Scenario: S1 — adds the prices",
            "S1 names more than one scenario; TASK-01 names the unknown scenario S2; "
            "part 1 names the unknown scenario S2",
        ),
        (
            "<strong>TASK-02</strong> · [S1] ·",
            "<strong>TASK-02</strong> ·",
            "TASK-02 names no scenario id, write them as [S1, S2] in its summary",
        ),
        (
            "<strong>TASK-02</strong> · [S1] ·",
            "<strong>TASK-02</strong> · [S1, S7, S8] ·",
            "TASK-02 names the unknown scenario S7, S8",
        ),
        (
            "- **Change:** `src/checkout.ts`",
            "- Change `src/checkout.ts`",
            "TASK-04 names no file to change, list them in backticks after **Change:**",
        ),
        (
            "<strong>TASK-04</strong>",
            "<strong>TASK-03</strong>",
            "TASK-03 names more than one task",
        ),
        (
            "### Part 2 of 2 · At checkout · [S3]",
            "### Part 1 of 2 · At checkout · [S3]",
            "part 1 has more than one header",
        ),
        (
            "### Part 2 of 2 · At checkout · [S3]",
            "### Part 2 of 2 · At checkout · [S3, S4]",
            "part 2 names the unknown scenario S4",
        ),
        (
            task("TASK-03", "[S3]", "tests/checkout.test.ts")
            + task("TASK-04", "[S3]", "src/checkout.ts"),
            "",
            "part 2 has no task; S3 is served by no task",
        ),
        (
            task("TASK-03", "[S3]", "tests/checkout.test.ts"),
            "",
            "TASK-04, the first task of part 2, changes src/checkout.ts: it must change test "
            "files only",
        ),
        (
            f"`{TEST}`",
            f"`{TEST}`, `src/cart.ts`, `tests/helpers.ts`",
            "TASK-01, the first task of part 1, changes src/cart.ts, tests/helpers.ts: it must "
            "change test files only",
        ),
        (
            "· [S3] · Work",
            "· [S2] · Work",
            "S3 is served by no task",
        ),
    ],
    ids=[
        "no problem section",
        "no scenarios section",
        "scenario without id",
        "scenario id twice",
        "task without scenario id",
        "task with unknown scenario ids",
        "task without a file to change",
        "task id twice",
        "part number twice",
        "part with unknown scenario id",
        "part without task",
        "first task changes product code",
        "first task changes a test and product code",
        "scenario served by no task",
    ],
)
def test_plan_fails_for_each_thing_that_is_wrong_with_the_plan(
    js_repo: Repo, run_cli: RunCli, old: str, new: str, problem: str
) -> None:
    assert old in TWO_PARTS
    discount_story(js_repo, plan=TWO_PARTS.replace(old, new))

    result = only(run_cli, js_repo, "plan")

    assert result.code == 1
    assert result.out == f"FAIL plan: {problem}\n"


def test_plan_fails_without_a_tasks_section_and_names_every_scenario_it_leaves_unserved(
    js_repo: Repo, run_cli: RunCli
) -> None:
    discount_story(js_repo, plan=TWO_PARTS.replace("## 3. Tasks", "## 3. Work"))

    assert line(run_cli, js_repo, "plan") == (
        "FAIL plan: the Tasks section is missing, add a heading like '## 3. Tasks'; "
        "S1 is served by no task; S2 is served by no task; S3 is served by no task"
    )


def test_plan_fails_on_a_tasks_section_without_a_task_and_a_plan_without_a_scenario(
    js_repo: Repo, run_cli: RunCli
) -> None:
    discount_story(js_repo, plan=HEADER + "## 2. Gherkin Scenarios\nNone yet.\n\n## 3. Tasks\n")

    assert line(run_cli, js_repo, "plan") == (
        "FAIL plan: .gauntlet/plan.md has no scenario in a gherkin block; the Tasks section "
        "holds no task"
    )


def test_plan_fails_for_a_task_above_the_first_part_header(js_repo: Repo, run_cli: RunCli) -> None:
    stray = tasks(task("TASK-00", "[S1]", "tests/stray.test.ts"))
    discount_story(js_repo, plan=TWO_PARTS.replace("## 3. Tasks\n\n", stray))

    assert line(run_cli, js_repo, "plan") == (
        "FAIL plan: TASK-00 stands above the first part header"
    )


def many_tasks(count: int) -> str:
    first = task("TASK-01", "[S1, S2, S3]", TEST)
    rest = [task(f"TASK-{number:02}", "[S1]", f"src/{number}.ts") for number in range(2, count + 1)]
    return HEADER + SCENARIOS + tasks(first, *rest)


def test_plan_allows_6_tasks_in_a_part_and_fails_on_7(js_repo: Repo, run_cli: RunCli) -> None:
    discount_story(js_repo, plan=many_tasks(6))
    six = line(run_cli, js_repo, "plan")
    write_plan(js_repo, many_tasks(7))
    seven = line(run_cli, js_repo, "plan")

    assert six == "PASS plan: 3 scenarios, 6 tasks in 1 part"
    assert seven == ("FAIL plan: the plan has 7 tasks, 6 are allowed (maxTasksPerPart): split it")


def test_max_tasks_per_part_is_counted_for_each_part_with_the_configured_limit(
    js_repo: Repo, run_cli: RunCli
) -> None:
    publish(js_repo, {".gauntlet.json": json.dumps({"maxTasksPerPart": 1})})
    discount_story(js_repo, plan=TWO_PARTS)
    one = line(run_cli, js_repo, "plan")
    js_repo.write(".gauntlet.json", json.dumps({"maxTasksPerPart": 2}))

    assert one == (
        "FAIL plan: part 1 has 2 tasks, 1 are allowed (maxTasksPerPart): split it; "
        "part 2 has 2 tasks, 1 are allowed (maxTasksPerPart): split it"
    )
    assert line(run_cli, js_repo, "plan").startswith("PASS plan: ")


def test_a_plan_that_changes_only_low_risk_files_needs_no_test_task(
    js_repo: Repo, run_cli: RunCli
) -> None:
    docs = HEADER + SCENARIOS + tasks(task("TASK-01", "[S1, S2, S3]", "README.md", "docs/a.txt"))
    discount_story(js_repo, plan=docs)
    passed = line(run_cli, js_repo, "plan")
    write_plan(js_repo, docs.replace("`docs/a.txt`", "`docs/a.txt`, `src/cart.ts`"))

    assert passed == "PASS plan: 3 scenarios, 1 task in 1 part"
    assert line(run_cli, js_repo, "plan") == (
        "FAIL plan: TASK-01, the first task of the plan, changes README.md, docs/a.txt, "
        "src/cart.ts: it must change test files only"
    )


def test_the_configured_globs_decide_what_a_test_file_and_a_low_risk_file_is(
    js_repo: Repo, run_cli: RunCli
) -> None:
    settings = {"testGlobs": ["checks/**"], "lowRiskGlobs": ["notes/**"]}
    publish(js_repo, {".gauntlet.json": json.dumps(settings)})
    first = HEADER + SCENARIOS + tasks(task("TASK-01", "[S1, S2, S3]", "checks/cart.ts"))
    discount_story(js_repo, plan=first)
    in_checks = line(run_cli, js_repo, "plan")
    write_plan(js_repo, first.replace("checks/cart.ts", "notes/cart.txt"))
    in_notes = line(run_cli, js_repo, "plan")
    write_plan(js_repo, first.replace("checks/cart.ts", TEST))

    assert in_checks == in_notes == "PASS plan: 3 scenarios, 1 task in 1 part"
    assert line(run_cli, js_repo, "plan") == (
        f"FAIL plan: TASK-01, the first task of the plan, changes {TEST}: it must change test "
        "files only"
    )


def test_a_plan_with_several_parts_says_which_one_is_checked_unless_the_run_names_one(
    js_repo: Repo, run_cli: RunCli
) -> None:
    discount_story(js_repo, plan=TWO_PARTS)

    assert line(run_cli, js_repo, "plan") == (
        "PASS plan: 3 scenarios, 4 tasks in 2 parts (part 1 of 2, pass --part <n> for another)"
    )
    assert line(run_cli, js_repo, "plan", "--part", "2") == (
        "PASS plan: 3 scenarios, 4 tasks in 2 parts"
    )


@pytest.mark.parametrize(
    ("plan", "part", "problem"),
    [
        (TWO_PARTS, "3", ".gauntlet/plan.md has no part 3, its parts are 1, 2"),
        (SKILL_PLAN, "2", ".gauntlet/plan.md has no part 2, its parts are 1"),
    ],
)
def test_a_part_the_plan_does_not_have_stops_the_gate_with_exit_code_2(
    js_repo: Repo, run_cli: RunCli, plan: str, part: str, problem: str
) -> None:
    discount_story(js_repo, plan=plan)

    result = run_cli("gate", "--part", part, cwd=js_repo.root)

    assert (result.code, result.out) == (2, "")
    assert problem in result.err
    assert result.next_lines == [
        "next: pass --part with the number of a part of the plan, then run the same command again"
    ]


@pytest.mark.parametrize("part", ["0", "-1", "one", "1.5"])
def test_a_part_that_is_no_number_of_1_or_more_is_a_usage_error(
    js_repo: Repo, run_cli: RunCli, part: str
) -> None:
    discount_story(js_repo)

    result = run_cli("gate", f"--part={part}", cwd=js_repo.root)

    assert (result.code, result.out) == (2, "")
    assert f"'{part}' is not the number of a part" in result.err


def test_a_part_is_not_looked_up_while_the_plan_is_absent(js_repo: Repo, run_cli: RunCli) -> None:
    discount_story(js_repo, plan=None)

    result = only(run_cli, js_repo, "plan", "--part", "9")

    assert (result.code, result.out) == (0, "SKIP plan: no .gauntlet/plan.md\n")


def test_plan_unchanged_fails_until_a_plan_approval_records_a_hash(
    js_repo: Repo, run_cli: RunCli
) -> None:
    discount_story(js_repo)
    without_record = line(run_cli, js_repo, "plan-unchanged")
    approve(js_repo, items=["part-size"])
    without_hash = line(run_cli, js_repo, "plan-unchanged")
    approve(js_repo, branch="feat/other", planHash="a" * 64)

    assert without_record == without_hash == "FAIL plan-unchanged: plan not approved yet"
    assert line(run_cli, js_repo, "plan-unchanged") == without_record


def test_plan_unchanged_passes_while_only_the_problem_text_and_the_layout_change(
    js_repo: Repo, run_cli: RunCli
) -> None:
    discount_story(js_repo)
    approve(js_repo, planHash=parse(SKILL_PLAN).content_hash)
    as_approved = only(run_cli, js_repo, "plan-unchanged")
    respaced = (
        SKILL_PLAN.replace("</details>\n", "</details>\n\n\n")
        .replace("  1. ", "   1.   ")
        .replace("A cart has no discount.", "A   cart   has   no   discount.")
    )
    write_plan(js_repo, respaced)

    assert respaced != SKILL_PLAN
    assert (as_approved.code, as_approved.out) == (
        0,
        "PASS plan-unchanged: the scenarios and tasks are as the user approved\n",
    )
    assert only(run_cli, js_repo, "plan-unchanged").out == as_approved.out


@pytest.mark.parametrize(
    ("old", "new"),
    [
        ("Then the total is 90", "Then the total is 99"),
        ("  @passes-on-base\n", ""),
        ("`src/discount.ts`, `src/cart.ts`", "`src/discount.ts`, `src/cart.ts`, `src/auth.ts`"),
        ("[S1] · Apply the discount", "[S1, S2] · Apply the discount"),
        ("  2. Commit the test file alone.\n", ""),
    ],
    ids=["scenario step", "tag", "file to change", "scenario ids of a task", "task step"],
)
def test_plan_unchanged_fails_when_a_scenario_or_a_task_differs_from_the_approved_plan(
    js_repo: Repo, run_cli: RunCli, old: str, new: str
) -> None:
    assert old in SKILL_PLAN
    discount_story(js_repo, plan=SKILL_PLAN.replace(old, new))
    approve(js_repo, planHash=parse(SKILL_PLAN).content_hash)

    result = only(run_cli, js_repo, "plan-unchanged")

    assert result.code == 1
    assert result.out == (
        "FAIL plan-unchanged: the scenarios or tasks of .gauntlet/plan.md differ from the plan "
        "the user approved: restore them, or ask the user to approve the plan again\n"
    )
    assert result.next_lines == [
        "next: undo what the failing 'plan-unchanged' check names, or stop and ask the user to "
        "approve it, then run gauntlet-next gate again"
    ]


def test_plan_unchanged_fails_when_an_approved_plan_is_deleted_or_points_to_another_branch(
    js_repo: Repo, run_cli: RunCli
) -> None:
    discount_story(js_repo)
    approve(js_repo, planHash=parse(SKILL_PLAN).content_hash)
    (js_repo.root / ".gauntlet/plan.md").unlink()
    deleted = only(run_cli, js_repo, "plan-unchanged")
    write_plan(js_repo, SKILL_PLAN.replace("`feat/cart`", "`feat/other`"))
    retargeted = only(run_cli, js_repo, "plan-unchanged")

    assert deleted.code == 1
    assert "a plan was approved for this branch, and now no .gauntlet/plan.md" in deleted.out
    assert retargeted.code == 1
    assert "is the plan of the branch 'feat/other'" in retargeted.out


def test_plan_drift_passes_on_listed_files_and_on_test_files_that_are_new(
    js_repo: Repo, run_cli: RunCli
) -> None:
    discount_story(
        js_repo,
        **{"src/cart.ts": CART + "// changed\n", "src/edge.test.ts": "", "spec/new.spec.js": ""},
    )

    result = only(run_cli, js_repo, "plan-drift")

    assert (result.code, result.out) == (
        0,
        "PASS plan-drift: 5 changed files, each one listed by a task of part 1 or a new test "
        "file\n",
    )


def test_plan_drift_fails_for_each_unlisted_product_file_and_each_unlisted_test_of_the_base(
    js_repo: Repo, run_cli: RunCli
) -> None:
    publish(js_repo, {"src/old.ts": "export {};\n", "src/moved.ts": "export const moved = 1;\n"})
    discount_story(
        js_repo,
        **{
            "src/tax.ts": "export {};\n",
            "src/cart.test.ts": JS_FILES["src/cart.test.ts"] + "// weakened\n",
            "docs/guide.md": "guide\n",
        },
    )
    js_repo.git("rm", "--quiet", "src/old.ts")
    js_repo.git("mv", "src/moved.ts", "src/renamed.ts")
    js_repo.commit("Remove and rename")
    js_repo.write("src/untracked.ts", "export {};\n")

    result = only(run_cli, js_repo, "plan-drift")

    assert result.code == 1
    assert result.out == (
        "FAIL plan-drift: files changed that no task of part 1 lists: "
        "docs/guide.md [plan-drift:docs/guide.md]; "
        "src/cart.test.ts [plan-drift:src/cart.test.ts]; "
        "src/moved.ts [plan-drift:src/moved.ts]; "
        "src/old.ts [plan-drift:src/old.ts]; "
        "src/renamed.ts [plan-drift:src/renamed.ts]; "
        "src/tax.ts [plan-drift:src/tax.ts]; "
        "src/untracked.ts [plan-drift:src/untracked.ts]\n"
    )
    assert result.next_lines == [
        "next: undo what the failing 'plan-drift' check names, or stop and ask the user to "
        "approve it, then run gauntlet-next gate again"
    ]


def test_plan_drift_lets_a_changed_test_of_the_base_through_when_a_task_lists_it(
    js_repo: Repo, run_cli: RunCli
) -> None:
    listed = SKILL_PLAN.replace(
        "`tests/discount.test.ts`\n", "`tests/discount.test.ts`, `src/cart.test.ts`\n"
    )
    discount_story(js_repo, plan=listed, **{"src/cart.test.ts": "// rewritten\n"})

    assert line(run_cli, js_repo, "plan-drift").startswith("PASS plan-drift: 3 changed files")


def test_plan_drift_reads_a_listed_folder_and_a_listed_glob(js_repo: Repo, run_cli: RunCli) -> None:
    listed = SKILL_PLAN.replace("`src/discount.ts`, `src/cart.ts`", "`src/pricing/`, `src/*.ts`")
    files = {"src/pricing/deep/rate.ts": "", "src/tax.ts": "", "src/pricing.ts": ""}
    discount_story(js_repo, plan=listed, **files)
    inside = only(run_cli, js_repo, "plan-drift")
    js_repo.write("src/deep/tax.ts", "export {};\n")
    js_repo.write("src/pricingx/rate.ts", "export {};\n")

    assert (inside.code, inside.out.split(",")[0]) == (0, "PASS plan-drift: 5 changed files")
    assert line(run_cli, js_repo, "plan-drift") == (
        "FAIL plan-drift: files changed that no task of part 1 lists: "
        "src/deep/tax.ts [plan-drift:src/deep/tax.ts]; "
        "src/pricingx/rate.ts [plan-drift:src/pricingx/rate.ts]"
    )


def test_plan_drift_passes_an_approved_file_and_the_gate_lists_the_approval(
    js_repo: Repo, run_cli: RunCli
) -> None:
    discount_story(js_repo, **{"src/tax.ts": "export {};\n", "src/vat.ts": "export {};\n"})
    approve(js_repo, items=["plan-drift:src/tax.ts", "plan-drift:src/other.ts"])
    one = only(run_cli, js_repo, "plan-drift")
    approve(js_repo, items=["plan-drift:src/tax.ts", "plan-drift:src/vat.ts"])

    both = only(run_cli, js_repo, "plan-drift")
    whole = run_cli("gate", "--json", cwd=js_repo.root)

    assert one.code == 1
    assert one.out.splitlines() == [
        "FAIL plan-drift: files changed that no task of part 1 lists: "
        "src/vat.ts [plan-drift:src/vat.ts]",
        *used(js_repo, "plan-drift:src/tax.ts"),
    ]
    assert both.code == 0
    assert both.out.splitlines() == [
        "PASS plan-drift: 4 changed files, each one listed by a task of part 1 or a new test "
        "file, 2 approved",
        *used(js_repo, "plan-drift:src/tax.ts", "plan-drift:src/vat.ts"),
    ]
    assert json.loads(whole.out)["approvalsUsed"] == used_json(
        js_repo, "plan-drift:src/tax.ts", "plan-drift:src/vat.ts"
    )


def test_plan_drift_looks_at_the_tasks_of_the_first_part_unless_the_run_names_another(
    js_repo: Repo, run_cli: RunCli
) -> None:
    files = {"tests/checkout.test.ts": "", "src/checkout.ts": "export {};\n"}
    story(js_repo, files)
    write_plan(js_repo, TWO_PARTS)

    first = only(run_cli, js_repo, "plan-drift")
    named = only(run_cli, js_repo, "plan-drift", "--part", "1")
    second = only(run_cli, js_repo, "plan-drift", "--part", "2")

    assert first.code == named.code == 1
    assert first.out == (
        "FAIL plan-drift: files changed that no task of part 1 lists (part 1 of 2, pass "
        "--part <n> for another): src/checkout.ts [plan-drift:src/checkout.ts]\n"
    )
    assert named.out == (
        "FAIL plan-drift: files changed that no task of part 1 lists: "
        "src/checkout.ts [plan-drift:src/checkout.ts]\n"
    )
    assert (second.code, second.out) == (
        0,
        "PASS plan-drift: 2 changed files, each one listed by a task of part 2 or a new test "
        "file\n",
    )


def test_plan_drift_counts_every_task_of_a_plan_without_part_headers(
    js_repo: Repo, run_cli: RunCli
) -> None:
    one_part = TWO_PARTS.replace("### Part 1 of 2 · On the cart · [S1, S2]\n", "").replace(
        "### Part 2 of 2 · At checkout · [S3]\n", ""
    )
    discount_story(js_repo, plan=one_part, **{"src/checkout.ts": "", "src/tax.ts": ""})

    assert line(run_cli, js_repo, "plan-drift") == (
        "FAIL plan-drift: files changed that no task lists: src/tax.ts [plan-drift:src/tax.ts]"
    )
    assert line(run_cli, js_repo, "plan") == "PASS plan: 3 scenarios, 4 tasks in 1 part"


def test_plan_drift_is_skipped_on_a_branch_that_changes_no_file(
    js_repo: Repo, run_cli: RunCli
) -> None:
    js_repo.story_branch(BRANCH)
    write_plan(js_repo, SKILL_PLAN)

    assert line(run_cli, js_repo, "plan-drift") == "SKIP plan-drift: no changed file"
    assert line(run_cli, js_repo, "part-size") == (
        "PASS part-size: 0 changed lines in 0 non-test files, 400 allowed (maxDiffLines)"
    )


def lines(count: int, word: str = "line") -> str:
    return "".join(f"{word} {number}\n" for number in range(count))


def test_part_size_counts_added_and_removed_lines_outside_test_files(
    js_repo: Repo, run_cli: RunCli
) -> None:
    publish(js_repo, {"src/old.ts": lines(7), "src/edit.ts": lines(10), "src/logo.png": "\0a\n"})
    files = {
        MODULE: lines(100),
        "src/big.test.ts": lines(900),
        "src/edit.ts": lines(8) + "new 8\nline 9\nadded\n",
        "src/logo.png": "\0b\n\0c\n",
    }
    discount_story(js_repo, **files)
    js_repo.git("rm", "--quiet", "src/old.ts")
    js_repo.write("src/untracked.ts", lines(3))

    result = only(run_cli, js_repo, "part-size")

    assert (result.code, result.out) == (
        0,
        "PASS part-size: 113 changed lines in 5 non-test files, 400 allowed (maxDiffLines)\n",
    )


def test_part_size_leaves_out_package_lock_files(js_repo: Repo, run_cli: RunCli) -> None:
    discount_story(
        js_repo,
        **{
            MODULE: lines(10),
            "package-lock.json": lines(900),
            "uv.lock": lines(900),
            "tests/fixtures/orders.json": lines(500),
        },
    )

    result = only(run_cli, js_repo, "part-size")

    assert (result.code, result.out) == (
        0,
        "PASS part-size: 10 changed lines in 1 non-test file, 400 allowed (maxDiffLines)\n",
    )


def test_t6_lockfile_with_listed_manifest_and_new_test_fixture_pass_plan_drift(
    js_repo: Repo, run_cli: RunCli
) -> None:
    plan_with_pkg = SKILL_PLAN.replace("`src/cart.ts`", "`src/cart.ts`, `package.json`")
    js_repo.story_branch(BRANCH)
    js_repo.write("package.json", '{"name": "shop", "dependencies": {"zod": "1.0.0"}}\n')
    js_repo.write("package-lock.json", '{"lockfileVersion": 3}\n')
    js_repo.write("tests/fixtures/orders.json", '[{"id": 1}]\n')
    js_repo.commit("Install dep and add fixture")
    write_plan(js_repo, plan_with_pkg)

    result = only(run_cli, js_repo, "plan-drift")

    assert result.code == 0


def test_u5_fixtures_under_src_or_app_are_not_treated_as_test_support(
    js_repo: Repo, run_cli: RunCli
) -> None:
    discount_story(
        js_repo,
        **{
            "src/fixtures/pricing.ts": "export const x = 1;\n",
            "app/spec/page.tsx": "export default function Page() { return null; }\n",
        },
    )

    result = only(run_cli, js_repo, "plan-drift")

    assert result.code == 1
    assert "src/fixtures/pricing.ts" in result.out
    assert "app/spec/page.tsx" in result.out


def test_v4_dunder_test_dirs_cypress_and_nx_libs_tests_count_as_test_support(
    js_repo: Repo, run_cli: RunCli
) -> None:
    discount_story(
        js_repo,
        **{
            "src/cart/__tests__/helper.ts": "export const h = 1;\n",
            "src/__mocks__/api.ts": "export const m = 1;\n",
            "cypress/fixtures/orders.json": "[]\n",
            "libs/ui/tests/helper.ts": "export const u = 1;\n",
        },
    )

    assert only(run_cli, js_repo, "plan-drift").code == 0


def test_part_size_counts_only_the_lines_that_differ_in_a_renamed_file(
    js_repo: Repo, run_cli: RunCli
) -> None:
    publish(js_repo, {"src/long.ts": lines(50)})
    js_repo.story_branch(BRANCH)
    js_repo.git("mv", "src/long.ts", "src/longer.ts")
    js_repo.write("src/longer.ts", lines(50) + "one more\n")
    js_repo.commit("Rename")
    write_plan(js_repo, SKILL_PLAN)

    assert line(run_cli, js_repo, "part-size") == (
        "PASS part-size: 1 changed line in 1 non-test file, 400 allowed (maxDiffLines)"
    )


def test_part_size_allows_the_limit_and_fails_one_line_above_it(
    js_repo: Repo, run_cli: RunCli
) -> None:
    discount_story(js_repo, **{MODULE: lines(400)})
    at_limit = only(run_cli, js_repo, "part-size")
    js_repo.write("src/tax.ts", "one more\n")

    above = only(run_cli, js_repo, "part-size")

    assert (at_limit.code, at_limit.out) == (
        0,
        "PASS part-size: 400 changed lines in 1 non-test file, 400 allowed (maxDiffLines)\n",
    )
    assert above.code == 1
    assert above.out == (
        "FAIL part-size: the part is too large: 401 changed lines in 2 non-test files, 400 "
        "allowed (maxDiffLines): split the part [part-size]\n"
    )


def test_part_size_uses_the_configured_limit_and_passes_once_approved(
    js_repo: Repo, run_cli: RunCli
) -> None:
    publish(js_repo, {".gauntlet.json": json.dumps({"maxDiffLines": 3})})
    discount_story(js_repo, **{MODULE: lines(4)})
    refused = only(run_cli, js_repo, "part-size")
    approve(js_repo, items=["part-size"])

    approved = only(run_cli, js_repo, "part-size")

    assert refused.code == 1
    assert refused.out == (
        "FAIL part-size: the part is too large: 4 changed lines in 1 non-test file, 3 allowed "
        "(maxDiffLines): split the part [part-size]\n"
    )
    assert approved.code == 0
    assert approved.out.splitlines() == [
        "PASS part-size: 4 changed lines in 1 non-test file, 3 allowed (maxDiffLines), 1 approved",
        *used(js_repo, "part-size"),
    ]


def as_json(run_cli: RunCli, repo: Repo, *options: str) -> Result:
    return run_cli("gate", "--json", *options, cwd=repo.root)


def test_json_holds_each_plan_check_with_its_status(js_repo: Repo, run_cli: RunCli) -> None:
    publish(js_repo, {".gauntlet.json": json.dumps({"maxDiffLines": 1})})
    discount_story(js_repo, **{"src/tax.ts": "export {};\n"})
    approve(js_repo, planHash="b" * 64)

    found = checks(as_json(run_cli, js_repo))
    alone = as_json(run_cli, js_repo, "--only", "plan-drift")

    assert {name: found[name]["status"] for name in NAMES[:4]} == {
        "plan": "pass",
        "plan-unchanged": "fail",
        "plan-drift": "fail",
        "part-size": "fail",
    }
    assert found["plan-drift"]["detail"] == (
        "files changed that no task of part 1 lists: src/tax.ts [plan-drift:src/tax.ts]"
    )
    assert alone.code == 1
    assert json.loads(alone.out) == {
        "ok": False,
        "base": json.loads(alone.out)["base"],
        "checks": [
            {"name": "plan-drift", "status": "fail", "detail": found["plan-drift"]["detail"]}
        ],
        "approvalsUsed": [],
        "caps": caps_line(js_repo),
        "envScrubbed": 0,
    }


def test_a_failed_plan_check_does_not_stop_the_later_checks_but_skips_the_scenarios(
    js_repo: Repo, run_cli: RunCli
) -> None:
    publish(js_repo, {".gauntlet.json": json.dumps({"commands": {"lint": "true"}})})
    discount_story(js_repo, **{"src/tax.ts": "export {};\n"})
    plan_hash = parse(SKILL_PLAN).content_hash
    head = js_repo.head()
    episodes.add_handoff(
        js_repo.root,
        Handoff(1.0, BRANCH, 1, "planner", "done", "p1", "plan", head, plan_hash, None),
        Memory(),
    )
    episodes.add_handoff(
        js_repo.root,
        Handoff(2.0, BRANCH, 1, "plan-reviewer", "approved", "r1", "ok", head, plan_hash, None),
        Memory(),
    )
    episodes.add_handoff(
        js_repo.root,
        Handoff(3.0, BRANCH, 1, "plan-reviewer", "approved", "r2", "ok", head, plan_hash, None),
        Memory(),
    )
    approve(js_repo, planHash=plan_hash)

    result = run_cli("gate", cwd=js_repo.root)

    shown = check_lines(result)
    assert result.code == 1
    assert [name.split(":")[0] for name in failed(shown)] == ["FAIL plan-drift"]
    assert [name.split(":")[0] for name in shown[-12:]] == [
        "PASS lint",
        "SKIP rules",
        "SKIP types",
        "PASS deps",
        "PASS deps-audit",
        "SKIP test",
        "SKIP coverage",
        "SKIP crap",
        "SKIP scenarios",
        "SKIP mutation",
        "SKIP unit-repeat",
        "SKIP bench",
    ]
    assert shown[-4] == "SKIP scenarios: earlier checks failed"


def test_the_plan_checks_leave_the_checkout_clean(js_repo: Repo, run_cli: RunCli) -> None:
    discount_story(js_repo)
    approve(js_repo, planHash=parse(SKILL_PLAN).content_hash)

    run_cli("gate", cwd=js_repo.root)

    assert js_repo.git("status", "--porcelain", "--untracked-files=all") == ""


def test_s602_committed_plan_passes_plan_and_untracked_plan_validates_until_clean_tree(
    js_repo: Repo, run_cli: RunCli
) -> None:
    js_repo.story_branch(BRANCH)
    exclude = js_repo.root / ".git" / "info" / "exclude"
    exclude.write_text("/.gauntlet/plan.md\n", encoding="utf-8")
    js_repo.write(".gauntlet/plan.md", SKILL_PLAN)

    # During planning before commit: plan validates structure, legacy exclude is pruned,
    # and clean-tree fails closed until .gauntlet/plan.md is committed.
    during_plan = only(run_cli, js_repo, "plan")
    assert during_plan.code == 0
    assert during_plan.out == "PASS plan: 2 scenarios, 2 tasks in 1 part\n"
    assert "/.gauntlet/plan.md" not in exclude.read_text(encoding="utf-8").splitlines()

    dirty = only(run_cli, js_repo, "clean-tree")
    assert dirty.code == 1
    assert ".gauntlet/plan.md" in dirty.out

    js_repo.git("add", "--", ".gauntlet/plan.md")
    js_repo.git("commit", "--only", "-m", "Commit approved plan", "--", ".gauntlet/plan.md")

    after_plan = only(run_cli, js_repo, "plan")
    after_clean = only(run_cli, js_repo, "clean-tree")
    assert after_plan.code == 0
    assert after_plan.out == "PASS plan: 2 scenarios, 2 tasks in 1 part\n"
    assert after_clean.code == 0
    assert after_clean.out == "PASS clean-tree: nothing uncommitted or untracked\n"


def test_s603_committed_plan_is_exempt_from_plan_drift_part_size_retro_repo_memory_and_hooks(
    js_repo: Repo, run_cli: RunCli
) -> None:
    import hashlib

    from gauntlet.agents.shared import contracts, records
    from gauntlet.agents.shared.records import Event, Install
    from gauntlet.core import config, git_ops
    from gauntlet.gate import gate_checks, tiers
    from gauntlet.gate.testing.anticheat import Scope
    from gauntlet.memory import repo_memory, retro

    js_repo.story_branch(BRANCH)
    base = js_repo.git("merge-base", "HEAD", "origin/main").strip()
    js_repo.write(".gauntlet/plan.md", SKILL_PLAN)
    js_repo.git("add", "--", ".gauntlet/plan.md")
    js_repo.git("commit", "--only", "-m", "Commit approved plan", "--", ".gauntlet/plan.md")

    # Artifacts-only diff: plan-drift skips, part-size counts 0 lines, tiers classifies Tier 0.
    assert line(run_cli, js_repo, "plan-drift") == "SKIP plan-drift: no changed file"
    assert line(run_cli, js_repo, "part-size") == (
        "PASS part-size: 0 changed lines in 0 non-test files, 400 allowed (maxDiffLines)"
    )
    settings = config.load(js_repo.root)
    ctx_only = gate_checks.context(js_repo.root, settings, base, js_repo.root)
    assert tiers.classify(Scope(ctx_only)) == tiers.Tier(0)

    # Add scenario test commit and 1-line product commit.
    js_repo.write(TEST, 'test("S1 — applies discount", () => {});\n')
    t_sha = js_repo.commit("Add scenario test")
    js_repo.write(MODULE, "export const d = 1;\n")
    p_sha = js_repo.commit("Add discount module")

    assert line(run_cli, js_repo, "plan-drift") == (
        "PASS plan-drift: 2 changed files, each one listed by a task of part 1 or a new test file"
    )
    assert line(run_cli, js_repo, "part-size") == (
        "PASS part-size: 1 changed line in 1 non-test file, 400 allowed (maxDiffLines)"
    )
    report = retro.analyze(js_repo.root, settings, 1)
    assert report.facts["diff_lines"] == 1
    compacted = repo_memory.compact(js_repo.root, branch=BRANCH, part=1)
    assert ".gauntlet/plan.md" not in compacted.files
    assert MODULE in compacted.files
    (js_repo.root / ".gauntlet/memory/episodes.jsonl").unlink()

    # Hooks mode: plan-only commit is exempt from coder attribution while coder commits pass.
    plan_hash = parse(SKILL_PLAN).content_hash
    approve(js_repo, BRANCH, planHash=plan_hash)
    cmd = "/opt/bin/gauntlet-next guard"
    hooks_cfg = {
        "PreToolUse": [{"matcher": "Bash", "hooks": [{"type": "command", "command": cmd}]}]
    }
    settings_path = js_repo.root / ".claude" / "settings.local.json"
    settings_path.parent.mkdir(parents=True, exist_ok=True)
    settings_path.write_text(json.dumps({"hooks": hooks_cfg}), encoding="utf-8")
    agent_path = js_repo.root / ".claude" / "agents" / "gauntlet-coder.md"
    agent_path.parent.mkdir(parents=True, exist_ok=True)
    agent_path.write_text("# coder\n", encoding="utf-8")
    digest = records.hooks_digest(settings_path, cmd)
    assert digest
    records.write_install(
        js_repo.root,
        Install(
            1.0,
            cmd,
            str(settings_path),
            {str(agent_path): hashlib.sha256(agent_path.read_bytes()).hexdigest()},
            digest,
        ),
    )
    records.append(
        js_repo.root, Event(10.0, "stop", "s", "p1", "gauntlet-planner", BRANCH, base, plan_hash)
    )
    for at, rid in ((20.0, "r1"), (22.0, "r2")):
        who = (rid, "gauntlet-plan-reviewer", BRANCH, base, plan_hash)
        records.append(
            js_repo.root, Event(at, "receipt", "s", *who, role="plan-reviewer", verdict="approved")
        )
        records.append(js_repo.root, Event(at + 1.0, "stop", "s", *who))

    pairs = ((t_sha, ""), (p_sha, ""))
    records.append(
        js_repo.root,
        Event(30.0, "commits", "s", "c1", "gauntlet-coder", BRANCH, p_sha, commits=pairs),
    )
    ctx_now = gate_checks.context(js_repo.root, settings, base, js_repo.root)
    ev = contracts.evidence(js_repo.root, 1, base)
    from dataclasses import replace

    ev_hooks = replace(ev, mode="hooks")
    res = contracts.role_receipts(ev_hooks, Scope(ctx_now))
    assert res.status == "pass", res.detail
    assert git_ops.is_gauntlet_artifact(".gauntlet/plan.md")


def test_s605_stale_committed_plan_on_main_is_ignored_by_caps_and_retro(
    js_repo: Repo,
) -> None:
    from gauntlet.core import caps, config
    from gauntlet.core.errors import UsageError
    from gauntlet.memory import retro

    stale_plan = (
        "# Plan: Old story\n\n"
        "- **Branch:** `feat/old-story` · **Base:** `origin/main`\n\n"
        "## 1. Problem & Goal\nOld story.\n\n"
        + SCENARIOS
        + tasks(
            "### Part 1 of 2 · Old part 1 · [S1, S2]\nEstimated non-test diff: ~10 lines\n\n",
            task("TASK-01", "[S1, S2]", TEST),
            task("TASK-02", "[S1]", MODULE),
            "### Part 2 of 2 · Old part 2 · [S3]\nEstimated non-test diff: ~10 lines\n\n",
            task("TASK-03", "[S3]", "tests/checkout.test.ts"),
            task("TASK-04", "[S3]", "src/checkout.ts"),
        )
    )
    js_repo.write(".gauntlet/plan.md", stale_plan)
    js_repo.git("add", "--", ".gauntlet/plan.md")
    js_repo.git("commit", "--only", "-m", "Merge old story plan", "--", ".gauntlet/plan.md")
    js_repo.git("push", "origin", "main")
    base = js_repo.head()

    js_repo.story_branch("feat/new-story")
    js_repo.write("src/cart.ts", "".join(f"export const v{i} = {i};\n" for i in range(50)))
    js_repo.commit("New story work without plan")

    assert caps.kept_for(js_repo.root, base, "feat/new-story", None) == ("feat/new-story", 1)
    with pytest.raises(UsageError, match="has only part 1"):
        caps.kept_for(js_repo.root, base, "feat/new-story", 2)
    assert caps.for_gate(js_repo.root, "feat/new-story", 2).over == ()

    report = retro.analyze(js_repo.root, config.load(js_repo.root), None)
    assert (report.branch, report.part) == ("feat/new-story", 1)
    assert report.facts["estimate_lines"] is None
    assert not any(a.key == "size-ratio" for a in report.anomalies)

    # Also verify a stale plan starting at Part 2 does not override default part 1.
    js_repo.git("switch", "main")
    part2_only = stale_plan.replace(
        "### Part 1 of 2 · Old part 1 · [S1, S2]\nEstimated non-test diff: ~10 lines\n\n"
        + task("TASK-01", "[S1, S2]", TEST)
        + task("TASK-02", "[S1]", MODULE),
        "",
    )
    js_repo.write(".gauntlet/plan.md", part2_only)
    js_repo.git("add", "--", ".gauntlet/plan.md")
    js_repo.git("commit", "--only", "-m", "Merge part2-only plan", "--", ".gauntlet/plan.md")
    js_repo.git("push", "origin", "main")
    base2 = js_repo.head()
    js_repo.story_branch("feat/brand-new")
    assert caps.kept_for(js_repo.root, base2, "feat/brand-new", None) == ("feat/brand-new", 1)


def test_plan_fails_closed_when_plan_file_is_git_ignored_until_tracked(
    js_repo: Repo, run_cli: RunCli
) -> None:
    js_repo.story_branch(BRANCH)
    js_repo.write(".gitignore", ".gauntlet/\n")
    js_repo.commit("Ignore .gauntlet directory")

    # Missing plan file while .gauntlet/ is ignored still skips cleanly.
    absent = only(run_cli, js_repo, "plan")
    assert (absent.code, absent.out) == (0, "SKIP plan: no .gauntlet/plan.md\n")

    # Untracked git-ignored plan fails closed.
    js_repo.write(".gauntlet/plan.md", SKILL_PLAN)
    ignored = only(run_cli, js_repo, "plan")
    assert ignored.code == 1
    assert "ignored by git" in ignored.out

    # Once force-tracked and committed, plan passes.
    js_repo.git("add", "--force", "--", ".gauntlet/plan.md")
    js_repo.git("commit", "--only", "-m", "Commit plan", "--", ".gauntlet/plan.md")
    tracked = only(run_cli, js_repo, "plan")
    assert tracked.code == 0
    assert tracked.out == "PASS plan: 2 scenarios, 2 tasks in 1 part\n"


def test_plan_fails_closed_when_plan_file_is_a_symlink(js_repo: Repo, run_cli: RunCli) -> None:
    js_repo.story_branch(BRANCH)
    js_repo.write("docs/real-plan.md", SKILL_PLAN)
    js_repo.commit("Add plan target")
    plan_path = js_repo.root / ".gauntlet" / "plan.md"
    plan_path.parent.mkdir(parents=True, exist_ok=True)
    plan_path.symlink_to("../docs/real-plan.md")
    js_repo.git("add", "--", ".gauntlet/plan.md")
    js_repo.git("commit", "--only", "-m", "Commit symlink plan", "--", ".gauntlet/plan.md")

    result = only(run_cli, js_repo, "plan")
    assert result.code == 1
    assert ".gauntlet/plan.md must be a regular file, not a symlink" in result.out


def test_plan_fails_closed_when_gauntlet_parent_directory_is_a_symlink(
    js_repo: Repo, run_cli: RunCli, tmp_path: Path
) -> None:
    outside = tmp_path / "outside-gauntlet"
    outside.mkdir()
    (outside / "plan.md").write_text(SKILL_PLAN, encoding="utf-8")
    js_repo.story_branch(BRANCH)
    (js_repo.root / ".gauntlet").symlink_to(outside)

    result = only(run_cli, js_repo, "plan")
    assert result.code == 1
    assert ".gauntlet/plan.md must be a regular file, not a symlink" in result.out


def test_s604_post_approval_problem_or_extra_heading_edit_fails_plan_unchanged(
    js_repo: Repo, run_cli: RunCli
) -> None:
    discount_story(js_repo)
    approve(js_repo, planHash=parse(SKILL_PLAN).content_hash)
    assert only(run_cli, js_repo, "plan-unchanged").code == 0

    problem_edited = SKILL_PLAN.replace(
        "A cart has no discount.", "Carts cannot apply promo codes yet.", 1
    )
    write_plan(js_repo, problem_edited)
    problem_result = only(run_cli, js_repo, "plan-unchanged")
    assert problem_result.code == 1
    assert problem_result.out.startswith("FAIL plan-unchanged:")

    extra_heading = SKILL_PLAN + "\n## Safety Requirements\nNever drop cart items.\n"
    write_plan(js_repo, extra_heading)
    heading_result = only(run_cli, js_repo, "plan-unchanged")
    assert heading_result.code == 1
    assert heading_result.out.startswith("FAIL plan-unchanged:")

    title_edited = SKILL_PLAN.replace("# Plan: Discount codes", "# Plan: Promo codes", 1)
    write_plan(js_repo, title_edited)
    title_result = only(run_cli, js_repo, "plan-unchanged")
    assert title_result.code == 1
    assert title_result.out.startswith("FAIL plan-unchanged:")
