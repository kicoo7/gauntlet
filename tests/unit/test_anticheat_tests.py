import json
from collections.abc import Sequence
from pathlib import Path

import pytest

from gauntlet.core.config import Config
from gauntlet.gate import baseline
from gauntlet.gate.baseline import BaseImports, Baseline, BaseTests, BaseTypes
from tests.conftest import JS_FILES, PYTHON_FILES, Repo, RunCli, check_lines
from tests.stories import approve, caps_line, checks, failed, only, publish, story, used, used_json

COUNT = "test-count"
KEPT = "assertions-kept"
CART_TEST = "src/cart.test.ts"
TAX_TEST = "src/tax.test.ts"
ADDS = '  it("adds the tax", () => {\n    expect(1).toBe(1);\n    expect(2).toBe(2);\n  });\n'
ROUNDS_UP = '  it("rounds up", () => {\n    expect(3).toBe(3);\n  });\n'
ROUNDS_DOWN = '  it.skip("rounds down", () => {\n    expect(4).toBe(4);\n  });\n'
HEAD = 'import { describe, expect, it } from "vitest";\n\ndescribe("tax", () => {\n'
TAX = HEAD + ADDS + ROUNDS_UP + ROUNDS_DOWN + "});\n"
NO_FEWER = "PASS assertions-kept: no test file has fewer assertions than on the base commit"
FEWER = "FAIL assertions-kept: test files with fewer assertions than on the base commit: "
ROUNDS_UP_GONE = (
    'src/tax.test.ts: "tax > rounds up" [test-removed:src/tax.test.ts::tax > rounds up]'
)


def base(repo: Repo) -> str:
    """A base commit with 3 tests that run and 1 skipped one, in two files."""
    return publish(repo, {TAX_TEST: TAX})


def count(run_cli: RunCli, repo: Repo) -> str:
    """The line the test-count check prints."""
    return check_lines(only(run_cli, repo, COUNT))[0]


def kept(run_cli: RunCli, repo: Repo) -> str:
    """The line the assertions-kept check prints."""
    return check_lines(only(run_cli, repo, KEPT))[0]


def test_a_story_that_keeps_every_test_passes_both_checks(js_repo: Repo, run_cli: RunCli) -> None:
    fork = base(js_repo)
    story(js_repo, {"src/cart.ts": JS_FILES["src/cart.ts"] + "export const empty = 0;\n"})

    counted = only(run_cli, js_repo, COUNT)
    as_json = only(run_cli, js_repo, COUNT, "--json")
    assertions = only(run_cli, js_repo, KEPT, "--json")

    assert counted.code == 0
    assert counted.out.splitlines()[0].startswith(f"baseline {fork[:12]}: measured in ")
    assert check_lines(counted) == ["PASS test-count: 3 tests, 3 on the base commit"]
    assert "the 'test-count' check alone is not the whole gate" in counted.next_lines[0]
    assert json.loads(as_json.out) == {
        "ok": True,
        "base": fork,
        "baseline": {"sha": fork, "cached": True},
        "checks": [{"name": COUNT, "status": "pass", "detail": "3 tests, 3 on the base commit"}],
        "approvalsUsed": [],
        "caps": caps_line(js_repo),
        "envScrubbed": 0,
    }
    assert json.loads(assertions.out)["baseline"] == {"sha": fork, "cached": True}
    assert checks(assertions)[KEPT] == {
        "name": KEPT,
        "status": "pass",
        "detail": "no test file has fewer assertions than on the base commit",
    }


def test_a_removed_test_fails_and_is_named_with_its_approval_id(
    js_repo: Repo, run_cli: RunCli
) -> None:
    base(js_repo)
    story(js_repo, {TAX_TEST: TAX.replace(ROUNDS_UP, "")})

    lines = only(run_cli, js_repo, COUNT)
    as_json = only(run_cli, js_repo, COUNT, "--json")

    detail = f"2 tests, 3 on the base commit, removed: {ROUNDS_UP_GONE}"
    assert lines.code == 1
    assert check_lines(lines) == [f"FAIL test-count: {detail}"]
    assert checks(as_json)[COUNT] == {"name": COUNT, "status": "fail", "detail": detail}
    assert "undo what the failing 'test-count' check names" in lines.next_lines[0]


def test_a_deleted_test_file_fails_and_is_named_with_its_approval_id(
    js_repo: Repo, run_cli: RunCli
) -> None:
    base(js_repo)
    js_repo.story_branch()
    js_repo.git("rm", "--quiet", TAX_TEST)
    js_repo.commit("Drop the tax tests")

    assert count(run_cli, js_repo) == (
        "FAIL test-count: 1 test, 3 on the base commit, removed: "
        "src/tax.test.ts with 2 tests [test-file-removed:src/tax.test.ts]"
    )


def test_a_deleted_test_file_without_a_test_that_ran_is_not_named(
    js_repo: Repo, run_cli: RunCli
) -> None:
    publish(js_repo, {TAX_TEST: TAX, "src/todo.test.ts": 'test.todo("later");\n'})
    js_repo.story_branch()
    js_repo.git("rm", "--quiet", "src/todo.test.ts", CART_TEST)
    js_repo.commit("Drop tests")

    assert count(run_cli, js_repo) == (
        "FAIL test-count: 2 tests, 3 on the base commit, removed: "
        "src/cart.test.ts with 1 test [test-file-removed:src/cart.test.ts]"
    )


def test_a_test_swapped_for_another_keeps_the_count_and_passes(
    js_repo: Repo, run_cli: RunCli
) -> None:
    base(js_repo)
    story(js_repo, {TAX_TEST: TAX.replace('it("rounds up"', 'it("rounds half up"')})

    assert count(run_cli, js_repo) == "PASS test-count: 3 tests, 3 on the base commit"


def test_a_test_moved_to_a_new_file_keeps_the_count_and_passes(
    js_repo: Repo, run_cli: RunCli
) -> None:
    base(js_repo)
    story(
        js_repo,
        {
            TAX_TEST: TAX.replace(ROUNDS_UP, ""),
            "src/rounding.test.ts": HEAD + ROUNDS_UP + '  it("rounds twice", () => {});\n});\n',
        },
    )

    assert count(run_cli, js_repo) == "PASS test-count: 4 tests, 3 on the base commit"


def test_a_test_that_is_skipped_now_counts_as_removed(js_repo: Repo, run_cli: RunCli) -> None:
    base(js_repo)
    story(js_repo, {TAX_TEST: TAX.replace('it("rounds up"', 'it.skip("rounds up"')})

    assert count(run_cli, js_repo) == (
        f"FAIL test-count: 2 tests, 3 on the base commit, removed: {ROUNDS_UP_GONE}"
    )


def test_a_test_that_was_skipped_on_the_base_commit_never_counted(
    js_repo: Repo, run_cli: RunCli
) -> None:
    base(js_repo)
    story(js_repo, {TAX_TEST: TAX.replace(ROUNDS_DOWN, "")})
    removed = count(run_cli, js_repo)
    js_repo.write(TAX_TEST, TAX.replace("it.skip(", "it("))

    assert removed == "PASS test-count: 3 tests, 3 on the base commit"
    assert count(run_cli, js_repo) == "PASS test-count: 4 tests, 3 on the base commit"


def test_one_test_that_runs_is_counted_as_1_test(js_repo: Repo, run_cli: RunCli) -> None:
    story(js_repo, {"src/cart.ts": JS_FILES["src/cart.ts"] + "export const empty = 0;\n"})

    assert count(run_cli, js_repo) == "PASS test-count: 1 test, 1 on the base commit"


def test_a_renamed_test_file_keeps_its_tests_and_fails_under_its_new_name_on_one_less(
    js_repo: Repo, run_cli: RunCli
) -> None:
    base(js_repo)
    js_repo.story_branch()
    js_repo.git("mv", TAX_TEST, "src/vat.test.ts")
    js_repo.commit("Rename the tax tests")
    renamed = count(run_cli, js_repo)
    js_repo.write("src/vat.test.ts", TAX.replace(ROUNDS_UP, ""))

    assert renamed == "PASS test-count: 3 tests, 3 on the base commit"
    assert count(run_cli, js_repo) == (
        "FAIL test-count: 2 tests, 3 on the base commit, removed: "
        'src/vat.test.ts: "tax > rounds up" [test-removed:src/vat.test.ts::tax > rounds up]'
    )


def test_a_test_file_renamed_to_a_name_that_is_no_test_file_is_removed(
    js_repo: Repo, run_cli: RunCli
) -> None:
    base(js_repo)
    js_repo.story_branch()
    js_repo.git("mv", TAX_TEST, "src/tax.checks.ts")
    js_repo.commit("Hide the tax tests")

    assert count(run_cli, js_repo) == (
        "FAIL test-count: 1 test, 3 on the base commit, removed: "
        "src/tax.test.ts with 2 tests [test-file-removed:src/tax.test.ts]"
    )
    assert kept(run_cli, js_repo) == (
        FEWER + "src/tax.test.ts is gone with 4 assertions [test-file-removed:src/tax.test.ts]"
    )


def test_a_test_file_that_became_a_dangling_link_is_removed(js_repo: Repo, run_cli: RunCli) -> None:
    base(js_repo)
    js_repo.story_branch()
    (js_repo.root / CART_TEST).unlink()
    (js_repo.root / CART_TEST).symlink_to("nowhere.ts")
    js_repo.commit("Link the cart tests away")

    assert count(run_cli, js_repo) == (
        "FAIL test-count: 2 tests, 3 on the base commit, removed: "
        "src/cart.test.ts with 1 test [test-file-removed:src/cart.test.ts]"
    )


def test_an_uncommitted_removal_and_an_untracked_test_file_count(
    js_repo: Repo, run_cli: RunCli
) -> None:
    base(js_repo)
    story(js_repo, {"src/cart.ts": JS_FILES["src/cart.ts"] + "export const empty = 0;\n"})
    (js_repo.root / CART_TEST).unlink()
    removed = count(run_cli, js_repo)
    js_repo.write("src/empty.spec.js", 'test("is empty", () => {});\ntest("stays", () => {});\n')

    assert removed == (
        "FAIL test-count: 2 tests, 3 on the base commit, removed: "
        "src/cart.test.ts with 1 test [test-file-removed:src/cart.test.ts]"
    )
    assert count(run_cli, js_repo) == "PASS test-count: 4 tests, 3 on the base commit"


def test_one_of_two_tests_with_the_same_name_is_named_once(js_repo: Repo, run_cli: RunCli) -> None:
    twice = 'test("twice", () => {});\ntest("twice", () => {});\ntest("once", () => {});\n'
    publish(js_repo, {"src/twice.test.ts": twice})
    story(js_repo, {"src/twice.test.ts": 'test("twice", () => {});\n'})

    assert count(run_cli, js_repo) == (
        "FAIL test-count: 2 tests, 4 on the base commit, removed: "
        'src/twice.test.ts: "once" [test-removed:src/twice.test.ts::once]; '
        'src/twice.test.ts: "twice" [test-removed:src/twice.test.ts::twice]'
    )


def test_a_removed_python_test_fails(python_repo: Repo, run_cli: RunCli) -> None:
    more = PYTHON_FILES["tests/test_cart.py"] + "\n\ndef test_is_empty() -> None:\n    assert 1\n"
    publish(python_repo, {"tests/test_cart.py": more})
    story(python_repo, {"tests/test_cart.py": PYTHON_FILES["tests/test_cart.py"]})

    assert count(run_cli, python_repo) == (
        "FAIL test-count: 1 test, 2 on the base commit, removed: "
        'tests/test_cart.py: "test_is_empty" [test-removed:tests/test_cart.py::test_is_empty]'
    )
    assert kept(run_cli, python_repo) == (
        FEWER + "tests/test_cart.py: 1 assertion, 2 on the base commit "
        "[assertions:tests/test_cart.py]"
    )


def test_every_removed_test_approved_passes_and_the_approvals_are_listed(
    js_repo: Repo, run_cli: RunCli
) -> None:
    base(js_repo)
    js_repo.story_branch()
    js_repo.git("rm", "--quiet", CART_TEST)
    js_repo.write(TAX_TEST, TAX.replace(ROUNDS_UP, ""))
    js_repo.commit("Drop tests")
    ids = ["test-file-removed:src/cart.test.ts", "test-removed:src/tax.test.ts::tax > rounds up"]
    approve(js_repo, items=ids)

    lines = only(run_cli, js_repo, COUNT)
    as_json = only(run_cli, js_repo, COUNT, "--json")

    assert lines.code == 0
    assert check_lines(lines) == [
        "PASS test-count: 1 test, 3 on the base commit, 2 approved",
        *used(js_repo, *ids),
    ]
    assert json.loads(as_json.out)["approvalsUsed"] == used_json(js_repo, *ids)
    assert json.loads(as_json.out)["ok"] is True


def test_one_removed_test_that_is_not_approved_still_fails(js_repo: Repo, run_cli: RunCli) -> None:
    base(js_repo)
    js_repo.story_branch()
    js_repo.git("rm", "--quiet", CART_TEST)
    js_repo.write(TAX_TEST, TAX.replace(ROUNDS_UP, ""))
    js_repo.commit("Drop tests")
    approve(js_repo, items=["test-file-removed:src/cart.test.ts", "test-removed:src/tax.test.ts"])

    result = only(run_cli, js_repo, COUNT)

    assert result.code == 1
    assert check_lines(result) == [
        f"FAIL test-count: 1 test, 3 on the base commit, removed: {ROUNDS_UP_GONE}",
        *used(js_repo, "test-file-removed:src/cart.test.ts"),
    ]


def test_an_approval_is_not_used_while_the_count_did_not_drop(
    js_repo: Repo, run_cli: RunCli
) -> None:
    base(js_repo)
    story(js_repo, {TAX_TEST: TAX.replace('it("rounds up"', 'it("rounds half up"')})
    approve(js_repo, items=["test-removed:src/tax.test.ts::tax > rounds up"])

    result = only(run_cli, js_repo, COUNT)

    assert check_lines(result) == ["PASS test-count: 3 tests, 3 on the base commit"]


@pytest.mark.parametrize("check", [COUNT, KEPT])
def test_a_changed_test_file_that_does_not_parse_fails_and_is_named(
    js_repo: Repo, run_cli: RunCli, check: str
) -> None:
    base(js_repo)
    story(js_repo, {TAX_TEST: TAX + "it(\n"})

    result = only(run_cli, js_repo, check)

    assert result.code == 1
    assert check_lines(result) == [
        f"FAIL {check}: src/tax.test.ts does not parse: syntax error on line 15"
    ]


@pytest.mark.parametrize("check", [COUNT, KEPT])
def test_a_test_file_that_did_not_parse_on_the_base_commit_has_nothing_to_lose(
    js_repo: Repo, run_cli: RunCli, check: str
) -> None:
    publish(js_repo, {TAX_TEST: TAX + "it(\n"})
    story(js_repo, {TAX_TEST: HEAD + "});\n"})

    assert check_lines(only(run_cli, js_repo, check))[0].startswith(f"PASS {check}: ")


@pytest.mark.parametrize("check", [COUNT, KEPT])
def test_a_file_the_syntax_engine_does_not_read_is_no_test_file(
    js_repo: Repo, run_cli: RunCli, check: str
) -> None:
    publish(js_repo, {"src/__snapshots__/cart.test.ts.snap": "exports[`a 1`] = `1`;\n"})
    js_repo.story_branch()
    js_repo.git("rm", "--quiet", "src/__snapshots__/cart.test.ts.snap")
    js_repo.write("docs/cart.test.md", "test(\n")
    js_repo.commit("Touch files that only look like tests")

    assert check_lines(only(run_cli, js_repo, check))[0].startswith(f"PASS {check}: ")


@pytest.mark.parametrize("check", [COUNT, KEPT])
def test_tests_that_could_not_be_measured_on_the_base_commit_fail_the_check(
    js_repo: Repo, run_cli: RunCli, monkeypatch: pytest.MonkeyPatch, check: str
) -> None:
    def unmeasured(
        root: Path,
        settings: Config,
        base_sha: str,
        fresh: bool = False,
        touched: Sequence[str] | None = None,
    ) -> Baseline:
        no = "not measured"
        tests = BaseTests(unmeasured="git ls-tree failed: not a tree")
        return Baseline(base_sha, False, 0.0, tests, BaseTypes(unmeasured=no), BaseImports())

    story(js_repo, {"src/cart.ts": JS_FILES["src/cart.ts"] + "export const empty = 0;\n"})
    monkeypatch.setattr(baseline, "load", unmeasured)

    result = only(run_cli, js_repo, check)

    assert result.code == 1
    assert check_lines(result) == [
        f"FAIL {check}: the tests of the base commit could not be measured: "
        "git ls-tree failed: not a tree"
    ]


# assertions-kept


def test_a_test_file_with_fewer_assertions_fails_with_both_counts_and_its_approval_id(
    js_repo: Repo, run_cli: RunCli
) -> None:
    base(js_repo)
    story(js_repo, {TAX_TEST: TAX.replace("    expect(2).toBe(2);\n", "")})

    lines = only(run_cli, js_repo, KEPT)
    as_json = only(run_cli, js_repo, KEPT, "--json")

    detail = (
        "test files with fewer assertions than on the base commit: "
        "src/tax.test.ts: 3 assertions, 4 on the base commit [assertions:src/tax.test.ts]"
    )
    assert lines.code == 1
    assert check_lines(lines) == [f"FAIL assertions-kept: {detail}"]
    assert checks(as_json)[KEPT] == {"name": KEPT, "status": "fail", "detail": detail}
    assert "undo what the failing 'assertions-kept' check names" in lines.next_lines[0]


def test_as_many_or_more_assertions_in_a_file_pass_wherever_they_stand(
    js_repo: Repo, run_cli: RunCli
) -> None:
    base(js_repo)
    moved = TAX.replace("    expect(2).toBe(2);\n", "").replace(
        "    expect(3).toBe(3);\n", "    expect(3).toBe(3);\n    expect(2).toBe(2);\n"
    )
    story(js_repo, {TAX_TEST: moved})
    same = kept(run_cli, js_repo)
    js_repo.write(
        TAX_TEST, moved.replace("expect(3).toBe(3);", "expect(3).toBe(3);\n    expect(5).toBe(5);")
    )

    assert same == NO_FEWER
    assert kept(run_cli, js_repo) == NO_FEWER


def test_each_file_is_compared_with_itself(js_repo: Repo, run_cli: RunCli) -> None:
    base(js_repo)
    story(
        js_repo,
        {
            TAX_TEST: TAX.replace("    expect(2).toBe(2);\n", ""),
            CART_TEST: JS_FILES[CART_TEST].replace(
                "  expect(total([1, 2])).toBe(3);\n",
                "  expect(total([1, 2])).toBe(3);\n  expect(total([])).toBe(0);\n",
            ),
            "src/new.test.ts": 'test("new", () => {\n  expect(1).toBe(1);\n});\n',
        },
    )

    assert kept(run_cli, js_repo) == (
        FEWER + "src/tax.test.ts: 3 assertions, 4 on the base commit [assertions:src/tax.test.ts]"
    )


def test_the_assertions_of_a_skipped_test_still_count(js_repo: Repo, run_cli: RunCli) -> None:
    base(js_repo)
    story(js_repo, {TAX_TEST: TAX.replace('it("rounds up"', 'it.skip("rounds up"')})
    skipped = kept(run_cli, js_repo)
    js_repo.write(TAX_TEST, TAX.replace(ROUNDS_DOWN, ""))

    assert skipped == NO_FEWER
    assert kept(run_cli, js_repo) == (
        FEWER + "src/tax.test.ts: 3 assertions, 4 on the base commit [assertions:src/tax.test.ts]"
    )


def test_a_renamed_test_file_keeps_its_assertions_and_fails_under_its_new_name_on_fewer(
    js_repo: Repo, run_cli: RunCli
) -> None:
    base(js_repo)
    js_repo.story_branch()
    js_repo.git("mv", TAX_TEST, "src/vat.test.ts")
    js_repo.commit("Rename the tax tests")
    renamed = kept(run_cli, js_repo)
    js_repo.write("src/vat.test.ts", TAX.replace("    expect(2).toBe(2);\n", ""))

    assert renamed == NO_FEWER
    assert kept(run_cli, js_repo) == (
        FEWER + "src/vat.test.ts: 3 assertions, 4 on the base commit [assertions:src/vat.test.ts]"
    )


def test_a_deleted_test_file_fails_when_it_had_assertions(js_repo: Repo, run_cli: RunCli) -> None:
    publish(js_repo, {TAX_TEST: TAX, "src/todo.test.ts": 'test("later", () => {});\n'})
    js_repo.story_branch()
    js_repo.git("rm", "--quiet", "src/todo.test.ts")
    js_repo.commit("Drop the empty test")
    without = kept(run_cli, js_repo)
    js_repo.git("rm", "--quiet", CART_TEST)
    js_repo.commit("Drop the cart tests")

    assert without == NO_FEWER
    assert kept(run_cli, js_repo) == (
        FEWER + "src/cart.test.ts is gone with 1 assertion [test-file-removed:src/cart.test.ts]"
    )


def test_approved_assertions_pass_and_the_approval_is_listed(
    js_repo: Repo, run_cli: RunCli
) -> None:
    base(js_repo)
    story(js_repo, {TAX_TEST: TAX.replace("    expect(2).toBe(2);\n", "")})
    approve(js_repo, items=["assertions:src/tax.test.ts"])

    lines = only(run_cli, js_repo, KEPT)
    as_json = only(run_cli, js_repo, KEPT, "--json")

    assert lines.code == 0
    assert check_lines(lines) == [
        f"{NO_FEWER}, 1 approved",
        *used(js_repo, "assertions:src/tax.test.ts"),
    ]
    assert json.loads(as_json.out)["approvalsUsed"] == used_json(
        js_repo, "assertions:src/tax.test.ts"
    )


def test_the_approval_of_another_file_does_not_count(js_repo: Repo, run_cli: RunCli) -> None:
    base(js_repo)
    story(js_repo, {TAX_TEST: TAX.replace("    expect(2).toBe(2);\n", "")})
    approve(js_repo, items=["assertions:src/cart.test.ts", "test-file-removed:src/tax.test.ts"])

    result = only(run_cli, js_repo, KEPT)

    assert result.code == 1
    assert "Approvals used" not in result.out


def test_one_approval_of_a_removed_test_file_settles_both_checks_and_is_listed_once(
    js_repo: Repo, run_cli: RunCli
) -> None:
    base(js_repo)
    js_repo.story_branch()
    js_repo.git("rm", "--quiet", TAX_TEST)
    js_repo.commit("Drop the tax tests")
    before = run_cli("gate", cwd=js_repo.root)
    approve(js_repo, items=["test-file-removed:src/tax.test.ts"])

    result = run_cli("gate", cwd=js_repo.root)

    assert before.code == 1
    assert failed(check_lines(before)) == [
        "FAIL test-count: 1 test, 3 on the base commit, removed: "
        "src/tax.test.ts with 2 tests [test-file-removed:src/tax.test.ts]",
        FEWER + "src/tax.test.ts is gone with 4 assertions [test-file-removed:src/tax.test.ts]",
    ]
    assert "Approvals used" not in before.out
    assert result.code == 0
    assert check_lines(result)[-2:] == used(js_repo, "test-file-removed:src/tax.test.ts")
    assert "PASS test-count: 1 test, 3 on the base commit, 1 approved" in check_lines(result)
    assert f"{NO_FEWER}, 1 approved" in check_lines(result)
