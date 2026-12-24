import pytest

from gauntlet.gate.protocol.plan import PLAN_FILE, parse
from gauntlet.memory import episodes
from tests.conftest import Repo, Result, RunCli
from tests.stories import BRANCH, plan_text, write_plan

SCENARIO = "  Scenario: S1 — adds discount\n    Given a cart\n    When total runs\n    Then 2\n"
OTHER_HASH = "d" * 64


def _planned(repo: Repo) -> str:
    repo.story_branch(BRANCH)
    text = plan_text(SCENARIO, ["src/cart.test.ts"], ["src/cart.ts"])
    write_plan(repo, text)
    return parse(text).content_hash


def _record(run_cli: RunCli, repo: Repo, *options: str) -> Result:
    said = ("--role", "plan-reviewer", "--verdict", "approved", "--session", "r1")
    return run_cli("receipt", "record", *said, "--summary", "ok", *options, cwd=repo.root)


def _hashes(repo: Repo) -> list[str | None]:
    return [handoff.plan_hash for handoff in episodes.handoffs(repo.root, BRANCH)]


def test_the_receipt_is_bound_to_the_plan_as_it_is_now(js_repo: Repo, run_cli: RunCli) -> None:
    digest = _planned(js_repo)

    assert _record(run_cli, js_repo).code == 0
    assert _record(run_cli, js_repo, "--plan-hash", digest).code == 0

    assert _hashes(js_repo) == [digest, digest]


@pytest.mark.parametrize("given", [OTHER_HASH, ""])
def test_another_hash_is_refused_and_nothing_is_recorded(
    js_repo: Repo, run_cli: RunCli, given: str
) -> None:
    digest = _planned(js_repo)

    refused = _record(run_cli, js_repo, "--plan-hash", given)

    assert (refused.code, refused.out) == (2, "")
    assert f"--plan-hash {given} is not the hash of {PLAN_FILE}" in refused.err
    assert "the plan changed since it was read" in refused.err
    assert digest not in refused.err
    assert refused.next_lines == [
        "next: read the plan again, then record a verdict on the plan as it is now"
    ]
    assert _hashes(js_repo) == []


def test_without_a_plan_only_a_receipt_that_names_no_hash_is_recorded(
    js_repo: Repo, run_cli: RunCli
) -> None:
    js_repo.story_branch(BRANCH)

    refused = _record(run_cli, js_repo, "--plan-hash", OTHER_HASH)
    assert refused.code == 2
    assert "the plan changed since it was read" in refused.err
    assert _hashes(js_repo) == []

    assert _record(run_cli, js_repo).code == 0
    assert _hashes(js_repo) == [None]


def test_the_record_options_cannot_be_shortened(js_repo: Repo, run_cli: RunCli) -> None:
    digest = _planned(js_repo)

    assert _record(run_cli, js_repo, "--plan", digest).code == 2
    assert _hashes(js_repo) == []
