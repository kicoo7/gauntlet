"""Every commit that first holds a test of a scenario locks that test, and `scenarios` proves
the locked copy of each."""

import json
import shlex
from pathlib import Path

from tests.conftest import Repo, Result, RunCli, trees
from tests.stories import BRANCH, checks, only, plan_text, publish, write_plan

FIRST = "tests/discount.test.js"
SECOND = "tests/rounding.test.js"
MODULE = "src/discount.js"
WRONG = "export const applyDiscount = (n) => n;\n"
RIGHT = "export const applyDiscount = (n) => n * 0.9;\n"
HALF = "export const applyDiscount = (n) => (n === 100 ? 90 : n);\n"
RUNNER = Path(__file__).parents[1] / "js_runner.mjs"
PLAN = plan_text(
    "  Scenario: S1 — applies discount\n    Then the total is 90\n", [FIRST, SECOND], [MODULE]
)
DISCOUNT = (
    'import { applyDiscount } from "../src/discount.js";\n'
    "\n"
    'test("S1 — applies discount", () => {\n'
    "  expect(applyDiscount(100)).toBe(90);\n"
    "});\n"
)
ROUNDING = (
    'import { applyDiscount } from "../src/discount.js";\n'
    "\n"
    'test("S1 — discounts fifty", () => {\n'
    "  expect(applyDiscount(50)).toBe(45);\n"
    "});\n"
)
LOCKED = "scenario-tests-locked"


def locked_in_two_commits(repo: Repo) -> None:
    """A story whose scenario S1 has one test locked in a first test-only commit and another
    test, in another file, locked in a second test-only commit."""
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
    repo.write(FIRST, DISCOUNT)
    repo.commit("Add the first scenario test")
    repo.write(SECOND, ROUNDING)
    repo.commit("Add the second scenario test")


def scenarios(run_cli: RunCli, repo: Repo) -> Result:
    return only(run_cli, repo, "scenarios", "--json")


def test_s5_a_scenario_test_locked_in_a_second_test_only_commit_must_pass(
    js_repo: Repo, run_cli: RunCli
) -> None:
    locked_in_two_commits(js_repo)
    js_repo.write(MODULE, HALF)
    js_repo.commit("Apply the discount to a hundred")

    locked = only(run_cli, js_repo, LOCKED, "--json")
    result = scenarios(run_cli, js_repo)

    assert locked.code == 0
    assert result.code == 1
    assert (
        'S1 must pass now, but "S1 — discounts fifty" fails [unlock-test:S1]'
        in checks(result)["scenarios"]["detail"]
    )
    assert trees(js_repo) == []


def test_s6_a_scenario_with_tests_locked_in_two_commits_passes_when_both_pass(
    js_repo: Repo, run_cli: RunCli
) -> None:
    locked_in_two_commits(js_repo)
    js_repo.write(MODULE, RIGHT)
    js_repo.commit("Apply the discount")

    result = scenarios(run_cli, js_repo)

    assert result.code == 0
    assert checks(result)["scenarios"]["detail"] == (
        "1 scenarios: 1 fail on the base and pass now, 0 pass on both"
    )
    assert trees(js_repo) == []


def test_s7_weakening_the_second_locked_test_later_does_not_weaken_the_proof(
    js_repo: Repo, run_cli: RunCli
) -> None:
    locked_in_two_commits(js_repo)
    js_repo.write(MODULE, HALF)
    js_repo.write(SECOND, ROUNDING.replace("toBe(45)", "toBeDefined()"))
    js_repo.commit("Apply the discount to a hundred and loosen the second test")

    result = scenarios(run_cli, js_repo)

    assert result.code == 1
    assert '"S1 — discounts fifty"' in checks(result)["scenarios"]["detail"]
    assert trees(js_repo) == []
