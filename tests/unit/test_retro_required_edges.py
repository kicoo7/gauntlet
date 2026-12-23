import json
from pathlib import Path

import pytest

from gauntlet.agents.shared import contracts, records
from gauntlet.agents.shared.contracts import Evidence
from gauntlet.agents.shared.records import Event
from gauntlet.core import config, git_ops, state
from gauntlet.memory import episodes, gate_runs, retro_ledger
from gauntlet.memory.episodes import Handoff
from gauntlet.memory.gate_runs import GateRun
from gauntlet.memory.retro_ledger import RetroEntry
from tests.conftest import FakeTime, Repo
from tests.hook_calls import own_home
from tests.stories import BRANCH


@pytest.fixture(autouse=True)
def home(monkeypatch: pytest.MonkeyPatch, tmp_path_factory: pytest.TempPathFactory) -> Path:
    return own_home(monkeypatch, tmp_path_factory)


def _ev(
    mode: str = "hooks",
    head: str = "a" * 40,
    base: str = "b" * 40,
    events: tuple[Event, ...] = (),
    handoffs: tuple[Handoff, ...] = (),
    gate_pass: GateRun | None = None,
    retro: RetroEntry | None = None,
    retro_error: str | None = None,
) -> Evidence:
    return Evidence(
        mode=mode,
        branch=BRANCH,
        current=BRANCH,
        part=1,
        head=head,
        base=base,
        approved_hash="c" * 64,
        events=events,
        handoffs=handoffs,
        gate_pass=gate_pass,
        install=None,
        settings=(),
        retro=retro,
        retro_error=retro_error,
    )


def _entry(at: float, head: str = "a" * 40, branch: str = BRANCH, part: int = 1) -> RetroEntry:
    return RetroEntry(at, branch, part, head, 5.0, 0, 0, 0, 0, 0, 1)


def test_check_retro_handles_missing_gate_or_review_in_both_modes(fake_time: FakeTime) -> None:
    now = state.now()
    gp = GateRun(BRANCH, 1, "a" * 40, now - 20.0, fast=False, base="b" * 40)
    entry = _entry(now)

    # Missing gate_pass -> fails closed.
    err_no_gate = contracts.check_retro(_ev(mode="hooks", gate_pass=None, retro=entry))
    assert err_no_gate is not None and "predates" in err_no_gate

    # Hooks mode with valid gate_pass but no valid reviewer -> fails closed.
    err_no_hooks_rev = contracts.check_retro(_ev(mode="hooks", gate_pass=gp, retro=entry))
    assert err_no_hooks_rev is not None and "predates" in err_no_hooks_rev

    # Agent mode with valid gate_pass but no valid reviewer -> fails closed.
    err_no_agent_rev = contracts.check_retro(_ev(mode="agent", gate_pass=gp, retro=entry))
    assert err_no_agent_rev is not None and "predates" in err_no_agent_rev


def test_check_retro_exact_boundary_equality_allows_and_strict_inequality_blocks(
    fake_time: FakeTime,
) -> None:
    now = state.now()
    head, base = "a" * 40, "b" * 40
    gp = GateRun(BRANCH, 1, head, now - 20.0, fast=False, base=base)
    review_at = now - 5.0
    ho = Handoff(review_at, BRANCH, 1, "code-reviewer", "approved", "cr1", "ok", head, None, None)

    # Exact equality with latest review timestamp -> allowed.
    assert (
        contracts.check_retro(
            _ev("agent", head, base, handoffs=(ho,), gate_pass=gp, retro=_entry(review_at))
        )
        is None
    )
    # Exact equality with state.now() -> allowed.
    assert (
        contracts.check_retro(
            _ev("agent", head, base, handoffs=(ho,), gate_pass=gp, retro=_entry(now))
        )
        is None
    )
    # Strictly before latest review -> blocked.
    assert (
        contracts.check_retro(
            _ev("agent", head, base, handoffs=(ho,), gate_pass=gp, retro=_entry(review_at - 0.01))
        )
        is not None
    )
    # Strictly after state.now() -> blocked.
    err_future = contracts.check_retro(
        _ev("agent", head, base, handoffs=(ho,), gate_pass=gp, retro=_entry(now + 0.01))
    )
    assert err_future is not None and "future" in err_future


def test_hooks_latest_review_skips_incomplete_and_invalid_reviewers_and_uses_max(
    fake_time: FakeTime,
) -> None:
    now = state.now()
    head, base = "a" * 40, "b" * 40
    gp = GateRun(BRANCH, 1, head, now - 50.0, fast=False, base=base)
    events = (
        # cr0: start only, no stop -> bounds is None -> skipped.
        Event(now - 40.0, "start", "s", "cr0", "gauntlet-code-reviewer", BRANCH, head),
        # cr1: started before gate pass -> invalid timing -> skipped.
        Event(now - 60.0, "start", "s", "cr1", "gauntlet-code-reviewer", BRANCH, head),
        Event(
            now - 5.0,
            "receipt",
            "s",
            "cr1",
            "gauntlet-code-reviewer",
            BRANCH,
            head,
            role="code-reviewer",
            verdict="approved",
        ),
        Event(now - 4.0, "stop", "s", "cr1", "gauntlet-code-reviewer", BRANCH, head),
        # cr2: valid reviewer approved at exact start time (e.at == earliest.at -> now - 30).
        Event(now - 30.0, "start", "s", "cr2", "gauntlet-code-reviewer", BRANCH, head),
        Event(
            now - 30.0,
            "receipt",
            "s",
            "cr2",
            "gauntlet-code-reviewer",
            BRANCH,
            head,
            role="code-reviewer",
            verdict="approved",
        ),
        Event(now - 29.0, "stop", "s", "cr2", "gauntlet-code-reviewer", BRANCH, head),
        # cr3: valid reviewer approved later at now - 10.
        Event(now - 15.0, "start", "s", "cr3", "gauntlet-code-reviewer", BRANCH, head),
        Event(
            now - 10.0,
            "receipt",
            "s",
            "cr3",
            "gauntlet-code-reviewer",
            BRANCH,
            head,
            role="code-reviewer",
            verdict="approved",
        ),
        Event(now - 9.0, "stop", "s", "cr3", "gauntlet-code-reviewer", BRANCH, head),
    )

    # Between cr2 (now - 30) and cr3 (now - 10) -> blocked because max is cr3 (now - 10).
    assert (
        contracts.check_retro(
            _ev("hooks", head, base, events=events, gate_pass=gp, retro=_entry(now - 20.0))
        )
        is not None
    )
    # At cr3 (now - 10) -> allowed (and cr1's invalid later receipt at now - 5 is ignored).
    assert (
        contracts.check_retro(
            _ev("hooks", head, base, events=events, gate_pass=gp, retro=_entry(now - 10.0))
        )
        is None
    )


def test_matching_retro_picks_latest_duplicate_row_and_empty_head_skips_retro_load(
    js_repo: Repo, monkeypatch: pytest.MonkeyPatch, fake_time: FakeTime
) -> None:
    js_repo.story_branch(BRANCH)
    head = js_repo.head()
    base = js_repo.git("merge-base", "HEAD", "origin/main").strip()
    now = state.now()

    ledger = retro_ledger.ledger_file(js_repo.root)
    ledger.parent.mkdir(parents=True, exist_ok=True)
    older = _entry(now - 30.0, head=head)
    newer = _entry(now - 5.0, head=head)
    ledger.write_text(
        json.dumps(older.to_dict()) + "\n" + json.dumps(newer.to_dict()) + "\n",
        encoding="utf-8",
    )

    ev = contracts.evidence(js_repo.root, 1, base)
    assert ev.retro == newer
    assert ev.retro_error is None

    # Empty HEAD short-circuits _load_retro even if retro.jsonl is corrupt.
    ledger.write_bytes(b"\xff\xfe\n")

    def _no_git(*_a: object, **_kw: object) -> None:
        return None

    monkeypatch.setattr(git_ops, "try_git", _no_git)
    ev_no_head = contracts.evidence(js_repo.root, 1, base)
    assert ev_no_head.retro is None and ev_no_head.retro_error is None


def test_memory_partial_config_uses_all_dataclass_defaults(repo: Repo) -> None:
    repo.write(".gauntlet.json", json.dumps({"memory": {}}))
    loaded = config.load(repo.root)
    assert loaded.memory == config.Memory(
        max_repeats=2, max_plan_rounds=10, digest_chars=3200, handoff_chars=3200
    )
    assert loaded.retro.max_plan_rounds == 10
    assert episodes.handoffs(repo.root, BRANCH) == []
    assert gate_runs.passes(repo.root, BRANCH) == []
    assert records.events(repo.root) == []


def test_load_retro_short_circuits_when_either_branch_or_head_is_empty(
    js_repo: Repo, monkeypatch: pytest.MonkeyPatch
) -> None:
    js_repo.story_branch(BRANCH)
    base = js_repo.git("merge-base", "HEAD", "origin/main").strip()
    ledger = retro_ledger.ledger_file(js_repo.root)
    ledger.parent.mkdir(parents=True, exist_ok=True)
    ledger.write_bytes(b"\xff\xfe\n")

    # Case 1: empty branch (detached HEAD) with non-empty head -> must not read corrupt retro.jsonl.
    js_repo.git("checkout", "--detach", "HEAD")
    ev_detached = contracts.evidence(js_repo.root, 1, base)
    assert ev_detached.branch == "" and ev_detached.head != ""
    assert ev_detached.retro is None and ev_detached.retro_error is None

    # Case 2: non-empty branch with empty head -> must not read corrupt retro.jsonl.
    js_repo.git("switch", BRANCH)
    real_try_git = git_ops.try_git

    def _no_rev_parse(*args: str, cwd: Path) -> str | None:
        if args == ("rev-parse", "HEAD"):
            return None
        return real_try_git(*args, cwd=cwd)

    monkeypatch.setattr(git_ops, "try_git", _no_rev_parse)
    ev_empty_head = contracts.evidence(js_repo.root, 1, base)
    assert ev_empty_head.branch == BRANCH and ev_empty_head.head == ""
    assert ev_empty_head.retro is None and ev_empty_head.retro_error is None


def test_receipt_at_exact_start_timestamp_satisfies_hooks_review_and_retro(
    fake_time: FakeTime,
) -> None:
    now = state.now()
    head, base = "a" * 40, "b" * 40
    gp = GateRun(BRANCH, 1, head, now - 50.0, fast=False, base=base)
    start_at = now - 20.0
    events = (
        Event(start_at, "start", "s", "cr_eq", "gauntlet-code-reviewer", BRANCH, head),
        Event(
            start_at,
            "receipt",
            "s",
            "cr_eq",
            "gauntlet-code-reviewer",
            BRANCH,
            head,
            role="code-reviewer",
            verdict="approved",
        ),
        Event(start_at + 1.0, "stop", "s", "cr_eq", "gauntlet-code-reviewer", BRANCH, head),
    )
    ev = _ev("hooks", head, base, events=events, gate_pass=gp, retro=_entry(start_at))
    assert contracts.check_retro(ev) is None
