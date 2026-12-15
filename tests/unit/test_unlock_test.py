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
    assert json.loads(corrected.out)["approvalsUsed"] == [
        {"id": "unlock-test:S1", "commit": given, "correction": fixed}
    ]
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


def corrected(repo: Repo, run_cli: RunCli) -> tuple[str, str]:
    """A story whose locked test was corrected once after an approval, as a gate run saw it.
    Returns (the approval's commit, the correction)."""
    setup(repo)
    commit(repo, "Add the scenario test", **{TEST: BROKEN})
    commit(repo, "Apply the discount", **{MODULE: RIGHT})
    given = unlock(run_cli, repo)
    fixed = commit(repo, "Import the module the plan creates", **{TEST: S1})
    assert scenarios(run_cli, repo).code == 0
    return given, fixed


HOLLOW = 'test("S1 — applies discount", () => {});\n'


def moved(fixed: str) -> str:
    return (
        f"scenario test S1 was locked again at {fixed[:12]} by unlock-test:S1, which is not in "
        "the history of HEAD, and no commit after the approval makes the same change "
        "[unlock-test:S1]"
    )


def test_amending_the_correction_does_not_move_the_lock(js_repo: Repo, run_cli: RunCli) -> None:
    _, fixed = corrected(js_repo, run_cli)
    js_repo.write(TEST, HOLLOW)
    js_repo.write(MODULE, WRONG)
    js_repo.git("add", "--all")
    js_repo.git("commit", "--amend", "--no-edit", "--quiet")

    result = run_cli("gate", "--fast", "--json", cwd=js_repo.root)

    assert result.code == 1
    assert checks(result)[LOCKED]["detail"] == moved(fixed)
    assert checks(result)[LOCKED]["status"] == "fail"


def test_a_new_correction_on_the_approval_commit_does_not_move_the_lock(
    js_repo: Repo, run_cli: RunCli
) -> None:
    given, fixed = corrected(js_repo, run_cli)
    js_repo.git("reset", "--soft", given)
    js_repo.write(TEST, HOLLOW)
    js_repo.git("add", "--all")
    js_repo.git("commit", "--quiet", "--message", "Import the module again")

    result = only(run_cli, js_repo, LOCKED, "--json")

    assert result.code == 1
    assert checks(result)[LOCKED]["detail"] == moved(fixed)


def test_a_later_commit_keeps_the_saved_correction(js_repo: Repo, run_cli: RunCli) -> None:
    _, fixed = corrected(js_repo, run_cli)
    commit(js_repo, "Hollow the test", **{TEST: HOLLOW})

    result = only(run_cli, js_repo, LOCKED, "--json")
    proof = scenarios(run_cli, js_repo)

    assert result.code == 0
    assert checks(result)[LOCKED]["detail"].endswith(
        f"S1 locked again at {fixed[:12]} by unlock-test:S1"
    )
    assert proof.code == 0


def test_a_correction_with_product_code_fails(js_repo: Repo, run_cli: RunCli) -> None:
    setup(js_repo)
    commit(js_repo, "Add the scenario test", **{TEST: BROKEN})
    commit(js_repo, "Apply the discount", **{MODULE: WRONG.replace("n;", "n * 0.5;")})
    unlock(run_cli, js_repo)
    mixed = commit(js_repo, "Fix the import and the discount", **{TEST: S1, MODULE: RIGHT})

    result = only(run_cli, js_repo, LOCKED, "--json")

    assert result.code == 1
    assert checks(result)[LOCKED]["detail"] == (
        f"the correction of scenario test S1 in {mixed[:12]} also changes product code "
        f"({MODULE}): commit the corrected test alone [unlock-test:S1]"
    )


def test_an_approval_given_before_the_base_commit_does_not_count(
    js_repo: Repo, run_cli: RunCli
) -> None:
    setup(js_repo)
    commit(js_repo, "Add the scenario test", **{TEST: BROKEN})
    commit(js_repo, "Apply the discount", **{MODULE: RIGHT})
    before_base = js_repo.git("rev-parse", "main~1").strip()
    js_repo.write(
        ".gauntlet/approvals.json",
        json.dumps({BRANCH: {"items": [{"id": "unlock-test:S1", "commit": before_base}]}}),
    )

    result = only(run_cli, js_repo, LOCKED, "--json")

    assert checks(result)[LOCKED]["detail"].endswith(
        f"unlock-test:S1 was given at {before_base[:12]}, which is not a commit from the base "
        "commit to HEAD, so it does not count"
    )


def test_the_correction_is_recorded_on_the_approval(js_repo: Repo, run_cli: RunCli) -> None:
    given, fixed = corrected(js_repo, run_cli)

    saved = json.loads((js_repo.root / ".gauntlet/approvals.json").read_text(encoding="utf-8"))

    [entry] = saved[BRANCH]["items"]
    assert (entry["id"], entry["commit"], entry["correction"]) == ("unlock-test:S1", given, fixed)
    assert approvals.load(js_repo.root, BRANCH).latest("unlock-test:S1") == approvals.Given(
        "unlock-test:S1", given, fixed, entry["tests"]
    )


def test_a_helper_edited_before_the_correction_is_not_the_correction(
    js_repo: Repo, run_cli: RunCli
) -> None:
    setup(js_repo)
    commit(js_repo, "Add the scenario test", **{TEST: BROKEN})
    commit(js_repo, "Apply the discount", **{MODULE: RIGHT})
    unlock(run_cli, js_repo)
    commit(js_repo, "Add a helper", **{"tests/helpers/util.js": "export const one = 1;\n"})
    fixed = commit(js_repo, "Import the module the plan creates", **{TEST: S1})

    result = only(run_cli, js_repo, LOCKED, "--json")
    proof = scenarios(run_cli, js_repo)

    assert result.code == proof.code == 0
    assert checks(result)[LOCKED]["detail"].endswith(
        f"S1 locked again at {fixed[:12]} by unlock-test:S1"
    )


def test_a_reworded_correction_still_counts(js_repo: Repo, run_cli: RunCli) -> None:
    corrected(js_repo, run_cli)
    js_repo.git("commit", "--amend", "--quiet", "--message", "Import the discount module")
    reworded = js_repo.head()

    result = only(run_cli, js_repo, LOCKED, "--json")

    assert result.code == 0
    assert checks(result)[LOCKED]["detail"].endswith(
        f"S1 locked again at {reworded[:12]} by unlock-test:S1"
    )
    assert scenarios(run_cli, js_repo).code == 0


def test_a_reworded_correction_under_rebased_product_commits_still_counts(
    js_repo: Repo, run_cli: RunCli
) -> None:
    given, _ = corrected(js_repo, run_cli)
    js_repo.git("reset", "--hard", "--quiet", given)
    js_repo.git("commit", "--allow-empty", "--quiet", "--message", "Note the discount")
    commit(js_repo, "Import the module again", **{TEST: S1})

    result = only(run_cli, js_repo, LOCKED, "--json")

    assert result.code == 0


def test_a_changed_correction_fails(js_repo: Repo, run_cli: RunCli) -> None:
    _, fixed = corrected(js_repo, run_cli)
    js_repo.write(TEST, S1.replace("toBe(90)", "toBeGreaterThan(0)"))
    js_repo.git("add", "--all")
    js_repo.git("commit", "--amend", "--no-edit", "--quiet")

    result = only(run_cli, js_repo, LOCKED, "--json")

    assert result.code == 1
    assert checks(result)[LOCKED]["detail"] == moved(fixed)


CHECKED = (
    'import { applyDiscount } from "../src/discount.js";\n'
    'import { check } from "./helpers/check.js";\n'
    "\n"
    'test("S1 — applies discount", () => {\n'
    "  check(applyDiscount(100));\n"
    "});\n"
)
STRICT = "export const check = (total) => expect(total).toBe(90);\n"
LENIENT = "export const check = () => {};\n"


def test_the_same_correction_on_a_weakened_helper_does_not_count(
    js_repo: Repo, run_cli: RunCli
) -> None:
    setup(js_repo)
    files = {TEST: CHECKED.replace("../src/discount.js", "../src/wrong_path.js")}
    commit(js_repo, "Add the scenario test", **files, **{"tests/helpers/check.js": STRICT})
    commit(js_repo, "Apply the discount", **{MODULE: RIGHT})
    given = unlock(run_cli, js_repo)
    fixed = commit(js_repo, "Import the module the plan creates", **{TEST: CHECKED})
    assert scenarios(run_cli, js_repo).code == 0
    js_repo.git("reset", "--hard", "--quiet", given)
    commit(js_repo, "Simplify the check", **{"tests/helpers/check.js": LENIENT})
    js_repo.git("cherry-pick", fixed)
    commit(js_repo, "Drop the discount", **{MODULE: WRONG})

    result = only(run_cli, js_repo, LOCKED, "--json")

    assert result.code == 1
    assert checks(result)[LOCKED]["detail"] == moved(fixed)


def test_the_gate_lists_the_correction_next_to_its_approval(js_repo: Repo, run_cli: RunCli) -> None:
    given, fixed = corrected(js_repo, run_cli)

    result = only(run_cli, js_repo, LOCKED)
    as_json = only(run_cli, js_repo, LOCKED, "--json")

    assert f"  unlock-test:S1 (given at {given[:12]}, correction {fixed[:12]})" in (
        result.out.splitlines()
    )
    assert json.loads(as_json.out)["approvalsUsed"] == [
        {"id": "unlock-test:S1", "commit": given, "correction": fixed}
    ]
