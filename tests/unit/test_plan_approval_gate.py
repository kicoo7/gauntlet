import hashlib
import json
from collections.abc import Callable
from pathlib import Path

import pytest

from gauntlet.agents.shared import contracts, records
from gauntlet.agents.shared.records import Event, Install
from gauntlet.core import approvals
from gauntlet.core.approvals import APPROVALS_FILE
from gauntlet.core.config import Memory
from gauntlet.gate.protocol import plan_sections
from gauntlet.gate.protocol.plan import parse
from gauntlet.memory import episodes
from gauntlet.memory.episodes import Handoff
from tests.conftest import Repo, Result, RunCli
from tests.hook_calls import own_home
from tests.stories import BRANCH, approve, only, plan_text, publish, write_plan

COMMAND = "/opt/bin/gauntlet-next guard"
HOOKS = {"PreToolUse": [{"matcher": "Bash", "hooks": [{"type": "command", "command": COMMAND}]}]}
PLAN_STATUS = "gauntlet-next receipt plan-status"
SCENARIO = "  Scenario: S1 — adds discount\n    Given a cart\n    When total runs\n    Then 2\n"
HEADING = "## 2. Gherkin Scenarios"
BOUNDARIES = "## External Boundaries & Spike Check"
LEDGER = (
    "\n## Plan Review Ledger\n"
    "| ID | Reviewer | Issue | Status | Resolution |\n|---|---|---|---|---|\n"
)
PROBE = "| Trigger | Boundary | Spike |\n|---|---|---|\n| 1 | The hook answer | `probe-hook` |"
AGENTS = ("a1b2c3d4e5f60718", "b2c3d4e5f6071829", "c3d4e5f60718293a")


@pytest.fixture(autouse=True)
def home(monkeypatch: pytest.MonkeyPatch, tmp_path_factory: pytest.TempPathFactory) -> Path:
    return own_home(monkeypatch, tmp_path_factory)


def _loop_text(boundary: str = plan_sections.NONE, total: int = 2) -> str:
    scenario = SCENARIO.replace("Then 2", f"Then {total}")
    text = plan_text(scenario, ["src/cart.test.ts"], ["src/cart.ts"])
    return text.replace(HEADING, f"{BOUNDARIES}\n{boundary}\n\n{HEADING}", 1) + LEDGER


def _receipt(repo: Repo, role: str, verdict: str, session: str, plan_hash: str) -> None:
    """A receipt of the current approval cycle, as `receipt record` stamps it."""
    cycle = approvals.load(repo.root, BRANCH).plan_hash
    said = (role, verdict, session, "", repo.head(), plan_hash, cycle)
    episodes.add_handoff(repo.root, Handoff(1.0, BRANCH, 1, *said), Memory())


def _planned(repo: Repo, text: str, *reviewers: str) -> str:
    """Write the plan with a planner `done` and an `approved` of each session on its hash."""
    write_plan(repo, text)
    plan_hash = parse(text).content_hash
    _receipt(repo, "planner", "done", "plan-1", plan_hash)
    for session in reviewers:
        _receipt(repo, "plan-reviewer", "approved", session, plan_hash)
    return plan_hash


def _approved(repo: Repo, *reviewers: str) -> str:
    """A story whose approved plan these sessions reviewed."""
    repo.story_branch(BRANCH)
    approve(repo, planHash=parse(_loop_text()).content_hash)
    return _planned(repo, _loop_text(), *reviewers)


def _install(repo: Repo) -> None:
    settings = repo.write(".claude/settings.local.json", json.dumps({"hooks": HOOKS}))
    agent = repo.write(".claude/agents/gauntlet-coder.md", "# coder\n")
    digest = records.hooks_digest(settings, COMMAND)
    assert digest
    files = {str(agent): hashlib.sha256(agent.read_bytes()).hexdigest()}
    records.write_install(repo.root, Install(1.0, COMMAND, str(settings), files, digest))


def _host_planner(repo: Repo, plan_hash: str) -> None:
    planner = ("agent-planner", "gauntlet-planner", BRANCH, repo.head(), plan_hash)
    records.append(repo.root, Event(10.0, "stop", "main", *planner))


def _host_receipt(repo: Repo, agent_id: str, verdict: str, plan_hash: str) -> None:
    who = (agent_id, "gauntlet-plan-reviewer", BRANCH, repo.head(), plan_hash)
    said = Event(20.0, "receipt", "main", *who, role="plan-reviewer", verdict=verdict)
    records.append(repo.root, said)


def _host_stop(repo: Repo, agent_id: str, plan_hash: str) -> None:
    who = (agent_id, "gauntlet-plan-reviewer", BRANCH, repo.head(), plan_hash)
    records.append(repo.root, Event(21.0, "stop", "main", *who))


def _host_review(repo: Repo, agent_id: str, verdict: str, plan_hash: str) -> None:
    _host_receipt(repo, agent_id, verdict, plan_hash)
    _host_stop(repo, agent_id, plan_hash)


def _approve(run_cli: RunCli, repo: Repo, item: str) -> Result:
    return run_cli("approve", item, cwd=repo.root)


def _role_line(run_cli: RunCli, repo: Repo, status: str) -> str:
    """The one line of the role-receipts check, once its status and exit code are checked."""
    result = only(run_cli, repo, "role-receipts")
    line = next(ln for ln in result.out.splitlines() if " role-receipts: " in ln)
    assert line.startswith(f"{status} "), line
    assert result.code == (0 if status == "PASS" else 1)
    return line


def test_s525_approve_plan_records_the_approval_and_prints_the_proof(
    js_repo: Repo, run_cli: RunCli
) -> None:
    js_repo.story_branch(BRANCH)
    plan_hash = _planned(js_repo, _loop_text(), "review-session-one", "review-session-two")

    result = _approve(run_cli, js_repo, "plan")

    assert result.code == 0
    assert approvals.load(js_repo.root, BRANCH).plan_hash == plan_hash
    assert result.out == (
        f"approved the plan of '{BRANCH}' at {js_repo.head()[:12]}, its scenarios and tasks "
        f"hashed as {plan_hash[:12]}, 0 local files recorded\n"
        "Plan Loop Proof Summary\n"
        f"  planHash: {plan_hash}\n"
        "  rounds: 1/10\n"
        "  spike: none\n"
        "  reviewer #1: review-session-one (agent)\n"
        "  reviewer #2: review-session-two (agent)\n"
        "  ledger: 0 addressed, 0 closed, 0 open\n"
    )


def _no_ledger(repo: Repo) -> None:
    _planned(repo, _loop_text().removesuffix(LEDGER), "r1", "r2")


def _no_boundaries(repo: Repo) -> None:
    section = f"{BOUNDARIES}\n{plan_sections.NONE}\n\n"
    _planned(repo, _loop_text().replace(section, "", 1), "r1", "r2")


def _one_reviewer(repo: Repo) -> None:
    _planned(repo, _loop_text(), "r1")


def _earlier_hash(repo: Repo) -> None:
    _planned(repo, _loop_text(total=3), "r1", "r2")
    write_plan(repo, _loop_text())


def _unanswered_round(repo: Repo) -> None:
    _receipt(repo, "plan-reviewer", "changes", "r0", parse(_loop_text(total=3)).content_hash)
    _planned(repo, _loop_text(), "r1", "r2")


def _changes_on_the_hash(repo: Repo) -> None:
    plan_hash = _planned(repo, _loop_text(), "r1", "r2")
    _receipt(repo, "plan-reviewer", "changes", "third-session", plan_hash)


def _no_spike(repo: Repo) -> None:
    _planned(repo, _loop_text(PROBE), "r1", "r2")


def _too_many_rounds(repo: Repo) -> None:
    for total in (4, 3, 2):
        _planned(repo, _loop_text(total=total), "r1", "r2")


@pytest.mark.parametrize(
    ("seed", "facts"),
    [
        (_no_ledger, ["Plan Review Ledger section is missing"]),
        (_no_boundaries, ["External Boundaries & Spike Check section is missing"]),
        (_one_reviewer, ["1 of 2 plan-reviewer approvals"]),
        (_earlier_hash, ["no planner 'done' receipt", "0 of 2 plan-reviewer approvals"]),
        (_unanswered_round, ["round 1 asked for changes"]),
        (_changes_on_the_hash, ["third-session recorded changes on this plan hash"]),
        (_no_spike, ["[no-spike:probe-hook]"]),
        (_too_many_rounds, ["3 plan review rounds", "not 1 to 2"]),
    ],
)
def test_s526_approve_plan_refuses_an_unproven_loop_and_records_nothing(
    js_repo: Repo, run_cli: RunCli, seed: Callable[[Repo], None], facts: list[str]
) -> None:
    publish(js_repo, {".gauntlet.json": json.dumps({"memory": {"maxPlanRounds": 2}}) + "\n"})
    js_repo.story_branch(BRANCH)
    approve(js_repo, items=["part-size"])
    seed(js_repo)
    before = (js_repo.root / APPROVALS_FILE).read_bytes()

    result = _approve(run_cli, js_repo, "plan")

    assert result.code != 0
    assert f"the plan loop of '{BRANCH}' is not proven" in result.err
    for fact in facts:
        assert fact in result.err
    assert PLAN_STATUS in result.err
    assert "approved the plan" not in result.out
    assert (js_repo.root / APPROVALS_FILE).read_bytes() == before


def test_s527_the_user_waives_one_spike_with_approve_no_spike(
    js_repo: Repo, run_cli: RunCli
) -> None:
    js_repo.story_branch(BRANCH)
    plan_hash = _planned(js_repo, _loop_text(PROBE), "r1", "r2")

    waived = _approve(run_cli, js_repo, "no-spike:probe-hook")
    result = _approve(run_cli, js_repo, "plan")

    assert (waived.code, result.code) == (0, 0)
    assert "  spike: override (probe-hook)" in result.out.splitlines()
    given = approvals.load(js_repo.root, BRANCH)
    assert (given.plan_hash, given.items) == (plan_hash, {"no-spike:probe-hook"})


def test_s528_role_receipts_fails_with_one_plan_reviewer_in_agent_mode(
    js_repo: Repo, run_cli: RunCli
) -> None:
    _approved(js_repo, "r1")

    line = _role_line(run_cli, js_repo, "FAIL")

    assert "1 of 2 plan-reviewer approvals" in line
    assert f"({contracts.AGENT_NOTE})" in line
    assert PLAN_STATUS in line


def test_s529_role_receipts_passes_with_two_distinct_plan_reviewers_in_agent_mode(
    js_repo: Repo, run_cli: RunCli
) -> None:
    _approved(js_repo, "r1", "r2")

    assert contracts.AGENT_NOTE in _role_line(run_cli, js_repo, "PASS")


def test_s530_role_receipts_in_hooks_mode_needs_two_host_verified_plan_reviewers(
    js_repo: Repo, run_cli: RunCli
) -> None:
    plan_hash = _approved(js_repo)
    first, foreign, second = AGENTS
    _install(js_repo)
    _host_planner(js_repo, plan_hash)

    _host_review(js_repo, first, "approved", plan_hash)
    alone = _role_line(run_cli, js_repo, "FAIL")
    _host_receipt(js_repo, foreign, "approved", "f" * 64)
    _host_stop(js_repo, foreign, plan_hash)
    other_plan = _role_line(run_cli, js_repo, "FAIL")
    _host_review(js_repo, second, "approved", plan_hash)
    both = _role_line(run_cli, js_repo, "PASS")

    for line in (alone, other_plan):
        assert "1 of 2" in line
        assert PLAN_STATUS in line
    assert f"gauntlet-plan-reviewer {first[:8]} and {second[:8]}," in both
    assert foreign[:8] not in both


@pytest.mark.parametrize("mode", ["agent", "hooks"])
def test_s539_role_receipts_fails_on_a_changes_receipt_on_the_approved_hash(
    js_repo: Repo, run_cli: RunCli, mode: str
) -> None:
    plan_hash = _approved(js_repo, "r1", "r2")
    first, second, third = AGENTS
    if mode == "hooks":
        _install(js_repo)
        _host_planner(js_repo, plan_hash)
        for agent_id in (first, second):
            _host_review(js_repo, agent_id, "approved", plan_hash)
        _role_line(run_cli, js_repo, "PASS")
        _host_review(js_repo, third, "changes", plan_hash)
    else:
        _role_line(run_cli, js_repo, "PASS")
        _receipt(js_repo, "plan-reviewer", "changes", third, plan_hash)

    line = _role_line(run_cli, js_repo, "FAIL")

    assert f"{third} recorded changes on the approved plan hash" in line
