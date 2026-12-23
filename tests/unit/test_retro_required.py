import hashlib
import json
from pathlib import Path

import pytest

from gauntlet.agents.shared import contracts, records
from gauntlet.agents.shared.records import Event, Install
from gauntlet.core import config, state
from gauntlet.gate import gate
from gauntlet.memory import episodes, gate_runs, retro, retro_ledger
from gauntlet.memory.episodes import Handoff
from gauntlet.memory.gate_runs import GateRun
from gauntlet.memory.retro_ledger import RetroEntry
from tests.conftest import FakeTime, Repo, RunCli
from tests.hook_calls import guard, own_home, pre_tool
from tests.stories import BRANCH, approve

COMMAND = "/opt/bin/gauntlet-next guard"
HOOKS = {"PreToolUse": [{"matcher": "Bash", "hooks": [{"type": "command", "command": COMMAND}]}]}
PUSH_PR_CMDS = ("git push -u origin feat/cart", "gh pr create --fill")
ALL_PUSH_CMDS = (*PUSH_PR_CMDS, "gh pr ready 1")


@pytest.fixture(autouse=True)
def home(monkeypatch: pytest.MonkeyPatch, tmp_path_factory: pytest.TempPathFactory) -> Path:
    return own_home(monkeypatch, tmp_path_factory)


def _tick(fake_time: FakeTime, seconds: float = 10.0) -> float:
    fake_time.at += seconds
    return fake_time.at


def _install_hooks(repo: Repo) -> None:
    settings = repo.root / ".claude" / "settings.local.json"
    settings.parent.mkdir(parents=True, exist_ok=True)
    settings.write_text(json.dumps({"hooks": HOOKS}), encoding="utf-8")
    agent = repo.root / ".claude" / "agents" / "gauntlet-coder.md"
    agent.parent.mkdir(parents=True, exist_ok=True)
    agent.write_text("# coder\n", encoding="utf-8")
    digest = records.hooks_digest(settings, COMMAND)
    assert digest
    records.write_install(
        repo.root,
        Install(
            1.0,
            COMMAND,
            str(settings),
            {str(agent): hashlib.sha256(agent.read_bytes()).hexdigest()},
            digest,
        ),
    )


def _setup_hooks_story(repo: Repo, fake_time: FakeTime) -> tuple[str, str, str]:
    repo.story_branch(BRANCH)
    base = repo.git("merge-base", "HEAD", "origin/main").strip()
    _install_hooks(repo)
    plan_hash = "a" * 64
    approve(repo, BRANCH, planHash=plan_hash)
    repo.write("src/tax.ts", "export const tax = 1;\n")
    sha = repo.commit("Add tax")
    records.append(
        repo.root,
        Event(_tick(fake_time), "stop", "s", "p1", "gauntlet-planner", BRANCH, base, plan_hash),
    )
    records.append(
        repo.root,
        Event(
            _tick(fake_time),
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
        repo.root,
        Event(
            _tick(fake_time), "stop", "s", "r1", "gauntlet-plan-reviewer", BRANCH, base, plan_hash
        ),
    )
    records.append(
        repo.root,
        Event(
            _tick(fake_time),
            "commits",
            "s",
            "c1",
            "gauntlet-coder",
            BRANCH,
            sha,
            commits=((sha, ""),),
        ),
    )
    return base, sha, plan_hash


def _setup_agent_story(repo: Repo, fake_time: FakeTime) -> tuple[str, str, str]:
    repo.story_branch(BRANCH)
    base = repo.git("merge-base", "HEAD", "origin/main").strip()
    plan_hash = "b" * 64
    approve(repo, BRANCH, planHash=plan_hash)
    repo.write("src/tax.ts", "export const tax = 1;\n")
    sha = repo.commit("Add tax")
    mem = config.Memory()
    episodes.add_handoff(
        repo.root,
        Handoff(_tick(fake_time), BRANCH, 1, "planner", "done", "p1", "plan", sha, plan_hash, None),
        mem,
    )
    episodes.add_handoff(
        repo.root,
        Handoff(
            _tick(fake_time),
            BRANCH,
            1,
            "plan-reviewer",
            "approved",
            "p2",
            "ok",
            sha,
            plan_hash,
            None,
        ),
        mem,
    )
    episodes.add_handoff(
        repo.root,
        Handoff(
            _tick(fake_time), BRANCH, 1, "coder", "done", "c1", "coded", sha, plan_hash, plan_hash
        ),
        mem,
    )
    return base, sha, plan_hash


def _setup_story(repo: Repo, fake_time: FakeTime, mode: str) -> tuple[str, str, str]:
    if mode == "hooks":
        return _setup_hooks_story(repo, fake_time)
    return _setup_agent_story(repo, fake_time)


def _add_hooks_review(repo: Repo, fake_time: FakeTime, sha: str, aid: str) -> float:
    records.append(
        repo.root, Event(_tick(fake_time), "start", "s", aid, "gauntlet-code-reviewer", BRANCH, sha)
    )
    receipt_at = _tick(fake_time)
    records.append(
        repo.root,
        Event(
            receipt_at,
            "receipt",
            "s",
            aid,
            "gauntlet-code-reviewer",
            BRANCH,
            sha,
            role="code-reviewer",
            verdict="approved",
        ),
    )
    records.append(
        repo.root, Event(_tick(fake_time), "stop", "s", aid, "gauntlet-code-reviewer", BRANCH, sha)
    )
    return receipt_at


def _add_agent_review(
    repo: Repo, fake_time: FakeTime, sha: str, plan_hash: str, session: str, part: int = 1
) -> float:
    at = _tick(fake_time)
    episodes.add_handoff(
        repo.root,
        Handoff(
            at,
            BRANCH,
            part,
            "code-reviewer",
            "approved",
            session,
            "lgtm",
            sha,
            plan_hash,
            plan_hash,
        ),
        config.Memory(),
    )
    return at


def _add_review(
    repo: Repo, fake_time: FakeTime, mode: str, sha: str, plan_hash: str, who: str
) -> float:
    if mode == "hooks":
        return _add_hooks_review(repo, fake_time, sha, who)
    return _add_agent_review(repo, fake_time, sha, plan_hash, who)


def _record_retro(repo: Repo, at: float, head: str, branch: str = BRANCH, part: int = 1) -> None:
    retro_ledger.record(repo.root, RetroEntry(at, branch, part, head, 10.0, 0, 0, 0, 0, 0, 1))


def _assert_blocked(
    repo: Repo,
    run_cli: RunCli,
    monkeypatch: pytest.MonkeyPatch,
    cmds: tuple[str, ...] = PUSH_PR_CMDS,
) -> str:
    reason = contracts.before_push(repo.root)
    assert reason is not None
    for cmd in cmds:
        res = guard(run_cli, monkeypatch, pre_tool(repo.root, "Bash", command=cmd), repo.root)
        assert res.code == 2, cmd
    return reason


def _assert_allowed(
    repo: Repo,
    run_cli: RunCli,
    monkeypatch: pytest.MonkeyPatch,
    cmds: tuple[str, ...] = PUSH_PR_CMDS,
) -> None:
    assert contracts.before_push(repo.root) is None
    for cmd in cmds:
        res = guard(run_cli, monkeypatch, pre_tool(repo.root, "Bash", command=cmd), repo.root)
        assert res.code == 0, cmd


def _raw_entry(head: str, at: object, part: object = 1) -> dict[str, object]:
    return {
        "v": 1,
        "at": at,
        "branch": BRANCH,
        "part": part,
        "head": head,
        "durationS": 5.0,
        "attempts": 0,
        "tokens": 0,
        "denials": 0,
        "failures": 0,
        "escapedBugs": 0,
        "diffLines": 1,
        "anomalies": [],
    }


def _bad_retro_payloads(head: str, now: float) -> list[bytes]:
    valid_json = json.dumps(_raw_entry(head, now))
    return [
        b'{"v": 1, "at": ',
        b"\xff\xfe\n",
        json.dumps({"v": 1, "at": now, "branch": BRANCH, "part": 1, "head": head}).encode(),
        json.dumps({**_raw_entry(head, now), "head": 12345}).encode(),
        json.dumps(_raw_entry(head, now, part=True)).encode(),
        json.dumps(_raw_entry(head, now, part="1")).encode(),
        valid_json.replace(f'"at": {now}', '"at": NaN').encode(),
        valid_json.replace(f'"at": {now}', '"at": Infinity').encode(),
        json.dumps(_raw_entry(head, True)).encode(),
        json.dumps(_raw_entry(head, now + 60.0)).encode(),
    ]


def test_s1_missing_retro_blocks_push_and_pr(
    js_repo: Repo, run_cli: RunCli, monkeypatch: pytest.MonkeyPatch, fake_time: FakeTime
) -> None:
    base, sha, _ = _setup_hooks_story(js_repo, fake_time)
    gate_runs.record_pass(
        js_repo.root, GateRun(BRANCH, 1, sha, _tick(fake_time), fast=False, base=base)
    )
    _add_hooks_review(js_repo, fake_time, sha, "cr1")

    reason = _assert_blocked(js_repo, run_cli, monkeypatch, ALL_PUSH_CMDS)
    assert "gauntlet-next retro --part 1" in reason


@pytest.mark.parametrize("mode", ["hooks", "agent"])
def test_s2_premature_retro_before_gate_fast_or_review_is_blocked(
    js_repo: Repo,
    run_cli: RunCli,
    monkeypatch: pytest.MonkeyPatch,
    fake_time: FakeTime,
    mode: str,
) -> None:
    base, sha, plan_hash = _setup_story(js_repo, fake_time, mode)

    # Retro after --fast gate only is blocked.
    gate_runs.record_pass(
        js_repo.root, GateRun(BRANCH, 1, sha, _tick(fake_time), fast=True, base=base)
    )
    _tick(fake_time)
    assert run_cli("retro", "--part", "1", cwd=js_repo.root).code == 0
    _assert_blocked(js_repo, run_cli, monkeypatch)

    # Full gate and review run AFTER that retro -> still blocked because retro predates gate/review.
    gate_runs.record_pass(
        js_repo.root, GateRun(BRANCH, 1, sha, _tick(fake_time), fast=False, base=base)
    )
    _add_review(js_repo, fake_time, mode, sha, plan_hash, "cr1")
    _assert_blocked(js_repo, run_cli, monkeypatch)

    # Retro after a newer full gate pass, but BEFORE a fresh code review -> still blocked.
    gate_runs.record_pass(
        js_repo.root, GateRun(BRANCH, 1, sha, _tick(fake_time), fast=False, base=base)
    )
    _tick(fake_time)
    assert run_cli("retro", "--part", "1", cwd=js_repo.root).code == 0
    _add_review(js_repo, fake_time, mode, sha, plan_hash, "cr2")
    _assert_blocked(js_repo, run_cli, monkeypatch)

    # Re-running retro after full gate and code review unlocks push and PR.
    _tick(fake_time)
    assert run_cli("retro", "--part", "1", cwd=js_repo.root).code == 0
    _assert_allowed(js_repo, run_cli, monkeypatch)


@pytest.mark.parametrize("mode", ["hooks", "agent"])
def test_s3_premature_retro_between_reviewer_1_and_reviewer_2_is_blocked(
    js_repo: Repo,
    run_cli: RunCli,
    monkeypatch: pytest.MonkeyPatch,
    fake_time: FakeTime,
    mode: str,
) -> None:
    base, sha, plan_hash = _setup_story(js_repo, fake_time, mode)
    gate_runs.record_pass(
        js_repo.root, GateRun(BRANCH, 1, sha, _tick(fake_time), fast=False, base=base)
    )
    _add_review(js_repo, fake_time, mode, sha, plan_hash, "cr1")
    _tick(fake_time)
    assert run_cli("retro", "--part", "1", cwd=js_repo.root).code == 0

    # Tier-2 second reviewer approves after retro ran -> retro is now stale vs latest reviewer.
    _add_review(js_repo, fake_time, mode, sha, plan_hash, "cr2")
    _assert_blocked(js_repo, run_cli, monkeypatch)

    # Re-running retro after Reviewer #2 approves unlocks push and PR.
    _tick(fake_time)
    assert run_cli("retro", "--part", "1", cwd=js_repo.root).code == 0
    _assert_allowed(js_repo, run_cli, monkeypatch)


def test_s4_stale_head_wrong_branch_or_wrong_part_retro_is_blocked(
    js_repo: Repo, run_cli: RunCli, monkeypatch: pytest.MonkeyPatch, fake_time: FakeTime
) -> None:
    base, sha1, _ = _setup_hooks_story(js_repo, fake_time)
    gate_runs.record_pass(
        js_repo.root, GateRun(BRANCH, 1, sha1, _tick(fake_time), fast=False, base=base)
    )
    _add_hooks_review(js_repo, fake_time, sha1, "cr1")
    _tick(fake_time)
    assert run_cli("retro", "--part", "1", cwd=js_repo.root).code == 0
    _assert_allowed(js_repo, run_cli, monkeypatch)

    # Advance HEAD to sha2 with fresh gate + review, but retro.jsonl only has sha1.
    js_repo.write("src/more.ts", "export const more = 2;\n")
    sha2 = js_repo.commit("Add more")
    records.append(
        js_repo.root,
        Event(
            _tick(fake_time),
            "commits",
            "s",
            "c1",
            "gauntlet-coder",
            BRANCH,
            sha2,
            commits=((sha2, ""),),
        ),
    )
    gate_runs.record_pass(
        js_repo.root, GateRun(BRANCH, 1, sha2, _tick(fake_time), fast=False, base=base)
    )
    _add_hooks_review(js_repo, fake_time, sha2, "cr2")
    _assert_blocked(js_repo, run_cli, monkeypatch)

    # Wrong branch entry on sha2 -> still blocked.
    _record_retro(js_repo, _tick(fake_time), sha2, branch="feat/other", part=1)
    _assert_blocked(js_repo, run_cli, monkeypatch)

    # Wrong part entry on sha2 -> still blocked.
    _record_retro(js_repo, _tick(fake_time), sha2, branch=BRANCH, part=2)
    _assert_blocked(js_repo, run_cli, monkeypatch)


def test_s5_corrupt_unreadable_malformed_or_future_retro_fails_closed(
    js_repo: Repo, run_cli: RunCli, monkeypatch: pytest.MonkeyPatch, fake_time: FakeTime
) -> None:
    base, sha, _ = _setup_hooks_story(js_repo, fake_time)
    gate_runs.record_pass(
        js_repo.root, GateRun(BRANCH, 1, sha, _tick(fake_time), fast=False, base=base)
    )
    _add_hooks_review(js_repo, fake_time, sha, "cr1")
    _tick(fake_time)

    ledger = retro_ledger.ledger_file(js_repo.root)
    ledger.parent.mkdir(parents=True, exist_ok=True)
    for raw in _bad_retro_payloads(sha, state.now()):
        ledger.write_bytes(raw)
        _assert_blocked(js_repo, run_cli, monkeypatch)

    ledger.unlink()
    ledger.mkdir()
    try:
        _assert_blocked(js_repo, run_cli, monkeypatch)
    finally:
        ledger.rmdir()


def test_s6_guard_blocks_direct_write_edit_symlink_and_bash_forgery_of_retro_jsonl(
    js_repo: Repo, run_cli: RunCli, monkeypatch: pytest.MonkeyPatch, fake_time: FakeTime
) -> None:
    _, sha, _ = _setup_hooks_story(js_repo, fake_time)
    _record_retro(js_repo, _tick(fake_time), sha)
    ledger = retro_ledger.ledger_file(js_repo.root)
    link = js_repo.root / "retro-link.jsonl"
    link.symlink_to(ledger)

    calls = (
        pre_tool(js_repo.root, "Write", file_path=str(ledger), content="{}\n"),
        pre_tool(js_repo.root, "Edit", file_path=str(ledger), old_string="{", new_string="{"),
        pre_tool(js_repo.root, "Write", file_path=str(link), content="{}\n"),
        pre_tool(js_repo.root, "Edit", file_path=str(link), old_string="{", new_string="{"),
        pre_tool(js_repo.root, "Bash", command=f"echo '{{}}' >> {ledger}"),
    )
    try:
        for call in calls:
            res = guard(run_cli, monkeypatch, call, js_repo.root)
            assert res.code == 2, call
    finally:
        link.unlink()


def test_s7_passing_review_receipt_gate_directs_agent_to_run_retro_before_pushing(
    js_repo: Repo, run_cli: RunCli, fake_time: FakeTime
) -> None:
    base, sha, _ = _setup_hooks_story(js_repo, fake_time)
    gate_runs.record_pass(
        js_repo.root, GateRun(BRANCH, 1, sha, _tick(fake_time), fast=False, base=base)
    )
    _add_hooks_review(js_repo, fake_time, sha, "cr1")

    verdict = gate.run(
        js_repo.root, config.load(js_repo.root), gate.Options(only=contracts.REVIEW_RECEIPT)
    )
    assert verdict.ok
    assert "gauntlet-next retro --part" in verdict.next_step

    cli_res = run_cli("gate", "--only", contracts.REVIEW_RECEIPT, cwd=js_repo.root)
    assert cli_res.code == 0
    assert "gauntlet-next retro --part" in cli_res.err


def test_s8_honest_end_to_end_flow_unlocks_push_and_pr_after_plain_or_json_retro(
    js_repo: Repo, run_cli: RunCli, monkeypatch: pytest.MonkeyPatch, fake_time: FakeTime
) -> None:
    base, sha, _ = _setup_hooks_story(js_repo, fake_time)
    pass_at = _tick(fake_time)
    gate_runs.record_pass(js_repo.root, GateRun(BRANCH, 1, sha, pass_at, fast=False, base=base))
    review_at = _add_hooks_review(js_repo, fake_time, sha, "cr1")

    rev_res = run_cli("gate", "--only", contracts.REVIEW_RECEIPT, cwd=js_repo.root)
    assert rev_res.code == 0
    assert "gauntlet-next retro --part" in rev_res.err
    _assert_blocked(js_repo, run_cli, monkeypatch, ALL_PUSH_CMDS)

    _tick(fake_time)
    plain = run_cli("retro", "--part", "1", cwd=js_repo.root)
    assert plain.code == 0
    assert retro.analyze(js_repo.root, config.load(js_repo.root), 1).head == sha
    rows = retro_ledger.entries(js_repo.root)
    assert len(rows) == 1
    assert (rows[0].branch, rows[0].part, rows[0].head) == (BRANCH, 1, sha)
    assert rows[0].at >= pass_at and rows[0].at >= review_at
    _assert_allowed(js_repo, run_cli, monkeypatch, ALL_PUSH_CMDS)

    _tick(fake_time)
    as_json = run_cli("retro", "--part", "1", "--json", cwd=js_repo.root)
    assert as_json.code == 0
    parsed = json.loads(as_json.out)
    assert (parsed["branch"], parsed["part"], parsed["head"]) == (BRANCH, 1, sha)
    rows_after = retro_ledger.entries(js_repo.root)
    assert len(rows_after) == 1
    assert rows_after[0].at >= rows[0].at
    _assert_allowed(js_repo, run_cli, monkeypatch, ALL_PUSH_CMDS)


def test_s9_default_max_plan_rounds_is_10_for_memory_and_retro_with_overrides(repo: Repo) -> None:
    default = config.load(repo.root)
    assert default.memory.max_plan_rounds == 10
    assert default.retro.max_plan_rounds == 10

    repo.write(
        ".gauntlet.json",
        json.dumps({"memory": {"maxRepeats": 4}, "retro": {"maxAttempts": 3}}),
    )
    partial = config.load(repo.root)
    assert partial.memory == config.Memory(max_repeats=4, max_plan_rounds=10)
    assert partial.retro.max_plan_rounds == 10
    assert partial.retro.max_attempts == 3

    repo.write(
        ".gauntlet.json",
        json.dumps({"memory": {"maxPlanRounds": 4}, "retro": {"maxPlanRounds": 7}}),
    )
    overridden = config.load(repo.root)
    assert overridden.memory.max_plan_rounds == 4
    assert overridden.retro.max_plan_rounds == 7
