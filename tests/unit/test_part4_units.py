import json
from dataclasses import replace
from pathlib import Path

import pytest

from gauntlet.agents.shared import contracts, records
from gauntlet.agents.shared.records import Event
from gauntlet.core import config, state
from gauntlet.core.errors import UsageError
from gauntlet.memory import episodes, gate_runs, repo_memory, retro, retro_ledger
from gauntlet.memory.episodes import Episode, Handoff
from gauntlet.memory.gate_runs import GateRun
from gauntlet.memory.retro_ledger import RetroEntry, Trend, TrendLine
from tests.conftest import FakeTime, Repo
from tests.hook_calls import own_home
from tests.stories import BRANCH, approve, plan_text, write_plan


@pytest.fixture(autouse=True)
def home(monkeypatch: pytest.MonkeyPatch, tmp_path_factory: pytest.TempPathFactory) -> Path:
    return own_home(monkeypatch, tmp_path_factory)


def _ep_row(branch: str = BRANCH, part: int = 1, lessons: tuple[str, ...] = ()) -> str:
    row = {
        "v": 1,
        "branch": branch,
        "part": part,
        "task_type": "feature",
        "files": ["src/tax.ts"],
        "outcome": "pass",
        "episodes_raw": 1,
        "changes": 0,
        "lessons": list(lessons),
        "prs": [],
    }
    return json.dumps(row, sort_keys=True) + "\n"


def test_repo_memory_infer_stabilize_merge_and_retro_proposal_filter(
    python_repo: Repo, fake_time: FakeTime
) -> None:
    root = python_repo.root
    python_repo.story_branch("fix/parser")
    python_repo.write("src/shop/tax.py", "RATE = 1\n")
    head = python_repo.commit("Fix parser")
    mem = config.Memory(max_repeats=10)

    # Only (role="orchestrator", task="retro") is excluded from _raw_stats.
    episodes.add_episode(
        root, Episode(1.0, "fix/parser", 1, "orchestrator", "retro", "sig", "pass", "", head), 10
    )
    episodes.add_episode(
        root, Episode(2.0, "fix/parser", 1, "orchestrator", "TASK-01", "work", "pass", "", head), 10
    )
    episodes.add_episode(
        root, Episode(3.0, "fix/parser", 1, "coder", "retro", "fix", "pass", "", head), 10
    )
    episodes.add_handoff(
        root,
        Handoff(4.0, "fix/parser", 1, "code-reviewer", "approved", "cr1", "ok", head, None, None),
        mem,
    )

    first = repo_memory.compact(root, branch="fix/parser", part=1, lessons=("curated",), prs=(42,))
    assert first.task_type == "bugfix"
    assert first.episodes_raw == 3
    assert first.at == fake_time.at

    # Matching non-at fields preserves previous at timestamp.
    fake_time.wait(10)
    again = repo_memory.compact(root, branch="fix/parser", part=1, lessons=("curated",), prs=(42,))
    assert again == first
    assert again.at == first.at

    # Changing a non-at field updates at timestamp.
    changed = repo_memory.compact(
        root, branch="fix/parser", part=1, task_type="hardening", lessons=("curated",), prs=(42,)
    )
    assert changed.task_type == "hardening"
    assert changed.at == fake_time.at and changed.at != first.at

    # merge_existing=True preserves curated fields when omitted, and allows explicit overrides.
    merged = repo_memory.compact(root, branch="fix/parser", part=1, merge_existing=True)
    assert (merged.task_type, merged.lessons, merged.prs) == ("hardening", ("curated",), (42,))
    overridden = repo_memory.compact(
        root,
        branch="fix/parser",
        part=1,
        task_type="refactor",
        lessons=("new",),
        prs=(99,),
        merge_existing=True,
    )
    assert (overridden.task_type, overridden.lessons, overridden.prs) == (
        "refactor",
        ("new",),
        (99,),
    )

    # merge_existing=False replaces curated fields with defaults.
    reset = repo_memory.compact(root, branch="fix/parser", part=1, merge_existing=False)
    assert (reset.task_type, reset.lessons, reset.prs) == ("bugfix", (), ())

    assert repo_memory.infer_task_type("plain-branch") == "feature"


def test_retro_ledger_unmeasured_validation_and_all_trend_combinations() -> None:
    base = RetroEntry(1.0, "feat/a", 1, "a" * 40, 10.0, 2, 100, 1, 1, 0, 5, ())
    row = base.to_dict()
    assert "unmeasured" not in row
    assert RetroEntry.from_dict({**row, "unmeasured": []}, "w").unmeasured == ()

    for bad_unmeasured in ("tokens", [1], 42):
        with pytest.raises(UsageError, match="unmeasured"):
            RetroEntry.from_dict({**row, "unmeasured": bad_unmeasured}, "w")

    prior_measured = RetroEntry(1.0, "feat/p1", 1, "1" * 40, 20.0, 2, 100, 0, 0, 0, 10)
    prior_partial = RetroEntry(
        2.0,
        "feat/p2",
        1,
        "2" * 40,
        0.0,
        4,
        0,
        0,
        0,
        0,
        20,
        unmeasured=("duration_s", "tokens", "denials"),
    )
    current = RetroEntry(
        3.0,
        "feat/cur",
        1,
        "3" * 40,
        0.0,
        0,
        50,
        0,
        0,
        0,
        30,
        unmeasured=("duration_s", "failures"),
    )
    tr = retro_ledger.trend(current, [prior_measured, prior_partial])
    # current unmeasured + 1 prior measured -> (None, 20.0, None)
    assert tr.metrics["duration_s"] == TrendLine(None, 20.0, None)
    # current measured + 1 prior measured (other unmeasured excluded!) -> (50, 100.0, -50.0)
    assert tr.metrics["tokens"] == TrendLine(50, 100.0, -50.0)
    # current measured + all priors unmeasured -> (cur, None, None)
    all_un = retro_ledger.trend(
        RetroEntry(3.0, "feat/cur", 1, "3" * 40, 15.0, 0, 50, 0, 0, 0, 30),
        [prior_partial],
    )
    assert all_un.metrics["duration_s"] == TrendLine(15.0, None, None)
    rendered = retro_ledger.lines(Trend(1, {"duration_s": TrendLine(15.0, None, None)}))
    assert rendered[1] == "  duration_s: 15 vs mean n/a (n/a)"
    rendered_cur_na = retro_ledger.lines(Trend(1, {"duration_s": TrendLine(None, 20.0, None)}))
    assert rendered_cur_na[1] == "  duration_s: n/a vs mean 20 (n/a)"


def test_retro_unmeasured_clock_running_token_counts_and_hooks_mode(
    python_repo: Repo, fake_time: FakeTime
) -> None:
    root = python_repo.root
    python_repo.story_branch(BRANCH)
    python_repo.write("src/shop/tax.py", "RATE = 1\n")
    head = python_repo.commit("Add tax")
    settings = config.load(root)

    # Running clock with seconds == 0 still counts duration_s as measured; token_counts == 1 too.
    state.resume_clock(root, BRANCH, 1)
    rep_running = retro.analyze(root, settings, 1)
    assert "duration_s" not in rep_running.unmeasured
    assert "tokens" in rep_running.unmeasured
    assert "denials" in rep_running.unmeasured and "failures" in rep_running.unmeasured

    # Pause with tokens=0 sets token_counts=1 -> tokens is measured even at 0!
    state.pause_clock(root, BRANCH, 1, tokens=0)
    rep_tok = retro.analyze(root, settings, 1)
    assert "tokens" not in rep_tok.unmeasured
    assert "duration_s" in rep_tok.unmeasured  # 0 seconds elapsed while paused

    # Adding a hook event in agent mode marks denials/failures as measured.
    records.append(root, Event(fake_time.at, "start", "s", "a1", "gauntlet-coder", BRANCH, head))
    rep_ev = retro.analyze(root, settings, 1)
    assert "denials" not in rep_ev.unmeasured and "failures" not in rep_ev.unmeasured

    # Hooks mode with 0 events also marks denials/failures as measured.
    python_repo.git("switch", "main")
    python_repo.write(".gauntlet.json", json.dumps({"protocol": {"receipts": "hooks"}}) + "\n")
    python_repo.commit("Enable hooks receipts")
    python_repo.git("push", "origin", "main")
    python_repo.story_branch("feat/hooks-empty")
    python_repo.write("src/shop/tax.py", "RATE = 2\n")
    python_repo.commit("Change tax")
    rep_hooks = retro.analyze(root, config.load(root), 1)
    assert "denials" not in rep_hooks.unmeasured and "failures" not in rep_hooks.unmeasured


def test_gate_runs_record_pass_tail_edge_cases(js_repo: Repo) -> None:
    js_repo.story_branch(BRANCH)
    base = js_repo.git("merge-base", "HEAD", "origin/main").strip()
    js_repo.write("src/tax.ts", "export const tax = 1;\n")
    h1 = js_repo.commit("Add tax")

    # Executable 100755 regular episodes.jsonl tail preserves full pass.
    ep_path = js_repo.root / ".gauntlet" / "memory" / "episodes.jsonl"
    js_repo.write(".gauntlet/memory/episodes.jsonl", _ep_row())
    ep_path.chmod(0o755)
    js_repo.git("add", "--", ".gauntlet/memory/episodes.jsonl")
    js_repo.git("commit", "-m", "Add exec episodes")
    h2 = js_repo.head()

    h1_full = GateRun(BRANCH, 1, h1, 100.0, fast=False, base=base)
    gate_runs.record_pass(js_repo.root, h1_full)
    gate_runs.record_pass(js_repo.root, GateRun(BRANCH, 1, h2, 200.0, fast=False, base=base))
    assert gate_runs.last_pass(js_repo.root, BRANCH, 1) == h1_full

    # Different base overwrites prev even on episodes-only tail.
    diff_base = GateRun(BRANCH, 1, h2, 210.0, fast=False, base="0" * 40)
    gate_runs.record_pass(js_repo.root, diff_base)
    assert gate_runs.last_pass(js_repo.root, BRANCH, 1) == diff_base

    # Reversing direction (prev is descendant H2, new run is ancestor H1) must NOT preserve H2!
    h2_full = GateRun(BRANCH, 1, h2, 220.0, fast=False, base=base)
    gate_runs.record_pass(js_repo.root, h2_full)
    back_to_h1 = GateRun(BRANCH, 1, h1, 230.0, fast=False, base=base)
    gate_runs.record_pass(js_repo.root, back_to_h1)
    assert gate_runs.last_pass(js_repo.root, BRANCH, 1) == back_to_h1

    # Fast pass at H1 is NOT preserved when H2 arrives.
    h1_fast = GateRun(BRANCH, 2, h1, 240.0, fast=True, base=base)
    gate_runs.record_pass(js_repo.root, h1_fast)
    h2_after_fast = GateRun(BRANCH, 2, h2, 250.0, fast=False, base=base)
    gate_runs.record_pass(js_repo.root, h2_after_fast)
    assert gate_runs.last_pass(js_repo.root, BRANCH, 2) == h2_after_fast

    # Deleting episodes.jsonl is NOT an episodes-only tail.
    gate_runs.record_pass(js_repo.root, GateRun(BRANCH, 1, h2, 260.0, fast=False, base=base))
    js_repo.git("rm", "--quiet", ".gauntlet/memory/episodes.jsonl")
    h_del = js_repo.commit("Delete episodes")
    del_run = GateRun(BRANCH, 1, h_del, 270.0, fast=False, base=base)
    gate_runs.record_pass(js_repo.root, del_run)
    assert gate_runs.last_pass(js_repo.root, BRANCH, 1) == del_run


def test_contracts_agent_mode_multi_tail_merge_and_base_stop(
    js_repo: Repo, fake_time: FakeTime
) -> None:
    js_repo.story_branch(BRANCH)
    base = js_repo.git("merge-base", "HEAD", "origin/main").strip()
    plan_hash = "e" * 64
    approve(js_repo, BRANCH, planHash=plan_hash)
    write_plan(
        js_repo,
        plan_text("  Scenario: S1 — ok\n    Then ok\n", ["tests/a.test.ts"], ["src/tax.ts"]),
    )
    js_repo.write("src/tax.ts", "export const tax = 1;\n")
    h1 = js_repo.commit("Add tax")
    mem = config.Memory()
    t = fake_time.at - 50.0
    episodes.add_handoff(
        js_repo.root,
        Handoff(t, BRANCH, 1, "planner", "done", "p1", "plan", h1, plan_hash, None),
        mem,
    )
    for idx, rev in enumerate(("r1", "r2"), 1):
        episodes.add_handoff(
            js_repo.root,
            Handoff(
                t + idx, BRANCH, 1, "plan-reviewer", "approved", rev, "ok", h1, plan_hash, None
            ),
            mem,
        )
    episodes.add_handoff(
        js_repo.root,
        Handoff(t + 5, BRANCH, 1, "coder", "done", "c1", "coded", h1, plan_hash, plan_hash),
        mem,
    )
    gate_runs.record_pass(js_repo.root, GateRun(BRANCH, 1, h1, t + 10, fast=False, base=base))
    episodes.add_handoff(
        js_repo.root,
        Handoff(
            t + 15, BRANCH, 1, "code-reviewer", "approved", "cr1", "lgtm", h1, plan_hash, plan_hash
        ),
        mem,
    )
    retro_ledger.record(js_repo.root, RetroEntry(t + 20, BRANCH, 1, h1, 5.0, 0, 0, 0, 0, 0, 1))

    # Two consecutive episodes-only tail commits walk back cleanly to H1.
    js_repo.write(".gauntlet/memory/episodes.jsonl", _ep_row(lessons=("first",)))
    h2 = js_repo.commit("chore(memory): first")
    assert contracts.pushed_part(js_repo.root, h2) == 1
    js_repo.write(".gauntlet/memory/episodes.jsonl", _ep_row(lessons=("second",)))
    h3 = js_repo.commit("chore(memory): second")
    assert contracts.pushed_part(js_repo.root, h3) == 1
    ev_h3 = contracts.evidence(js_repo.root, 1, base)
    assert ev_h3.code_head == h1
    assert contracts.review_receipt(ev_h3).status == "pass"
    assert contracts.before_push(js_repo.root) is None

    # Dirty lessons.md under .gauntlet/memory/ also fails closed on H3.
    js_repo.write(".gauntlet/memory/lessons.md", "# dirty\n")
    assert contracts.pushed_part(js_repo.root, h3) is None
    assert contracts.review_receipt(contracts.evidence(js_repo.root, 1, base)).status == "fail"
    (js_repo.root / ".gauntlet" / "memory" / "lessons.md").unlink()

    # Merge commit at tail does NOT walk back.
    js_repo.git("checkout", "-b", "side", h1)
    js_repo.write(".gauntlet/memory/episodes.jsonl", _ep_row(lessons=("side",)))
    side = js_repo.commit("Side episodes")
    js_repo.git("checkout", BRANCH)
    js_repo.git("merge", "--no-ff", "-X", "ours", "-m", "Merge side", side)
    h_merge = js_repo.head()
    assert contracts.pushed_part(js_repo.root, h_merge) is None
    assert contracts.review_receipt(replace(ev_h3, gate_pass=None)).status == "fail"


def test_gate_runs_rejects_symlink_rename_and_empty_tail_commits(js_repo: Repo) -> None:
    js_repo.story_branch(BRANCH)
    base = js_repo.git("merge-base", "HEAD", "origin/main").strip()
    js_repo.write("src/tax.ts", "export const tax = 1;\n")
    h1 = js_repo.commit("Add tax")
    h1_pass = GateRun(BRANCH, 1, h1, 100.0, fast=False, base=base)

    # Symlink episodes.jsonl (mode 120000) overwrites H1 pass.
    gate_runs.record_pass(js_repo.root, h1_pass)
    ep_file = js_repo.root / ".gauntlet" / "memory" / "episodes.jsonl"
    ep_file.parent.mkdir(parents=True, exist_ok=True)
    ep_file.symlink_to("../../README.md")
    js_repo.git("add", "--", ".gauntlet/memory/episodes.jsonl")
    js_repo.git(
        "commit", "--only", "-m", "Symlink episodes", "--", ".gauntlet/memory/episodes.jsonl"
    )
    h_sym = js_repo.head()
    sym_run = GateRun(BRANCH, 1, h_sym, 110.0, fast=False, base=base)
    gate_runs.record_pass(js_repo.root, sym_run)
    assert gate_runs.last_pass(js_repo.root, BRANCH, 1) == sym_run

    # Rename README.md -> episodes.jsonl overwrites H1 pass (--no-renames).
    js_repo.git("reset", "--hard", h1)
    gate_runs.record_pass(js_repo.root, h1_pass)
    ep_file.parent.mkdir(parents=True, exist_ok=True)
    js_repo.git("mv", "README.md", ".gauntlet/memory/episodes.jsonl")
    h_mv = js_repo.commit("Rename to episodes")
    mv_run = GateRun(BRANCH, 1, h_mv, 120.0, fast=False, base=base)
    gate_runs.record_pass(js_repo.root, mv_run)
    assert gate_runs.last_pass(js_repo.root, BRANCH, 1) == mv_run

    # Empty commit overwrites H1 pass.
    js_repo.git("reset", "--hard", h1)
    gate_runs.record_pass(js_repo.root, h1_pass)
    js_repo.git("commit", "--allow-empty", "-m", "Empty tail")
    h_empty = js_repo.head()
    empty_run = GateRun(BRANCH, 1, h_empty, 130.0, fast=False, base=base)
    gate_runs.record_pass(js_repo.root, empty_run)
    assert gate_runs.last_pass(js_repo.root, BRANCH, 1) == empty_run


def test_contracts_tail_base_stops_at_episodes_only_base_commit(js_repo: Repo) -> None:
    # Make origin/main itself end in an episodes-only commit so base is episodes-only.
    js_repo.write(".gauntlet/memory/episodes.jsonl", _ep_row(branch="feat/prev"))
    ep_base = js_repo.commit("Seed episodes on main")
    js_repo.git("push", "origin", "main")
    js_repo.story_branch(BRANCH)

    # _tail_base must stop at ep_base and never walk past base.
    assert contracts.pushed_part(js_repo.root, ep_base) is None
    ev = contracts.evidence(js_repo.root, 1, ep_base)
    assert ev.code_head == ep_base
    assert ev.tail_error is None
