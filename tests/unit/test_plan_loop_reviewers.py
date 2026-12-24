import hashlib
import json
from dataclasses import replace
from pathlib import Path

import pytest

from gauntlet.agents.shared import plan_loop, records
from gauntlet.agents.shared.records import Event, Install
from gauntlet.memory.episodes import Handoff
from tests.conftest import Repo
from tests.hook_calls import own_home
from tests.stories import BRANCH, publish

COMMAND = "/opt/bin/gauntlet-next guard"
HOOKS = {"PreToolUse": [{"matcher": "Bash", "hooks": [{"type": "command", "command": COMMAND}]}]}
H1, H2 = "1" * 64, "2" * 64
PLANNER, REVIEWER = "gauntlet-planner", "gauntlet-plan-reviewer"
LONG_ID = "agent-0123456789abcdef0123456789abcdef"


@pytest.fixture(autouse=True)
def home(monkeypatch: pytest.MonkeyPatch, tmp_path_factory: pytest.TempPathFactory) -> Path:
    return own_home(monkeypatch, tmp_path_factory)


def _handoff(
    session: str, verdict: str = "approved", plan_hash: str | None = H1, role: str = "plan-reviewer"
) -> Handoff:
    return Handoff(1.0, BRANCH, 1, role, verdict, session, "", "a" * 40, plan_hash, None)


def _stop(
    agent_id: str | None, at: float, agent_type: str | None = REVIEWER, plan_hash: str = H1
) -> Event:
    return Event(at, "stop", "main", agent_id, agent_type, BRANCH, "a" * 40, plan_hash)


def _said(
    agent_id: str | None,
    at: float,
    verdict: str = "approved",
    plan_hash: str | None = H1,
    role: str = "plan-reviewer",
) -> Event:
    said = Event(at, "receipt", "main", agent_id, REVIEWER, BRANCH, "a" * 40, plan_hash)
    return replace(said, role=role, verdict=verdict)


def _installed(folder: Path) -> tuple[Install, Path, Path]:
    settings, agent = folder / "settings.json", folder / "gauntlet-coder.md"
    settings.write_text(json.dumps({"hooks": HOOKS}), encoding="utf-8")
    agent.write_text("# coder\n", encoding="utf-8")
    files = {str(agent): hashlib.sha256(agent.read_bytes()).hexdigest()}
    digest = records.hooks_digest(settings, COMMAND)
    assert digest
    return Install(1.0, COMMAND, str(settings), files, digest), settings, agent


def test_receipts_mode_is_hooks_once_installed_else_the_committed_config(
    js_repo: Repo, tmp_path: Path
) -> None:
    assert plan_loop.receipts_mode(js_repo.root) == "agent"
    publish(js_repo, {".gauntlet.json": json.dumps({"protocol": {"receipts": "hooks"}}) + "\n"})
    assert plan_loop.receipts_mode(js_repo.root) == "hooks"
    publish(js_repo, {".gauntlet.json": json.dumps({"protocol": {"receipts": "agent"}}) + "\n"})
    assert plan_loop.receipts_mode(js_repo.root) == "agent"

    records.write_install(js_repo.root, _installed(tmp_path)[0])
    assert plan_loop.receipts_mode(js_repo.root) == "hooks"


def test_install_problem_names_what_keeps_the_hooks_from_vouching(tmp_path: Path) -> None:
    install, settings, agent = _installed(tmp_path)
    assert plan_loop.install_problem(install, [settings]) is None
    assert (
        plan_loop.install_problem(None, [settings])
        == "run gauntlet-next install-agents in this clone"
    )

    off = tmp_path / "off.json"
    off.write_text(json.dumps({"disableAllHooks": True}), encoding="utf-8")
    assert plan_loop.install_problem(install, [settings, off]) == f"hooks are disabled in {off}"

    changed = f"installed agent file changed: {agent}"
    agent.write_text("# another coder\n", encoding="utf-8")
    assert plan_loop.install_problem(install, [settings]) == changed
    agent.unlink()
    assert plan_loop.install_problem(install, [settings]) == changed

    settings.write_text("{}", encoding="utf-8")
    expected = f"installed hooks changed in {settings}"
    assert plan_loop.install_problem(install, [settings]) == expected


def test_agent_reviewers_are_distinct_approving_sessions_that_never_planned() -> None:
    assert plan_loop.REVIEWERS == 2
    handoffs = [
        _handoff("plan-1", "done", H2, role="planner"),
        _handoff("rev-2"),
        _handoff("rev-1"),
        _handoff("rev-2"),
        _handoff("plan-1"),
        _handoff("rev-3", "changes"),
        _handoff("rev-4", plan_hash=H2),
        _handoff("rev-5", plan_hash=None),
        _handoff("code-1", role="code-reviewer"),
    ]

    assert plan_loop.agent_reviewers(handoffs, H1) == ["rev-2", "rev-1"]
    assert plan_loop.agent_reviewers([], H1) == []


def test_host_reviewers_are_whole_ids_that_approved_and_stopped_after_the_planner() -> None:
    events = [
        _stop("p1", 10.0, PLANNER),
        _stop("p1", 90.0, PLANNER),
        _said("r2", 10.0),
        _stop("r2", 10.0),
        _said(LONG_ID, 20.0),
        _said(LONG_ID, 21.0),
        _stop(LONG_ID, 22.0),
    ]

    assert plan_loop.host_reviewers(events, H1) == ["r2", LONG_ID]
    assert plan_loop.host_reviewers(events, H2) == []


def test_host_reviewers_need_a_planner_stop_on_the_hash() -> None:
    review = [_said("r1", 20.0), _stop("r1", 21.0)]

    assert plan_loop.host_reviewers(review, H1) == []
    assert plan_loop.host_reviewers([_stop("p1", 10.0, PLANNER, H2), *review], H1) == []
    assert plan_loop.host_reviewers([_stop("p1", 10.0, PLANNER), *review], H1) == ["r1"]


@pytest.mark.parametrize(
    "review",
    [
        [_said("r1", 20.0)],
        [_stop("r1", 21.0)],
        [_said("r1", 20.0), _stop("r1", 21.0, plan_hash=H2)],
        [_said("r1", 20.0, plan_hash=H2), _stop("r1", 21.0)],
        [_said("r1", 20.0, plan_hash=None), _stop("r1", 21.0)],
        [_said("r1", 5.0), _stop("r1", 21.0)],
        [_said("r1", 5.0), _stop("r1", 6.0)],
        [_said("r1", 20.0, "changes"), _stop("r1", 21.0)],
        [_said("r1", 20.0, role="code-reviewer"), _stop("r1", 21.0)],
        [_said("r1", 20.0), _stop("r1", 21.0), _stop("r1", 5.0, "gauntlet-coder")],
        [_said("r1", 20.0), _stop("r1", 21.0, "gauntlet-coder")],
        [_said(None, 20.0), _stop(None, 21.0)],
    ],
)
def test_host_reviewers_refuse_an_incomplete_or_mixed_review(review: list[Event]) -> None:
    assert plan_loop.host_reviewers([_stop("p1", 10.0, PLANNER), *review], H1) == []


def test_host_reviewers_ignore_events_that_name_no_agent_type() -> None:
    events = [
        _stop("p1", 10.0, PLANNER),
        _said("r1", 20.0),
        _stop("r1", 21.0),
        _stop("r1", 22.0, None),
    ]

    assert plan_loop.host_reviewers(events, H1) == ["r1"]


def test_changes_on_names_each_session_and_agent_once_and_no_approval_withdraws_it() -> None:
    handoffs = [
        _handoff("rev-1", "changes"),
        _handoff("rev-1", "changes"),
        _handoff("rev-1"),
        _handoff("rev-2", "changes", H2),
        _handoff("rev-3"),
        _handoff("both", "changes"),
    ]
    events = [
        _said("both", 20.0, "changes"),
        _said(LONG_ID, 21.0, "changes"),
        _said(LONG_ID, 22.0),
        _said("r2", 23.0, "changes", H2),
        _said(None, 24.0, "changes"),
    ]

    assert plan_loop.changes_on(handoffs, events, H1) == ["rev-1", "both", LONG_ID]
    assert plan_loop.changes_on(handoffs, events, H2) == ["rev-2", "r2"]
    assert plan_loop.changes_on([], [], H1) == []


def test_changes_on_ignores_a_code_reviewer_that_asked_for_changes_on_the_plan_hash() -> None:
    handoffs = [_handoff("code-1", "changes", role="code-reviewer")]
    events = [_said("c1", 20.0, "changes", role="code-reviewer")]

    assert plan_loop.changes_on(handoffs, events, H1) == []
