"""A scenario whose tests were locked in two commits of the same file is proven at both lock
points, and what both points find is reported once."""

import json
import shlex
from pathlib import Path

from tests.conftest import Repo, Result, RunCli
from tests.stories import BRANCH, checks, only, plan_text, publish, write_plan

TEST = "tests/discount.test.js"
MODULE = "src/discount.js"
WRONG = "export const applyDiscount = (n) => n;\n"
RIGHT = "export const applyDiscount = (n) => n * 0.9;\n"
RUNNER = Path(__file__).parents[1] / "js_runner.mjs"
ONE = (
    'import { applyDiscount } from "../src/{module}";\n'
    "\n"
    'test("S1 — applies discount", () => {\n'
    "  expect(applyDiscount(100)).toBe(90);\n"
    "});\n"
)
TWO = 'test("S1 — discounts fifty", () => {\n  expect(applyDiscount(50)).toBe(45);\n});\n'


def locked_twice_in_one_file(repo: Repo, module: str) -> None:
    """A story whose scenario S1 has one test locked in a first commit and a second test, in
    the same file importing `module`, locked in a second commit."""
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
    write_plan(repo, plan_text("  Scenario: S1 — applies discount\n", [TEST], [f"src/{module}"]))
    first = ONE.replace("{module}", module)
    repo.write(TEST, first)
    repo.commit("Add the first scenario test")
    repo.write(TEST, f"{first}\n{TWO}")
    repo.commit("Add the second scenario test")


def scenarios(run_cli: RunCli, repo: Repo) -> Result:
    return only(run_cli, repo, "scenarios", "--json")


def test_a_reason_both_lock_points_find_is_reported_once(js_repo: Repo, run_cli: RunCli) -> None:
    locked_twice_in_one_file(js_repo, "discount.js")
    js_repo.write("docs/notes.md", "The discount comes later.\n")
    js_repo.commit("Note the discount")

    result = scenarios(run_cli, js_repo)

    assert result.code == 1
    assert checks(result)["scenarios"]["detail"] == (
        'S1 must pass now, but "S1 — applies discount" fails [unlock-test:S1]'
    )


def test_an_unloaded_note_both_lock_points_find_is_reported_once(
    js_repo: Repo, run_cli: RunCli
) -> None:
    locked_twice_in_one_file(js_repo, "pricing.js")
    js_repo.write("src/pricing.js", RIGHT)
    js_repo.commit("Add the pricing")

    result = scenarios(run_cli, js_repo)

    detail = checks(result)["scenarios"]["detail"]
    assert result.code == 0
    assert detail.startswith("1 scenarios: 1 fail on the base and pass now, 0 pass on both (S1: ")
    assert detail.count("the test file does not load on the base") == 1
