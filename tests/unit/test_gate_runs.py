import pytest

from gauntlet.core import state
from gauntlet.core.errors import UsageError
from gauntlet.gate import gate
from gauntlet.memory import gate_runs
from gauntlet.memory.gate_runs import GateRun
from tests.conftest import Repo, RunCli
from tests.stories import BRANCH


def test_gate_run_store_roundtrip_and_validation(js_repo: Repo) -> None:
    js_repo.story_branch(BRANCH)
    first = GateRun(branch=BRANCH, part=1, head="a" * 40, at=10.0, fast=False)
    second = GateRun(branch=BRANCH, part=2, head="b" * 40, at=20.0, fast=True)
    tenth = GateRun(branch=BRANCH, part=10, head="c" * 40, at=30.0, fast=False)
    gate_runs.record_pass(js_repo.root, tenth)
    gate_runs.record_pass(js_repo.root, first)
    gate_runs.record_pass(js_repo.root, second)

    assert gate_runs.last_pass(js_repo.root, BRANCH, 1) == first
    assert gate_runs.last_pass(js_repo.root, BRANCH, 2) == second
    assert gate_runs.last_pass(js_repo.root, BRANCH, 3) is None
    assert gate_runs.passes(js_repo.root, BRANCH) == [first, second, tenth]

    # A later --fast pass on the same HEAD must not downgrade a full pass.
    gate_runs.record_pass(
        js_repo.root, GateRun(branch=BRANCH, part=1, head="a" * 40, at=99.0, fast=True)
    )
    assert gate_runs.last_pass(js_repo.root, BRANCH, 1) == first

    newer_fast = GateRun(branch=BRANCH, part=1, head="d" * 40, at=100.0, fast=True)
    gate_runs.record_pass(js_repo.root, newer_fast)
    assert gate_runs.last_pass(js_repo.root, BRANCH, 1) == newer_fast

    assert GateRun.from_dict(first.to_dict(), "gate-runs.json") == first
    bad = dict(first.to_dict())
    bad["fast"] = "yes"
    with pytest.raises(UsageError, match="gate-runs.json.*fast"):
        GateRun.from_dict(bad, "gate-runs.json")

    runs_file = js_repo.root / ".git" / "gauntlet" / gate_runs.RUNS_FILE
    runs_file.write_text("{broken json", encoding="utf-8")
    with pytest.raises(UsageError, match="invalid JSON"):
        gate_runs.last_pass(js_repo.root, BRANCH, 1)


def test_s7_gate_records_passing_full_run_and_skips_only_failing_and_detached(
    js_repo: Repo, run_cli: RunCli, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(state, "now", lambda: 1234.5)
    js_repo.story_branch(BRANCH)
    js_repo.write("README.md", "# Shop\n\nUpdated.\n")
    head = js_repo.commit("Update README")

    passed = run_cli("gate", cwd=js_repo.root)
    assert passed.code == 0
    recorded = gate_runs.last_pass(js_repo.root, BRANCH, 1)
    assert recorded is not None
    assert (recorded.branch, recorded.part, recorded.head, recorded.at, recorded.fast) == (
        BRANCH,
        1,
        head,
        1234.5,
        False,
    )
    assert getattr(recorded, "duration_s", -1.0) >= 0.0
    assert len(getattr(recorded, "checks", {})) > 0

    monkeypatch.setattr(state, "now", lambda: 2000.0)
    only_run = run_cli("gate", "--only", "clean-tree", cwd=js_repo.root)
    assert only_run.code == 0
    assert gate_runs.last_pass(js_repo.root, BRANCH, 1) == recorded

    js_repo.write("untracked.txt", "dirty\n")
    failed_run = run_cli("gate", cwd=js_repo.root)
    assert failed_run.code == 1
    assert gate_runs.last_pass(js_repo.root, BRANCH, 1) == recorded
    (js_repo.root / "untracked.txt").unlink()

    js_repo.git("checkout", "--detach", "HEAD")
    detached = run_cli("gate", cwd=js_repo.root)
    assert detached.code == 0
    assert gate_runs.passes(js_repo.root, "HEAD") == []
    assert callable(gate.run)
