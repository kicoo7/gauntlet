"""A lock record of an earlier story on the same branch name, squashed onto the default branch,
is stale only when the base is where HEAD left the default branch of `origin`."""

import json

from gauntlet.gate.protocol import locks
from tests.conftest import Repo, RunCli
from tests.stories import BRANCH, plan_text, write_plan
from tests.unit.test_locks import S1_TEST, TEST, branch, commit, lock, locked, orphaned

TAX_TEST = "tests/tax.test.ts"
TAX_PLAN = plan_text(
    "  Scenario: S1 — applies tax\n    Then tax is added\n", [TAX_TEST], ["src/tax.ts"]
)
TAX_S1 = 'test("S1 — applies tax", () => { expect(1).toBe(1); });\n'


def saved_commits(repo: Repo) -> list[str]:
    saved = json.loads(locks.locks_file(repo.root).read_text(encoding="utf-8"))
    return [entry["commit"] for entry in saved[BRANCH]]


def squashed_then_reused(repo: Repo, run_cli: RunCli) -> str:
    """Story 1 locks its scenario test, is squashed onto main and origin/main, and a new story
    on the same branch name commits its own scenario test alone, with story 1's lock record
    still saved. Returns story 1's lock commit."""
    branch(repo)
    first = commit(repo, "Add story 1 test", **{TEST: S1_TEST})
    assert lock(run_cli, repo).code == 0
    commit(repo, "Implement story 1", **{"src/discount.ts": "export const discount = 1;\n"})
    repo.git("switch", "main")
    repo.git("merge", "--squash", BRANCH)
    repo.commit("Squash story 1")
    repo.git("push", "origin", "main")
    repo.git("branch", "-D", BRANCH)
    repo.git("switch", "-c", BRANCH, "main")
    write_plan(repo, TAX_PLAN)
    commit(repo, "Add story 2 test", **{TAX_TEST: TAX_S1})
    assert saved_commits(repo) == [first]
    return first


def test_a_record_squashed_onto_the_default_base_is_dropped_without_lock_tests(
    js_repo: Repo, run_cli: RunCli
) -> None:
    first = squashed_then_reused(js_repo, run_cli)

    result = locked(run_cli, js_repo)

    assert result.code == 0, result.out
    assert first[:12] not in result.out


def test_a_record_squashed_onto_the_default_branch_stays_for_another_base(
    js_repo: Repo, run_cli: RunCli
) -> None:
    first = squashed_then_reused(js_repo, run_cli)

    result = locked(run_cli, js_repo, "--base", "HEAD")

    assert result.code == 1
    assert orphaned(first) in result.out
