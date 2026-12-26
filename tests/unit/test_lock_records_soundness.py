"""A lock record stays until its story is delivered, and a new `unlock-test` approval given at
the same commit allows a new correction, while a hand edit of the approval allows none."""

import json
import shlex
from pathlib import Path

from gauntlet.gate.protocol import locks
from tests.conftest import Repo, Result, RunCli
from tests.stories import BRANCH, checks, only, plan_text, publish, write_plan

TEST = "tests/discount.test.js"
MODULE = "src/discount.js"
RIGHT = "export const applyDiscount = (n) => n * 0.9;\n"
WRONG = "export const applyDiscount = (n) => n;\n"
RUNNER = Path(__file__).parents[1] / "js_runner.mjs"
THEN = "    Then the total is 90\n"
PLAN = plan_text(f"  Scenario: S1 — applies discount\n{THEN}", [TEST], [MODULE])
S1 = (
    'import { applyDiscount } from "../src/discount.js";\n'
    "\n"
    'test("S1 — applies discount", () => {\n'
    "  expect(applyDiscount(100)).toBe(90);\n"
    "});\n"
)
BROKEN = S1.replace("../src/discount.js", "../src/wrong_path.js")
WEAK = S1.replace("toBe(90)", "toBeDefined()")
HOLLOW = 'test("S1 — applies discount", () => {});\n'
LOCKED = "scenario-tests-locked"


def setup(repo: Repo) -> None:
    command = f"node {shlex.quote(str(RUNNER))} {{out}} {{tests}}"
    publish(
        repo,
        {
            "package.json": json.dumps({"name": "shop", "type": "module"}) + "\n",
            ".gauntlet.json": json.dumps({"commands": {"scenarioTest": command}}),
            MODULE: WRONG,
        },
    )
    repo.story_branch(BRANCH)
    write_plan(repo, PLAN)


def commit(repo: Repo, message: str, **files: str) -> str:
    for name, text in files.items():
        repo.write(name, text)
    return repo.commit(message)


def lock_commits(repo: Repo) -> list[str]:
    saved = json.loads(locks.locks_file(repo.root).read_text(encoding="utf-8"))
    return [entry["commit"] for entry in saved[BRANCH]]


def amended_after_a_plan_change(repo: Repo, run_cli: RunCli) -> str:
    """A story whose scenario test was locked by `lock tests`, then the plan text of the
    scenario changed and the lock commit was amended to hold a weaker test. Returns the lock
    commit."""
    setup(repo)
    first = commit(repo, "Add the scenario test", **{TEST: S1})
    assert run_cli("lock", "tests", cwd=repo.root).code == 0
    write_plan(repo, PLAN.replace(THEN, "    Then the total is 90 euros\n"), commit=False)
    repo.write(TEST, WEAK)
    repo.git("add", "--all")
    repo.git("commit", "--amend", "--no-edit", "--quiet")
    return first


def test_s1_a_changed_plan_does_not_drop_the_lock_of_an_amended_test_commit(
    js_repo: Repo, run_cli: RunCli
) -> None:
    first = amended_after_a_plan_change(js_repo, run_cli)

    result = only(run_cli, js_repo, LOCKED, "--json")

    assert result.code == 1
    assert "[unlock-test:S1]" in checks(result)[LOCKED]["detail"]
    assert lock_commits(js_repo) == [first]


def test_s2_lock_tests_cannot_lock_again_after_a_changed_plan_and_an_amended_test_commit(
    js_repo: Repo, run_cli: RunCli
) -> None:
    first = amended_after_a_plan_change(js_repo, run_cli)

    result = run_cli("lock", "tests", cwd=js_repo.root)

    assert result.code == 1
    assert lock_commits(js_repo) == [first]


def scenarios(run_cli: RunCli, repo: Repo) -> Result:
    return only(run_cli, repo, "scenarios", "--json")


def corrected_then_reset(repo: Repo, run_cli: RunCli) -> tuple[str, str]:
    """A story whose locked test was corrected once after an `unlock-test:S1` approval, as a
    gate run saw it, with the branch then reset to the approval's commit. Returns (the
    approval's commit, the correction)."""
    setup(repo)
    commit(repo, "Add the scenario test", **{TEST: BROKEN})
    commit(repo, "Apply the discount", **{MODULE: RIGHT})
    assert run_cli("approve", "unlock-test:S1", cwd=repo.root).code == 0
    given = repo.head()
    fixed = commit(repo, "Import the module the plan creates", **{TEST: S1})
    assert scenarios(run_cli, repo).code == 0
    repo.git("reset", "--hard", "--quiet", given)
    return given, fixed


def test_s3_a_new_unlock_test_approval_at_the_same_commit_allows_a_new_correction(
    js_repo: Repo, run_cli: RunCli
) -> None:
    corrected_then_reset(js_repo, run_cli)
    assert run_cli("approve", "unlock-test:S1", cwd=js_repo.root).code == 0
    again = commit(
        js_repo, "Import the module once more", **{TEST: S1.replace("toBe(90)", "toEqual(90)")}
    )

    result = only(run_cli, js_repo, LOCKED, "--json")

    assert result.code == 0
    assert checks(result)[LOCKED]["detail"].endswith(
        f"S1 locked again at {again[:12]} by unlock-test:S1"
    )


def test_s4_deleting_the_recorded_correction_by_hand_allows_no_new_correction(
    js_repo: Repo, run_cli: RunCli
) -> None:
    given, fixed = corrected_then_reset(js_repo, run_cli)
    path = js_repo.root / ".gauntlet/approvals.json"
    saved = json.loads(path.read_text(encoding="utf-8"))
    saved[BRANCH]["items"] = [{"id": "unlock-test:S1", "commit": given}]
    path.write_text(json.dumps(saved), encoding="utf-8")
    commit(js_repo, "Hollow the test", **{TEST: HOLLOW})

    result = only(run_cli, js_repo, LOCKED, "--json")

    assert result.code == 1
    assert f"locked again at {fixed[:12]}" in checks(result)[LOCKED]["detail"]
