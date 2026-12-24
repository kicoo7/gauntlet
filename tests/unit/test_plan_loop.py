"""Scenarios S514 and S516-S524: hash-bound receipts, `receipt plan-status` and the context that
`memory recall --context` prints, all through the CLI."""

import hashlib
import json
from pathlib import Path

import pytest

from gauntlet.agents.shared import records
from gauntlet.agents.shared.records import Event, Install
from gauntlet.core.approvals import APPROVALS_FILE
from gauntlet.gate.protocol import plan_sections
from gauntlet.gate.protocol.plan import parse
from gauntlet.memory import episodes, repo_memory
from gauntlet.memory.repo_memory import CompactedEpisode
from tests.conftest import Repo, Result, RunCli
from tests.hook_calls import guard, own_home, payload, pre_tool
from tests.stories import BRANCH, approve, plan_text, publish, write_plan

COMMAND = "/opt/bin/gauntlet-next guard"
HOOKS = {"PreToolUse": [{"matcher": "Bash", "hooks": [{"type": "command", "command": COMMAND}]}]}
CYCLE, OTHER_HASH = "c" * 64, "d" * 64
SCENARIO = "  Scenario: S1 — adds discount\n    Given a cart\n    When total runs\n    Then 2\n"
HEADING = "## 2. Gherkin Scenarios"
LEDGER_HEAD = "| ID | Reviewer | Issue | Status | Resolution |\n|---|---|---|---|---|\n"
R1_1 = "| R1-1 | reviewer-1 | Missing edge case | ADDRESSED | Added it to S1 |\n"
NO_BOUNDARY = f"{plan_sections.NONE}\n"
PROBED = "| Trigger | Boundary | Spike |\n|---|---|---|\n| 1 | Hook schema | `probe-hook` |\n"
EMPTY_LEDGER = "0 addressed, 0 closed, 0 open"
LESSONS = (
    "# Repo Lessons\n\n"
    "## [CHURN-ALERT] Hot files\n- cart churn note\n\n"
    "## [ARCHITECTURE] Layout\n- cart layout note\n\n"
    "## [CONSTRAINT] Invariants\n- cart constraint note\n\n"
    "## [PITFALL] Traps\n- cart pitfall note\n"
)


@pytest.fixture(autouse=True)
def home(monkeypatch: pytest.MonkeyPatch, tmp_path_factory: pytest.TempPathFactory) -> Path:
    return own_home(monkeypatch, tmp_path_factory)


def _text(then: str = "Then 2", boundaries: str | None = NO_BOUNDARY, rows: str | None = "") -> str:
    """A plan with both loop sections; None leaves the section out."""
    scenario = SCENARIO.replace("Then 2", then)
    text = plan_text(scenario, ["src/cart.test.ts"], ["src/cart.ts"])
    if boundaries is not None:
        section = f"## External Boundaries & Spike Check\n{boundaries}\n"
        text = text.replace(HEADING, f"{section}{HEADING}", 1)
    return text if rows is None else f"{text}\n## Plan Review Ledger\n{LEDGER_HEAD}{rows}"


def _record(run_cli: RunCli, repo: Repo, said: str, session: str, *options: str) -> Result:
    """Record a receipt; `said` is its role and its verdict."""
    role, verdict = said.split()
    given = ("--role", role, "--verdict", verdict, "--session", session, "--summary", "ok")
    return run_cli("receipt", "record", *given, *options, cwd=repo.root)


def _review(run_cli: RunCli, repo: Repo, *sessions: str, verdict: str = "approved") -> None:
    for session in sessions:
        done = _record(run_cli, repo, f"plan-reviewer {verdict}", session)
        assert done.code == 0, done.err


def _planned(run_cli: RunCli, repo: Repo, text: str) -> str:
    """Write the plan, record the planner's `done` on it and return its hash."""
    write_plan(repo, text)
    done = _record(run_cli, repo, "planner done", "p1")
    assert done.code == 0, done.err
    return parse(text).content_hash


def _status(run_cli: RunCli, repo: Repo) -> Result:
    return run_cli("receipt", "plan-status", cwd=repo.root)


def _failure(run_cli: RunCli, repo: Repo) -> str:
    """The FAIL line of a plan-status run that must fail; the proof follows it."""
    result = _status(run_cli, repo)
    assert result.code == 1, (result.out, result.err)
    line, title = result.out.splitlines()[:2]
    assert line.startswith("FAIL plan-loop: ")
    assert title == "Plan Loop Proof Summary"
    return line


def _passed(
    digest: str,
    rounds: str = "1/10",
    spike: str = "none",
    reviewers: tuple[str, str] = ("r1 (agent)", "r2 (agent)"),
    ledger: str = EMPTY_LEDGER,
) -> str:
    """All that a plan-status run prints on a proven loop."""
    return (
        "PASS plan-loop\n"
        "Plan Loop Proof Summary\n"
        f"  planHash: {digest}\n"
        f"  rounds: {rounds}\n"
        f"  spike: {spike}\n"
        f"  reviewer #1: {reviewers[0]}\n"
        f"  reviewer #2: {reviewers[1]}\n"
        f"  ledger: {ledger}\n"
    )


def test_s514_receipt_record_refuses_a_plan_hash_that_is_not_the_plans(
    js_repo: Repo, run_cli: RunCli
) -> None:
    js_repo.story_branch(BRANCH)
    text = _text()
    write_plan(js_repo, text)
    digest = parse(text).content_hash

    refused = _record(run_cli, js_repo, "plan-reviewer approved", "r1", "--plan-hash", OTHER_HASH)
    assert refused.code != 0
    assert "the plan changed since it was read" in refused.err
    assert episodes.read_all(js_repo.root) == []

    named = _record(run_cli, js_repo, "plan-reviewer approved", "r1", "--plan-hash", digest)
    assert named.code == 0, named.err
    _review(run_cli, js_repo, "r2")
    found = episodes.handoffs(js_repo.root, BRANCH)
    assert [(h.session, h.plan_hash) for h in found] == [("r1", digest), ("r2", digest)]


def test_s516_plan_status_proves_a_complete_loop_and_writes_nothing(
    js_repo: Repo, run_cli: RunCli
) -> None:
    js_repo.story_branch(BRANCH)
    approve(js_repo, planHash=CYCLE)
    digest = _planned(run_cli, js_repo, _text())
    _review(run_cli, js_repo, "r1", "r2")
    kept = (episodes.store_file(js_repo.root), js_repo.root / APPROVALS_FILE)
    before = [path.read_bytes() for path in kept]

    result = _status(run_cli, js_repo)

    assert (result.code, result.out) == (0, _passed(digest))
    assert [path.read_bytes() for path in kept] == before


@pytest.mark.parametrize(
    ("broken", "missing"),
    [
        ("one reviewer", "1 of 2 plan-reviewer approvals"),
        ("shared session", "1 of 2 plan-reviewer approvals"),
        ("planner session", "1 of 2 plan-reviewer approvals"),
        ("edited plan", "0 of 2 plan-reviewer approvals"),
        ("changes", "r3 recorded changes on this plan hash"),
        ("outvoted changes", "r3 recorded changes on this plan hash"),
        ("no planner", "no planner 'done' receipt on this plan hash"),
    ],
)
def test_s517_plan_status_needs_two_independent_approvals_on_the_exact_hash(
    js_repo: Repo, run_cli: RunCli, broken: str, missing: str
) -> None:
    js_repo.story_branch(BRANCH)
    if broken == "no planner":
        write_plan(js_repo, _text())
    else:
        _planned(run_cli, js_repo, _text())
    second = {"one reviewer": (), "shared session": ("r1",), "planner session": ("p1",)}
    _review(run_cli, js_repo, "r1", *second.get(broken, ("r2",)))
    if broken == "edited plan":
        write_plan(js_repo, _text("Then 3"))
    if broken in ("changes", "outvoted changes"):
        _review(run_cli, js_repo, "r3", verdict="changes")
    if broken == "outvoted changes":
        _review(run_cli, js_repo, "r3")

    assert missing in _failure(run_cli, js_repo)


@pytest.mark.parametrize("rows", ["", R1_1])
def test_s518_plan_status_needs_a_ledger_row_for_each_changes_round(
    js_repo: Repo, run_cli: RunCli, rows: str
) -> None:
    js_repo.story_branch(BRANCH)
    first = _planned(run_cli, js_repo, _text())
    _review(run_cli, js_repo, "r0", verdict="changes")
    second = _planned(run_cli, js_repo, _text("Then 3", rows=rows))
    assert first != second
    _review(run_cli, js_repo, "r1", "r2")

    if rows:
        result = _status(run_cli, js_repo)
        ledger = "1 addressed, 0 closed, 0 open"
        assert (result.code, result.out) == (0, _passed(second, "2/10", ledger=ledger))
    else:
        assert "round 1 asked for changes" in _failure(run_cli, js_repo)


@pytest.mark.parametrize(
    ("text", "section"),
    [
        (_text(rows=None), "Plan Review Ledger"),
        (_text(boundaries=None), "External Boundaries & Spike Check"),
    ],
    ids=["ledger", "boundaries"],
)
def test_s519_plan_status_fails_when_a_loop_section_is_missing(
    js_repo: Repo, run_cli: RunCli, text: str, section: str
) -> None:
    js_repo.story_branch(BRANCH)
    _planned(run_cli, js_repo, text)
    _review(run_cli, js_repo, "r1", "r2")

    assert f"{section} section is missing" in _failure(run_cli, js_repo)


def test_s520_plan_status_holds_a_named_boundary_to_a_verified_spike(
    js_repo: Repo, run_cli: RunCli
) -> None:
    def spike(*args: str) -> None:
        done = run_cli("spike", *args, cwd=js_repo.root)
        assert done.code == 0, done.err

    js_repo.story_branch(BRANCH)
    digest = _planned(run_cli, js_repo, _text(boundaries=PROBED))
    _review(run_cli, js_repo, "r1", "r2")
    unproven = "spike 'probe-hook' has no verified episode [no-spike:probe-hook]"
    is_open = "spike 'probe-hook' is active"

    assert _failure(run_cli, js_repo) == f"FAIL plan-loop: {unproven}"
    spike("start", "probe-hook")
    assert is_open in _failure(run_cli, js_repo)
    spike("finish", "probe-hook", "--abort")
    assert _failure(run_cli, js_repo) == f"FAIL plan-loop: {unproven}"

    approve(js_repo, items=["no-spike:probe-hook"])
    waived = _status(run_cli, js_repo)
    assert (waived.code, waived.out) == (0, _passed(digest, spike="override (probe-hook)"))
    spike("start", "probe-hook")
    assert is_open in _failure(run_cli, js_repo)

    spike("finish", "probe-hook", "--summary", "The hook answers as documented")
    approve(js_repo)
    proven = _status(run_cli, js_repo)
    assert (proven.code, proven.out) == (0, _passed(digest, spike="verified (probe-hook)"))


def test_s521_plan_status_fails_closed_outside_the_round_bound(
    js_repo: Repo, run_cli: RunCli
) -> None:
    publish(js_repo, {".gauntlet.json": json.dumps({"memory": {"maxPlanRounds": 2}}) + "\n"})
    js_repo.story_branch(BRANCH)
    _planned(run_cli, js_repo, _text())
    assert "0 plan review rounds" in _failure(run_cli, js_repo)
    assert "  rounds: 0/2" in _status(run_cli, js_repo).out.splitlines()

    _review(run_cli, js_repo, "r1")
    for then in ("Then 3", "Then 4"):
        _planned(run_cli, js_repo, _text(then))
        _review(run_cli, js_repo, "r1", "r2")

    assert _failure(run_cli, js_repo).startswith("FAIL plan-loop: 3 plan review rounds")
    shown = _status(run_cli, js_repo).out.splitlines()
    assert "  rounds: 3/2" in shown
    assert "  reviewer #2: r2 (agent)" in shown


def _install(repo: Repo) -> Path:
    """Record installed hooks and one agent file, and return the agent file."""
    settings = repo.write(".claude/settings.local.json", json.dumps({"hooks": HOOKS}))
    agent = repo.write(".claude/agents/gauntlet-coder.md", "# coder\n")
    digest = records.hooks_digest(settings, COMMAND)
    assert digest
    files = {str(agent): hashlib.sha256(agent.read_bytes()).hexdigest()}
    records.write_install(repo.root, Install(1.0, COMMAND, str(settings), files, digest))
    return agent


def _stop(repo: Repo, agent_id: str, agent_type: str, digest: str, at: float) -> None:
    who = (agent_id, agent_type, BRANCH, repo.head(), digest)
    records.append(repo.root, Event(at, "stop", "main", *who))


def _said(repo: Repo, agent_id: str, verdict: str, digest: str, at: float) -> None:
    """The receipt event of a plan reviewer."""
    who = (agent_id, "gauntlet-plan-reviewer", BRANCH, repo.head(), digest)
    event = Event(at, "receipt", "main", *who, role="plan-reviewer", verdict=verdict)
    records.append(repo.root, event)


def test_s522_in_hooks_mode_plan_status_counts_only_host_verified_reviewers(
    js_repo: Repo, run_cli: RunCli, home: Path
) -> None:
    js_repo.story_branch(BRANCH)
    digest = _planned(run_cli, js_repo, _text())
    _review(run_cli, js_repo, "r1", "r2")
    agent = _install(js_repo)
    one, two, three = (f"agent-{name}-0123456789abcdef" for name in ("one", "two", "three"))
    reviewer, few = "gauntlet-plan-reviewer", "1 of 2 plan-reviewer approvals"

    _stop(js_repo, "agent-planner", "gauntlet-planner", digest, 10.0)
    _said(js_repo, one, "approved", digest, 20.0)
    _stop(js_repo, one, reviewer, digest, 21.0)
    assert few in _failure(run_cli, js_repo)

    _said(js_repo, two, "approved", OTHER_HASH, 30.0)
    _stop(js_repo, two, reviewer, digest, 31.0)
    assert few in _failure(run_cli, js_repo)

    _said(js_repo, two, "approved", digest, 32.0)
    proven = _passed(digest, reviewers=(f"{one} (hooks)", f"{two} (hooks)"))
    result = _status(run_cli, js_repo)
    assert (result.code, result.out) == (0, proven)

    user_settings = home / ".claude" / "settings.json"
    user_settings.parent.mkdir()
    user_settings.write_text(json.dumps({"disableAllHooks": True}), encoding="utf-8")
    assert "hooks are disabled" in _failure(run_cli, js_repo)
    user_settings.unlink()
    agent.write_text("# another coder\n", encoding="utf-8")
    assert "installed agent file changed" in _failure(run_cli, js_repo)
    agent.write_text("# coder\n", encoding="utf-8")
    assert _status(run_cli, js_repo).code == 0

    _said(js_repo, three, "changes", digest, 40.0)
    assert f"{three} recorded changes on this plan hash" in _failure(run_cli, js_repo)


def _remember(run_cli: RunCli, repo: Repo) -> None:
    """Lessons, compacted episodes of a file the plan changes, and an episode of the branch."""
    repo.story_branch(BRANCH)
    write_plan(repo, _text())
    lessons = repo_memory.lessons_file(repo.root)
    lessons.parent.mkdir(parents=True, exist_ok=True)
    lessons.write_text(LESSONS, encoding="utf-8")
    for n in range(1, 4):
        lesson = (f"matched lesson {n}",)
        past = CompactedEpisode(f"fix/cart-{n}", 1, "fix", ("src/cart.ts",), "pass", 2, 0, lesson)
        repo_memory.upsert_compacted(repo.root, past)
    tried = ("--role", "coder", "--tried", "round the total", "--outcome", "fail")
    assert run_cli("episode", "add", *tried, cwd=repo.root).code == 0


@pytest.mark.parametrize("role", ["planner", "plan-reviewer", "coder", "code-reviewer"])
def test_s523_recall_with_the_context_flag_prints_what_the_hook_injects(
    js_repo: Repo, run_cli: RunCli, monkeypatch: pytest.MonkeyPatch, role: str
) -> None:
    _remember(run_cli, js_repo)
    sent = payload("subagent-start", js_repo.root, agent_type=f"gauntlet-{role}")
    answer = guard(run_cli, monkeypatch, sent, js_repo.root)
    injected = str(json.loads(answer.out)["hookSpecificOutput"]["additionalContext"])
    assert "cart pitfall note" in injected
    assert ("round the total" in injected) == (role != "code-reviewer")

    printed = run_cli("memory", "recall", "--role", role, "--context", cwd=js_repo.root)

    assert (printed.code, printed.out) == (0, f"{injected}\n")


@pytest.mark.parametrize("agent_type", ["gauntlet-planner", "gauntlet-plan-reviewer"])
def test_s524_the_planning_roles_may_run_plan_status(
    js_repo: Repo, run_cli: RunCli, monkeypatch: pytest.MonkeyPatch, agent_type: str
) -> None:
    js_repo.story_branch(BRANCH)
    command = "gauntlet-next receipt plan-status"
    sent = pre_tool(js_repo.root, "Bash", agent_type, command=command)

    answer = guard(run_cli, monkeypatch, sent, js_repo.root)

    assert (answer.code, answer.next_lines) == (0, ["next: go on"]), answer.err
