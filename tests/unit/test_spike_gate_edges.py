from pathlib import Path

import pytest

from gauntlet.core import config, spike
from gauntlet.gate import gate, gate_checks
from tests.conftest import Repo, RunCli


def _make_story(repo: Repo) -> tuple[config.Config, str]:
    base = repo.head()
    repo.story_branch("feat/clean-tree-edges")
    repo.write(repo.source, "VALUE = 2\n")
    repo.commit("Update source")
    return config.load(repo.root), base


def test_clean_tree_uncommitted_boundary_at_five_and_six_files(
    python_repo: Repo, tmp_path: Path
) -> None:
    settings, base = _make_story(python_repo)
    for idx in range(1, 6):
        python_repo.write(f"note{idx}.txt", "x\n")

    ctx = gate_checks.context(python_repo.root, settings, base, tmp_path / "s5")
    at_five = gate_checks.clean_tree(ctx)
    assert at_five.status == "fail"
    assert at_five.detail == (
        "uncommitted or untracked: note1.txt, note2.txt, note3.txt, note4.txt, note5.txt"
    )

    python_repo.write("note6.txt", "x\n")
    at_six = gate_checks.clean_tree(ctx)
    assert at_six.status == "fail"
    assert at_six.detail == (
        "uncommitted or untracked: note1.txt, note2.txt, note3.txt, note4.txt, note5.txt, "
        "and 1 more"
    )


def test_clean_tree_tracked_local_path_failure_and_next_hint(
    python_repo: Repo, run_cli: RunCli
) -> None:
    _make_story(python_repo)
    python_repo.write(".gauntlet/approvals.json", "{}\n")
    python_repo.git("add", "-f", ".gauntlet/approvals.json")
    python_repo.commit("Track local approvals")

    res = run_cli("gate", "--only", "clean-tree", cwd=python_repo.root)
    assert res.code == 1
    assert res.out == (
        "FAIL clean-tree: local Gauntlet path is tracked by git: .gauntlet/approvals.json: "
        "run git rm --cached .gauntlet/approvals.json and commit that\n"
    )
    assert res.next_lines
    assert "git rm --cached" in res.next_lines[0]


def test_clean_tree_lists_multiple_open_spikes_and_prefers_uncommitted_first(
    python_repo: Repo, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    settings, base = _make_story(python_repo)
    first = spike.SpikeRecord(
        slug="alpha-probe",
        story_branch="feat/clean-tree-edges",
        spike_branch="spike/alpha-probe",
        worktree=tmp_path / "tree-a",
        base_commit=base,
        started_at=100.0,
        max_minutes=10,
        max_turns=15,
        max_probes=3,
    )
    second = spike.SpikeRecord(
        slug="beta-probe",
        story_branch="feat/clean-tree-edges",
        spike_branch="spike/beta-probe",
        worktree=tmp_path / "tree-b",
        base_commit=base,
        started_at=200.0,
        max_minutes=10,
        max_turns=15,
        max_probes=3,
    )

    def fake_active(_root: Path, _branch: str | None) -> tuple[spike.SpikeRecord, ...]:
        return (first, second)

    monkeypatch.setattr(spike, "active_for_branch", fake_active)

    ctx = gate_checks.context(python_repo.root, settings, base, tmp_path / "multi")
    multi = gate_checks.clean_tree(ctx)
    assert multi.status == "fail"
    assert multi.detail == (
        f"{gate_checks.OPEN_SPIKE_PREFIX} alpha-probe, beta-probe; "
        "run gauntlet-next spike finish alpha-probe --summary <findings> (or --abort)"
    )

    python_repo.write("dirty.txt", "dirty\n")
    dirty_first = gate_checks.clean_tree(ctx)
    assert dirty_first.status == "fail"
    assert dirty_first.detail == "uncommitted or untracked: dirty.txt"


def test_clean_tree_fails_inside_active_spike_worktree_and_keeps_gate_lists_intact(
    python_repo: Repo, tmp_path: Path
) -> None:
    settings, base = _make_story(python_repo)
    python_repo.write(".gitignore", ".venv\n")
    python_repo.commit("Ignore linked venv")
    record = spike.start(python_repo.root, settings, "inside-probe")
    try:
        ctx = gate_checks.context(record.worktree, settings, base, tmp_path / "inside")
        res = gate_checks.clean_tree(ctx)
        assert res.status == "fail"
        assert res.detail.startswith(gate_checks.OPEN_SPIKE_PREFIX)
        assert "inside-probe" in res.detail
        assert "clean-tree" in gate.CHECKS
        assert "clean-tree" in gate.ONLY
    finally:
        spike.finish(python_repo.root, settings, "inside-probe")
