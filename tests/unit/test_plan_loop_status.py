import json
from pathlib import Path

import pytest

from gauntlet.agents.shared import plan_loop, records
from gauntlet.agents.shared.records import Event, Install
from gauntlet.core import config, spike
from gauntlet.core.config import Memory
from gauntlet.gate.protocol import plan_sections
from gauntlet.gate.protocol.plan import Plan, parse
from gauntlet.gate.protocol.plan_sections import Row
from gauntlet.memory import episodes
from gauntlet.memory.episodes import Handoff, SpikeEpisode
from tests.conftest import Repo
from tests.hook_calls import own_home
from tests.stories import BRANCH, approve, plan_text, publish

COMMAND = "/opt/bin/gauntlet-next guard"
HOOKS = {"PreToolUse": [{"matcher": "Bash", "hooks": [{"type": "command", "command": COMMAND}]}]}
CYCLE, OLD = "c" * 64, "d" * 64
RENAMED = "feat/cart-renamed"
SCENARIO = "  Scenario: S1 — adds discount\n    Given a cart\n    When total runs\n    Then 2\n"
LEDGER_HEAD = "| ID | Reviewer | Issue | Status | Resolution |\n|---|---|---|---|---|\n"
EDIT = "edit the plan, then review it again"
NO_PLANNER = "no planner 'done' receipt on this plan hash"


@pytest.fixture(autouse=True)
def home(monkeypatch: pytest.MonkeyPatch, tmp_path_factory: pytest.TempPathFactory) -> Path:
    return own_home(monkeypatch, tmp_path_factory)


def _plan(rows: str = "", slugs: tuple[str, ...] = (), then: str = "Then 2") -> Plan:
    table = "| Trigger | Boundary | Spike |\n|---|---|---|\n"
    listed = "".join(f"| 1 | Hook schema | `{slug}` |\n" for slug in slugs)
    boundaries = f"{table}{listed}" if slugs else f"{plan_sections.NONE}\n"
    heading = "## 2. Gherkin Scenarios"
    text = plan_text(SCENARIO.replace("Then 2", then), ["src/cart.test.ts"], ["src/cart.ts"])
    section = f"## External Boundaries & Spike Check\n{boundaries}\n{heading}"
    ledger = f"\n## Plan Review Ledger\n{LEDGER_HEAD}{rows}"
    return parse(text.replace(heading, section, 1) + ledger)


def _receipt(
    repo: Repo,
    plan: Plan,
    session: str,
    verdict: str = "approved",
    cycle: str | None = CYCLE,
    branch: str = BRANCH,
) -> None:
    role = "planner" if verdict == "done" else "plan-reviewer"
    digest = plan.content_hash
    handoff = Handoff(1.0, branch, 1, role, verdict, session, "", repo.head(), digest, cycle)
    episodes.add_handoff(repo.root, handoff, Memory())


def _loop(repo: Repo, plan: Plan, cycle: str | None = CYCLE, branch: str = BRANCH) -> None:
    """A planner `done` and two approvals on the plan."""
    for session, verdict in (("plan-1", "done"), ("rev-1", "approved"), ("rev-2", "approved")):
        _receipt(repo, plan, session, verdict, cycle, branch)


def _status(repo: Repo, plan: Plan, memory: Memory | None = None) -> plan_loop.Status:
    return plan_loop.status(repo.root, BRANCH, plan, memory or Memory())


def _spiked(repo: Repo, slug: str, outcome: str, branch: str = BRANCH) -> None:
    item = SpikeEpisode(1.0, branch, 1, slug, outcome, "probed it", repo.head())
    episodes.add_spike(repo.root, item, Memory())


def test_status_lists_missing_sections_and_each_grammar_problem_first(js_repo: Repo) -> None:
    js_repo.story_branch(BRANCH)
    bare = parse(plan_text(SCENARIO, ["src/cart.test.ts"], ["src/cart.ts"]))
    assert list(_status(js_repo, bare).problems[:2]) == plan_sections.missing(bare)

    open_row = _plan("| R1-1 | reviewer-1 | Gap | OPEN | Later |\n", ("Bad Slug",))
    _loop(js_repo, open_row)
    found = _status(js_repo, open_row)
    assert len(found.problems) == 2
    assert list(found.problems) == plan_sections.problems(open_row)
    assert found.ledger == ()


def test_status_needs_a_planner_receipt_on_this_very_hash(js_repo: Repo) -> None:
    js_repo.story_branch(BRANCH)
    approve(js_repo, planHash=CYCLE)
    plan, older = _plan(), _plan(then="Then 3")
    _receipt(js_repo, older, "plan-1", "done")
    for session in ("rev-1", "rev-2"):
        _receipt(js_repo, plan, session)
    assert _status(js_repo, plan).problems == (NO_PLANNER,)

    _receipt(js_repo, plan, "plan-1", "done")
    assert _status(js_repo, plan).problems == ()


def test_the_cycle_is_that_of_the_latest_planner_receipt_on_the_hash(js_repo: Repo) -> None:
    js_repo.story_branch(BRANCH)
    approve(js_repo, planHash=OLD)
    plan = _plan()
    _receipt(js_repo, plan, "plan-1", "done", OLD)
    _loop(js_repo, plan, CYCLE)
    assert (_status(js_repo, plan).rounds, _status(js_repo, plan).problems) == (1, ())

    _receipt(js_repo, plan, "plan-1", "done", OLD)
    assert _status(js_repo, plan).rounds == 0


@pytest.mark.parametrize("approved", [None, CYCLE])
def test_without_a_planner_receipt_the_cycle_is_the_approved_hash(
    js_repo: Repo, approved: str | None
) -> None:
    js_repo.story_branch(BRANCH)
    if approved:
        approve(js_repo, planHash=approved)
    plan, older = _plan(), _plan(then="Then 3")
    _receipt(js_repo, older, "rev-9", "changes", approved)
    _receipt(js_repo, older, "rev-8", "changes", OLD)
    _receipt(js_repo, plan, "rev-1", cycle=approved)

    found = _status(js_repo, plan)

    assert found.rounds == 2
    assert found.problems == (
        NO_PLANNER,
        "1 of 2 plan-reviewer approvals on this plan hash",
        "round 1 asked for changes but the ledger has no row R1-<n>",
    )


def test_status_bounds_the_rounds_by_one_and_max_plan_rounds(js_repo: Repo) -> None:
    js_repo.story_branch(BRANCH)
    plan = _plan()
    _receipt(js_repo, plan, "plan-1", "done")
    assert _status(js_repo, plan).problems == (
        "0 plan review rounds recorded for this approval, not 1 to 10",
        "0 of 2 plan-reviewer approvals on this plan hash",
    )

    _receipt(js_repo, _plan(then="Then 3"), "rev-9")
    _loop(js_repo, plan)
    assert _status(js_repo, plan, Memory(max_plan_rounds=2)).problems == ()
    capped = _status(js_repo, plan, Memory(max_plan_rounds=1))
    assert (capped.rounds, capped.max_rounds) == (2, 1)
    over = "2 plan review rounds recorded for this approval, not 1 to 1"
    assert capped.problems == (over,)


def test_status_in_agent_mode_reports_few_reviewers_then_each_changes(js_repo: Repo) -> None:
    js_repo.story_branch(BRANCH)
    plan = _plan()
    for session, verdict in (("plan-1", "done"), ("rev-1", "approved"), ("plan-1", "approved")):
        _receipt(js_repo, plan, session, verdict)
    for session in ("rev-3", "rev-4"):
        _receipt(js_repo, plan, session, "changes")

    found = _status(js_repo, plan)

    assert (found.mode, found.reviewers) == ("agent", ("rev-1",))
    assert found.problems == (
        "1 of 2 plan-reviewer approvals on this plan hash",
        f"rev-3 recorded changes on this plan hash: {EDIT}",
        f"rev-4 recorded changes on this plan hash: {EDIT}",
    )


def test_status_in_hooks_mode_trusts_host_events_and_checks_the_install(js_repo: Repo) -> None:
    publish(js_repo, {".gauntlet.json": json.dumps({"protocol": {"receipts": "hooks"}}) + "\n"})
    js_repo.story_branch(BRANCH)
    plan = _plan()
    _loop(js_repo, plan)
    few = "0 of 2 plan-reviewer approvals on this plan hash"
    not_installed = _status(js_repo, plan)
    assert not_installed.mode == "hooks"
    assert not_installed.problems == ("run gauntlet-next install-agents in this clone", few)

    settings = js_repo.write(".claude/settings.local.json", json.dumps({"hooks": HOOKS}))
    digest = records.hooks_digest(settings, COMMAND)
    assert digest
    records.write_install(js_repo.root, Install(1.0, COMMAND, str(settings), {}, digest))
    assert _status(js_repo, plan).problems == (few,)

    def seen(at: float, kind: str, who: str, agent_type: str, verdict: str | None = None) -> None:
        role = "plan-reviewer" if verdict else None
        place = (BRANCH, js_repo.head(), plan.content_hash)
        event = Event(at, kind, "main", who, agent_type, *place, role=role, verdict=verdict)
        records.append(js_repo.root, event)

    seen(10.0, "stop", "p1", "gauntlet-planner")
    for at, who in ((20.0, "agent-one"), (30.0, "agent-two")):
        seen(at, "receipt", who, "gauntlet-plan-reviewer", "approved")
        seen(at + 1, "stop", who, "gauntlet-plan-reviewer")
    proven = _status(js_repo, plan)
    assert (proven.problems, proven.reviewers) == ((), ("agent-one", "agent-two"))
    assert "  reviewer #1: agent-one (hooks)\n" in plan_loop.proof(proven)

    settings.write_text("{}", encoding="utf-8")
    assert _status(js_repo, plan).problems == (f"installed hooks changed in {settings}",)


def test_status_needs_a_ledger_row_for_each_earlier_round_with_changes(js_repo: Repo) -> None:
    js_repo.story_branch(BRANCH)
    first, second, third = (_plan(then=f"Then {n}") for n in (3, 4, 5))
    row = "| R{}-1 | reviewer-2 | Gap | CLOSED | Not in scope |\n"
    plan = _plan(row.format(3))
    _receipt(js_repo, first, "rev-7", "changes")
    _receipt(js_repo, second, "rev-8")
    _receipt(js_repo, third, "rev-9", "changes")
    _loop(js_repo, plan)

    found = _status(js_repo, plan)
    assert found.rounds == 4
    assert found.problems == ("round 1 asked for changes but the ledger has no row R1-<n>",)

    answered = _plan(row.format(1) + row.format(3))
    _loop(js_repo, answered)
    assert _status(js_repo, answered).problems == ()


def test_status_reports_an_active_spike_even_when_the_boundary_is_approved(js_repo: Repo) -> None:
    js_repo.story_branch(BRANCH)
    settings = config.load(js_repo.root)
    plan = _plan(slugs=("probe-hook",))
    _loop(js_repo, plan)
    spike.start(js_repo.root, settings, "probe-hook")
    approve(js_repo, items=["no-spike:probe-hook"])

    active = "spike 'probe-hook' is active: run gauntlet-next spike finish probe-hook"
    assert _status(js_repo, plan).problems == (active,)
    spike.finish(js_repo.root, settings, "probe-hook")
    assert _status(js_repo, plan).problems == ()


def test_each_boundary_slug_needs_a_verified_spike_or_an_approval_once(js_repo: Repo) -> None:
    js_repo.story_branch(BRANCH)
    slugs = ("probe-d", "probe-c", "probe-b", "probe-a", "probe-d", "probe-e")
    plan = _plan(slugs=slugs)
    _loop(js_repo, plan)
    _spiked(js_repo, "probe-a", "aborted")
    _spiked(js_repo, "probe-a", "verified")
    _spiked(js_repo, "probe-c", "verified")
    _spiked(js_repo, "probe-c", "aborted")
    _spiked(js_repo, "probe-e", "verified")
    approve(js_repo, items=["no-spike:probe-b", "no-spike:probe-a"])

    found = _status(js_repo, plan)

    assert found.problems == (
        "spike 'probe-d' has no verified episode [no-spike:probe-d]",
        "spike 'probe-c' has no verified episode [no-spike:probe-c]",
    )
    assert list(found.spikes) == ["probe-d", "probe-c", "probe-b", "probe-a", "probe-e"]
    line = "  spike: verified (probe-a, probe-e), override (probe-b), missing (probe-d, probe-c)\n"
    assert line in plan_loop.proof(found)


def test_a_renamed_branch_keeps_its_proof(js_repo: Repo) -> None:
    js_repo.story_branch(BRANCH)
    plan = _plan(slugs=("probe-a", "probe-b"))
    approve(js_repo, planHash=CYCLE, items=["no-spike:probe-b"])
    _receipt(js_repo, plan, "rev-1")
    _spiked(js_repo, "probe-a", "verified")
    spike.start(js_repo.root, config.load(js_repo.root), "probe-open")
    js_repo.git("branch", "--move", RENAMED)
    _receipt(js_repo, plan, "rev-2", branch=RENAMED)
    _receipt(js_repo, plan, "rev-3", "changes", branch="feat/unrelated")
    who = ("r9", "gauntlet-plan-reviewer", RENAMED, None, plan.content_hash)
    said = Event(1.0, "receipt", "main", *who, role="plan-reviewer", verdict="changes")
    records.append(js_repo.root, said)

    found = _status(js_repo, plan)

    assert (found.rounds, found.reviewers) == (1, ("rev-1", "rev-2"))
    assert found.problems == (
        NO_PLANNER,
        f"r9 recorded changes on this plan hash: {EDIT}",
        "spike 'probe-open' is active: run gauntlet-next spike finish probe-open",
    )


def test_status_reads_the_story_branch_when_head_is_detached(js_repo: Repo) -> None:
    js_repo.story_branch(BRANCH)
    plan = _plan()
    _loop(js_repo, plan)
    js_repo.git("switch", "--detach", "HEAD")

    assert _status(js_repo, plan).problems == ()


def test_proof_prints_every_line_with_whole_ids_and_a_dash_for_a_missing_reviewer() -> None:
    long_id = "agent-0123456789abcdef0123456789abcdef"
    rows = tuple(
        Row(f"R1-{n}", 1, "reviewer-1", "Gap", said, "Done")
        for n, said in enumerate(("ADDRESSED", "CLOSED", "ADDRESSED"), 1)
    )
    one = plan_loop.Status(CYCLE, "hooks", 3, 10, {"probe-a": "missing"}, (long_id,), rows, ("x",))

    assert plan_loop.proof(one) == (
        "Plan Loop Proof Summary\n"
        f"  planHash: {CYCLE}\n"
        "  rounds: 3/10\n"
        "  spike: missing (probe-a)\n"
        f"  reviewer #1: {long_id} (hooks)\n"
        "  reviewer #2: -\n"
        "  ledger: 2 addressed, 1 closed, 0 open"
    )

    three = plan_loop.Status(CYCLE, "agent", 1, 10, {}, ("a", "b", "c"), (), ())
    assert plan_loop.proof(three).splitlines()[3:] == [
        "  spike: none",
        "  reviewer #1: a (agent)",
        "  reviewer #2: b (agent)",
        "  ledger: 0 addressed, 0 closed, 0 open",
    ]
    assert (three.plan_hash, three.problems) == (CYCLE, ())
