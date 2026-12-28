import hashlib
import json
import subprocess
from collections.abc import Callable
from dataclasses import replace
from pathlib import Path

import pytest

from gauntlet.agents.shared import contracts, plan_loop, records
from gauntlet.agents.shared.records import Event, Install
from gauntlet.core import approvals, config, git_ops
from gauntlet.core.config import Memory
from gauntlet.core.errors import UsageError
from gauntlet.gate import gate_checks
from gauntlet.gate.testing.anticheat import Scope
from gauntlet.memory import episodes, gate_runs, retro_ledger, story
from gauntlet.memory.episodes import Handoff
from gauntlet.memory.gate_runs import GateRun
from gauntlet.memory.retro_ledger import RetroEntry
from tests.conftest import FakeTime, Repo
from tests.stories import BRANCH, approve, plan_text, publish, write_plan

COMMAND = "/opt/bin/gauntlet-next guard"
HOOKS = {"PreToolUse": [{"matcher": "Bash", "hooks": [{"type": "command", "command": COMMAND}]}]}


@pytest.fixture(autouse=True)
def home(monkeypatch: pytest.MonkeyPatch, tmp_path_factory: pytest.TempPathFactory) -> Path:
    folder = tmp_path_factory.mktemp("home").resolve()
    monkeypatch.setenv("HOME", str(folder))
    return folder


def _patch_id(repo: Repo, sha: str) -> str:
    shown = repo.git("show", sha)
    done = subprocess.run(
        ["git", "patch-id", "--stable"], input=shown + "\n", capture_output=True, text=True
    )
    return done.stdout.split()[0]


def _install(repo: Repo) -> tuple[Path, Path]:
    settings = repo.root / ".claude" / "settings.local.json"
    settings.parent.mkdir(parents=True, exist_ok=True)
    settings.write_text(json.dumps({"hooks": HOOKS}), encoding="utf-8")
    agent = repo.root / ".claude" / "agents" / "gauntlet-coder.md"
    agent.parent.mkdir(parents=True, exist_ok=True)
    agent.write_text("# coder\n", encoding="utf-8")
    agent_sha = hashlib.sha256(agent.read_bytes()).hexdigest()
    digest = records.hooks_digest(settings, COMMAND)
    assert digest
    records.write_install(
        repo.root, Install(1.0, COMMAND, str(settings), {str(agent): agent_sha}, digest)
    )
    return settings, agent


def _scope(repo: Repo, base: str, approved: frozenset[str] = frozenset()) -> Scope:
    ctx = gate_checks.context(repo.root, config.load(repo.root), base, repo.root)
    return Scope(ctx, approved)


def _plan_review(
    at: float, agent_id: str, verdict: str, head: str, plan_hash: str
) -> tuple[Event, Event]:
    """The receipt and the stop of one plan reviewer the host saw."""
    who = (agent_id, "gauntlet-plan-reviewer", BRANCH, head, plan_hash)
    said = Event(at, "receipt", "s", *who, role="plan-reviewer", verdict=verdict)
    return said, Event(at + 1.0, "stop", "s", *who)


def _setup_hooks_story(repo: Repo, plan_hash: str = "a" * 64) -> tuple[str, list[str], Path, Path]:
    repo.story_branch(BRANCH)
    base = repo.git("merge-base", "HEAD", "origin/main").strip()
    settings, agent = _install(repo)
    approve(repo, BRANCH, planHash=plan_hash)
    shas: list[str] = []
    for name in ("tax", "fee"):
        repo.write(f"src/{name}.ts", f"export const {name} = 1;\n")
        shas.append(repo.commit(f"Add {name}"))
    records.append(
        repo.root, Event(10.0, "stop", "s", "p1", "gauntlet-planner", BRANCH, base, plan_hash)
    )
    for at, reviewer in ((20.0, "r1"), (22.0, "r2")):
        for event in _plan_review(at, reviewer, "approved", base, plan_hash):
            records.append(repo.root, event)
    pairs = tuple((sha, _patch_id(repo, sha)) for sha in shas)
    records.append(
        repo.root,
        Event(30.0, "commits", "s", "c1", "gauntlet-coder", BRANCH, shas[-1], commits=pairs),
    )
    return base, shas, settings, agent


def test_protocol_config_validation_and_receipts_mode(js_repo: Repo) -> None:
    assert config.Protocol().receipts == "agent"
    assert plan_loop.receipts_mode(js_repo.root) == "agent"

    publish(js_repo, {".gauntlet.json": json.dumps({"protocol": {"receipts": "hooks"}}) + "\n"})
    assert plan_loop.receipts_mode(js_repo.root) == "hooks"
    js_repo.write(".gauntlet.json", json.dumps({"protocol": {"receipts": "agent"}}) + "\n")
    assert plan_loop.receipts_mode(js_repo.root) == "hooks"

    publish(js_repo, {".gauntlet.json": json.dumps({"protocol": {"receipts": "agent"}}) + "\n"})
    assert plan_loop.receipts_mode(js_repo.root) == "agent"
    _install(js_repo)
    assert plan_loop.receipts_mode(js_repo.root) == "hooks"

    js_repo.write(".gauntlet.json", json.dumps({"protocol": {"receipts": "off"}}) + "\n")
    with pytest.raises(UsageError, match="protocol.receipts"):
        config.load(js_repo.root)

    assert approvals.is_approvable("unattributed-commit:0123456789ab")
    assert not approvals.is_approvable("unattributed-commit:not-a-hex-sha")


def test_s1_s2_s3_s4_hooks_role_receipts_planner_and_reviewer(js_repo: Repo) -> None:
    plan_hash = "a" * 64
    base, _, _, _ = _setup_hooks_story(js_repo, plan_hash)
    ev = contracts.evidence(js_repo.root, 1, base)
    res = contracts.role_receipts(ev, _scope(js_repo, base))
    assert res.status == "pass"
    assert "gauntlet-planner p1" in res.detail
    assert "gauntlet-plan-reviewer r1 and r2, " in res.detail
    assert "2 commits by gauntlet-coder (hooks)" in res.detail

    # Unapproved plan skips role-receipts.
    unapproved = contracts.Evidence(
        ev.mode,
        ev.branch,
        ev.current,
        ev.part,
        ev.head,
        ev.base,
        None,
        ev.events,
        ev.handoffs,
        ev.gate_pass,
        ev.install,
        ev.settings,
        ev.commits,
    )
    assert contracts.role_receipts(unapproved, _scope(js_repo, base)).status == "skip"

    # S2: missing plan-reviewer stop fails naming plan reviewer.
    no_rev_events = tuple(e for e in ev.events if e.agent_type != "gauntlet-plan-reviewer")
    no_rev = contracts.Evidence(
        ev.mode,
        ev.branch,
        ev.current,
        ev.part,
        ev.head,
        ev.base,
        plan_hash,
        no_rev_events,
        ev.handoffs,
        ev.gate_pass,
        ev.install,
        ev.settings,
        ev.commits,
    )
    r2 = contracts.role_receipts(no_rev, _scope(js_repo, base))
    assert r2.status == "fail" and "gauntlet-plan-reviewer" in r2.detail

    # S3: plan-reviewer agent id reused as planner fails.
    reused_events = tuple(
        Event(
            e.at,
            e.kind,
            e.session,
            "p1",
            e.agent_type,
            e.branch,
            e.head,
            e.plan_hash,
            e.commits,
            e.role,
            e.verdict,
        )
        if e.agent_type == "gauntlet-plan-reviewer"
        else e
        for e in ev.events
    )
    reused = contracts.Evidence(
        ev.mode,
        ev.branch,
        ev.current,
        ev.part,
        ev.head,
        ev.base,
        plan_hash,
        reused_events,
        ev.handoffs,
        ev.gate_pass,
        ev.install,
        ev.settings,
        ev.commits,
    )
    assert contracts.role_receipts(reused, _scope(js_repo, base)).status == "fail"

    # S4: reviewed plan hash H0 differs from approved plan hash H.
    h_new = "b" * 64
    approve(js_repo, BRANCH, planHash=h_new)
    records.append(
        js_repo.root, Event(25.0, "stop", "s", "p2", "gauntlet-planner", BRANCH, base, h_new)
    )
    ev_h_new = contracts.evidence(js_repo.root, 1, base)
    r4 = contracts.role_receipts(ev_h_new, _scope(js_repo, base))
    assert r4.status == "fail" and "0 of 2 gauntlet-plan-reviewer approvals" in r4.detail


H1, H2 = "a" * 64, "b" * 64
Said = tuple[str, str, str]
R1, R2 = ("r1", "approved", H1), ("r2", "approved", H1)
FEW = "approvals on the approved plan hash: run gauntlet-next receipt plan-status"
ASKED = (
    "recorded changes on the approved plan hash: edit the plan and ask the user to approve it again"
)


def _reviewed(repo: Repo, mode: str, planned: bool, said: list[Said]) -> contracts.Evidence:
    """The evidence of a story with a passing gate and these plan-reviewer verdicts, as receipts
    in agent mode and as host records in hooks mode."""
    base, _, _, _ = _setup_hooks_story(repo, H1)
    ev = contracts.evidence(repo.root, 1, base)
    gate_pass = GateRun(BRANCH, 1, ev.head, 100.0, fast=False, base=base)
    if mode == "agent":
        rows = [("planner", "p1", "done", H1)] if planned else []
        rows += [("plan-reviewer", *row) for row in said]
        handoffs = tuple(
            Handoff(10.0 + n, BRANCH, 1, role, verdict, who, "", ev.head, plan_hash, None)
            for n, (role, who, verdict, plan_hash) in enumerate(rows)
        )
        return replace(ev, mode=mode, events=(), handoffs=handoffs, gate_pass=gate_pass)
    stop = Event(10.0, "stop", "s", "p1", "gauntlet-planner", BRANCH, base, H1)
    events = [e for e in ev.events if e.kind == "commits"] + ([stop] if planned else [])
    for n, (who, verdict, plan_hash) in enumerate(said):
        events += _plan_review(20.0 + 2 * n, who, verdict, base, plan_hash)
    return replace(ev, events=tuple(events), handoffs=(), gate_pass=gate_pass)


@pytest.mark.parametrize(
    ("planned", "said", "agent", "hooks"),
    [
        (True, [], f"0 of 2 plan-reviewer {FEW}", f"0 of 2 gauntlet-plan-reviewer {FEW}"),
        (True, [R1], f"1 of 2 plan-reviewer {FEW}", f"1 of 2 gauntlet-plan-reviewer {FEW}"),
        (True, [R1, R1], f"1 of 2 plan-reviewer {FEW}", f"1 of 2 gauntlet-plan-reviewer {FEW}"),
        (
            True,
            [R1, ("p1", "approved", H1)],
            f"1 of 2 plan-reviewer {FEW}",
            f"1 of 2 gauntlet-plan-reviewer {FEW}",
        ),
        (
            True,
            [R1, ("r2", "approved", H2)],
            f"1 of 2 plan-reviewer {FEW}",
            f"1 of 2 gauntlet-plan-reviewer {FEW}",
        ),
        (False, [R1, R2], "no planner receipt 'done' for plan", "no stop for gauntlet-planner"),
    ],
    ids=["none", "one", "same-session", "planner-session", "foreign-hash", "no-planner"],
)
@pytest.mark.parametrize("mode", ["agent", "hooks"])
def test_both_receipt_checks_need_a_planner_and_two_separate_plan_reviewers(
    js_repo: Repo, mode: str, planned: bool, said: list[Said], agent: str, hooks: str
) -> None:
    ev = _reviewed(js_repo, mode, planned, said)

    found = contracts.role_receipts(ev, _scope(js_repo, ev.base))
    review = contracts.review_receipt(ev)

    detail = f"{agent} ({contracts.AGENT_NOTE})" if mode == "agent" else hooks
    assert (found.status, found.detail) == ("fail", detail)
    assert (review.status, review.detail) == ("fail", detail)


@pytest.mark.parametrize("mode", ["agent", "hooks"])
def test_a_changes_verdict_on_the_approved_hash_fails_both_receipt_checks_first(
    js_repo: Repo, mode: str
) -> None:
    asked = [("reviewer-three", "changes", H1), ("reviewer-four", "changes", H1)]
    withdrawn = ("reviewer-three", "approved", H1)
    unplanned = _reviewed(js_repo, mode, False, [R1, R2, *asked, withdrawn])
    records.write_install(js_repo.root, Install(1.0, COMMAND, "gone.json", {}, "stale"))
    ev = replace(unplanned, install=records.read_install(js_repo.root))

    found = contracts.role_receipts(ev, _scope(js_repo, ev.base))
    review = contracts.review_receipt(ev)

    assert found.detail == review.detail == f"reviewer-three, reviewer-four {ASKED}"
    assert found.status == review.status == "fail"


@pytest.mark.parametrize("mode", ["agent", "hooks"])
def test_a_changes_verdict_on_another_plan_hash_does_not_fail_role_receipts(
    js_repo: Repo, mode: str
) -> None:
    ev = _reviewed(js_repo, mode, True, [("r3", "changes", H2), R1, R2])

    assert contracts.role_receipts(ev, _scope(js_repo, ev.base)).status == "pass"


def test_the_hooks_detail_names_the_first_planner_and_two_reviewers_by_short_ids(
    js_repo: Repo,
) -> None:
    said = [(f"{n}-reviewer", "approved", H1) for n in ("one", "two", "three")]
    ev = _reviewed(js_repo, "hooks", True, said)
    unnamed = Event(9.0, "stop", "s", None, "gauntlet-planner", BRANCH, ev.base, H1)

    found = contracts.role_receipts(
        replace(ev, events=(*ev.events, unnamed)), _scope(js_repo, ev.base)
    )

    assert (found.status, found.detail) == (
        "pass",
        "plan by gauntlet-planner ?, reviewed by gauntlet-plan-reviewer one-revi and two-revi, "
        "2 commits by gauntlet-coder (hooks)",
    )


def test_s5_s6_unattributed_commit_approval_and_clean_rebase(js_repo: Repo) -> None:
    base, _, _, _ = _setup_hooks_story(js_repo)
    js_repo.write("src/manual.ts", "export const m = 1;\n")
    manual = js_repo.commit("Manual edit")
    records.append(
        js_repo.root,
        Event(
            40.0,
            "commits",
            "s",
            None,
            None,
            BRANCH,
            manual,
            commits=((manual, _patch_id(js_repo, manual)),),
        ),
    )

    ev = contracts.evidence(js_repo.root, 1, base)
    aid = f"unattributed-commit:{manual[:12]}"
    failed = contracts.role_receipts(ev, _scope(js_repo, base))
    assert failed.status == "fail"
    assert aid in failed.detail
    assert "Manual edit" in failed.detail
    assert "the main agent" in failed.detail

    passed = contracts.role_receipts(ev, _scope(js_repo, base, frozenset({aid})))
    assert passed.status == "pass"
    assert passed.approvals == (aid,)

    # S6: clean rebase of coder commits recorded by main agent still passes via patch-id.
    js_repo.git("reset", "--hard", "HEAD~1")
    js_repo.git("switch", "main")
    js_repo.write("src/upstream.ts", "export const u = 1;\n")
    js_repo.commit("Upstream change")
    js_repo.git("push", "origin", "main")
    js_repo.git("switch", BRANCH)
    js_repo.git("rebase", "origin/main")
    new_base = js_repo.git("merge-base", "HEAD", "origin/main").strip()
    new_head = js_repo.head()
    rebased_shas = js_repo.git("rev-list", "--reverse", f"{new_base}..{new_head}").splitlines()
    rebased_pairs = tuple((s, _patch_id(js_repo, s)) for s in rebased_shas)
    records.append(
        js_repo.root,
        Event(50.0, "commits", "s", None, None, BRANCH, new_head, commits=rebased_pairs),
    )
    ev_rebased = contracts.evidence(js_repo.root, 1, new_base)
    assert contracts.role_receipts(ev_rebased, _scope(js_repo, new_base)).status == "pass"


def test_s7_s8_missing_install_events_disabled_hooks_and_tampered_files(js_repo: Repo) -> None:
    js_repo.story_branch(BRANCH)
    base = js_repo.git("merge-base", "HEAD", "origin/main").strip()
    approve(js_repo, BRANCH, planHash="a" * 64)

    # Neither install nor hooks config -> agent mode.
    ev_agent = contracts.evidence(js_repo.root, 1, base)
    assert ev_agent.mode == "agent"
    assert contracts.role_receipts(ev_agent, _scope(js_repo, base)).status == "fail"

    # Base sets protocol.receipts = hooks without install record -> fails naming install-agents.
    js_repo.git("switch", "main")
    publish(js_repo, {".gauntlet.json": json.dumps({"protocol": {"receipts": "hooks"}}) + "\n"})
    js_repo.git("switch", BRANCH)
    js_repo.git("rebase", "origin/main")
    new_base = js_repo.git("merge-base", "HEAD", "origin/main").strip()
    ev_no_install = contracts.evidence(js_repo.root, 1, new_base)
    r_no_inst = contracts.role_receipts(ev_no_install, _scope(js_repo, new_base))
    assert r_no_inst.status == "fail" and "install-agents" in r_no_inst.detail

    # Install record with no events -> fails (missing planner stop).
    settings, agent = _install(js_repo)
    ev_empty = contracts.evidence(js_repo.root, 1, new_base)
    assert contracts.role_receipts(ev_empty, _scope(js_repo, new_base)).status == "fail"

    # S8: disableAllHooks in project settings fails.
    proj_settings = js_repo.write(".claude/settings.json", json.dumps({"disableAllHooks": True}))
    r_disabled = contracts.role_receipts(
        contracts.evidence(js_repo.root, 1, new_base), _scope(js_repo, new_base)
    )
    assert r_disabled.status == "fail" and "disabled" in r_disabled.detail
    proj_settings.unlink()

    # S8: modified hooks in installed settings file fails.
    orig_settings = settings.read_text(encoding="utf-8")
    settings.write_text(json.dumps({"hooks": {}}), encoding="utf-8")
    r_hooks = contracts.role_receipts(
        contracts.evidence(js_repo.root, 1, new_base), _scope(js_repo, new_base)
    )
    assert r_hooks.status == "fail" and "installed hooks changed" in r_hooks.detail
    settings.write_text(orig_settings, encoding="utf-8")

    # S8: modified or missing agent file fails.
    agent.write_text("# tampered\n", encoding="utf-8")
    r_tampered = contracts.role_receipts(
        contracts.evidence(js_repo.root, 1, new_base), _scope(js_repo, new_base)
    )
    assert r_tampered.status == "fail" and "installed agent file changed" in r_tampered.detail
    agent.unlink()
    r_missing = contracts.role_receipts(
        contracts.evidence(js_repo.root, 1, new_base), _scope(js_repo, new_base)
    )
    assert r_missing.status == "fail" and "installed agent file changed" in r_missing.detail


def test_s9_s10_review_receipt_hooks_resume_fast_and_plan_blocker(js_repo: Repo) -> None:
    scenario = "  Scenario: S1 — adds discount\n    Given a cart\n    When total runs\n    Then 2\n"
    two_part = plan_text(scenario, ["src/cart.test.ts"], ["src/cart.ts"], branch=BRANCH).replace(
        "Part 1 of 1", "Part 1 of 2"
    ) + (
        "\n### Part 2 of 2 · Follow up · [S1]\n\n"
        "<details>\n<summary><strong>TASK-03</strong> · [S1] · Follow up</summary>\n\n"
        "- **Read:** `src/cart.ts`\n- **Change:** `src/cart.ts`\n"
        "- **Steps:**\n  1. Finish.\n\n</details>\n"
    )
    plan_hash = "a" * 64
    base, shas, _, _ = _setup_hooks_story(js_repo, plan_hash)
    write_plan(js_repo, two_part, commit=False)
    head = shas[-1]

    # Without a full pass -> fails; with only --fast pass -> fails.
    assert contracts.pushed_part(js_repo.root, head) is None
    assert contracts.before_push(js_repo.root) is not None
    gate_runs.record_pass(js_repo.root, GateRun(BRANCH, 2, head, 100.0, fast=True, base=base))
    assert contracts.pushed_part(js_repo.root, head) is None
    assert contracts.review_receipt(contracts.evidence(js_repo.root, 2, base)).status == "fail"

    # Full pass at t=100 for part 2.
    gate_runs.record_pass(js_repo.root, GateRun(BRANCH, 2, head, 100.0, fast=False, base=base))
    assert contracts.pushed_part(js_repo.root, head) == 2

    # Reviewer with start only (no stop) -> fails.
    records.append(
        js_repo.root, Event(105.0, "start", "s", "cr0", "gauntlet-code-reviewer", BRANCH, head)
    )
    assert contracts.review_receipt(contracts.evidence(js_repo.root, 2, base)).status == "fail"

    # Resumed reviewer: earliest start at t=50 < 100, later start at t=110 -> fails.
    records.append(
        js_repo.root, Event(50.0, "start", "s", "cr1", "gauntlet-code-reviewer", BRANCH, head)
    )
    records.append(
        js_repo.root, Event(110.0, "start", "s", "cr1", "gauntlet-code-reviewer", BRANCH, head)
    )
    records.append(
        js_repo.root,
        Event(
            115.0,
            "receipt",
            "s",
            "cr1",
            "gauntlet-code-reviewer",
            BRANCH,
            head,
            role="code-reviewer",
            verdict="approved",
        ),
    )
    records.append(
        js_repo.root, Event(116.0, "stop", "s", "cr1", "gauntlet-code-reviewer", BRANCH, head)
    )
    r_resume = contracts.review_receipt(contracts.evidence(js_repo.root, 2, base))
    assert r_resume.status == "fail" and "before the passing gate" in r_resume.detail

    # Reviewer started after gate pass on wrong head or missing receipt -> fails.
    records.append(
        js_repo.root, Event(120.0, "start", "s", "cr2", "gauntlet-code-reviewer", BRANCH, "0" * 40)
    )
    records.append(
        js_repo.root, Event(121.0, "stop", "s", "cr2", "gauntlet-code-reviewer", BRANCH, head)
    )
    assert contracts.review_receipt(contracts.evidence(js_repo.root, 2, base)).status == "fail"
    records.append(
        js_repo.root, Event(122.0, "start", "s", "cr3", "gauntlet-code-reviewer", BRANCH, head)
    )
    records.append(
        js_repo.root, Event(123.0, "stop", "s", "cr3", "gauntlet-code-reviewer", BRANCH, head)
    )
    assert contracts.review_receipt(contracts.evidence(js_repo.root, 2, base)).status == "fail"

    # Fresh reviewer started at t=130 > 100 on HEAD with stop on HEAD and approved receipt -> PASS!
    records.append(
        js_repo.root, Event(130.0, "start", "s", "cr4", "gauntlet-code-reviewer", BRANCH, head)
    )
    records.append(
        js_repo.root,
        Event(
            131.0,
            "receipt",
            "s",
            "cr4",
            "gauntlet-code-reviewer",
            BRANCH,
            head,
            role="code-reviewer",
            verdict="approved",
        ),
    )
    records.append(
        js_repo.root, Event(132.0, "stop", "s", "cr4", "gauntlet-code-reviewer", BRANCH, head)
    )
    r_ok = contracts.review_receipt(contracts.evidence(js_repo.root, None, base))
    assert r_ok.status == "pass" and "part 2" in r_ok.detail
    assert contracts.before_push(js_repo.root) is not None
    retro_ledger.record(js_repo.root, RetroEntry(132.0, BRANCH, 2, head, 10.0, 0, 0, 0, 0, 0, 1))
    assert contracts.before_push(js_repo.root) is None

    # A later 'changes' receipt from the same reviewer supersedes an earlier 'approved' receipt.
    records.append(
        js_repo.root,
        Event(
            133.0,
            "receipt",
            "s",
            "cr4",
            "gauntlet-code-reviewer",
            BRANCH,
            head,
            role="code-reviewer",
            verdict="changes",
        ),
    )
    assert contracts.review_receipt(contracts.evidence(js_repo.root, None, base)).status == "fail"
    records.append(
        js_repo.root,
        Event(
            134.0,
            "receipt",
            "s",
            "cr4",
            "gauntlet-code-reviewer",
            BRANCH,
            head,
            role="code-reviewer",
            verdict="approved",
        ),
    )
    assert contracts.review_receipt(contracts.evidence(js_repo.root, None, base)).status == "pass"

    # S10: plan-blocker receipt under approved hash fails both checks; approving new plan clears it.
    episodes.add_handoff(
        js_repo.root,
        Handoff(
            140.0,
            BRANCH,
            2,
            "code-reviewer",
            "plan-blocker",
            "cr4",
            "plan gap",
            head,
            plan_hash,
            plan_hash,
        ),
        Memory(),
    )
    ev_blocked = contracts.evidence(js_repo.root, 2, base)
    assert (
        contracts.PLAN_BLOCKER_MSG
        in contracts.role_receipts(ev_blocked, _scope(js_repo, base)).detail
    )
    assert contracts.PLAN_BLOCKER_MSG in contracts.review_receipt(ev_blocked).detail

    h2 = "c" * 64
    approve(js_repo, BRANCH, planHash=h2)
    records.append(
        js_repo.root, Event(145.0, "stop", "s", "p2", "gauntlet-planner", BRANCH, head, h2)
    )
    for at, reviewer in ((146.0, "r3"), (148.0, "r4")):
        for event in _plan_review(at, reviewer, "approved", head, h2):
            records.append(js_repo.root, event)
    assert contracts.review_receipt(contracts.evidence(js_repo.root, 2, base)).status == "pass"

    # Unattributed commit fails review_receipt too.
    js_repo.write("src/extra.ts", "export const e = 1;\n")
    extra = js_repo.commit("Extra commit")
    gate_runs.record_pass(js_repo.root, GateRun(BRANCH, 2, extra, 200.0, fast=False, base=base))
    r_extra = contracts.review_receipt(contracts.evidence(js_repo.root, 2, base))
    assert r_extra.status == "fail" and f"unattributed-commit:{extra[:12]}" in r_extra.detail


def test_s14_agent_mode_distinct_sessions_and_detached_head(
    js_repo: Repo, monkeypatch: pytest.MonkeyPatch
) -> None:
    js_repo.story_branch(BRANCH)
    base = js_repo.git("merge-base", "HEAD", "origin/main").strip()
    head = js_repo.head()
    plan_hash = "d" * 64
    approve(js_repo, BRANCH, planHash=plan_hash)
    mem = Memory()

    # No planner -> fails.
    assert (
        contracts.role_receipts(
            contracts.evidence(js_repo.root, 1, base), _scope(js_repo, base)
        ).status
        == "fail"
    )
    # Planner done (plus earlier draft session p0), no plan-reviewer -> fails.
    episodes.add_handoff(
        js_repo.root,
        Handoff(9.0, BRANCH, 1, "planner", "done", "p0", "draft", head, "0" * 64, None),
        mem,
    )
    episodes.add_handoff(
        js_repo.root,
        Handoff(10.0, BRANCH, 1, "planner", "done", "p1", "plan", head, plan_hash, None),
        mem,
    )
    assert (
        contracts.role_receipts(
            contracts.evidence(js_repo.root, 1, base), _scope(js_repo, base)
        ).status
        == "fail"
    )
    # Earlier planner draft session p0 or current session p1 cannot act as plan-reviewer.
    episodes.add_handoff(
        js_repo.root,
        Handoff(19.0, BRANCH, 1, "plan-reviewer", "approved", "p0", "ok", head, plan_hash, None),
        mem,
    )
    episodes.add_handoff(
        js_repo.root,
        Handoff(20.0, BRANCH, 1, "plan-reviewer", "approved", "p1", "ok", head, plan_hash, None),
        mem,
    )
    assert (
        contracts.role_receipts(
            contracts.evidence(js_repo.root, 1, base), _scope(js_repo, base)
        ).status
        == "fail"
    )
    # Distinct sessions p2 and p3 -> passes with not-verified-by-host detail.
    for session in ("p2", "p3"):
        said = ("plan-reviewer", "approved", session, "ok", head, plan_hash, None)
        episodes.add_handoff(js_repo.root, Handoff(21.0, BRANCH, 1, *said), mem)
    r_agent = contracts.role_receipts(
        contracts.evidence(js_repo.root, 1, base), _scope(js_repo, base)
    )
    assert r_agent.status == "pass" and "not verified by the host" in r_agent.detail

    # Agent-mode review-receipt: requires full gate pass and distinct session from coder.
    gate_runs.record_pass(js_repo.root, GateRun(BRANCH, 1, head, 30.0, fast=False, base=base))
    assert contracts.review_receipt(contracts.evidence(js_repo.root, 1, base)).status == "fail"
    episodes.add_handoff(
        js_repo.root,
        Handoff(25.0, BRANCH, 1, "coder", "done", "c1", "coded", head, plan_hash, plan_hash),
        mem,
    )
    episodes.add_handoff(
        js_repo.root,
        Handoff(
            35.0, BRANCH, 1, "code-reviewer", "approved", "c1", "same", head, plan_hash, plan_hash
        ),
        mem,
    )
    assert contracts.review_receipt(contracts.evidence(js_repo.root, 1, base)).status == "fail"
    episodes.add_handoff(
        js_repo.root,
        Handoff(
            36.0, BRANCH, 1, "code-reviewer", "approved", "cr1", "lgtm", head, plan_hash, plan_hash
        ),
        mem,
    )
    r_rev = contracts.review_receipt(contracts.evidence(js_repo.root, 1, base))
    assert r_rev.status == "pass" and "part 1" in r_rev.detail

    # Agent-mode review_receipt fails when role_receipts fails (e.g. different approved plan hash).
    approve(js_repo, BRANCH, planHash="e" * 64)
    assert contracts.review_receipt(contracts.evidence(js_repo.root, 1, base)).status == "fail"

    # Detached HEAD and error branches for pushed_part / before_push / evidence.
    js_repo.git("checkout", "--detach", "HEAD")
    ev_det = contracts.evidence(js_repo.root, None, base)
    assert ev_det.branch == "" and contracts.review_receipt(ev_det).status == "fail"
    assert contracts.pushed_part(js_repo.root, head) is None
    assert contracts.evidence(js_repo.root, None, "0" * 40).commits == ()

    def _bad_key(*_a: object, **_kw: object) -> tuple[str, int]:
        raise UsageError("bad")

    def _no_git(*_a: object, **_kw: object) -> None:
        return None

    js_repo.git("switch", BRANCH)
    monkeypatch.setattr(story, "key", _bad_key)
    assert contracts.pushed_part(js_repo.root, head) is None

    monkeypatch.setattr(git_ops, "try_git", _no_git)
    assert contracts.before_push(js_repo.root) == "no HEAD commit"


def test_default_base_missing_fails_closed_for_push_and_review_receipt(js_repo: Repo) -> None:
    js_repo.story_branch(BRANCH)
    head = js_repo.head()
    plan_hash = "e" * 64
    approve(js_repo, BRANCH, planHash=plan_hash)
    mem = Memory()
    episodes.add_handoff(
        js_repo.root,
        Handoff(10.0, BRANCH, 1, "planner", "done", "p1", "plan", head, plan_hash, None),
        mem,
    )
    for session in ("p2", "p3"):
        said = ("plan-reviewer", "approved", session, "ok", head, plan_hash, None)
        episodes.add_handoff(js_repo.root, Handoff(20.0, BRANCH, 1, *said), mem)
    gate_runs.record_pass(js_repo.root, GateRun(BRANCH, 1, head, 30.0, fast=False, base=""))
    episodes.add_handoff(
        js_repo.root,
        Handoff(
            40.0, BRANCH, 1, "code-reviewer", "approved", "cr1", "ok", head, plan_hash, plan_hash
        ),
        mem,
    )
    js_repo.git("update-ref", "-d", "refs/remotes/origin/main")

    assert contracts.default_base(js_repo.root) is None
    pushable: Callable[[Path, str, str], list[GateRun]] = vars(contracts)["_pushable_runs"]
    assert pushable(js_repo.root, BRANCH, head) == []
    assert contracts.pushed_part(js_repo.root, head) is None
    assert contracts.review_receipt(contracts.evidence(js_repo.root, 1, "")).status == "fail"


def test_hooks_mode_exempts_regular_plan_only_commits_and_rejects_non_plan_variants(
    js_repo: Repo,
) -> None:
    plan_hash = "b" * 64
    base, _shas, _, _ = _setup_hooks_story(js_repo, plan_hash)

    # Regular 100644 plan-only commit is exempt from coder attribution.
    js_repo.write(".gauntlet/plan.md", "# Plan v1\n")
    js_repo.git("add", "--", ".gauntlet/plan.md")
    js_repo.git("commit", "--only", "-m", "Commit plan", "--", ".gauntlet/plan.md")
    ev_regular = replace(contracts.evidence(js_repo.root, 1, base), mode="hooks")
    res_regular = contracts.role_receipts(ev_regular, _scope(js_repo, base))
    assert res_regular.status == "pass"
    assert "2 commits by gauntlet-coder (hooks)" in res_regular.detail

    # Executable 100755 regular plan-only commit is also exempt.
    plan_path = js_repo.root / ".gauntlet" / "plan.md"
    plan_path.chmod(0o755)
    js_repo.git("add", "--", ".gauntlet/plan.md")
    js_repo.git("commit", "--only", "-m", "Chmod plan", "--", ".gauntlet/plan.md")
    ev_exec = replace(contracts.evidence(js_repo.root, 1, base), mode="hooks")
    assert contracts.role_receipts(ev_exec, _scope(js_repo, base)).status == "pass"

    # Empty commit is NOT exempt.
    good_head = js_repo.head()
    js_repo.git("commit", "--allow-empty", "-m", "Empty commit")
    ev_empty = replace(contracts.evidence(js_repo.root, 1, base), mode="hooks")
    assert contracts.role_receipts(ev_empty, _scope(js_repo, base)).status == "fail"
    js_repo.git("reset", "--hard", good_head)

    # Mixed plan + source commit is NOT exempt.
    js_repo.write(".gauntlet/plan.md", "# Plan v2\n")
    js_repo.write("src/extra.ts", "export const x = 1;\n")
    js_repo.commit("Mixed plan and code")
    ev_mixed = replace(contracts.evidence(js_repo.root, 1, base), mode="hooks")
    assert contracts.role_receipts(ev_mixed, _scope(js_repo, base)).status == "fail"
    js_repo.git("reset", "--hard", good_head)

    # Deleting .gauntlet/plan.md is NOT exempt.
    js_repo.git("rm", "--quiet", ".gauntlet/plan.md")
    js_repo.commit("Delete plan")
    ev_del = replace(contracts.evidence(js_repo.root, 1, base), mode="hooks")
    assert contracts.role_receipts(ev_del, _scope(js_repo, base)).status == "fail"
    js_repo.git("reset", "--hard", good_head)

    # Symlink .gauntlet/plan.md (mode 120000) is NOT exempt.
    plan_path.unlink()
    plan_path.symlink_to("../README.md")
    js_repo.git("add", "--", ".gauntlet/plan.md")
    js_repo.git("commit", "--only", "-m", "Symlink plan", "--", ".gauntlet/plan.md")
    ev_sym = replace(contracts.evidence(js_repo.root, 1, base), mode="hooks")
    assert contracts.role_receipts(ev_sym, _scope(js_repo, base)).status == "fail"
    js_repo.git("reset", "--hard", good_head)

    # Rename another file to .gauntlet/plan.md is NOT exempt (--no-renames sees 2 paths).
    js_repo.git("mv", "-f", "README.md", ".gauntlet/plan.md")
    js_repo.commit("Rename README to plan")
    ev_mv = replace(contracts.evidence(js_repo.root, 1, base), mode="hooks")
    assert contracts.role_receipts(ev_mv, _scope(js_repo, base)).status == "fail"


def test_hooks_plan_only_commit_does_not_exempt_ignored_submodule_change(js_repo: Repo) -> None:
    plan_hash = "c" * 64
    base, _shas, _, _ = _setup_hooks_story(js_repo, plan_hash)
    sub_sha1 = js_repo.head()

    # Seed a submodule gitlink with ignore = all in .gitmodules (attributed to coder).
    js_repo.write(
        ".gitmodules", '[submodule "sub"]\n\tpath = sub\n\turl = https://x.test/s\n\tignore = all\n'
    )
    js_repo.git("add", "--", ".gitmodules")
    js_repo.git("update-index", "--add", "--cacheinfo", f"160000,{sub_sha1},sub")
    js_repo.git("commit", "-m", "Add ignored submodule")
    seed_sha = js_repo.head()
    records.append(
        js_repo.root,
        Event(
            31.0,
            "commits",
            "s",
            "c1",
            "gauntlet-coder",
            BRANCH,
            seed_sha,
            commits=((seed_sha, ""),),
        ),
    )

    # Unattributed commit touching .gauntlet/plan.md AND bumping the ignore=all submodule.
    js_repo.write(".gauntlet/plan.md", "# Plan\n")
    js_repo.git("add", "--", ".gauntlet/plan.md")
    js_repo.git("update-index", "--cacheinfo", f"160000,{base},sub")
    js_repo.git("commit", "-m", "Plan plus hidden submodule bump")

    ev = replace(contracts.evidence(js_repo.root, 1, base), mode="hooks")
    res = contracts.role_receipts(ev, _scope(js_repo, base))
    assert res.status == "fail"
    assert "unattributed-commit:" in res.detail


def test_before_push_and_evidence_handle_stale_merged_plan_on_main(js_repo: Repo) -> None:
    stale_plan = plan_text(
        "  Scenario: S1 — old\n    Then ok\n",
        ["tests/a.test.ts"],
        ["src/cart.ts"],
        branch="feat/old-story",
    )
    js_repo.write(".gauntlet/plan.md", stale_plan)
    js_repo.git("add", "--", ".gauntlet/plan.md")
    js_repo.git("commit", "--only", "-m", "Merge old plan", "--", ".gauntlet/plan.md")
    js_repo.git("push", "origin", "main")
    base = js_repo.head()

    js_repo.story_branch("feat/new-story")
    js_repo.write("src/cart.ts", "export const v = 2;\n")
    head = js_repo.commit("Work on new story")
    gate_runs.record_pass(js_repo.root, GateRun("feat/new-story", 2, head, 10.0, False, base=base))

    assert contracts.pushed_part(js_repo.root, head) == 2
    ev = contracts.evidence(js_repo.root, 2, base)
    assert (ev.branch, ev.part) == ("feat/new-story", 2)
    err = contracts.before_push(js_repo.root)
    assert err == "plan not approved yet"


def _ep_row(branch: str = BRANCH, part: int = 1, lessons: tuple[str, ...] = ()) -> str:
    row = {
        "v": 1,
        "branch": branch,
        "part": part,
        "task_type": "feature",
        "files": ["src/tax.ts", "src/fee.ts"],
        "outcome": "pass",
        "episodes_raw": 1,
        "changes": 0,
        "lessons": list(lessons),
        "prs": [],
    }
    return json.dumps(row, sort_keys=True) + "\n"


def test_s611_verified_episodes_only_tail_commit_walks_back_and_fails_closed(
    js_repo: Repo, fake_time: FakeTime
) -> None:
    plan_hash = "d" * 64
    base, shas, _, _ = _setup_hooks_story(js_repo, plan_hash)
    h1 = shas[-1]
    pass_at = fake_time.at - 30.0
    h1_pass = GateRun(BRANCH, 1, h1, pass_at, fast=False, base=base)
    gate_runs.record_pass(js_repo.root, h1_pass)
    records.append(
        js_repo.root,
        Event(pass_at + 5.0, "start", "s", "cr1", "gauntlet-code-reviewer", BRANCH, h1),
    )
    records.append(
        js_repo.root,
        Event(
            pass_at + 10.0,
            "receipt",
            "s",
            "cr1",
            "gauntlet-code-reviewer",
            BRANCH,
            h1,
            role="code-reviewer",
            verdict="approved",
        ),
    )
    records.append(
        js_repo.root,
        Event(pass_at + 15.0, "stop", "s", "cr1", "gauntlet-code-reviewer", BRANCH, h1),
    )
    retro_ledger.record(
        js_repo.root, RetroEntry(pass_at + 20.0, BRANCH, 1, h1, 10.0, 0, 0, 0, 0, 0, 2)
    )

    # Existing H1 flow with dirty .gauntlet/memory/episodes.jsonl still passes.
    js_repo.write(".gauntlet/memory/episodes.jsonl", _ep_row())
    assert contracts.review_receipt(contracts.evidence(js_repo.root, 1, base)).status == "pass"
    assert contracts.before_push(js_repo.root) is None

    # Commit H2 touching ONLY regular file .gauntlet/memory/episodes.jsonl.
    js_repo.git("add", "--", ".gauntlet/memory/episodes.jsonl")
    js_repo.git(
        "commit",
        "--only",
        "-m",
        "chore(memory): record retro",
        "--",
        ".gauntlet/memory/episodes.jsonl",
    )
    h2 = js_repo.head()

    # Re-running gate (full or --fast) at H2 preserves H1's full pass.
    gate_runs.record_pass(
        js_repo.root, GateRun(BRANCH, 1, h2, pass_at + 25.0, fast=True, base=base)
    )
    gate_runs.record_pass(
        js_repo.root, GateRun(BRANCH, 1, h2, pass_at + 26.0, fast=False, base=base)
    )
    assert gate_runs.last_pass(js_repo.root, BRANCH, 1) == h1_pass

    # pushed_part, role_receipts (hooks), review_receipt, and before_push walk back to H1.
    assert contracts.pushed_part(js_repo.root, h2) == 1
    ev_h2 = contracts.evidence(js_repo.root, 1, base)
    assert contracts.role_receipts(ev_h2, _scope(js_repo, base)).status == "pass"
    assert contracts.review_receipt(ev_h2).status == "pass"
    assert contracts.before_push(js_repo.root) is None

    # Dirty .gauntlet/memory/episodes.jsonl on H2 fails closed.
    js_repo.write(".gauntlet/memory/episodes.jsonl", _ep_row(lessons=("uncommitted edit",)))
    assert contracts.pushed_part(js_repo.root, h2) is None
    assert contracts.review_receipt(contracts.evidence(js_repo.root, 1, base)).status == "fail"
    assert contracts.before_push(js_repo.root) is not None
    js_repo.git("checkout", "--", ".gauntlet/memory/episodes.jsonl")

    # H2 touching lessons.md fails closed.
    js_repo.git("reset", "--hard", h1)
    js_repo.write(".gauntlet/memory/lessons.md", "# Lessons\n")
    h_lessons = js_repo.commit("Touch lessons")
    assert contracts.pushed_part(js_repo.root, h_lessons) is None
    ev_l = contracts.evidence(js_repo.root, 1, base)
    assert contracts.role_receipts(ev_l, _scope(js_repo, base)).status == "fail"
    assert contracts.review_receipt(ev_l).status == "fail"
    assert contracts.before_push(js_repo.root) is not None

    # H2 touching episodes.jsonl + another file fails closed.
    js_repo.git("reset", "--hard", h1)
    js_repo.write(".gauntlet/memory/episodes.jsonl", _ep_row())
    js_repo.write("src/sneak.ts", "export const sneak = 1;\n")
    h_mixed = js_repo.commit("Mixed episodes and code")
    assert contracts.pushed_part(js_repo.root, h_mixed) is None
    ev_m = contracts.evidence(js_repo.root, 1, base)
    assert contracts.role_receipts(ev_m, _scope(js_repo, base)).status == "fail"
    assert contracts.review_receipt(ev_m).status == "fail"
    assert contracts.before_push(js_repo.root) is not None

    # H2 failing repo-memory (forged row for another branch) fails closed.
    js_repo.git("reset", "--hard", h1)
    js_repo.write(".gauntlet/memory/episodes.jsonl", _ep_row(branch="feat/other"))
    h_bad_mem = js_repo.commit("Forged episode row")
    assert contracts.pushed_part(js_repo.root, h_bad_mem) is None
    ev_bm = contracts.evidence(js_repo.root, 1, base)
    assert contracts.role_receipts(ev_bm, _scope(js_repo, base)).status == "fail"
    assert contracts.review_receipt(ev_bm).status == "fail"
    assert contracts.before_push(js_repo.root) is not None

    # H2 leaking a secret in episodes.jsonl fails closed.
    js_repo.git("reset", "--hard", h1)
    leaked = "ghp_" + "A" * 36
    js_repo.write(".gauntlet/memory/episodes.jsonl", _ep_row(lessons=(f"token {leaked}",)))
    h_secret = js_repo.commit("Leaked secret in episodes")
    assert contracts.pushed_part(js_repo.root, h_secret) is None
    ev_sec = contracts.evidence(js_repo.root, 1, base)
    assert contracts.role_receipts(ev_sec, _scope(js_repo, base)).status == "fail"
    assert contracts.review_receipt(ev_sec).status == "fail"
    assert contracts.before_push(js_repo.root) is not None

    # H2 committing a symlink episodes.jsonl (mode 120000) fails closed.
    js_repo.git("reset", "--hard", h1)
    ep_file = js_repo.root / ".gauntlet" / "memory" / "episodes.jsonl"
    ep_file.parent.mkdir(parents=True, exist_ok=True)
    ep_file.symlink_to("../../README.md")
    js_repo.git("add", "--", ".gauntlet/memory/episodes.jsonl")
    js_repo.git(
        "commit", "--only", "-m", "Symlink episodes", "--", ".gauntlet/memory/episodes.jsonl"
    )
    h_sym = js_repo.head()
    assert contracts.pushed_part(js_repo.root, h_sym) is None
    ev_sym = contracts.evidence(js_repo.root, 1, base)
    assert contracts.role_receipts(ev_sym, _scope(js_repo, base)).status == "fail"
    assert contracts.review_receipt(ev_sym).status == "fail"
    assert contracts.before_push(js_repo.root) is not None

    # H2 renaming another file to episodes.jsonl fails closed (--no-renames sees 2 paths).
    js_repo.git("reset", "--hard", h1)
    ep_file.parent.mkdir(parents=True, exist_ok=True)
    js_repo.git("mv", "README.md", ".gauntlet/memory/episodes.jsonl")
    h_mv = js_repo.commit("Rename README to episodes")
    assert contracts.pushed_part(js_repo.root, h_mv) is None
    ev_mv = contracts.evidence(js_repo.root, 1, base)
    assert contracts.role_receipts(ev_mv, _scope(js_repo, base)).status == "fail"
    assert contracts.review_receipt(ev_mv).status == "fail"
    assert contracts.before_push(js_repo.root) is not None
