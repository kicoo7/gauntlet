import hashlib
import json
import subprocess
from collections.abc import Callable
from pathlib import Path

import pytest

from gauntlet.agents.shared import contracts, records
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
from tests.conftest import Repo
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
    records.append(
        repo.root,
        Event(
            20.0,
            "receipt",
            "s",
            "r1",
            "gauntlet-plan-reviewer",
            BRANCH,
            base,
            role="plan-reviewer",
            verdict="approved",
        ),
    )
    records.append(
        repo.root, Event(21.0, "stop", "s", "r1", "gauntlet-plan-reviewer", BRANCH, base, plan_hash)
    )
    pairs = tuple((sha, _patch_id(repo, sha)) for sha in shas)
    records.append(
        repo.root,
        Event(30.0, "commits", "s", "c1", "gauntlet-coder", BRANCH, shas[-1], commits=pairs),
    )
    return base, shas, settings, agent


def test_protocol_config_validation_and_effective_mode(js_repo: Repo) -> None:
    assert config.Protocol().receipts == "agent"
    assert contracts.effective_mode(js_repo.root) == "agent"

    publish(js_repo, {".gauntlet.json": json.dumps({"protocol": {"receipts": "hooks"}}) + "\n"})
    assert contracts.effective_mode(js_repo.root) == "hooks"
    js_repo.write(".gauntlet.json", json.dumps({"protocol": {"receipts": "agent"}}) + "\n")
    assert contracts.effective_mode(js_repo.root) == "hooks"

    publish(js_repo, {".gauntlet.json": json.dumps({"protocol": {"receipts": "agent"}}) + "\n"})
    assert contracts.effective_mode(js_repo.root) == "agent"
    _install(js_repo)
    assert contracts.effective_mode(js_repo.root) == "hooks"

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
    assert "gauntlet-plan-reviewer r1" in res.detail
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
    assert r4.status == "fail" and "approved plan was not reviewed" in r4.detail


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
    write_plan(js_repo, two_part)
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
    records.append(
        js_repo.root,
        Event(
            146.0,
            "receipt",
            "s",
            "r2",
            "gauntlet-plan-reviewer",
            BRANCH,
            head,
            role="plan-reviewer",
            verdict="approved",
        ),
    )
    records.append(
        js_repo.root, Event(147.0, "stop", "s", "r2", "gauntlet-plan-reviewer", BRANCH, head, h2)
    )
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
    # Distinct session p2 -> passes with not-verified-by-host detail.
    episodes.add_handoff(
        js_repo.root,
        Handoff(21.0, BRANCH, 1, "plan-reviewer", "approved", "p2", "ok", head, plan_hash, None),
        mem,
    )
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
    episodes.add_handoff(
        js_repo.root,
        Handoff(20.0, BRANCH, 1, "plan-reviewer", "approved", "p2", "ok", head, plan_hash, None),
        mem,
    )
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
