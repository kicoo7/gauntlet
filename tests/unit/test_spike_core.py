import json
import os
from pathlib import Path

import pytest

from gauntlet.core import config, git_ops, spike, state
from gauntlet.core.errors import UsageError
from tests.conftest import FakeTime, Repo, run_git, trees


def _install_failing_post_checkout_hook(repo: Repo, marker: Path) -> None:
    hook = repo.root / ".git" / "hooks" / "post-checkout"
    hook.parent.mkdir(parents=True, exist_ok=True)
    hook.write_text(f"#!/bin/sh\necho ran > {marker}\nexit 1\n", encoding="utf-8")
    hook.chmod(0o755)


def test_s1_spike_budget_caps_default_override_and_validate(repo: Repo) -> None:
    defaults = config.load(repo.root)
    assert (defaults.spike_max_minutes, defaults.spike_max_turns, defaults.spike_max_probes) == (
        10,
        15,
        3,
    )

    repo.write(
        ".gauntlet.json",
        '{"spikeMaxMinutes": 12, "spikeMaxTurns": 20, "spikeMaxProbes": 5}',
    )
    overridden = config.load(repo.root)
    assert (
        overridden.spike_max_minutes,
        overridden.spike_max_turns,
        overridden.spike_max_probes,
    ) == (12, 20, 5)
    assert overridden.extra == {}

    for key in ("spikeMaxMinutes", "spikeMaxTurns", "spikeMaxProbes"):
        for bad in ("0", "-2", "1.5", '"10"', "true", "false", "null"):
            repo.write(".gauntlet.json", f'{{"{key}": {bad}}}')
            with pytest.raises(UsageError, match=f"'{key}' must be a whole number of 1 or more"):
                config.load(repo.root)


def test_s2_spike_start_creates_isolated_worktree_state_and_rollback(
    repo: Repo, fake_time: FakeTime, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    repo.story_branch("feat/spike-demo")
    repo.write(".gitignore", f"{repo.dep_dir}/\n.env.local\n")
    repo.write(".gauntlet.json", '{"linkPaths": [".env.local"]}')
    repo.commit("Add spike test config")
    repo.write(".env.local", "TOKEN=demo\n")

    marker = tmp_path / "hook-ran.txt"
    _install_failing_post_checkout_hook(repo, marker)

    settings = config.load(repo.root)
    record = spike.start(repo.root, settings, "probe-auth")

    expected_tree = git_ops.tree_path(repo.root, "spike-probe-auth")
    assert record == spike.SpikeRecord(
        slug="probe-auth",
        story_branch="feat/spike-demo",
        spike_branch="spike/probe-auth",
        worktree=expected_tree,
        base_commit=repo.head(),
        started_at=state.now(),
        max_minutes=10,
        max_turns=15,
        max_probes=3,
    )
    assert record.started_at == fake_time.at
    assert git_ops.current_branch(record.worktree) == "spike/probe-auth"
    assert not marker.exists()
    assert git_ops.uncommitted(repo.root) == []
    assert (record.worktree / repo.dep_dir).is_symlink()
    assert (record.worktree / repo.dep_file).exists()
    assert (record.worktree / ".env.local").read_text(encoding="utf-8") == "TOKEN=demo\n"

    stored_path = git_ops.common_dir(repo.root) / "gauntlet" / spike.SPIKES_FILE
    stored = json.loads(stored_path.read_text(encoding="utf-8"))
    assert stored == {
        "probe-auth": {
            "slug": "probe-auth",
            "storyBranch": "feat/spike-demo",
            "spikeBranch": "spike/probe-auth",
            "worktree": str(expected_tree),
            "baseCommit": repo.head(),
            "startedAt": fake_time.at,
            "maxMinutes": 10,
            "maxTurns": 15,
            "maxProbes": 3,
        }
    }

    # Partial setup failure on a second story branch must roll back worktree, shim, deps, branch.
    (repo.root / ".git" / "hooks" / "post-checkout").unlink()
    repo.story_branch("feat/spike-rollback")
    fail_tree = git_ops.tree_path(repo.root, "spike-probe-fail")
    fail_shim = fail_tree.parent / f".{fail_tree.name}.py"

    def fail_copy(root: Path, tree: Path, link_paths: tuple[str, ...]) -> list[str]:
        del root, link_paths
        fail_shim.mkdir(parents=True, exist_ok=True)
        (fail_shim / "marker.txt").write_text("shim", encoding="utf-8")
        assert (tree / repo.dep_dir).is_symlink()
        raise OSError("copy boom")

    monkeypatch.setattr(git_ops, "copy_local", fail_copy)
    with pytest.raises(UsageError, match="copy boom"):
        spike.start(repo.root, settings, "probe-fail")

    assert not os.path.lexists(fail_tree)
    assert not fail_shim.exists()
    assert (
        git_ops.try_git(
            "show-ref", "--verify", "--quiet", "refs/heads/spike/probe-fail", cwd=repo.root
        )
        is None
    )
    assert (repo.root / repo.dep_file).exists()
    after = json.loads(stored_path.read_text(encoding="utf-8"))
    assert "probe-fail" not in after
    assert "probe-auth" in after


def test_s3_spike_start_rejects_unsafe_uppercase_slugs_non_story_branches_and_duplicates(
    repo: Repo,
) -> None:
    settings = config.load(repo.root)

    # Default branch rejected.
    with pytest.raises(UsageError):
        spike.start(repo.root, settings, "on-main")
    assert trees(repo) == []

    # Detached HEAD rejected.
    repo.git("checkout", "--detach", "HEAD")
    with pytest.raises(UsageError):
        spike.start(repo.root, settings, "detached")
    assert trees(repo) == []

    # Unsafe and uppercase slugs rejected on a story branch.
    repo.story_branch("feat/rejects")
    for bad_slug in ("../x", "a/b", "-flag", "a..b", "x.lock", "UpperCase", "", "a" * 49):
        with pytest.raises(UsageError):
            spike.start(repo.root, settings, bad_slug)
    assert trees(repo) == []
    assert not spike.spikes_file(repo.root).exists()

    # Pre-existing spike/<slug> branch rejected.
    repo.git("branch", "spike/taken")
    with pytest.raises(UsageError):
        spike.start(repo.root, settings, "taken")
    assert trees(repo) == []
    assert not spike.spikes_file(repo.root).exists()

    # Pre-existing target worktree path rejected.
    occupied = git_ops.tree_path(repo.root, "spike-occupied")
    occupied.mkdir(parents=True)
    with pytest.raises(UsageError):
        spike.start(repo.root, settings, "occupied")
    assert (
        git_ops.try_git(
            "show-ref", "--verify", "--quiet", "refs/heads/spike/occupied", cwd=repo.root
        )
        is None
    )
    assert not spike.spikes_file(repo.root).exists()
    occupied.rmdir()

    # Active spike blocks duplicate slug, second spike on same story branch, and spike/* branch.
    first = spike.start(repo.root, settings, "first")
    with pytest.raises(UsageError):
        spike.start(repo.root, settings, "first")
    with pytest.raises(UsageError):
        spike.start(repo.root, settings, "second")
    with pytest.raises(UsageError):
        spike.start(first.worktree, settings, "nested")
    repo.story_branch("feat/other")
    with pytest.raises(UsageError):
        spike.start(repo.root, settings, "first")


def test_s4_spike_status_active_for_branch_and_finish_containment_cleanup(
    repo: Repo, fake_time: FakeTime, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    repo.story_branch("feat/inspect")
    settings = config.load(repo.root)
    record = spike.start(repo.root, settings, "probe-auth")

    # Dirty the throwaway worktree with both a commit and uncommitted edits, plus a shim dir.
    (record.worktree / "probe.txt").write_text("commit me\n", encoding="utf-8")
    run_git(record.worktree, "add", "probe.txt")
    run_git(record.worktree, "commit", "-m", "Spike probe commit")
    (record.worktree / "scratch.txt").write_text("uncommitted\n", encoding="utf-8")
    shim = record.worktree.parent / f".{record.worktree.name}.py"
    shim.mkdir(parents=True, exist_ok=True)
    (shim / "sitecustomize.txt").write_text("shim", encoding="utf-8")

    # active_for_branch handles None and matches story_branch or spike_branch.
    assert spike.active_for_branch(repo.root, None) == ()
    assert spike.active_for_branch(repo.root, "feat/inspect") == (record,)
    assert spike.active_for_branch(repo.root, "spike/probe-auth") == (record,)
    assert spike.active_for_branch(repo.root, "feat/other") == ()

    # status is read-only, tracks elapsed/remaining/over_budget, and matches detached spike tree.
    state_path = spike.spikes_file(repo.root)
    snapshot = state_path.read_text(encoding="utf-8")

    fake_time.wait(4)
    before_limit = spike.status(repo.root, "feat/inspect")
    assert before_limit == (
        spike.SpikeStatus(
            record=record,
            elapsed_seconds=240.0,
            remaining_seconds=360.0,
            over_budget=False,
            worktree_exists=True,
        ),
    )

    fake_time.wait(7)
    after_limit = spike.status(repo.root, "feat/inspect")
    assert after_limit == (
        spike.SpikeStatus(
            record=record,
            elapsed_seconds=660.0,
            remaining_seconds=0.0,
            over_budget=True,
            worktree_exists=True,
        ),
    )

    run_git(record.worktree, "checkout", "--detach", "HEAD")
    assert spike.status(record.worktree, None) == after_limit
    assert spike.status(repo.root, None) == ()
    assert state_path.read_text(encoding="utf-8") == snapshot

    # finish rejects inside-worktree calls (both via root and via Path.cwd()).
    with pytest.raises(UsageError):
        spike.finish(record.worktree, settings, "probe-auth")
    monkeypatch.chdir(record.worktree)
    with pytest.raises(UsageError):
        spike.finish(repo.root, settings, "probe-auth")
    monkeypatch.chdir(repo.root)

    # finish rejects worktree path outside trees_dir(root).
    outside = tmp_path / "outside"
    outside.mkdir()
    tampered = json.loads(snapshot)
    tampered["probe-auth"]["worktree"] = str(outside)
    state_path.write_text(json.dumps(tampered), encoding="utf-8")
    with pytest.raises(UsageError):
        spike.finish(repo.root, settings, "probe-auth")
    assert outside.is_dir()
    state_path.write_text(snapshot, encoding="utf-8")

    # Normal finish unlinks deps without deleting story deps, removes worktree/shim/branch, clears.
    result = spike.finish(repo.root, settings, "probe-auth")
    assert result == spike.FinishResult(
        record=record,
        worktree_removed=True,
        branch_deleted=True,
    )
    assert (repo.root / repo.dep_file).exists()
    assert not os.path.lexists(record.worktree)
    assert not shim.exists()
    assert trees(repo) == []
    assert (
        git_ops.try_git(
            "show-ref", "--verify", "--quiet", "refs/heads/spike/probe-auth", cwd=repo.root
        )
        is None
    )
    assert json.loads(state_path.read_text(encoding="utf-8")) == {}

    # finish rejects a root symlink inside trees_dir(root) without touching its target.
    target = tmp_path / "symlink-target"
    target.mkdir()
    (target / "keep.txt").write_text("safe\n", encoding="utf-8")
    link_tree = git_ops.tree_path(repo.root, "spike-link-test")
    link_tree.parent.mkdir(parents=True, exist_ok=True)
    link_tree.symlink_to(target)
    state_path.write_text(
        json.dumps(
            {
                "link-test": {
                    "slug": "link-test",
                    "storyBranch": "feat/inspect",
                    "spikeBranch": "spike/link-test",
                    "worktree": str(link_tree),
                    "baseCommit": repo.head(),
                    "startedAt": fake_time.at,
                    "maxMinutes": 10,
                    "maxTurns": 15,
                    "maxProbes": 3,
                }
            }
        ),
        encoding="utf-8",
    )
    with pytest.raises(UsageError):
        spike.finish(repo.root, settings, "link-test")
    assert (target / "keep.txt").read_text(encoding="utf-8") == "safe\n"
    link_tree.unlink()
