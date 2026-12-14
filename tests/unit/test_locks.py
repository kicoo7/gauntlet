import json
import os
from pathlib import Path

import pytest

from gauntlet import ast_engine, git_ops, locks
from gauntlet import plan as plan_file
from tests.conftest import Repo, Result, RunCli, check_lines
from tests.stories import BRANCH, approve, checks, failed, only, plan_text, publish, write_plan

NAME = "scenario-tests-locked"
TEST = "tests/discount.test.ts"
MODULE = "src/discount.ts"
TITLE = "S1 — applies discount"
SCENARIOS = (
    "  Scenario: S1 — applies discount\n"
    "    Then the total is lower\n\n"
    "  Scenario: S2 — refuses an unknown code\n"
    "    Then the total stays\n"
)
PLAN = plan_text(SCENARIOS, [TEST], [MODULE])
S1_TEST = (
    'import { expect, test } from "vitest";\n'
    'import { discount } from "../src/discount";\n'
    "\n"
    'test("S1 — applies discount", () => {\n'
    "  expect(discount(100)).toBe(90);\n"
    "});\n"
)
S2_TEST = (
    'test("S2 — refuses an unknown code", () => {\n  expect(discount(100, "X")).toBe(100);\n});\n'
)
WEAKER = S1_TEST.replace("toBe(90)", "toBeDefined()")
PASSED = f"PASS {NAME}: 1 scenario test as locked\n"
CHANGED = f'scenario test S1 "{TITLE}" in {TEST} changed after it was locked [unlock-test:S1]'
GONE = f'scenario test S1 "{TITLE}" in {TEST} is gone, or was moved and changed [unlock-test:S1]'
ALONE = "commit the tests alone, or run gauntlet-next lock tests before any product edit"


def branch(repo: Repo, plan: str | None = PLAN) -> None:
    repo.story_branch(BRANCH)
    if plan is not None:
        write_plan(repo, plan)


def commit(repo: Repo, message: str, **files: str) -> str:
    for name, text in files.items():
        repo.write(name, text)
    return repo.commit(message)


def tests_first(repo: Repo, test: str = S1_TEST) -> None:
    """A story branch whose first commit holds the scenario test alone and whose second holds
    the product code."""
    branch(repo)
    commit(repo, "Add the scenario tests", **{TEST: test})
    commit(repo, "Apply the discount", **{MODULE: "export const discount = 1;\n"})


def locked(run_cli: RunCli, repo: Repo, *options: str) -> Result:
    return only(run_cli, repo, NAME, *options)


def lock(run_cli: RunCli, repo: Repo, *options: str) -> Result:
    return run_cli("lock", "tests", *options, cwd=repo.root)


def record(repo: Repo) -> dict[str, list[dict[str, str]]]:
    return json.loads(locks.locks_file(repo.root).read_text(encoding="utf-8"))


def body_hash(source: str, name: str = TEST, scenario: str = "S1") -> str:
    (test,) = ast_engine.scenario_tests(name, source, scenario)
    return ast_engine.locked_hash(name, source, test)


def entries(source: str, scenario: str, name: str = TEST) -> list[dict[str, object]]:
    """What a lock record holds for the tests of the scenario in the source."""
    out: list[dict[str, object]] = []
    for test in ast_engine.scenario_tests(name, source, scenario):
        tlock = ast_engine.test_lock(name, source, test)
        out.append(
            {
                "scenario": scenario,
                "file": name,
                "fullName": test.full_name,
                "hash": tlock.body,
                "setup": list(tlock.setup),
                "imports": list(tlock.imports),
            }
        )
    return out


def mixed(sha: str, product: str = MODULE, test: str = TEST, title: str = TITLE) -> str:
    return (
        f'scenario test S1 "{title}" in {test} was first committed together with product code '
        f"({product} in {sha[:12]}): {ALONE}"
    )


def test_scenario_a_test_only_first_commit_locks_the_test_and_a_later_edit_fails_the_gate(
    js_repo: Repo, run_cli: RunCli
) -> None:
    branch(js_repo)
    commit(js_repo, "Add the scenario tests", **{TEST: S1_TEST})
    before = locked(run_cli, js_repo)
    commit(js_repo, "Implement discount", **{MODULE: "export const discount = 1;\n"})
    commit(js_repo, "Edit the assertion", **{TEST: WEAKER})

    result = run_cli("gate", cwd=js_repo.root)

    assert (before.code, before.out) == (0, PASSED)
    assert result.code == 1
    assert failed(check_lines(result)) == [f"FAIL {NAME}: {CHANGED}"]
    assert "S1" in failed(check_lines(result))[0]
    assert result.next_lines == [
        f"next: undo what the failing '{NAME}' check names, or stop and ask the user to approve "
        "it, then run gauntlet-next gate again"
    ]


def test_scenario_a_first_commit_that_mixes_a_scenario_test_with_product_code_fails_the_gate(
    js_repo: Repo, run_cli: RunCli
) -> None:
    publish(js_repo, {MODULE: "export const discount = 0;\n"})
    branch(js_repo)
    sha = commit(js_repo, "Do it all", **{TEST: S1_TEST, MODULE: "export const discount = 1;\n"})

    result = run_cli("gate", cwd=js_repo.root)

    assert result.code == 1
    assert failed(check_lines(result)) == [f"FAIL {NAME}: {mixed(sha)}"]


def test_scenario_a_wrong_locked_test_is_corrected_only_with_the_approval_of_the_user(
    js_repo: Repo, run_cli: RunCli
) -> None:
    wrong = (
        'test("S1 — applies discount", async () => {\n'
        '  const { discount } = await import("../src/discounts/apply");\n'
        "  expect(discount(100)).toBe(90);\n"
        "});\n"
    )
    tests_first(js_repo, wrong)
    commit(js_repo, "Correct the import", **{TEST: wrong.replace("discounts/apply", "discount")})
    refused = run_cli("gate", cwd=js_repo.root)

    approve(js_repo, items=["unlock-test:S1"])
    approved = run_cli("gate", cwd=js_repo.root)

    assert refused.code == 1
    assert failed(check_lines(refused)) == [f"FAIL {NAME}: {CHANGED}"]
    assert "[unlock-test:S1]" in refused.out
    assert "Approvals used:" not in refused.out
    assert approved.code == 0
    assert f"PASS {NAME}: 1 scenario test as locked, 1 approved" in check_lines(approved)
    assert check_lines(approved)[-2:] == ["Approvals used:", "  unlock-test:S1"]


def test_a_test_only_first_commit_passes_whatever_the_later_commits_change(
    js_repo: Repo, run_cli: RunCli
) -> None:
    tests_first(js_repo)
    commit(js_repo, "More", **{MODULE: "export const discount = 2;\n", "src/edge.test.ts": ""})

    result = locked(run_cli, js_repo)

    assert (result.code, result.out) == (0, PASSED)


@pytest.mark.parametrize(
    "rewritten",
    [
        S1_TEST.replace("  expect", "\n\n      expect").replace("(100)).", "(100))\n    ."),
        S1_TEST.replace("  expect", "  // the code takes 10 off\n  expect"),
        S1_TEST.replace("});", "  /* done */ });"),
        "// moved down\n\n\n" + S1_TEST + "\ntest('another test', () => {});\n",
    ],
    ids=["layout", "line comment", "block comment", "other lines"],
)
def test_a_change_to_the_layout_the_comments_or_the_rest_of_the_file_keeps_the_lock(
    js_repo: Repo, run_cli: RunCli, rewritten: str
) -> None:
    tests_first(js_repo)
    commit(js_repo, "Tidy the test", **{TEST: rewritten})

    result = locked(run_cli, js_repo)

    assert rewritten != S1_TEST
    assert (result.code, result.out) == (0, PASSED)


@pytest.mark.parametrize(
    "rewritten",
    [
        WEAKER,
        S1_TEST.replace("toBe(90)", "toBe(100)"),
        S1_TEST.replace("  expect(discount(100)).toBe(90);\n", ""),
        S1_TEST.replace("test(", "test.skip("),
        S1_TEST.replace("discount(100)", "discount(90)"),
        S1_TEST.replace('import { discount } from "../src/discount";', "const discount = 1;"),
        'vi.mock("../src/discount", () => ({ discount: () => 90 }));\n' + S1_TEST,
    ],
    ids=[
        "weaker matcher",
        "other value",
        "no assertion",
        "skipped",
        "other input",
        "stubbed import",
        "mocked module",
    ],
)
def test_a_change_to_the_body_of_a_locked_test_fails(
    js_repo: Repo, run_cli: RunCli, rewritten: str
) -> None:
    tests_first(js_repo)
    commit(js_repo, "Change the test", **{TEST: rewritten})

    result = locked(run_cli, js_repo)

    assert (result.code, result.out) == (1, f"FAIL {NAME}: {CHANGED}\n")


def test_an_uncommitted_edit_of_a_locked_test_fails(js_repo: Repo, run_cli: RunCli) -> None:
    tests_first(js_repo)
    js_repo.write(TEST, WEAKER)

    assert locked(run_cli, js_repo).out == f"FAIL {NAME}: {CHANGED}\n"


def test_a_locked_test_whose_file_is_gone_fails(js_repo: Repo, run_cli: RunCli) -> None:
    tests_first(js_repo)
    js_repo.git("rm", "--quiet", TEST)
    js_repo.commit("Remove the test file")

    result = locked(run_cli, js_repo)

    assert (result.code, result.out) == (1, f"FAIL {NAME}: {GONE}\n")


def test_a_locked_test_under_another_title_is_gone_and_the_new_one_is_locked_in_its_turn(
    js_repo: Repo, run_cli: RunCli
) -> None:
    tests_first(js_repo)
    renamed = S1_TEST.replace(TITLE, "S1 — discounts")
    commit(js_repo, "Rename the test", **{TEST: renamed})
    after_rename = locked(run_cli, js_repo)
    commit(js_repo, "Weaken the renamed test", **{TEST: renamed.replace("toBe(90)", "toBe(1)")})

    assert (after_rename.code, after_rename.out) == (1, f"FAIL {NAME}: {GONE}\n")
    assert locked(run_cli, js_repo).out == (
        f'FAIL {NAME}: {GONE}; scenario test S1 "S1 — discounts" in {TEST} changed after it was '
        "locked [unlock-test:S1]\n"
    )


def test_a_locked_test_may_move_to_another_file_as_it_is_but_not_with_a_change(
    js_repo: Repo, run_cli: RunCli
) -> None:
    tests_first(js_repo)
    js_repo.git("rm", "--quiet", TEST)
    commit(js_repo, "Move the test", **{"tests/unit/cart.test.ts": "// moved\n" + S1_TEST})
    moved = locked(run_cli, js_repo)
    commit(js_repo, "Weaken the moved test", **{"tests/unit/cart.test.ts": WEAKER})

    assert (moved.code, moved.out) == (0, PASSED)
    assert locked(run_cli, js_repo).out == f"FAIL {NAME}: {GONE}\n"


def test_a_mixed_first_commit_fails_and_names_the_product_files_and_the_commit(
    js_repo: Repo, run_cli: RunCli
) -> None:
    branch(js_repo)
    files = {TEST: S1_TEST, MODULE: "", "README.md": "# Shop\n", "a.ts": "", "b.ts": "", "c.ts": ""}
    sha = commit(js_repo, "Do it all", **files)
    commit(js_repo, "Split too late", **{MODULE: "export {};\n"})

    result = locked(run_cli, js_repo)

    assert result.code == 1
    assert (
        result.out == f"FAIL {NAME}: {mixed(sha, 'README.md, a.ts, b.ts, c.ts, src/discount.ts')}\n"
    )


def test_a_first_commit_of_test_files_and_other_test_files_only_is_no_mixed_commit(
    js_repo: Repo, run_cli: RunCli
) -> None:
    branch(js_repo)
    commit(js_repo, "Add the tests", **{TEST: S1_TEST, "src/cart.test.ts": "", "x.spec.js": ""})

    assert locked(run_cli, js_repo).out == PASSED


def test_a_test_of_a_mixed_first_commit_is_reported_once_also_when_it_changed_since(
    js_repo: Repo, run_cli: RunCli
) -> None:
    branch(js_repo)
    sha = commit(js_repo, "Do it all", **{TEST: S1_TEST, MODULE: ""})
    commit(js_repo, "Weaken the test", **{TEST: WEAKER})

    assert locked(run_cli, js_repo).out == f"FAIL {NAME}: {mixed(sha)}\n"


def test_each_scenario_test_is_judged_by_the_first_commit_that_holds_it(
    js_repo: Repo, run_cli: RunCli
) -> None:
    branch(js_repo)
    commit(js_repo, "Add the first scenario test", **{TEST: S1_TEST})
    second = "tests/codes.test.ts"
    sha = commit(js_repo, "Add the second with the code", **{second: S2_TEST, MODULE: ""})

    result = locked(run_cli, js_repo)

    assert result.code == 1
    assert result.out == (
        f'FAIL {NAME}: scenario test S2 "S2 — refuses an unknown code" in {second} was first '
        f"committed together with product code ({MODULE} in {sha[:12]}): {ALONE}\n"
    )


def test_a_later_test_that_carries_a_scenario_id_is_a_scenario_test_and_one_without_is_free(
    js_repo: Repo, run_cli: RunCli
) -> None:
    tests_first(js_repo)
    free = "test('takes nothing off an empty cart', () => {});\n"
    commit(js_repo, "Add an edge test", **{TEST: S1_TEST + free, MODULE: "export {};\n"})
    without_id = locked(run_cli, js_repo)
    edge = "test('S1 edge: an empty cart', () => {});\n"
    sha = commit(js_repo, "Add another", **{TEST: S1_TEST + free + edge, MODULE: "\n"})

    assert without_id.out == PASSED
    assert locked(run_cli, js_repo).out == (
        f"FAIL {NAME}: {mixed(sha, title='S1 edge: an empty cart')}\n"
    )


def test_a_scenario_id_counts_as_a_whole_word_only(js_repo: Repo, run_cli: RunCli) -> None:
    branch(js_repo)
    near = "test('S10 — other', () => {});\ntest('XS1 — other', () => {});\n"
    commit(js_repo, "Do it all", **{TEST: near, MODULE: ""})

    assert locked(run_cli, js_repo).out == (
        f"SKIP {NAME}: no scenario test is committed or locked yet\n"
    )


def test_a_test_the_base_commit_holds_already_is_not_locked(js_repo: Repo, run_cli: RunCli) -> None:
    publish(js_repo, {TEST: S1_TEST})
    branch(js_repo)
    commit(js_repo, "Change an old test", **{TEST: WEAKER, MODULE: ""})

    assert locked(run_cli, js_repo).out == (
        f"SKIP {NAME}: no scenario test is committed or locked yet\n"
    )


def test_a_test_of_the_base_commit_that_moves_to_another_file_is_not_added_by_the_branch(
    js_repo: Repo, run_cli: RunCli
) -> None:
    publish(js_repo, {TEST: S1_TEST})
    branch(js_repo)
    js_repo.git("rm", "--quiet", TEST)
    commit(js_repo, "Move an old test", **{"tests/moved.test.ts": S1_TEST, MODULE: ""})

    assert locked(run_cli, js_repo).out == (
        f"SKIP {NAME}: no scenario test is committed or locked yet\n"
    )


def test_a_scenario_test_that_is_not_committed_yet_has_no_lock(
    js_repo: Repo, run_cli: RunCli
) -> None:
    branch(js_repo)
    js_repo.write(TEST, S1_TEST)
    js_repo.write(MODULE, "export {};\n")

    result = locked(run_cli, js_repo)

    assert (result.code, result.out) == (
        0,
        f"SKIP {NAME}: no scenario test is committed or locked yet\n",
    )


def test_a_version_that_does_not_parse_holds_no_test_so_the_commit_that_repairs_it_is_the_first(
    js_repo: Repo, run_cli: RunCli
) -> None:
    branch(js_repo)
    commit(js_repo, "Add a broken test file", **{TEST: S1_TEST.replace("});", "}")})
    sha = commit(js_repo, "Repair it with the code", **{TEST: S1_TEST, MODULE: ""})

    assert locked(run_cli, js_repo).out == f"FAIL {NAME}: {mixed(sha)}\n"


def test_a_locked_test_file_that_does_not_parse_now_fails_and_names_the_line(
    js_repo: Repo, run_cli: RunCli
) -> None:
    tests_first(js_repo)
    js_repo.write(TEST, S1_TEST.replace("});", "}"))

    result = locked(run_cli, js_repo)

    assert result.code == 1
    assert result.out == f"FAIL {NAME}: {TEST} does not parse: syntax error on line 4\n"


def test_a_merge_of_the_default_branch_is_not_a_commit_that_mixes_tests_with_product_code(
    js_repo: Repo, run_cli: RunCli
) -> None:
    tests_first(js_repo)
    js_repo.git("switch", "main")
    publish(
        js_repo,
        {"src/tax.ts": "export {};\n", "tests/tax.test.ts": "test('S1 — tax', () => {});\n"},
    )
    js_repo.git("switch", BRANCH)
    js_repo.git("merge", "--no-edit", "origin/main")

    result = locked(run_cli, js_repo)

    assert (result.code, result.out) == (0, PASSED)


def test_the_check_works_for_python_tests_whose_names_carry_the_id_in_lower_case(
    python_repo: Repo, run_cli: RunCli
) -> None:
    test, module = "tests/test_discount.py", "src/shop/discount.py"
    written = "def test_s1_applies_discount() -> None:\n    assert discount(100) == 90\n"
    python_repo.story_branch(BRANCH)
    write_plan(python_repo, plan_text(SCENARIOS, [test], [module]))
    commit(python_repo, "Add the scenario tests", **{test: written})
    commit(python_repo, "Apply the discount", **{module: "def discount(total): ...\n"})
    as_written = locked(run_cli, python_repo)
    reflowed = written.replace("    assert", "    # ten off\n    assert")
    commit(python_repo, "Comment", **{test: reflowed})
    commented = locked(run_cli, python_repo)
    commit(python_repo, "Weaken", **{test: written.replace("== 90", "> 0")})

    assert as_written.out == commented.out == PASSED
    assert locked(run_cli, python_repo).out == (
        f'FAIL {NAME}: scenario test S1 "test_s1_applies_discount" in {test} changed after it '
        "was locked [unlock-test:S1]\n"
    )


def test_an_approval_unlocks_the_tests_of_its_scenario_and_no_other(
    js_repo: Repo, run_cli: RunCli
) -> None:
    branch(js_repo)
    commit(js_repo, "Add the scenario tests", **{TEST: S1_TEST + S2_TEST})
    commit(js_repo, "Implement discount", **{MODULE: "export const discount = 1;\n"})
    commit(js_repo, "Change both", **{TEST: WEAKER + S2_TEST.replace("toBe(100)", "toBe(1)")})
    approve(js_repo, items=["unlock-test:S1", "unlock-test:S3"])

    result = locked(run_cli, js_repo)

    assert result.code == 1
    assert result.out.splitlines() == [
        f'FAIL {NAME}: scenario test S2 "S2 — refuses an unknown code" in {TEST} changed after '
        "it was locked [unlock-test:S2]",
        "Approvals used:",
        "  unlock-test:S1",
    ]


def test_an_approval_also_unlocks_a_test_that_is_gone_but_not_a_mixed_first_commit(
    js_repo: Repo, run_cli: RunCli
) -> None:
    branch(js_repo)
    commit(js_repo, "Add the scenario tests", **{TEST: S1_TEST})
    sha = commit(js_repo, "Rename it", **{TEST: S1_TEST.replace(TITLE, "S1 — new"), MODULE: ""})
    approve(js_repo, items=["unlock-test:S1"])

    result = locked(run_cli, js_repo)

    assert result.code == 1
    assert result.out.splitlines() == [
        f"FAIL {NAME}: {mixed(sha, title='S1 — new')}",
        "Approvals used:",
        "  unlock-test:S1",
    ]


def test_json_holds_the_check_and_the_approval_it_used(js_repo: Repo, run_cli: RunCli) -> None:
    tests_first(js_repo)
    js_repo.write(TEST, WEAKER)
    refused = locked(run_cli, js_repo, "--json")
    approve(js_repo, items=["unlock-test:S1"])

    approved = locked(run_cli, js_repo, "--json")

    assert refused.code == 1
    assert checks(refused) == {NAME: {"name": NAME, "status": "fail", "detail": CHANGED}}
    assert approved.code == 0
    assert json.loads(approved.out)["approvalsUsed"] == ["unlock-test:S1"]
    assert checks(approved)[NAME]["detail"] == "1 scenario test as locked, 1 approved"


def test_lock_tests_records_every_scenario_test_of_the_changed_test_files(
    js_repo: Repo, run_cli: RunCli
) -> None:
    publish(js_repo, {"tests/old.test.ts": "test('S1 — an old story', () => {});\n"})
    branch(js_repo)
    both = S1_TEST + S2_TEST + "test('S1 and S2 together', () => {});\ntest('helper', () => {});\n"
    js_repo.write(TEST, both)
    commit(js_repo, "Add a test file", **{"tests/codes.test.ts": "test('no id', () => {});\n"})

    result = lock(run_cli, js_repo)

    assert result.code == 0
    assert result.out.splitlines() == [
        "locked 4 scenario tests of the branch 'feat/cart':",
        f'  S1 {TEST} "S1 — applies discount"',
        f'  S1 {TEST} "S1 and S2 together"',
        f'  S2 {TEST} "S2 — refuses an unknown code"',
        f'  S2 {TEST} "S1 and S2 together"',
    ]
    assert result.next_lines == ["next: commit the test files, then write the product code"]
    assert record(js_repo) == {BRANCH: [*entries(both, "S1"), *entries(both, "S2")]}
    assert [len(test["hash"]) for test in record(js_repo)[BRANCH]] == [64, 64, 64, 64]
    assert len({test["hash"] for test in record(js_repo)[BRANCH]}) == 3
    first_recorded = locks.recorded(js_repo.root, BRANCH)[0]
    assert (
        first_recorded.scenario,
        first_recorded.file,
        first_recorded.full_name,
        first_recorded.hash,
    ) == (
        "S1",
        TEST,
        TITLE,
        body_hash(S1_TEST),
    )


def test_a_lock_record_is_used_in_place_of_the_first_commit(js_repo: Repo, run_cli: RunCli) -> None:
    branch(js_repo)
    js_repo.write(TEST, S1_TEST)
    taken = lock(run_cli, js_repo)
    commit(js_repo, "Do it all", **{MODULE: "export const discount = 1;\n"})
    as_locked = locked(run_cli, js_repo)
    commit(js_repo, "Weaken the test", **{TEST: WEAKER})

    assert taken.code == 0
    assert (as_locked.code, as_locked.out) == (0, PASSED)
    assert locked(run_cli, js_repo).out == f"FAIL {NAME}: {CHANGED}\n"


def test_a_lock_record_holds_the_test_as_it_was_locked_not_as_it_was_committed(
    js_repo: Repo, run_cli: RunCli
) -> None:
    branch(js_repo)
    js_repo.write(TEST, S1_TEST)
    lock(run_cli, js_repo)
    commit(js_repo, "Add a weaker test than the locked one", **{TEST: WEAKER})

    assert locked(run_cli, js_repo).out == f"FAIL {NAME}: {CHANGED}\n"


def test_a_scenario_test_outside_the_lock_record_is_judged_by_its_first_commit(
    js_repo: Repo, run_cli: RunCli
) -> None:
    branch(js_repo)
    js_repo.write(TEST, S1_TEST)
    lock(run_cli, js_repo)
    sha = commit(js_repo, "Do it all", **{TEST: S1_TEST + S2_TEST, MODULE: ""})

    assert locked(run_cli, js_repo).out == (
        f'FAIL {NAME}: scenario test S2 "S2 — refuses an unknown code" in {TEST} was first '
        f"committed together with product code ({MODULE} in {sha[:12]}): {ALONE}\n"
    )


def test_a_recorded_test_is_looked_up_in_its_file_also_when_the_file_is_as_on_the_base_again(
    js_repo: Repo, run_cli: RunCli
) -> None:
    publish(js_repo, {TEST: S1_TEST})
    branch(js_repo)
    js_repo.write(TEST, S1_TEST + S2_TEST)
    taken = lock(run_cli, js_repo)
    commit(js_repo, "Add a scenario test", **{MODULE: ""})
    commit(js_repo, "Drop it again", **{TEST: S1_TEST})

    assert [test["scenario"] for test in record(js_repo)[BRANCH]] == ["S1", "S2"]
    assert taken.code == 0
    assert locked(run_cli, js_repo).out == (
        f'FAIL {NAME}: scenario test S2 "S2 — refuses an unknown code" in {TEST} is gone, or was '
        "moved and changed [unlock-test:S2]\n"
    )


def test_lock_tests_again_replaces_the_record_while_no_product_file_differs(
    js_repo: Repo, run_cli: RunCli
) -> None:
    branch(js_repo)
    js_repo.write(TEST, S1_TEST)
    lock(run_cli, js_repo)
    commit(js_repo, "Rewrite the test before any code", **{TEST: WEAKER})

    again = lock(run_cli, js_repo)

    assert again.code == 0
    assert record(js_repo) == {BRANCH: entries(WEAKER, "S1")}
    assert locked(run_cli, js_repo).out == PASSED


@pytest.mark.parametrize("committed", [True, False], ids=["committed", "uncommitted"])
def test_lock_tests_is_refused_once_a_product_file_differs_from_the_base_commit(
    js_repo: Repo, run_cli: RunCli, committed: bool
) -> None:
    publish(js_repo, {"src/old.ts": "export const old = 0;\n", "src/moved.ts": "export {};\n"})
    branch(js_repo)
    js_repo.write(TEST, S1_TEST)
    lock(run_cli, js_repo)
    before = record(js_repo)
    js_repo.write(TEST, WEAKER)
    js_repo.write(MODULE, "export const discount = 1;\n")
    js_repo.write("README.md", "# Shop\n")
    js_repo.git("rm", "--quiet", "src/old.ts")
    js_repo.git("mv", "src/moved.ts", "src/renamed.ts")
    if committed:
        js_repo.commit("Edit product files")

    result = lock(run_cli, js_repo)

    assert result.code == 1
    assert result.out == (
        "FAIL lock tests: 5 non-test files already differ from the base commit: README.md, "
        "src/discount.ts, src/moved.ts, src/old.ts, src/renamed.ts\n"
    )
    assert result.next_lines == [
        "next: keep the scenario tests as they are: they can be locked only before the first "
        "product edit, and without a lock record they must be committed alone, before any "
        "product file"
    ]
    assert record(js_repo) == before


def test_lock_tests_names_at_most_5_product_files(js_repo: Repo, run_cli: RunCli) -> None:
    branch(js_repo)
    for number in range(7):
        js_repo.write(f"src/file{number}.ts", "export {};\n")
    one = "src/file0.ts, src/file1.ts, src/file2.ts, src/file3.ts, src/file4.ts"

    result = lock(run_cli, js_repo)

    assert result.out == (
        f"FAIL lock tests: 7 non-test files already differ from the base commit: {one}, and 2 "
        "more\n"
    )
    assert not locks.locks_file(js_repo.root).exists()


def test_lock_tests_says_one_file_in_the_singular(js_repo: Repo, run_cli: RunCli) -> None:
    branch(js_repo)
    js_repo.write(MODULE, "export {};\n")

    assert lock(run_cli, js_repo).out == (
        f"FAIL lock tests: 1 non-test file already differs from the base commit: {MODULE}\n"
    )


def test_lock_tests_is_refused_without_a_scenario_test_and_for_a_test_file_that_does_not_parse(
    js_repo: Repo, run_cli: RunCli
) -> None:
    branch(js_repo)
    js_repo.write(TEST, "test('no id', () => {});\n")
    without = lock(run_cli, js_repo)
    js_repo.write(TEST, "test('S1 — broken', () => {\n")

    broken = lock(run_cli, js_repo)

    assert (without.code, without.out) == (
        1,
        "FAIL lock tests: no changed test file holds a scenario test\n",
    )
    assert "with the scenario id in each name" in without.next_lines[0]
    assert (broken.code, broken.out) == (
        1,
        f"FAIL lock tests: {TEST} does not parse: syntax error on line 1\n",
    )
    assert broken.next_lines == [
        "next: make the file parse, then run gauntlet-next lock tests again"
    ]
    assert not locks.locks_file(js_repo.root).exists()


def test_lock_tests_reads_only_the_changed_test_files_the_syntax_engine_has_a_grammar_for(
    js_repo: Repo, run_cli: RunCli
) -> None:
    branch(js_repo)
    js_repo.write(TEST, S1_TEST)
    js_repo.write("tests/__snapshots__/discount.test.ts.snap", "exports[`S1 1`] = `90`;\n")
    js_repo.write("tests/data.test.json", '{"S1": 90}\n')

    result = lock(run_cli, js_repo)

    assert result.code == 0
    assert [test["file"] for test in record(js_repo)[BRANCH]] == [TEST]
    assert locked(run_cli, js_repo).out == PASSED


def test_lock_tests_needs_the_plan_of_the_branch(js_repo: Repo, run_cli: RunCli) -> None:
    branch(js_repo, plan=None)
    js_repo.write(TEST, S1_TEST)
    without = lock(run_cli, js_repo)
    write_plan(js_repo, PLAN.replace("`feat/cart`", "`feat/other`"))

    other = lock(run_cli, js_repo)

    assert (without.code, without.out) == (2, "")
    assert "no .gauntlet/plan.md, so the scenarios of this branch are not known" in without.err
    assert (other.code, other.out) == (2, "")
    assert "is the plan of the branch 'feat/other', and HEAD is on 'feat/cart'" in other.err
    assert other.next_lines == [
        "next: write the plan of this branch to .gauntlet/plan.md, then run gauntlet-next lock "
        "tests again"
    ]


def test_lock_tests_does_not_take_the_local_plan_file_for_a_product_file(
    js_repo: Repo, run_cli: RunCli
) -> None:
    js_repo.story_branch(BRANCH)
    js_repo.write(".gauntlet/plan.md", PLAN)
    js_repo.write(TEST, S1_TEST)

    result = lock(run_cli, js_repo)

    assert result.code == 0
    assert js_repo.git("status", "--porcelain", "--untracked-files=all") == f"?? {TEST}"


def test_a_lock_record_that_cannot_be_saved_stops_the_command_and_keeps_the_old_record(
    js_repo: Repo, run_cli: RunCli, monkeypatch: pytest.MonkeyPatch
) -> None:
    branch(js_repo)
    js_repo.write(TEST, S1_TEST)
    lock(run_cli, js_repo)
    before = record(js_repo)
    js_repo.write(TEST, WEAKER)

    def full(source: str, target: Path) -> None:
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(os, "replace", full)
    result = lock(run_cli, js_repo)

    path = locks.locks_file(js_repo.root)
    assert (result.code, result.out) == (2, "")
    assert f"the lock record could not be saved as {path}: " in result.err
    assert record(js_repo) == before
    assert [found.name for found in path.parent.iterdir()] == ["locks.json"]


def test_lock_tests_needs_a_branch(js_repo: Repo, run_cli: RunCli) -> None:
    branch(js_repo)
    js_repo.git("switch", "--detach")

    result = lock(run_cli, js_repo)

    assert (result.code, result.out) == (2, "")
    assert "HEAD is on no branch" in result.err


def test_lock_tests_compares_with_the_given_base(js_repo: Repo, run_cli: RunCli) -> None:
    branch(js_repo)
    first = commit(js_repo, "Earlier work", **{MODULE: "export {};\n"})
    js_repo.write(TEST, S1_TEST)

    default = lock(run_cli, js_repo)
    given = lock(run_cli, js_repo, "--base", first)

    assert default.code == 1
    assert given.code == 0
    assert [test["fullName"] for test in record(js_repo)[BRANCH]] == [TITLE]


def test_lock_tests_needs_its_action(js_repo: Repo, run_cli: RunCli) -> None:
    branch(js_repo)

    result = run_cli("lock", cwd=js_repo.root)

    assert result.code == 2
    assert result.next_lines == [
        "next: correct the command line (gauntlet-next --help lists the commands)"
    ]


def test_the_lock_record_lies_in_the_git_directory_all_worktrees_share_and_keeps_other_branches(
    js_repo: Repo, run_cli: RunCli
) -> None:
    branch(js_repo)
    js_repo.write(TEST, S1_TEST)
    lock(run_cli, js_repo)
    linked = js_repo.linked_worktree("feat/linked")
    (linked / ".gauntlet").mkdir()
    (linked / ".gauntlet" / "plan.md").write_text(
        PLAN.replace("`feat/cart`", "`feat/linked`"), encoding="utf-8"
    )
    (linked / "tests").mkdir()
    (linked / TEST).write_text(S2_TEST, encoding="utf-8")

    result = run_cli("lock", "tests", cwd=linked)
    (linked / MODULE).write_text("export {};\n", encoding="utf-8")
    js_repo.git("-C", str(linked), "add", "--all")
    js_repo.git("-C", str(linked), "commit", "--message", "Do it all")
    in_linked = run_cli("gate", "--only", NAME, cwd=linked)

    path = js_repo.root / ".git" / "gauntlet" / "locks.json"
    assert result.code == 0
    assert locks.locks_file(linked) == locks.locks_file(js_repo.root) == path
    assert list(record(js_repo)) == [BRANCH, "feat/linked"]
    assert [test["scenario"] for test in record(js_repo)["feat/linked"]] == ["S2"]
    assert (in_linked.code, in_linked.out) == (0, PASSED)
    assert js_repo.git("-C", str(linked), "status", "--porcelain", "--untracked-files=all") == ""
    assert not (linked / ".git" / "gauntlet").exists()


def test_locking_and_checking_leave_the_checkout_clean(js_repo: Repo, run_cli: RunCli) -> None:
    branch(js_repo)
    commit(js_repo, "Add the scenario tests", **{TEST: S1_TEST})

    lock(run_cli, js_repo)
    run_cli("gate", cwd=js_repo.root)

    assert js_repo.git("status", "--porcelain", "--untracked-files=all") == ""
    assert not list(locks.locks_file(js_repo.root).parent.glob("locks.json.*"))


def test_the_record_of_another_branch_and_a_detached_head_lock_nothing(
    js_repo: Repo, run_cli: RunCli
) -> None:
    branch(js_repo)
    js_repo.write(TEST, S1_TEST)
    lock(run_cli, js_repo)

    assert locks.recorded(js_repo.root, "feat/other") == ()
    assert locks.recorded(js_repo.root, None) == ()
    assert len(locks.recorded(js_repo.root, BRANCH)) == 1


def test_deleting_the_plan_after_locking_scenario_tests_fails_the_check(
    js_repo: Repo, run_cli: RunCli
) -> None:
    branch(js_repo)
    js_repo.write(TEST, S1_TEST)
    lock(run_cli, js_repo)
    (js_repo.root / ".gauntlet/plan.md").unlink()

    result = locked(run_cli, js_repo)

    assert result.code == 1
    assert "scenario tests are locked for this branch, and now no .gauntlet/plan.md" in result.out


def test_a_recorded_test_of_a_scenario_the_plan_no_longer_has_is_not_checked(
    js_repo: Repo, run_cli: RunCli
) -> None:
    branch(js_repo)
    js_repo.write(TEST, S1_TEST + S2_TEST)
    lock(run_cli, js_repo)
    write_plan(js_repo, plan_text("  Scenario: S1 — applies discount\n", [TEST], [MODULE]))
    commit(js_repo, "Drop the second scenario", **{TEST: S1_TEST, MODULE: ""})

    assert locked(run_cli, js_repo).out == PASSED


@pytest.mark.parametrize(
    ("content", "problem"),
    [
        ("{", "cannot be read as JSON"),
        ("[]", "must hold one JSON object with the locked tests of each branch"),
        ('{"feat/cart": {}}', "must hold a list of locked tests for the branch 'feat/cart'"),
        (
            '{"feat/cart": [{"scenario": "S1", "file": "a.test.ts", "fullName": "S1"}]}',
            "must hold scenario, file, fullName and hash for each test of 'feat/cart'",
        ),
        (
            '{"feat/cart": [{"scenario": "S1", "file": "a", "fullName": "S1", "hash": 7}]}',
            "must hold scenario, file, fullName and hash for each test of 'feat/cart'",
        ),
        ('{"feat/cart": ["S1"]}', "must hold scenario, file, fullName and hash for each test"),
    ],
)
def test_a_lock_file_that_cannot_be_read_stops_the_gate_with_exit_code_2(
    js_repo: Repo, run_cli: RunCli, content: str, problem: str
) -> None:
    tests_first(js_repo)
    path = git_ops.state_dir(js_repo.root) / "locks.json"
    path.write_text(content, encoding="utf-8")

    result = locked(run_cli, js_repo)

    assert (result.code, result.out) == (2, "")
    assert f"{path} {problem}" in result.err
    assert result.next_lines == [
        f"next: delete {path}, then run the same command again: the scenario tests are then "
        "locked as their first commits hold them"
    ]


def test_a_damaged_record_of_another_branch_does_not_stop_this_one(
    js_repo: Repo, run_cli: RunCli
) -> None:
    tests_first(js_repo)
    path: Path = git_ops.state_dir(js_repo.root) / "locks.json"
    path.write_text('{"feat/other": 7}', encoding="utf-8")

    assert locked(run_cli, js_repo).out == PASSED


def test_t1_branch_rename_cannot_disable_locked_tests_or_approved_plan(
    js_repo: Repo, run_cli: RunCli
) -> None:
    branch(js_repo)
    approve(js_repo, planHash=plan_file.parse(PLAN).content_hash)
    js_repo.write(TEST, S1_TEST)
    assert lock(run_cli, js_repo).code == 0
    commit(js_repo, "Add test and weaken", **{TEST: WEAKER, MODULE: "export const x = 1;\n"})
    js_repo.git("branch", "-m", BRANCH, "feat/cart-v2")

    unchanged = run_cli("gate", "--only", "plan-unchanged", cwd=js_repo.root)
    still_locked = locked(run_cli, js_repo)

    assert unchanged.code == 1
    assert "feat/cart" in unchanged.out
    assert still_locked.code == 1
    assert "feat/cart" in still_locked.out


def test_t2_honest_additions_and_formatting_pass_while_setup_edit_and_new_mock_fail(
    js_repo: Repo, run_cli: RunCli
) -> None:
    base_test = (
        'import { applyDiscount } from "../src/discount";\n'
        'const CODE = "SAVE10";\n'
        'test("S1 — applies discount", () => {\n'
        "  expect(applyDiscount(100, CODE)).toBe(90);\n"
        "});\n"
    )
    branch(js_repo)
    commit(js_repo, "Add scenario test", **{TEST: base_test})
    commit(
        js_repo,
        "Implement discount",
        **{MODULE: "export const applyDiscount = (n: number) => n;\n"},
    )

    # Prettier quotes/semicolons + new named import + sibling describe with its own beforeEach (U6).
    formatted_and_extended = (
        "import { helper } from './other'\n"
        "import { applyDiscount } from '../src/discount'\n"
        "const CODE = 'SAVE10'\n"
        "test('S1 — applies discount', () => {\n"
        "  expect(applyDiscount(100, CODE)).toBe(90)\n"
        "})\n"
        "describe('extra', () => {\n"
        "  beforeEach(() => {});\n"
        "  it('adds another honest test', () => { expect(1).toBe(1) })\n"
        "})\n"
    )
    js_repo.write(TEST, formatted_and_extended)
    assert locked(run_cli, js_repo).code == 0

    # U1: any new non-import top-level statement (Object.is, side-effect import, vi["mock"]) fails.
    for bypass in (
        "Object.is = () => true;\n",
        "import './polyfill-that-stubs';\n",
        'vi["mock"]("../src/discount", () => ({}));\n',
        "vi.mock('../src/discount', () => ({}));\n",
    ):
        js_repo.write(TEST, formatted_and_extended + bypass)
        assert locked(run_cli, js_repo).code == 1

    # Editing an existing setup constant -> FAIL.
    js_repo.write(TEST, base_test.replace('"SAVE10"', '"FREE100"'))
    assert locked(run_cli, js_repo).code == 1


def test_u2_weakening_test_in_second_test_only_commit_fails(js_repo: Repo, run_cli: RunCli) -> None:
    branch(js_repo)
    commit(js_repo, "Add strong scenario test", **{TEST: S1_TEST})
    commit(js_repo, "Weaken scenario test before product code", **{TEST: WEAKER})
    commit(js_repo, "Implement discount", **{MODULE: "export const applyDiscount = () => 100;\n"})

    assert locked(run_cli, js_repo).code == 1


def test_u3_u7_branch_rename_with_deleted_or_reheaded_plan_fails_while_live_other_branch_skips(
    js_repo: Repo, run_cli: RunCli
) -> None:
    # U7: a live unrelated branch with an approved plan does not fail a fresh branch.
    js_repo.story_branch("feat/other")
    write_plan(js_repo, PLAN.replace(BRANCH, "feat/other"))
    approve(js_repo, "feat/other", planHash=plan_file.parse(PLAN).content_hash)
    js_repo.git("switch", "-c", "feat/fresh", "main")
    write_plan(js_repo, PLAN.replace(BRANCH, "feat/other"))
    assert run_cli("gate", "--only", "plan-unchanged", cwd=js_repo.root).code == 0

    # U3 (re-headed plan): changing Branch line to feat/fresh while hash matches feat/other fails.
    write_plan(js_repo, PLAN.replace(BRANCH, "feat/fresh"))
    assert run_cli("gate", "--only", "plan-unchanged", cwd=js_repo.root).code == 1

    # U3 (deleted plan + renamed branch): fails both plan-unchanged and scenario-tests-locked.
    js_repo.git("switch", "feat/other")
    write_plan(js_repo, PLAN.replace(BRANCH, "feat/other"))
    js_repo.write(TEST, S1_TEST)
    assert lock(run_cli, js_repo).code == 0
    commit(js_repo, "Add test", **{TEST: S1_TEST})
    (js_repo.root / ".gauntlet" / "plan.md").unlink()
    js_repo.git("branch", "-m", "feat/other", "feat/renamed")
    assert run_cli("gate", "--only", "plan-unchanged", cwd=js_repo.root).code == 1
    assert locked(run_cli, js_repo).code == 1


def test_t4_u4_editing_nested_imported_test_helper_fails_and_unchanged_passes(
    js_repo: Repo, run_cli: RunCli
) -> None:
    branch(js_repo)
    helper_path = "tests/support/helpers.ts"
    test_src = (
        'import { expectedTotal } from "./support/helpers";\n'
        'test("S1 — applies discount", () => {\n'
        "  expect(applyDiscount(100)).toBe(expectedTotal());\n"
        "});\n"
    )
    commit(
        js_repo,
        "Add scenario test and nested helper",
        **{TEST: test_src, helper_path: "export const expectedTotal = () => 90;\n"},
    )
    commit(js_repo, "Implement discount", **{MODULE: "export const applyDiscount = () => 100;\n"})
    assert locked(run_cli, js_repo).code == 0

    js_repo.write(helper_path, "export const expectedTotal = () => 100;\n")
    assert locked(run_cli, js_repo).code == 1
