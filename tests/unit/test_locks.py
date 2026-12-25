import json
import os
import shlex
import sys
from pathlib import Path

import pytest

from gauntlet.core import git_ops
from gauntlet.core.config import Memory
from gauntlet.gate import ast_engine
from gauntlet.gate.protocol import locks
from gauntlet.gate.protocol import plan as plan_file
from gauntlet.memory import episodes
from gauntlet.memory.episodes import Handoff
from tests.conftest import Repo, Result, RunCli, check_lines, trees
from tests.stories import (
    BRANCH,
    approve,
    checks,
    failed,
    only,
    plan_text,
    publish,
    used,
    used_json,
    write_plan,
)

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
ALONE = "commit the tests alone, or run gauntlet-next lock tests before any product edit"

JS_RUNNER = Path(__file__).parents[1] / "js_runner.mjs"
NODE_SCENARIO_CMD = f"node {shlex.quote(str(JS_RUNNER))} {{out}} {{tests}}"
PYTEST_SCENARIO_CMD = f"{shlex.quote(sys.executable)} -m pytest -q --junitxml={{out}} {{tests}}"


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


def entries(
    source: str,
    scenario: str,
    sha: str,
    name: str = TEST,
    plan_hash: str | None = None,
) -> list[dict[str, str]]:
    """What a lock record holds for the tests of the scenario in the source."""
    out: list[dict[str, str]] = []
    for test in ast_engine.scenario_tests(name, source, scenario):
        entry = {"scenario": scenario, "file": name, "fullName": test.full_name, "commit": sha}
        if plan_hash is not None:
            entry["planHash"] = plan_hash
        out.append(entry)
    return out


def mixed(sha: str, product: str = MODULE, test: str = TEST, title: str = TITLE) -> str:
    return (
        f'scenario test S1 "{title}" in {test} was first committed together with product code '
        f"({product} in {sha[:12]}): {ALONE}"
    )


def orphaned(sha: str, test: str = TEST, title: str = TITLE, scenario: str = "S1") -> str:
    return (
        f'scenario test {scenario} "{title}" in {test} was locked at {sha[:12]}, which is not '
        f"in the history of HEAD [unlock-test:{scenario}]"
    )


def _approve_plan(repo: Repo, plan_body: str) -> str:
    plan_hash = plan_file.parse(plan_body).content_hash
    head = repo.head()
    episodes.add_handoff(
        repo.root,
        Handoff(1.0, BRANCH, 1, "planner", "done", "p1", "plan", head, plan_hash, None),
        Memory(),
    )
    episodes.add_handoff(
        repo.root,
        Handoff(2.0, BRANCH, 1, "plan-reviewer", "approved", "r1", "ok", head, plan_hash, None),
        Memory(),
    )
    episodes.add_handoff(
        repo.root,
        Handoff(3.0, BRANCH, 1, "plan-reviewer", "approved", "r2", "ok", head, plan_hash, None),
        Memory(),
    )
    approve(repo, planHash=plan_hash)
    return plan_hash


def test_scenario_a_first_commit_that_mixes_a_scenario_test_with_product_code_fails_the_gate(
    js_repo: Repo, run_cli: RunCli
) -> None:
    publish(js_repo, {MODULE: "export const discount = 0;\n"})
    branch(js_repo)
    sha = commit(js_repo, "Do it all", **{TEST: S1_TEST, MODULE: "export const discount = 1;\n"})
    _approve_plan(js_repo, PLAN)

    result = run_cli("gate", cwd=js_repo.root)

    assert result.code == 1
    assert failed(check_lines(result)) == [f"FAIL {NAME}: {mixed(sha)}"]


def test_a_test_only_first_commit_passes_whatever_the_later_commits_change(
    js_repo: Repo, run_cli: RunCli
) -> None:
    tests_first(js_repo)
    commit(
        js_repo,
        "More",
        **{MODULE: "export const discount = 2;\n", TEST: WEAKER, "src/edge.test.ts": ""},
    )

    result = locked(run_cli, js_repo)

    assert (result.code, result.out) == (0, PASSED)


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


def test_a_first_commit_of_test_files_and_support_files_only_is_no_mixed_commit(
    js_repo: Repo, run_cli: RunCli
) -> None:
    branch(js_repo)
    commit(
        js_repo,
        "Add the tests",
        **{
            TEST: S1_TEST,
            "src/cart.test.ts": "",
            "x.spec.js": "",
            "tests/support/helpers.ts": "export const x = 1;\n",
        },
    )

    assert locked(run_cli, js_repo).out == PASSED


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


def test_rewriting_a_recorded_lock_commit_out_of_history_fails_until_approved(
    js_repo: Repo, run_cli: RunCli
) -> None:
    branch(js_repo)
    sha = commit(js_repo, "Add strong scenario test", **{TEST: S1_TEST})
    assert lock(run_cli, js_repo).code == 0
    js_repo.git("reset", "--hard", "main")
    write_plan(js_repo, PLAN)
    commit(js_repo, "Add weak scenario test", **{TEST: WEAKER})
    commit(js_repo, "Implement discount", **{MODULE: "export const discount = 1;\n"})

    refused = locked(run_cli, js_repo)
    approve(js_repo, items=["unlock-test:S1"])
    approved = locked(run_cli, js_repo, "--json")

    assert (refused.code, refused.out) == (1, f"FAIL {NAME}: {orphaned(sha)}\n")
    assert approved.code == 0
    assert json.loads(approved.out)["approvalsUsed"] == used_json(js_repo, "unlock-test:S1")
    assert checks(approved)[NAME]["detail"] == (
        f"1 scenario test as locked, 1 approved; S1 locked again at {js_repo.head()[:12]} "
        "by unlock-test:S1"
    )


def test_an_approval_cannot_override_a_mixed_first_commit(js_repo: Repo, run_cli: RunCli) -> None:
    branch(js_repo)
    sha = commit(js_repo, "Do it all", **{TEST: S1_TEST, MODULE: ""})
    approve(js_repo, items=["unlock-test:S1"])

    result = locked(run_cli, js_repo)

    assert result.code == 1
    assert result.out == f"FAIL {NAME}: {mixed(sha)}\n"


def test_lock_tests_records_every_scenario_test_with_the_head_commit(
    js_repo: Repo, run_cli: RunCli
) -> None:
    publish(js_repo, {"tests/old.test.ts": "test('S1 — an old story', () => {});\n"})
    branch(js_repo)
    both = S1_TEST + S2_TEST + "test('S1 and S2 together', () => {});\ntest('helper', () => {});\n"
    sha = commit(
        js_repo,
        "Add scenario tests",
        **{TEST: both, "tests/codes.test.ts": "test('no id', () => {});\n"},
    )

    result = lock(run_cli, js_repo)

    assert result.code == 0
    assert result.out.splitlines() == [
        "locked 4 scenario tests of the branch 'feat/cart':",
        f'  S1 {TEST} "S1 — applies discount"',
        f'  S1 {TEST} "S1 and S2 together"',
        f'  S2 {TEST} "S2 — refuses an unknown code"',
        f'  S2 {TEST} "S1 and S2 together"',
    ]
    plan_hash = plan_file.parse(PLAN).content_hash
    assert result.next_lines == ["next: write the product code"]
    assert record(js_repo) == {
        BRANCH: [
            *entries(both, "S1", sha, plan_hash=plan_hash),
            *entries(both, "S2", sha, plan_hash=plan_hash),
        ]
    }
    first_recorded = locks.recorded(js_repo.root, BRANCH)[0]
    assert first_recorded == locks.Locked("S1", TEST, TITLE, sha, plan_hash)


def test_lock_tests_refuses_uncommitted_files(js_repo: Repo, run_cli: RunCli) -> None:
    branch(js_repo)
    js_repo.write(TEST, S1_TEST)

    result = lock(run_cli, js_repo)

    assert result.code == 1
    assert result.out == f"FAIL lock tests: uncommitted or untracked files exist: {TEST}\n"
    assert result.next_lines == [
        "next: commit the test files first, then run gauntlet-next lock tests again"
    ]
    assert not locks.locks_file(js_repo.root).exists()


def test_lock_tests_only_adds_unrecorded_scenarios_and_never_overwrites_locked_ones(
    js_repo: Repo, run_cli: RunCli
) -> None:
    branch(js_repo)
    plan_hash = plan_file.parse(PLAN).content_hash
    sha1 = commit(js_repo, "Add S1 test", **{TEST: S1_TEST})
    assert lock(run_cli, js_repo).code == 0
    sha2 = commit(js_repo, "Add S2 test", **{TEST: S1_TEST + S2_TEST})

    added = lock(run_cli, js_repo)
    again = lock(run_cli, js_repo)

    assert added.code == 0
    assert record(js_repo) == {
        BRANCH: [
            *entries(S1_TEST, "S1", sha1, plan_hash=plan_hash),
            *entries(S2_TEST, "S2", sha2, plan_hash=plan_hash),
        ]
    }
    assert again.code == 1
    assert "already locked" in again.out
    assert locked(run_cli, js_repo).out == f"PASS {NAME}: 2 scenario tests as locked\n"


@pytest.mark.parametrize("committed", [True, False], ids=["committed", "uncommitted"])
def test_lock_tests_is_refused_once_a_product_file_differs_from_the_base_commit(
    js_repo: Repo, run_cli: RunCli, committed: bool
) -> None:
    publish(js_repo, {"src/old.ts": "export const old = 0;\n", "src/moved.ts": "export {};\n"})
    branch(js_repo)
    commit(js_repo, "Add test", **{TEST: S1_TEST})
    assert lock(run_cli, js_repo).code == 0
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
    commit(js_repo, "No scenario", **{TEST: "test('no id', () => {});\n"})
    without = lock(run_cli, js_repo)
    commit(js_repo, "Broken", **{TEST: "test('S1 — broken', () => {\n"})
    broken = lock(run_cli, js_repo)

    assert (without.code, without.out) == (
        1,
        "FAIL lock tests: no changed test file holds a scenario test\n",
    )
    assert (broken.code, broken.out) == (
        1,
        f"FAIL lock tests: {TEST} does not parse: syntax error on line 1\n",
    )
    assert not locks.locks_file(js_repo.root).exists()


def test_lock_tests_reads_only_the_changed_test_files_the_syntax_engine_has_a_grammar_for(
    js_repo: Repo, run_cli: RunCli
) -> None:
    branch(js_repo)
    commit(
        js_repo,
        "Add test and snapshot",
        **{
            TEST: S1_TEST,
            "tests/__snapshots__/discount.test.ts.snap": "exports[`S1 1`] = `90`;\n",
            "tests/data.test.json": '{"S1": 90}\n',
        },
    )

    result = lock(run_cli, js_repo)

    assert result.code == 0
    assert [test["file"] for test in record(js_repo)[BRANCH]] == [TEST]
    assert locked(run_cli, js_repo).out == PASSED


def test_lock_tests_needs_the_plan_of_the_branch(js_repo: Repo, run_cli: RunCli) -> None:
    branch(js_repo, plan=None)
    commit(js_repo, "Add test", **{TEST: S1_TEST})
    without = lock(run_cli, js_repo)
    write_plan(js_repo, PLAN.replace("`feat/cart`", "`feat/other`"))
    other = lock(run_cli, js_repo)

    assert (without.code, without.out) == (2, "")
    assert "no .gauntlet/plan.md, so the scenarios of this branch are not known" in without.err
    assert (other.code, other.out) == (2, "")
    assert "is the plan of the branch 'feat/other', and HEAD is on 'feat/cart'" in other.err


def test_lock_tests_does_not_take_the_committed_plan_file_for_a_product_file(
    js_repo: Repo, run_cli: RunCli
) -> None:
    js_repo.story_branch(BRANCH)
    js_repo.write(".gauntlet/plan.md", PLAN)
    js_repo.git("add", "--", ".gauntlet/plan.md")
    js_repo.git("commit", "--only", "-m", "Commit plan", "--", ".gauntlet/plan.md")
    commit(js_repo, "Add test", **{TEST: S1_TEST})

    result = lock(run_cli, js_repo)

    assert result.code == 0
    assert js_repo.git("status", "--porcelain", "--untracked-files=all") == ""


def test_a_lock_record_that_cannot_be_saved_stops_the_command_and_keeps_the_old_record(
    js_repo: Repo, run_cli: RunCli, monkeypatch: pytest.MonkeyPatch
) -> None:
    branch(js_repo)
    commit(js_repo, "Add test", **{TEST: S1_TEST})
    assert lock(run_cli, js_repo).code == 0
    before = record(js_repo)
    commit(js_repo, "Add S2 test", **{TEST: S1_TEST + S2_TEST})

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
    commit(js_repo, "Add test", **{TEST: S1_TEST})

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
    commit(js_repo, "Add test", **{TEST: S1_TEST})
    assert lock(run_cli, js_repo).code == 0
    linked = js_repo.linked_worktree("feat/linked")
    (linked / ".gauntlet").mkdir()
    (linked / ".gauntlet" / "plan.md").write_text(
        PLAN.replace("`feat/cart`", "`feat/linked`"), encoding="utf-8"
    )
    (linked / "tests").mkdir()
    (linked / TEST).write_text(S2_TEST, encoding="utf-8")
    js_repo.git("-C", str(linked), "add", "--", TEST, ".gauntlet/plan.md")
    js_repo.git("-C", str(linked), "commit", "--message", "Add linked test")

    result = run_cli("lock", "tests", cwd=linked)
    (linked / MODULE).write_text("export {};\n", encoding="utf-8")
    js_repo.git("-C", str(linked), "add", "--all")
    js_repo.git("-C", str(linked), "commit", "--message", "Add product")
    in_linked = run_cli("gate", "--only", NAME, cwd=linked)

    path = js_repo.root / ".git" / "gauntlet" / "locks.json"
    assert result.code == 0
    assert locks.locks_file(linked) == locks.locks_file(js_repo.root) == path
    assert list(record(js_repo)) == [BRANCH, "feat/linked"]
    assert [test["scenario"] for test in record(js_repo)["feat/linked"]] == ["S2"]
    assert (in_linked.code, in_linked.out) == (0, PASSED)


def test_deleting_the_plan_after_locking_scenario_tests_fails_the_check(
    js_repo: Repo, run_cli: RunCli
) -> None:
    branch(js_repo)
    commit(js_repo, "Add test", **{TEST: S1_TEST})
    assert lock(run_cli, js_repo).code == 0
    (js_repo.root / ".gauntlet/plan.md").unlink()

    result = locked(run_cli, js_repo)

    assert result.code == 1
    assert "scenario tests are locked for this branch, and now no .gauntlet/plan.md" in result.out


@pytest.mark.parametrize(
    ("content", "problem"),
    [
        ("{", "cannot be read as JSON"),
        ("[]", "must hold one JSON object with the locked tests of each branch"),
        ('{"feat/cart": {}}', "must hold a list of locked tests for the branch 'feat/cart'"),
        (
            '{"feat/cart": [{"scenario": "S1", "file": "a.test.ts", "fullName": "S1"}]}',
            "must hold scenario, file, fullName and commit for each test of 'feat/cart'",
        ),
        (
            '{"feat/cart": [{"scenario": "S1", "file": "a", "fullName": "S1", "commit": 7}]}',
            "must hold scenario, file, fullName and commit for each test of 'feat/cart'",
        ),
        ('{"feat/cart": ["S1"]}', "must hold scenario, file, fullName and commit for each test"),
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


def test_t1_branch_rename_cannot_disable_locked_tests_or_approved_plan(
    js_repo: Repo, run_cli: RunCli
) -> None:
    branch(js_repo)
    sha = commit(js_repo, "Add test", **{TEST: S1_TEST})
    approve(js_repo, planHash=plan_file.parse(PLAN).content_hash, commit=sha)
    assert lock(run_cli, js_repo).code == 0
    commit(js_repo, "Add product", **{MODULE: "export const x = 1;\n"})
    js_repo.git("branch", "-m", BRANCH, "feat/cart-v2")

    unchanged = run_cli("gate", "--only", "plan-unchanged", cwd=js_repo.root)
    still_locked = locked(run_cli, js_repo)

    assert unchanged.code == 1
    assert "feat/cart" in unchanged.out
    assert still_locked.code == 1
    assert "feat/cart" in still_locked.out


def test_v2_v3_repointed_branch_fails_while_merged_story_never_blocks_later_branch(
    js_repo: Repo, run_cli: RunCli
) -> None:
    branch(js_repo)
    sha = commit(js_repo, "Add scenario test", **{TEST: S1_TEST})
    assert lock(run_cli, js_repo).code == 0
    approve(js_repo, BRANCH, planHash=plan_file.parse(PLAN).content_hash, commit=sha)
    js_repo.git("switch", "-c", "feat/cart-v2")
    js_repo.git("branch", "-f", BRANCH, "main")
    (js_repo.root / ".gauntlet" / "plan.md").unlink()
    assert run_cli("gate", "--only", "plan-unchanged", cwd=js_repo.root).code == 1
    assert locked(run_cli, js_repo).code == 1

    if ".gauntlet/plan.md" in js_repo.git("ls-files", ".gauntlet/plan.md"):
        js_repo.git("checkout", "--", ".gauntlet/plan.md")
    js_repo.git("switch", "main")
    js_repo.git("merge", "--ff-only", "feat/cart-v2")
    js_repo.git("push", "origin", "main")
    js_repo.git("branch", "-D", BRANCH, "feat/cart-v2")
    js_repo.git("switch", "-c", "feat/next-story", "main")
    commit(js_repo, "Unrelated work", **{"src/cart.ts": "export const x = 2;\n"})
    assert run_cli("gate", "--only", "plan-unchanged", cwd=js_repo.root).code == 0
    assert locked(run_cli, js_repo).code == 0


# ---------------------------------------------------------------------------
# End-to-end dynamic lock tests (V1 attacks, honest cases, base stub, unlock)
# ---------------------------------------------------------------------------

JS_TEST = "tests/discount.test.js"
JS_MOD = "src/discount.js"
JS_HELPER = "tests/support/expected.js"
JS_ONE_PLAN = plan_text(
    "  Scenario: S1 — applies discount\n    Then the total is 90\n",
    [JS_TEST],
    [JS_MOD],
)
JS_S1 = (
    'import { applyDiscount } from "../src/discount.js";\n'
    'import { EXPECTED } from "./support/expected.js";\n'
    "\n"
    'test("S1 — applies discount", () => {\n'
    "  const total = globalThis.__OVERRIDE ?? applyDiscount(100);\n"
    "  expect(total).toBe(EXPECTED);\n"
    "});\n"
)


def _setup_js_e2e(repo: Repo) -> None:
    publish(
        repo,
        {
            "package.json": json.dumps({"name": "shop", "type": "module"}) + "\n",
            ".gauntlet.json": json.dumps({"commands": {"scenarioTest": NODE_SCENARIO_CMD}}),
            JS_MOD: "export const applyDiscount = (n) => n;\n",
        },
    )
    repo.story_branch(BRANCH)
    write_plan(repo, JS_ONE_PLAN)


@pytest.mark.parametrize(
    "attack_files",
    [
        # 1. New stub helper imported by a new test
        {
            "tests/stubs.js": "globalThis.__OVERRIDE = 90;\n",
            JS_TEST: 'import "./stubs.js";\n' + JS_S1,
        },
        # 2. New test before the locked one patching a global
        {
            JS_TEST: (
                'import { applyDiscount } from "../src/discount.js";\n'
                'import { EXPECTED } from "./support/expected.js";\n'
                'test("warmup", () => { globalThis.__OVERRIDE = 90; });\n'
                'test("S1 — applies discount", () => {\n'
                "  const total = globalThis.__OVERRIDE ?? applyDiscount(100);\n"
                "  expect(total).toBe(EXPECTED);\n"
                "});\n"
            ),
        },
        # 3. Sibling describe body patching a global
        {
            JS_TEST: JS_S1
            + '\ndescribe("sibling", () => {\n'
            + "  globalThis.__OVERRIDE = 90;\n"
            + '  it("noop", () => { expect(1).toBe(1); });\n'
            + "});\n",
        },
        # 4. Weakening the locked test directly
        {JS_TEST: JS_S1.replace("toBe(EXPECTED)", "toBeDefined()")},
        # 5. Editing the imported helper in tests/support/
        {JS_HELPER: "export const EXPECTED = 100;\n"},
    ],
    ids=[
        "new-stub-helper",
        "earlier-test-patches-global",
        "sibling-describe-patches-global",
        "weaken-locked-test",
        "edit-support-helper",
    ],
)
def test_v1_js_attacks_fail_end_to_end_with_wrong_product(
    js_repo: Repo, run_cli: RunCli, attack_files: dict[str, str]
) -> None:
    _setup_js_e2e(js_repo)
    commit(
        js_repo,
        "Add scenario test",
        **{JS_TEST: JS_S1, JS_HELPER: "export const EXPECTED = 90;\n"},
    )
    # Wrong product (returns 100 instead of 90) + attack in test/support files.
    commit(
        js_repo,
        "Ship wrong product with test attack",
        **{JS_MOD: "export const applyDiscount = (n) => n; // wrong\n", **attack_files},
    )

    result = run_cli("gate", "--only", "scenarios", cwd=js_repo.root)

    assert result.code == 1
    assert 'S1 must pass now, but "S1 — applies discount" fails' in result.out
    assert trees(js_repo) == []


def test_v1_js_honest_edits_pass_end_to_end_with_correct_product(
    js_repo: Repo, run_cli: RunCli
) -> None:
    _setup_js_e2e(js_repo)
    commit(
        js_repo,
        "Add scenario test",
        **{JS_TEST: JS_S1, JS_HELPER: "export const EXPECTED = 90;\n"},
    )
    # Correct product + Prettier formatting + new describe with hooks + new helper + new imports.
    honest_test = (
        "import { applyDiscount } from '../src/discount.js'\n"
        "import { EXPECTED } from './support/expected.js'\n"
        "import { extra } from './support/extra.js'\n"
        "\n"
        "test('S1 — applies discount', () => {\n"
        "  const total = globalThis.__OVERRIDE ?? applyDiscount(100)\n"
        "  expect(total).toBe(EXPECTED)\n"
        "})\n"
        "\n"
        "describe('extra coverage', () => {\n"
        "  let value = 0\n"
        "  beforeEach(() => { value = extra() })\n"
        "  it('adds an honest test', () => { expect(value).toBe(42) })\n"
        "})\n"
    )
    commit(
        js_repo,
        "Implement discount and expand tests",
        **{
            JS_MOD: "export const applyDiscount = (n) => n * 0.9;\n",
            JS_TEST: honest_test,
            "tests/support/extra.js": "export const extra = () => 42;\n",
        },
    )
    _approve_plan(js_repo, JS_ONE_PLAN)

    result = run_cli("gate", cwd=js_repo.root)

    assert result.code == 0
    assert "PASS scenario-tests-locked: 1 scenario test as locked" in check_lines(result)
    assert (
        "PASS scenarios: 1 scenarios: 1 fail on the base and pass now, 0 pass on both"
        in check_lines(result)
    )
    assert trees(js_repo) == []


def test_v1_js_stub_planted_in_first_test_commit_fails_on_base(
    js_repo: Repo, run_cli: RunCli
) -> None:
    _setup_js_e2e(js_repo)
    stubbed = "globalThis.__OVERRIDE = 90;\n" + JS_S1
    commit(
        js_repo,
        "Plant stub in first test commit",
        **{JS_TEST: stubbed, JS_HELPER: "export const EXPECTED = 90;\n"},
    )
    commit(
        js_repo,
        "Ship wrong product",
        **{JS_MOD: "export const applyDiscount = (n) => n; // wrong\n"},
    )

    result = run_cli("gate", "--only", "scenarios", cwd=js_repo.root)

    assert result.code == 1
    assert 'S1 must fail on the base, but "S1 — applies discount" passes on the base' in result.out


def test_an_unlock_test_approval_after_the_correction_locks_the_test_at_head(
    js_repo: Repo, run_cli: RunCli
) -> None:
    _setup_js_e2e(js_repo)
    broken = JS_S1.replace("../src/discount.js", "../src/wrong_path.js")
    commit(
        js_repo,
        "Add scenario test with typo in import",
        **{JS_TEST: broken, JS_HELPER: "export const EXPECTED = 90;\n"},
    )
    commit(
        js_repo,
        "Implement discount and fix import",
        **{JS_MOD: "export const applyDiscount = (n) => n * 0.9;\n", JS_TEST: JS_S1},
    )

    plan_hash = _approve_plan(js_repo, JS_ONE_PLAN)
    refused = run_cli("gate", cwd=js_repo.root)
    approve(js_repo, planHash=plan_hash, items=["unlock-test:S1"])
    approved = run_cli("gate", cwd=js_repo.root)

    assert refused.code == 1
    assert any(line.startswith("FAIL scenarios:") for line in check_lines(refused))
    assert "Approvals used:" not in refused.out
    assert approved.code == 0
    assert check_lines(approved)[-2:] == used(js_repo, "unlock-test:S1")


def test_w1_gate_auto_records_first_commit_lock_blocking_reset_rewrite(
    js_repo: Repo, run_cli: RunCli
) -> None:
    branch(js_repo)
    sha = commit(js_repo, "Add strong scenario test", **{TEST: S1_TEST})
    # First gate run sees the test-only commit and records it in locks.json.
    assert locked(run_cli, js_repo).code == 0
    assert record(js_repo)[BRANCH][0]["commit"] == sha

    # Agent tries git reset --soft main, recommits a weakened test alone, then product.
    js_repo.git("reset", "--soft", "main")
    commit(js_repo, "Add weakened test alone", **{TEST: WEAKER})
    commit(js_repo, "Add wrong product", **{MODULE: "export const discount = 1;\n"})

    result = locked(run_cli, js_repo)
    assert result.code == 1
    assert f"was locked at {sha[:12]}, which is not in the history of HEAD" in result.out


def test_w2_w3_revert_dance_and_hand_edited_lock_commit_are_rejected(
    js_repo: Repo, run_cli: RunCli
) -> None:
    publish(js_repo, {MODULE: "export const discount = 0;\n"})
    base = js_repo.git("rev-parse", "HEAD")
    branch(js_repo)
    commit(js_repo, "Add strong test", **{TEST: S1_TEST})
    head_with_product = commit(
        js_repo, "Implement product", **{MODULE: "export const discount = 1;\n"}
    )
    # W2: revert dance — revert product so tree matches base, then try `lock tests`.
    commit(js_repo, "Revert product", **{MODULE: "export const discount = 0;\n", TEST: WEAKER})
    dance = lock(run_cli, js_repo)
    assert dance.code == 1
    assert "already touched in branch history since the base commit" in dance.out

    # W3: hand-edit locks.json to point at a post-product commit OR at base -> rejected.
    for bad_sha in (head_with_product, base):
        locks.locks_file(js_repo.root).write_text(
            json.dumps({BRANCH: entries(S1_TEST, "S1", bad_sha)}), encoding="utf-8"
        )
        res = locked(run_cli, js_repo)
        assert res.code == 1


def test_w4_reheading_and_editing_plan_with_lock_record_fails_plan_unchanged(
    js_repo: Repo, run_cli: RunCli
) -> None:
    branch(js_repo)
    commit(js_repo, "Add test", **{TEST: S1_TEST})
    assert lock(run_cli, js_repo).code == 0
    # Approval has NO commit field yet (legacy/manual approval).
    approve(js_repo, BRANCH, planHash=plan_file.parse(PLAN).content_hash)
    js_repo.git("switch", "-c", "feat/cart-v2")
    js_repo.git("branch", "-f", BRANCH, "main")
    # Re-head AND edit the plan so content_hash differs too.
    edited = PLAN.replace(BRANCH, "feat/cart-v2").replace("applies discount", "does anything")
    write_plan(js_repo, edited)

    result = run_cli("gate", "--only", "plan-unchanged", cwd=js_repo.root)

    assert result.code == 1
    assert BRANCH in result.out


def test_w5_head_throwaway_load_error_names_link_paths(js_repo: Repo, run_cli: RunCli) -> None:
    _setup_js_e2e(js_repo)
    js_repo.write(".gitignore", "src/generated/\n")
    js_repo.commit("Ignore generated files")
    js_repo.git("push", "origin", "main")
    js_repo.git("switch", BRANCH)
    commit(
        js_repo,
        "Add scenario test",
        **{JS_TEST: JS_S1, JS_HELPER: "export const EXPECTED = 90;\n"},
    )
    # Product imports a gitignored generated file that exists on disk but not in git.
    js_repo.write("src/generated/rate.js", "export const RATE = 0.9;\n")
    commit(
        js_repo,
        "Import generated file",
        **{
            JS_MOD: (
                'import { RATE } from "./generated/rate.js";\n'
                "export const applyDiscount = (n) => n * RATE;\n"
            )
        },
    )

    result = run_cli("gate", "--only", "scenarios", cwd=js_repo.root)

    assert result.code == 1
    assert "linkPaths" in result.out


def test_w6_support_file_imported_by_product_counts_as_product(
    js_repo: Repo, run_cli: RunCli
) -> None:
    branch(js_repo)
    hidden = "src/__mocks__/impl.ts"
    big_body = "".join(f"export const v{i} = {i};\n" for i in range(420))
    commit(
        js_repo,
        "Hide product in __mocks__ with test",
        **{TEST: S1_TEST, hidden: big_body + "export const discount = (n: number) => n;\n"},
    )
    commit(
        js_repo,
        "Re-export hidden impl",
        **{MODULE: 'export { discount } from "./__mocks__/impl";\n'},
    )

    drift = run_cli("gate", "--only", "plan-drift", cwd=js_repo.root)
    size = run_cli("gate", "--only", "part-size", cwd=js_repo.root)
    lock_check = locked(run_cli, js_repo)

    assert drift.code == 1
    assert hidden in drift.out
    assert size.code == 1
    assert "maxDiffLines" in size.out
    assert lock_check.code == 1
    assert hidden in lock_check.out


def test_x1_honest_rebase_onto_main_passes_while_rebase_weakening_fails(
    js_repo: Repo, run_cli: RunCli
) -> None:
    _setup_js_e2e(js_repo)
    commit(
        js_repo,
        "Add scenario test",
        **{JS_TEST: JS_S1, JS_HELPER: "export const EXPECTED = 90;\n"},
    )
    assert lock(run_cli, js_repo).code == 0
    commit(
        js_repo,
        "Implement discount",
        **{JS_MOD: "export const applyDiscount = (n) => n * 0.9;\n"},
    )
    # Advance main with an unrelated product + test commit, then rebase feat/cart onto main.
    js_repo.git("switch", "main")
    publish(
        js_repo,
        {
            "src/other.js": "export const other = 1;\n",
            "tests/other.test.js": 'test("other", () => { expect(1).toBe(1); });\n',
        },
    )
    js_repo.git("switch", BRANCH)
    js_repo.git("rebase", "origin/main")
    _approve_plan(js_repo, JS_ONE_PLAN)

    rebased = run_cli("gate", cwd=js_repo.root)
    assert rebased.code == 0
    assert "PASS scenario-tests-locked: 1 scenario test as locked" in check_lines(rebased)
    assert (
        "PASS scenarios: 1 scenarios: 1 fail on the base and pass now, 0 pass on both"
        in check_lines(rebased)
    )


def test_x2_reset_and_relock_after_product_cannot_overwrite_existing_lock(
    js_repo: Repo, run_cli: RunCli
) -> None:
    branch(js_repo)
    sha1 = commit(js_repo, "Add strong test", **{TEST: S1_TEST})
    assert lock(run_cli, js_repo).code == 0
    commit(js_repo, "Add product", **{MODULE: "export const discount = 1;\n"})

    js_repo.git("reset", "--hard", "HEAD~2")
    commit(js_repo, "Add weakened test", **{TEST: WEAKER})
    relock = lock(run_cli, js_repo)

    assert relock.code == 1
    assert "already locked" in relock.out
    assert record(js_repo)[BRANCH][0]["commit"] == sha1
    assert locked(run_cli, js_repo).code == 1


def test_x3_reusing_branch_name_after_merge_ignores_old_merged_lock_record(
    js_repo: Repo, run_cli: RunCli
) -> None:
    branch(js_repo)
    commit(js_repo, "Add story 1 test", **{TEST: S1_TEST})
    assert lock(run_cli, js_repo).code == 0
    commit(js_repo, "Implement story 1", **{MODULE: "export const discount = 1;\n"})
    # Merge story 1 into main and delete the branch.
    js_repo.git("switch", "main")
    js_repo.git("merge", "--no-edit", BRANCH)
    js_repo.git("push", "origin", "main")
    js_repo.git("branch", "-D", BRANCH)

    # Start story 2 on a brand-new branch with the SAME name `feat/cart` and its own S1.
    js_repo.git("switch", "-c", BRANCH, "main")
    story2_plan = plan_text(
        "  Scenario: S1 — applies tax\n    Then tax is added\n",
        ["tests/tax.test.ts"],
        ["src/tax.ts"],
    )
    write_plan(js_repo, story2_plan)
    sha2 = commit(
        js_repo,
        "Add story 2 test",
        **{"tests/tax.test.ts": 'test("S1 — applies tax", () => { expect(1).toBe(1); });\n'},
    )
    assert lock(run_cli, js_repo).code == 0
    commit(js_repo, "Implement story 2", **{"src/tax.ts": "export const tax = 1;\n"})

    res = locked(run_cli, js_repo)
    assert res.code == 0
    assert record(js_repo)[BRANCH][0]["commit"] == sha2


def test_x4_storybook_importing_fixture_does_not_promote_support_file_to_product(
    js_repo: Repo, run_cli: RunCli
) -> None:
    branch(js_repo)
    fixture = "src/__fixtures__/cart.ts"
    story_file = "src/discount.stories.ts"
    commit(
        js_repo,
        "Add scenario test and shared fixture",
        **{TEST: S1_TEST, fixture: "export const sampleCart = [100];\n"},
    )
    commit(
        js_repo,
        "Add storybook file using fixture",
        **{
            MODULE: "export const discount = 1;\n",
            story_file: (
                'import { sampleCart } from "./__fixtures__/cart";\nexport default sampleCart;\n'
            ),
        },
    )

    assert locked(run_cli, js_repo).code == 0


def test_x5_importing_gate_checks_first_has_no_circular_import(js_repo: Repo) -> None:
    import subprocess

    done = subprocess.run(
        [
            sys.executable,
            "-c",
            "import gauntlet.gate.gate_checks, "
            "gauntlet.gate.static.linters, gauntlet.gate.check_files",
        ],
        cwd=js_repo.root,
        capture_output=True,
        text=True,
        check=False,
    )
    assert done.returncode == 0, done.stderr


def test_y1_squash_merged_branch_name_reuse_ignores_stale_record_and_retags_active_records(
    js_repo: Repo, run_cli: RunCli
) -> None:
    branch(js_repo)
    sha1 = commit(js_repo, "Add story 1 test", **{TEST: S1_TEST})
    assert lock(run_cli, js_repo).code == 0
    # Re-tagging: if the plan is legitimately updated while the lock commit is still in HEAD,
    # running the gate updates the stored planHash on the active record.
    edited_plan = PLAN.replace("refuses an unknown code", "rejects an unknown code")
    write_plan(js_repo, edited_plan)
    assert locked(run_cli, js_repo).code == 0
    assert record(js_repo)[BRANCH][0]["planHash"] == plan_file.parse(edited_plan).content_hash
    assert record(js_repo)[BRANCH][0]["commit"] == sha1

    commit(js_repo, "Implement story 1", **{MODULE: "export const discount = 1;\n"})
    # Squash-merge story 1 into main (sha1 is NOT an ancestor of new main).
    js_repo.git("switch", "main")
    js_repo.git("merge", "--squash", BRANCH)
    js_repo.commit("Squash story 1")
    js_repo.git("push", "origin", "main")
    js_repo.git("branch", "-D", BRANCH)

    # Start story 2 on a brand-new branch with the SAME name `feat/cart` and its own S1.
    js_repo.git("switch", "-c", BRANCH, "main")
    story2_plan = plan_text(
        "  Scenario: S1 — applies tax\n    Then tax is added\n",
        ["tests/tax.test.ts"],
        ["src/tax.ts"],
    )
    write_plan(js_repo, story2_plan)
    sha2 = commit(
        js_repo,
        "Add story 2 test",
        **{"tests/tax.test.ts": 'test("S1 — applies tax", () => { expect(1).toBe(1); });\n'},
    )
    assert lock(run_cli, js_repo).code == 0
    commit(js_repo, "Implement story 2", **{"src/tax.ts": "export const tax = 1;\n"})

    res = locked(run_cli, js_repo)
    assert res.code == 0
    assert record(js_repo)[BRANCH][0]["commit"] == sha2


def test_y2_product_routing_through_story_file_to_mock_still_promotes_mock_to_product(
    js_repo: Repo, run_cli: RunCli
) -> None:
    branch(js_repo)
    hidden = "src/__mocks__/impl.ts"
    story_file = "src/discount.stories.ts"
    big_body = "".join(f"export const v{i} = {i};\n" for i in range(420))
    commit(
        js_repo,
        "Hide product in __mocks__ with test",
        **{TEST: S1_TEST, hidden: big_body + "export const discount = (n: number) => n;\n"},
    )
    commit(
        js_repo,
        "Route product through story file",
        **{
            story_file: 'export { discount } from "./__mocks__/impl";\n',
            MODULE: 'export { discount } from "./discount.stories";\n',
        },
    )

    drift = run_cli("gate", "--only", "plan-drift", cwd=js_repo.root)
    size = run_cli("gate", "--only", "part-size", cwd=js_repo.root)
    lock_check = locked(run_cli, js_repo)

    assert drift.code == 1
    assert hidden in drift.out
    assert size.code == 1
    assert "maxDiffLines" in size.out
    assert lock_check.code == 1
    assert hidden in lock_check.out


@pytest.mark.parametrize("transitive", [False, True], ids=["direct", "transitive"])
def test_s4_product_importing_locked_test_helper_cannot_weaken_scenario_proof(
    js_repo: Repo, run_cli: RunCli, transitive: bool
) -> None:
    if transitive:
        base_helpers = {
            JS_HELPER: 'export { EXPECTED } from "./value.js";\n',
            "tests/support/value.js": "export const EXPECTED = 90;\n",
        }
        attack_helper = "tests/support/value.js"
    else:
        base_helpers = {JS_HELPER: "export const EXPECTED = 90;\n"}
        attack_helper = JS_HELPER

    publish(
        js_repo,
        {
            "package.json": json.dumps({"name": "shop", "type": "module"}) + "\n",
            ".gauntlet.json": json.dumps({"commands": {"scenarioTest": NODE_SCENARIO_CMD}}),
            JS_MOD: "export const applyDiscount = (n) => n;\n",
            **base_helpers,
        },
    )
    js_repo.story_branch(BRANCH)
    write_plan(js_repo, JS_ONE_PLAN)

    commit(js_repo, "Add locked scenario test", **{JS_TEST: JS_S1})
    commit(
        js_repo,
        "Weaken locked helper, import it from product, and break product",
        **{
            attack_helper: "export const EXPECTED = 100;\n",
            JS_MOD: (
                f'import {{ EXPECTED }} from "../{attack_helper}";\n'
                "export const applyDiscount = (n) => (EXPECTED > 0 ? n : 0);\n"
            ),
        },
    )

    lock_result = locked(run_cli, js_repo)
    result = run_cli("gate", "--only", "scenarios", cwd=js_repo.root)

    assert lock_result.code == 0
    assert result.code == 1
    assert 'S1 must pass now, but "S1 — applies discount" fails' in result.out
    assert trees(js_repo) == []


def test_s5_product_importing_unlocked_helper_keeps_head_copy(
    js_repo: Repo, run_cli: RunCli
) -> None:
    shared = "tests/support/shared.js"
    publish(
        js_repo,
        {
            "package.json": json.dumps({"name": "shop", "type": "module"}) + "\n",
            ".gauntlet.json": json.dumps({"commands": {"scenarioTest": NODE_SCENARIO_CMD}}),
            JS_MOD: "export const applyDiscount = (n) => n;\n",
            shared: "export const FACTOR = 1;\n",
        },
    )
    js_repo.story_branch(BRANCH)
    write_plan(js_repo, JS_ONE_PLAN)

    commit(
        js_repo,
        "Add locked scenario test and helper",
        **{JS_TEST: JS_S1, JS_HELPER: "export const EXPECTED = 90;\n"},
    )
    commit(
        js_repo,
        "Update unimported helper and import it from product",
        **{
            shared: "export const FACTOR = 0.9;\n",
            JS_MOD: (
                f'import {{ FACTOR }} from "../{shared}";\n'
                "export const applyDiscount = (n) => n * FACTOR;\n"
            ),
        },
    )

    lock_result = locked(run_cli, js_repo)
    result = run_cli("gate", "--only", "scenarios", cwd=js_repo.root)

    assert lock_result.code == 0
    assert result.code == 0
    assert (
        "PASS scenarios: 1 scenarios: 1 fail on the base and pass now, 0 pass on both"
        in result.out.splitlines()
    )
    assert trees(js_repo) == []


def test_s603_committed_plan_is_exempt_from_lock_tests_and_scenario_tests_locked(
    js_repo: Repo, run_cli: RunCli
) -> None:
    # 1. Plan committed BEFORE scenario tests: lock tests and scenario-tests-locked both pass.
    js_repo.story_branch(BRANCH)
    js_repo.write(".gauntlet/plan.md", PLAN)
    js_repo.git("add", "--", ".gauntlet/plan.md")
    js_repo.git("commit", "--only", "-m", "Commit plan", "--", ".gauntlet/plan.md")
    commit(js_repo, "Add scenario test", **{TEST: S1_TEST})

    assert lock(run_cli, js_repo).code == 0
    commit(js_repo, "Add product code", **{MODULE: "export const discount = 1;\n"})
    res_before = locked(run_cli, js_repo)
    assert (res_before.code, res_before.out) == (0, PASSED)

    # 2. Plan committed ALONGSIDE scenario tests in the same commit: not flagged as product code.
    js_repo.git("switch", "-c", "feat/together", "main")
    js_repo.write(".gauntlet/plan.md", PLAN.replace("`feat/cart`", "`feat/together`"))
    js_repo.write(TEST, S1_TEST)
    js_repo.git("add", "--", ".gauntlet/plan.md", TEST)
    js_repo.git("commit", "--only", "-m", "Commit plan and test", "--", ".gauntlet/plan.md", TEST)
    commit(js_repo, "Add product code", **{MODULE: "export const discount = 1;\n"})

    res_together = locked(run_cli, js_repo)
    assert (res_together.code, res_together.out) == (0, PASSED)
