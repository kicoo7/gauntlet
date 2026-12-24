import io
import sys
from argparse import Namespace
from pathlib import Path

import pytest

from gauntlet.gate.protocol import plan_sections
from gauntlet.gate.protocol.plan import PLAN_FILE, parse
from gauntlet.memory import commands, episodes
from tests.conftest import Repo, Result, RunCli
from tests.hook_calls import own_home
from tests.stories import BRANCH, plan_text, write_plan

SCENARIO = "  Scenario: S1 — adds discount\n    Given a cart\n    When total runs\n    Then 2\n"
HEADING = "## 2. Gherkin Scenarios"
BOUNDARIES = f"## External Boundaries & Spike Check\n{plan_sections.NONE}\n\n"
TABLE = "| ID | Reviewer | Issue | Status | Resolution |\n|---|---|---|---|---|\n"
LEDGER = f"\n## Plan Review Ledger\n{TABLE}"
CONFIRM = (
    "ask the user to confirm the plan and to run gauntlet-next approve plan in their own terminal"
)


@pytest.fixture(autouse=True)
def home(monkeypatch: pytest.MonkeyPatch, tmp_path_factory: pytest.TempPathFactory) -> Path:
    return own_home(monkeypatch, tmp_path_factory)


def _planned(repo: Repo) -> str:
    repo.story_branch(BRANCH)
    text = plan_text(SCENARIO, ["src/cart.test.ts"], ["src/cart.ts"])
    text = text.replace(HEADING, f"{BOUNDARIES}{HEADING}", 1) + LEDGER
    write_plan(repo, text)
    return parse(text).content_hash


def _record(run_cli: RunCli, repo: Repo, role: str, verdict: str, session: str) -> Result:
    said = ("--role", role, "--verdict", verdict, "--session", session, "--summary", "ok")
    done = run_cli("receipt", "record", *said, cwd=repo.root)
    assert done.code == 0, done.err
    return done


def test_each_receipt_names_the_next_step_of_the_loop(js_repo: Repo, run_cli: RunCli) -> None:
    _planned(js_repo)

    planned = _record(run_cli, js_repo, "planner", "done", "p1")
    approved = _record(run_cli, js_repo, "plan-reviewer", "approved", "r1")

    assert planned.next_lines == [
        "next: start two fresh gauntlet-plan-reviewer subagents, each with its own session"
    ]
    assert approved.next_lines == [
        f"next: run gauntlet-next receipt plan-status; when it passes, {CONFIRM}"
    ]


def test_a_proven_loop_passes_and_sends_the_plan_to_the_user(
    js_repo: Repo, run_cli: RunCli
) -> None:
    digest = _planned(js_repo)
    _record(run_cli, js_repo, "planner", "done", "p1")
    for session in ("r1", "r2"):
        _record(run_cli, js_repo, "plan-reviewer", "approved", session)

    result = run_cli("receipt", "plan-status", cwd=js_repo.root)

    assert result.code == 0
    assert result.out.splitlines()[:3] == [
        "PASS plan-loop",
        "Plan Loop Proof Summary",
        f"  planHash: {digest}",
    ]
    assert result.next_lines == [f"next: {CONFIRM}"]


def test_an_unproven_loop_fails_with_every_problem_and_the_proof(
    js_repo: Repo, run_cli: RunCli
) -> None:
    digest = _planned(js_repo)

    result = run_cli("receipt", "plan-status", cwd=js_repo.root)

    assert result.code == 1
    assert result.out == (
        "FAIL plan-loop: no planner 'done' receipt on this plan hash; "
        "0 plan review rounds recorded for this approval, not 1 to 10; "
        "0 of 2 plan-reviewer approvals on this plan hash\n"
        "Plan Loop Proof Summary\n"
        f"  planHash: {digest}\n"
        "  rounds: 0/10\n"
        "  spike: none\n"
        "  reviewer #1: -\n"
        "  reviewer #2: -\n"
        "  ledger: 0 addressed, 0 closed, 0 open\n"
    )
    assert result.next_lines == [
        "next: finish the loop, then run gauntlet-next receipt plan-status"
    ]
    assert episodes.read_all(js_repo.root) == []


def test_without_a_plan_there_is_no_loop_to_prove(js_repo: Repo, run_cli: RunCli) -> None:
    js_repo.story_branch(BRANCH)

    result = run_cli("receipt", "plan-status", cwd=js_repo.root)

    assert (result.code, result.out) == (2, "")
    assert f"no {PLAN_FILE}, so there is no plan loop to prove" in result.err


def test_plan_status_takes_no_option(js_repo: Repo, run_cli: RunCli) -> None:
    _planned(js_repo)

    assert run_cli("receipt", "plan-status", "--part", "1", cwd=js_repo.root).code == 2


def test_the_proof_reaches_a_pipe_before_the_command_returns(
    js_repo: Repo, monkeypatch: pytest.MonkeyPatch
) -> None:
    digest = _planned(js_repo)
    monkeypatch.chdir(js_repo.root)
    pipe = io.BytesIO()
    buffered = io.TextIOWrapper(pipe, encoding="utf-8")
    monkeypatch.setattr(sys, "stdout", buffered)

    code, _ = commands.run_receipt(Namespace(action="plan-status"))

    received = pipe.getvalue().decode("utf-8")
    assert code == 1
    assert received.startswith("FAIL plan-loop: ")
    assert f"  planHash: {digest}\n" in received
    assert received.endswith("  ledger: 0 addressed, 0 closed, 0 open\n")


def test_receipt_without_an_action_is_a_usage_error(js_repo: Repo, run_cli: RunCli) -> None:
    refused = run_cli("receipt", cwd=js_repo.root)

    assert (refused.code, refused.out) == (2, "")
    assert "the following arguments are required: action" in refused.err
