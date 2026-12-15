"""An `unlock-test:<scenario>` approval allows one correction of a locked scenario test: the
scenario is locked again at the first commit after the approval that changes a test or
test-support file, or at the approval's commit until there is one."""

import json
import shlex
from pathlib import Path

from gauntlet import approvals
from tests.conftest import Repo, Result, RunCli, trees
from tests.stories import BRANCH, approve, checks, only, plan_text, publish, write_plan

TEST = "tests/discount.test.js"
MODULE = "src/discount.js"
RIGHT = "export const applyDiscount = (n) => n * 0.9;\n"
WRONG = "export const applyDiscount = (n) => n;\n"
RUNNER = Path(__file__).parents[1] / "js_runner.mjs"
PLAN = plan_text("  Scenario: S1 — applies discount\n    Then the total is 90\n", [TEST], [MODULE])
S1 = (
    'import { applyDiscount } from "../src/discount.js";\n'
    "\n"
    'test("S1 — applies discount", () => {\n'
    "  expect(applyDiscount(100)).toBe(90);\n"
    "});\n"
)
BROKEN = S1.replace("../src/discount.js", "../src/wrong_path.js")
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


def scenarios(run_cli: RunCli, repo: Repo) -> Result:
    return only(run_cli, repo, "scenarios", "--json")


def unlock(run_cli: RunCli, repo: Repo) -> str:
    assert run_cli("approve", "unlock-test:S1", cwd=repo.root).code == 0
    return repo.head()


def test_a_wrong_locked_test_fails_with_its_unlock_id_until_one_correction_after_the_approval(
    js_repo: Repo, run_cli: RunCli
) -> None:
    setup(js_repo)
    commit(js_repo, "Add the scenario test", **{TEST: BROKEN})
    commit(js_repo, "Apply the discount", **{MODULE: RIGHT})
    refused = scenarios(run_cli, js_repo)

    given = unlock(run_cli, js_repo)
    pending = scenarios(run_cli, js_repo)
    fixed = commit(js_repo, "Import the module the plan creates", **{TEST: S1})
    corrected = scenarios(run_cli, js_repo)
    locked = only(run_cli, js_repo, LOCKED, "--json")

    assert refused.code == 1
    assert checks(refused)["scenarios"]["detail"].endswith("[unlock-test:S1]")
    assert pending.code == 1
    assert checks(pending)["scenarios"]["detail"].endswith("[unlock-test:S1]")
    assert corrected.code == 0
    assert json.loads(corrected.out)["approvalsUsed"] == [{"id": "unlock-test:S1", "commit": given}]
    assert checks(locked)[LOCKED]["detail"] == (
        f"1 scenario test as locked, 1 approved; S1 locked again at {fixed[:12]} by unlock-test:S1"
    )
    assert trees(js_repo) == []


def test_an_edit_after_the_one_correction_is_not_part_of_the_proof(
    js_repo: Repo, run_cli: RunCli
) -> None:
    setup(js_repo)
    commit(js_repo, "Add the scenario test", **{TEST: BROKEN})
    commit(js_repo, "Apply the discount", **{MODULE: RIGHT})
    unlock(run_cli, js_repo)
    commit(js_repo, "Import the module the plan creates", **{TEST: S1})

    commit(
        js_repo,
        "Break the discount and weaken its test",
        **{MODULE: WRONG, TEST: S1.replace("toBe(90)", "toBeDefined()")},
    )
    result = scenarios(run_cli, js_repo)

    assert result.code == 1
    assert checks(result)["scenarios"]["detail"] == (
        'S1 must pass now, but "S1 — applies discount" fails [unlock-test:S1]'
    )


def test_a_second_correction_needs_a_second_approval(js_repo: Repo, run_cli: RunCli) -> None:
    setup(js_repo)
    commit(js_repo, "Add the scenario test", **{TEST: BROKEN})
    commit(js_repo, "Apply the discount", **{MODULE: RIGHT})
    unlock(run_cli, js_repo)
    commit(js_repo, "Try another path", **{TEST: S1.replace("discount.js", "discounts.js")})
    commit(js_repo, "Import the module the plan creates", **{TEST: S1})
    refused = scenarios(run_cli, js_repo)

    given = unlock(run_cli, js_repo)
    passed = scenarios(run_cli, js_repo)

    assert refused.code == 1
    assert passed.code == 0
    assert json.loads(passed.out)["approvalsUsed"] == [{"id": "unlock-test:S1", "commit": given}]


def test_an_approval_given_after_the_correction_locks_the_test_as_it_is_then(
    js_repo: Repo, run_cli: RunCli
) -> None:
    setup(js_repo)
    commit(js_repo, "Add the scenario test", **{TEST: BROKEN})
    commit(js_repo, "Apply the discount and fix the import", **{MODULE: RIGHT, TEST: S1})

    given = unlock(run_cli, js_repo)
    result = only(run_cli, js_repo, LOCKED)

    assert scenarios(run_cli, js_repo).code == 0
    assert result.out.splitlines() == [
        f"PASS {LOCKED}: 1 scenario test as locked, 1 approved; S1 locked again at "
        f"{given[:12]} by unlock-test:S1",
        "Approvals used:",
        f"  unlock-test:S1 (given at {given[:12]})",
    ]


def test_an_approval_from_a_commit_that_left_the_history_does_not_count(
    js_repo: Repo, run_cli: RunCli
) -> None:
    setup(js_repo)
    commit(js_repo, "Add the scenario test", **{TEST: S1})
    commit(js_repo, "Apply the discount", **{MODULE: RIGHT})
    given = unlock(run_cli, js_repo)
    js_repo.git("reset", "--hard", "HEAD~1")
    commit(js_repo, "Apply the discount again", **{MODULE: RIGHT})

    result = only(run_cli, js_repo, LOCKED, "--json")

    assert result.code == 0
    assert checks(result)[LOCKED]["detail"] == (
        f"1 scenario test as locked; unlock-test:S1 was given at {given[:12]}, which is not a "
        "commit from the base commit to HEAD, so it does not count"
    )
    assert json.loads(result.out)["approvalsUsed"] == []


def test_a_hand_written_approval_counts_from_the_commit_it_names(
    js_repo: Repo, run_cli: RunCli
) -> None:
    setup(js_repo)
    commit(js_repo, "Add the scenario test", **{TEST: BROKEN})
    commit(js_repo, "Apply the discount", **{MODULE: RIGHT})
    approve(js_repo, items=["unlock-test:S1"])
    commit(js_repo, "Import the module the plan creates", **{TEST: S1})

    result = scenarios(run_cli, js_repo)

    assert result.code == 0
    assert approvals.load(js_repo.root, BRANCH).items == {"unlock-test:S1"}
