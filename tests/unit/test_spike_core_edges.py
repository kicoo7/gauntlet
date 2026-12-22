import json
import os
import shutil
from collections.abc import Sequence
from pathlib import Path

import pytest

from gauntlet.core import atomic, config, git_ops, spike, state
from gauntlet.core.errors import UsageError
from tests.conftest import FakeTime, Repo, trees


def _valid_entry(repo: Repo, slug: str = "probe-a", started_at: float = 0.0) -> dict[str, object]:
    return {
        "slug": slug,
        "storyBranch": "feat/edge",
        "spikeBranch": f"spike/{slug}",
        "worktree": str(git_ops.tree_path(repo.root, f"spike-{slug}")),
        "baseCommit": repo.head(),
        "startedAt": started_at,
        "maxMinutes": 1,
        "maxTurns": 1,
        "maxProbes": 1,
    }


def _write_raw_spikes(repo: Repo, text: str) -> Path:
    path = spike.spikes_file(repo.root)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def test_validate_slug_boundaries() -> None:
    for good in ("a", "0", "a_1-b", "a" * 48):
        assert spike.validate_slug(good) == good
    for bad in ("", "A", "_a", "-a", "a.b", "a/b", "a" * 49, "probe\n"):
        with pytest.raises(UsageError):
            spike.validate_slug(bad)


def test_read_empty_and_malformed_json_fail_closed(repo: Repo) -> None:
    assert spike.active_for_branch(repo.root, "feat/none") == ()
    assert spike.status(repo.root, "feat/none") == ()
    assert not spike.spikes_file(repo.root).exists()

    # Corrupt JSON syntax.
    _write_raw_spikes(repo, "{not json")
    with pytest.raises(UsageError, match="cannot be read as JSON"):
        spike.active_for_branch(repo.root, "feat/edge")

    # Top-level non-object.
    _write_raw_spikes(repo, "[]")
    with pytest.raises(UsageError, match="must hold an object"):
        spike.active_for_branch(repo.root, "feat/edge")

    # Entry non-object.
    _write_raw_spikes(repo, '{"probe-a": []}')
    with pytest.raises(UsageError, match="must hold an object"):
        spike.active_for_branch(repo.root, "feat/edge")

    # Unreadable spikes.json path (directory instead of file).
    path = spike.spikes_file(repo.root)
    path.unlink()
    path.mkdir()
    with pytest.raises(UsageError, match="cannot be read as JSON"):
        spike.active_for_branch(repo.root, "feat/edge")
    path.rmdir()


@pytest.mark.parametrize(
    ("key", "patch"),
    [
        ("probe-a", {"slug": "other"}),
        ("BadSlug", {"slug": "BadSlug", "spikeBranch": "spike/BadSlug"}),
        ("probe-a", {"slug": ""}),
        ("probe-a", {"slug": 123}),
        ("probe-a", {"storyBranch": "   "}),
        ("probe-a", {"spikeBranch": "spike/other"}),
        ("probe-a", {"spikeBranch": "other/probe-a"}),
        ("probe-a", {"worktree": ""}),
        ("probe-a", {"baseCommit": None}),
        ("probe-a", {"startedAt": -1}),
        ("probe-a", {"startedAt": True}),
        ("probe-a", {"startedAt": "10"}),
        ("probe-a", {"maxMinutes": 0}),
        ("probe-a", {"maxMinutes": True}),
        ("probe-a", {"maxTurns": -3}),
        ("probe-a", {"maxTurns": 1.5}),
        ("probe-a", {"maxProbes": "3"}),
    ],
)
def test_malformed_spike_record_fields_fail_closed(
    repo: Repo, key: str, patch: dict[str, object]
) -> None:
    entry = {**_valid_entry(repo, slug="probe-a"), **patch}
    _write_raw_spikes(repo, json.dumps({key: entry}))
    with pytest.raises(UsageError):
        spike.active_for_branch(repo.root, "feat/edge")


@pytest.mark.parametrize("bad_started", ["Infinity", "-Infinity", "NaN"])
def test_non_finite_started_at_fails_closed(repo: Repo, bad_started: str) -> None:
    entry = _valid_entry(repo)
    raw = json.dumps({"probe-a": entry}).replace('"startedAt": 0.0', f'"startedAt": {bad_started}')
    _write_raw_spikes(repo, raw)
    with pytest.raises(UsageError, match="finite number"):
        spike.active_for_branch(repo.root, "feat/edge")


def test_zero_started_at_and_min_caps_are_valid(repo: Repo) -> None:
    _write_raw_spikes(repo, json.dumps({"probe-a": _valid_entry(repo, started_at=0.0)}))
    found = spike.active_for_branch(repo.root, "feat/edge")
    assert len(found) == 1
    assert found[0].started_at == 0.0
    assert (found[0].max_minutes, found[0].max_turns, found[0].max_probes) == (1, 1, 1)


def test_start_rollback_on_copy_link_write_and_git_failures(
    repo: Repo, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo.story_branch("feat/rollback")
    settings = config.load(repo.root)

    # 1. OSError during copy_local rolls back deps, worktree, shim, branch, and empty trees_dir.
    tree1 = git_ops.tree_path(repo.root, "spike-copy-fail")
    shim1 = tree1.parent / f".{tree1.name}.py"

    def boom_copy(root: Path, tree: Path, link_paths: Sequence[str]) -> list[str]:
        del root, link_paths
        shim1.mkdir(parents=True, exist_ok=True)
        (shim1 / "x.txt").write_text("x", encoding="utf-8")
        assert (tree / repo.dep_dir).is_symlink()
        raise OSError("copy failed")

    with monkeypatch.context() as mp:
        mp.setattr(git_ops, "copy_local", boom_copy)
        with pytest.raises(UsageError, match="copy failed"):
            spike.start(repo.root, settings, "copy-fail")
    assert not os.path.lexists(tree1)
    assert not shim1.exists()
    assert not git_ops.trees_dir(repo.root).exists()
    assert (repo.root / repo.dep_file).exists()
    assert (
        git_ops.try_git(
            "show-ref", "--verify", "--quiet", "refs/heads/spike/copy-fail", cwd=repo.root
        )
        is None
    )

    # 2. OSError during link_deps rolls back worktree and branch.
    def boom_link(root: Path, tree: Path, dep_dirs: Sequence[str]) -> list[str]:
        del root, tree, dep_dirs
        raise OSError("link failed")

    with monkeypatch.context() as mp:
        mp.setattr(git_ops, "link_deps", boom_link)
        with pytest.raises(UsageError, match="link failed"):
            spike.start(repo.root, settings, "link-fail")
    assert trees(repo) == []
    assert (
        git_ops.try_git(
            "show-ref", "--verify", "--quiet", "refs/heads/spike/link-fail", cwd=repo.root
        )
        is None
    )

    # 3. OSError during atomic.write wraps into UsageError and rolls back via BaseException path.
    def boom_write(path: Path, text: str) -> None:
        del path, text
        raise OSError("disk full")

    with monkeypatch.context() as mp:
        mp.setattr(atomic, "write", boom_write)
        with pytest.raises(UsageError, match="could not be saved"):
            spike.start(repo.root, settings, "write-fail")
    assert trees(repo) == []
    assert (
        git_ops.try_git(
            "show-ref", "--verify", "--quiet", "refs/heads/spike/write-fail", cwd=repo.root
        )
        is None
    )

    # 4. UsageError during git worktree add rolls back cleanly when tree never existed.
    real_git = git_ops.git

    def boom_worktree(*args: str, cwd: Path) -> str:
        if "worktree" in args and "add" in args:
            raise UsageError("worktree add boom")
        return real_git(*args, cwd=cwd)

    with monkeypatch.context() as mp:
        mp.setattr(git_ops, "git", boom_worktree)
        with pytest.raises(UsageError, match="worktree add boom"):
            spike.start(repo.root, settings, "git-fail")
    assert trees(repo) == []


def test_start_rejects_stale_git_worktree_record_after_manual_delete(repo: Repo) -> None:
    repo.story_branch("feat/stale-rec")
    settings = config.load(repo.root)
    stale_tree = git_ops.tree_path(repo.root, "spike-ghost")
    stale_tree.parent.mkdir(parents=True, exist_ok=True)
    repo.git("worktree", "add", "--detach", str(stale_tree), "HEAD")
    shutil.rmtree(stale_tree)

    with pytest.raises(UsageError, match="already exists"):
        spike.start(repo.root, settings, "ghost")
    repo.git("worktree", "prune")


def test_status_exact_budget_boundary_clock_skew_spike_branch_and_deleted_tree(
    repo: Repo, fake_time: FakeTime
) -> None:
    repo.story_branch("feat/bounds")
    settings = config.load(repo.root)
    record = spike.start(repo.root, settings, "probe-bounds")

    # Clock skew backward clamps elapsed to 0.0.
    fake_time.at -= 30.0
    skewed = spike.status(repo.root, "spike/probe-bounds")
    assert skewed == (
        spike.SpikeStatus(
            record=record,
            elapsed_seconds=0.0,
            remaining_seconds=600.0,
            over_budget=False,
            worktree_exists=True,
        ),
    )

    # Exact budget boundary (600.0s == 10m) is NOT over_budget.
    fake_time.at = record.started_at + 600.0
    exact = spike.status(repo.root, "feat/bounds")
    assert exact[0].elapsed_seconds == 600.0
    assert exact[0].remaining_seconds == 0.0
    assert exact[0].over_budget is False

    # 1 second past budget IS over_budget, and state.now() is read consistently.
    fake_time.at = record.started_at + 601.0
    assert state.now() == record.started_at + 601.0
    over = spike.status(repo.root, "feat/bounds")
    assert over[0].over_budget is True

    # Deleted worktree directory is reflected without mutating state.
    shutil.rmtree(record.worktree)
    missing = spike.status(repo.root, "feat/bounds")
    assert missing[0].worktree_exists is False


def test_finish_prunes_deleted_tree_handles_missing_branch_and_cleans_empty_parent(
    repo: Repo,
) -> None:
    repo.story_branch("feat/prune-a")
    settings = config.load(repo.root)
    rec_a = spike.start(repo.root, settings, "prune-a")

    # Second story branch spike keeps trees_dir alive until last spike finishes.
    repo.story_branch("feat/prune-b")
    rec_b = spike.start(repo.root, settings, "prune-b")

    # Delete rec_a folder manually before finish -> git worktree prune runs.
    shutil.rmtree(rec_a.worktree)
    res_a = spike.finish(repo.root, settings, "prune-a")
    assert res_a == spike.FinishResult(rec_a, worktree_removed=True, branch_deleted=True)
    assert git_ops.trees_dir(repo.root).is_dir()
    assert spike.active_for_branch(repo.root, "feat/prune-b") == (rec_b,)

    # Delete rec_b worktree, prune record, and delete branch manually before finish.
    shutil.rmtree(rec_b.worktree)
    repo.git("worktree", "prune")
    repo.git("branch", "-D", rec_b.spike_branch)
    res_b = spike.finish(repo.root, settings, "prune-b")
    assert res_b == spike.FinishResult(rec_b, worktree_removed=False, branch_deleted=False)
    assert not git_ops.trees_dir(repo.root).exists()
    assert json.loads(spike.spikes_file(repo.root).read_text(encoding="utf-8")) == {}


def test_finish_removes_unrecorded_leftover_dir_and_rejects_errors(
    repo: Repo, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    repo.story_branch("feat/finish-edge")
    settings = config.load(repo.root)

    # Unknown and invalid slugs rejected.
    with pytest.raises(UsageError, match="no active discovery spike"):
        spike.finish(repo.root, settings, "missing")
    with pytest.raises(UsageError, match="not a valid spike slug"):
        spike.finish(repo.root, settings, "../bad")

    # Symlink pointing to ANOTHER folder inside trees_dir is still rejected.
    trees_root = git_ops.trees_dir(repo.root)
    sibling = trees_root / "sibling-dir"
    sibling.mkdir(parents=True)
    (sibling / "keep.txt").write_text("ok", encoding="utf-8")
    link_tree = git_ops.tree_path(repo.root, "spike-in-link")
    link_tree.symlink_to(sibling)
    _write_raw_spikes(repo, json.dumps({"in-link": _valid_entry(repo, slug="in-link")}))
    with pytest.raises(UsageError, match="symlink"):
        spike.finish(repo.root, settings, "in-link")
    assert (sibling / "keep.txt").read_text(encoding="utf-8") == "ok"
    link_tree.unlink()
    shutil.rmtree(sibling)

    # Nested path and trees_dir itself are rejected by containment check.
    for bad_worktree in (trees_root, trees_root / "sub" / "spike-nested"):
        entry = {**_valid_entry(repo, slug="nested"), "worktree": str(bad_worktree)}
        _write_raw_spikes(repo, json.dumps({"nested": entry}))
        with pytest.raises(UsageError, match="lies outside"):
            spike.finish(repo.root, settings, "nested")

    # Subdirectory inside worktree triggers inside-worktree refusal via root and cwd.
    spike.spikes_file(repo.root).unlink()
    rec = spike.start(repo.root, settings, "sub-guard")
    subdir = rec.worktree / "nested-dir"
    subdir.mkdir()
    with pytest.raises(UsageError, match="inside its worktree"):
        spike.finish(subdir, settings, "sub-guard")
    with monkeypatch.context() as mp:
        mp.chdir(subdir)
        with pytest.raises(UsageError, match="inside its worktree"):
            spike.finish(repo.root, settings, "sub-guard")

    # clear_deps leaving stubborn path aborts finish and preserves spikes.json.
    def stuck_deps(root: Path, tree: Path, dep_dirs: Sequence[str]) -> list[Path]:
        del root, tree, dep_dirs
        return [tmp_path / "stuck"]

    with monkeypatch.context() as mp:
        mp.setattr(git_ops, "clear_deps", stuck_deps)
        with pytest.raises(UsageError, match="could not be removed"):
            spike.finish(repo.root, settings, "sub-guard")
    assert spike.active_for_branch(repo.root, "feat/finish-edge") == (rec,)

    # Unrecorded leftover folder at worktree path is removed by shutil.rmtree.
    shutil.rmtree(rec.worktree)
    repo.git("worktree", "prune")
    rec.worktree.mkdir(parents=True)
    (rec.worktree / "leftover.txt").write_text("bye", encoding="utf-8")
    res = spike.finish(repo.root, settings, "sub-guard")
    assert res == spike.FinishResult(rec, worktree_removed=True, branch_deleted=True)
    assert not os.path.lexists(rec.worktree)
    assert not git_ops.trees_dir(repo.root).exists()


def test_start_rollback_calls_clear_deps_before_removing_worktree(
    repo: Repo, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo.story_branch("feat/rollback-deps")
    settings = config.load(repo.root)
    expected_tree = git_ops.tree_path(repo.root, "spike-clear-spy")
    cleared: list[Path] = []
    real_clear_deps = git_ops.clear_deps

    def spy_clear_deps(root: Path, tree: Path, dep_dirs: Sequence[str]) -> list[Path]:
        cleared.append(tree)
        return real_clear_deps(root, tree, dep_dirs)

    def fail_copy(root: Path, tree: Path, link_paths: Sequence[str]) -> list[str]:
        del root, tree, link_paths
        raise OSError("copy fail")

    with monkeypatch.context() as mp:
        mp.setattr(git_ops, "clear_deps", spy_clear_deps)
        mp.setattr(git_ops, "copy_local", fail_copy)
        with pytest.raises(UsageError, match="copy fail"):
            spike.start(repo.root, settings, "clear-spy")
    assert cleared == [expected_tree]
    assert not os.path.lexists(expected_tree)
