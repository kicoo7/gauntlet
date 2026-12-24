import hashlib
import importlib
import json
from pathlib import Path
from typing import Any

import pytest

from gauntlet.agents.shared import records
from gauntlet.agents.shared.records import Event, Install
from gauntlet.core import config, spike
from gauntlet.core.approvals import APPROVALS_FILE
from gauntlet.core.config import Memory
from gauntlet.core.errors import EXIT_ASK_USER
from gauntlet.gate.protocol import plan_sections
from gauntlet.gate.protocol.plan import Plan, parse
from gauntlet.memory import episodes
from gauntlet.memory.episodes import Handoff
from tests.conftest import Repo, Result, RunCli
from tests.hook_calls import own_home
from tests.stories import BRANCH, approve, plan_text, publish, write_plan

COMMAND = "/opt/bin/gauntlet-next guard"
HOOKS = {"PreToolUse": [{"matcher": "Bash", "hooks": [{"type": "command", "command": COMMAND}]}]}
CYCLE = "c" * 64
SCENARIO = "  Scenario: S1 — adds discount\n    Given a cart\n    When total runs\n    Then 2\n"
LEDGER_HEAD = "| ID | Reviewer | Issue | Status | Resolution |\n|---|---|---|---|---|\n"
R1_1 = "| R1-1 | reviewer-1 | Missing edge case | ADDRESSED | Added it to S1 |\n"


@pytest.fixture(autouse=True)
def home(monkeypatch: pytest.MonkeyPatch, tmp_path_factory: pytest.TempPathFactory) -> Path:
    return own_home(monkeypatch, tmp_path_factory)


def _engine() -> Any:
    return importlib.import_module("gauntlet.agents.shared.plan_loop")


def _bare_text(scenario: str = SCENARIO) -> str:
    return plan_text(scenario, ["src/cart.test.ts"], ["src/cart.ts"])


def _loop_plan(rows: str = "") -> Plan:
    heading = "## 2. Gherkin Scenarios"
    boundaries = f"## External Boundaries & Spike Check\n{plan_sections.NONE}\n\n"
    text = _bare_text().replace(heading, f"{boundaries}{heading}", 1)
    return parse(f"{text}\n## Plan Review Ledger\n{LEDGER_HEAD}{rows}")


def _receipt(repo: Repo, role: str, verdict: str, session: str, plan: Plan) -> None:
    handoff = Handoff(
        at=1.0,
        branch=BRANCH,
        part=1,
        role=role,
        verdict=verdict,
        session=session,
        summary="",
        head=repo.head(),
        plan_hash=plan.content_hash,
        approved_hash=CYCLE,
    )
    episodes.add_handoff(repo.root, handoff, Memory())


def _planned(repo: Repo, plan: Plan, *reviewers: str) -> None:
    """A planner `done` on the plan and an `approved` of each reviewer session."""
    _receipt(repo, "planner", "done", "plan-1", plan)
    for session in reviewers:
        _receipt(repo, "plan-reviewer", "approved", session, plan)


def _install(repo: Repo) -> None:
    settings = repo.write(".claude/settings.local.json", json.dumps({"hooks": HOOKS}))
    agent = repo.write(".claude/agents/gauntlet-coder.md", "# coder\n")
    digest = records.hooks_digest(settings, COMMAND)
    assert digest
    files = {str(agent): hashlib.sha256(agent.read_bytes()).hexdigest()}
    records.write_install(repo.root, Install(1.0, COMMAND, str(settings), files, digest))


def _host_planner(repo: Repo, plan: Plan, at: float) -> None:
    planner = ("agent-planner", "gauntlet-planner", BRANCH, repo.head())
    records.append(repo.root, Event(at, "stop", "main", *planner, plan.content_hash))


def _host_review(repo: Repo, plan: Plan, agent_id: str, verdict: str, at: float) -> None:
    who = (agent_id, "gauntlet-plan-reviewer", BRANCH, repo.head(), plan.content_hash)
    said = Event(at, "receipt", "main", *who, role="plan-reviewer", verdict=verdict)
    records.append(repo.root, said)
    records.append(repo.root, Event(at + 1, "stop", "main", *who))


def _record_changes(run_cli: RunCli, repo: Repo, session: str) -> Result:
    said = ("--role", "plan-reviewer", "--verdict", "changes", "--session", session)
    return run_cli("receipt", "record", *said, "--summary", "tighten S1", cwd=repo.root)


def test_s515_two_changes_receipts_on_one_plan_hash_are_one_round(
    js_repo: Repo, run_cli: RunCli
) -> None:
    publish(js_repo, {".gauntlet.json": json.dumps({"memory": {"maxPlanRounds": 2}}) + "\n"})
    js_repo.story_branch(BRANCH)
    first, second = _bare_text(), _bare_text(SCENARIO.replace("Then 2", "Then 3"))
    assert parse(first).content_hash != parse(second).content_hash

    write_plan(js_repo, first)
    for session in ("rev-1", "rev-2"):
        assert _record_changes(run_cli, js_repo, session).code == 0, session

    write_plan(js_repo, second)
    stopped = _record_changes(run_cli, js_repo, "rev-3")
    assert stopped.code == EXIT_ASK_USER
    assert "STOP: 2 plan rounds" in stopped.out.splitlines()
    assert len(episodes.handoffs(js_repo.root, BRANCH)) == 3


def test_s536_status_proves_a_complete_loop_and_writes_nothing(js_repo: Repo) -> None:
    engine = _engine()
    js_repo.story_branch(BRANCH)
    approve(js_repo, planHash=CYCLE)
    plan = _loop_plan()
    _planned(js_repo, plan, "review-session-one", "review-session-two")
    kept = (episodes.store_file(js_repo.root), js_repo.root / APPROVALS_FILE)
    before = [path.read_bytes() for path in kept]

    status = engine.status(js_repo.root, BRANCH, plan, Memory())

    assert list(status.problems) == []
    assert engine.proof(status) == (
        "Plan Loop Proof Summary\n"
        f"  planHash: {plan.content_hash}\n"
        "  rounds: 1/10\n"
        "  spike: none\n"
        "  reviewer #1: review-session-one (agent)\n"
        "  reviewer #2: review-session-two (agent)\n"
        "  ledger: 0 addressed, 0 closed, 0 open"
    )
    assert [path.read_bytes() for path in kept] == before


def test_s537_status_lists_every_unproven_fact_in_one_fixed_order(js_repo: Repo) -> None:
    engine = _engine()
    js_repo.story_branch(BRANCH)
    spike.start(js_repo.root, config.load(js_repo.root), "probe-auth")

    status = engine.status(js_repo.root, BRANCH, parse(_bare_text()), Memory())

    problems = [str(problem) for problem in status.problems]
    expected = (
        "External Boundaries & Spike Check section is missing",
        "Plan Review Ledger section is missing",
        "planner",
        "rounds",
        "0 of 2",
        "probe-auth",
    )
    assert len(problems) == len(expected), problems
    for problem, fact in zip(problems, expected, strict=True):
        assert fact in problem


@pytest.mark.parametrize("mode", ["agent", "hooks"])
def test_s538_changes_receipt_on_the_reviewed_hash_blocks_the_loop(
    js_repo: Repo, mode: str
) -> None:
    engine = _engine()
    js_repo.story_branch(BRANCH)
    plan, hooks = _loop_plan(), mode == "hooks"
    third = "agent-three" if hooks else "rev-3"
    _planned(js_repo, plan, "rev-1", "rev-2")
    if hooks:
        _install(js_repo)
        _host_planner(js_repo, plan, 10.0)
        _host_review(js_repo, plan, "agent-one", "approved", 20.0)
        _host_review(js_repo, plan, "agent-two", "approved", 30.0)
    assert engine.receipts_mode(js_repo.root) == mode
    assert list(engine.status(js_repo.root, BRANCH, plan, Memory()).problems) == []

    def review(verdict: str, at: float) -> list[str]:
        """What the loop lists once the third reviewer recorded this verdict."""
        if hooks:
            _host_review(js_repo, plan, third, verdict, at)
        else:
            _receipt(js_repo, "plan-reviewer", verdict, third, plan)
        return [str(p) for p in engine.status(js_repo.root, BRANCH, plan, Memory()).problems]

    for verdict, at in (("changes", 40.0), ("approved", 50.0)):
        problems = review(verdict, at)
        assert len(problems) == 1, (verdict, problems)
        assert third in problems[0]
        assert "edit the plan" in problems[0]

    edited = _loop_plan(R1_1)
    assert edited.content_hash != plan.content_hash
    _planned(js_repo, edited, "rev-4", "rev-5")
    if hooks:
        _host_planner(js_repo, edited, 60.0)
        _host_review(js_repo, edited, "agent-four", "approved", 70.0)
        _host_review(js_repo, edited, "agent-five", "approved", 80.0)
    assert list(engine.status(js_repo.root, BRANCH, edited, Memory()).problems) == []
