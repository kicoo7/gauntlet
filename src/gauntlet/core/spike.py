"""Throwaway worktrees and atomic clone-wide state for tech discovery spikes."""

import json
import math
import os
import re
import shutil
from collections.abc import Mapping, Sequence
from contextlib import suppress
from dataclasses import dataclass
from pathlib import Path
from typing import cast

from gauntlet.core import atomic, config, git_ops, state
from gauntlet.core.errors import UsageError

SPIKES_FILE = "spikes.json"
LOCK_FILE = "spikes.lock"
BRANCH_PREFIX = "spike/"
TREE_PREFIX = "spike-"
_SLUG = re.compile(r"[a-z0-9][a-z0-9_-]{0,47}")


@dataclass(frozen=True)
class SpikeRecord:
    slug: str
    story_branch: str
    spike_branch: str
    worktree: Path
    base_commit: str
    started_at: float
    max_minutes: int
    max_turns: int
    max_probes: int


@dataclass(frozen=True)
class SpikeStatus:
    record: SpikeRecord
    elapsed_seconds: float
    remaining_seconds: float
    over_budget: bool
    worktree_exists: bool


@dataclass(frozen=True)
class FinishResult:
    record: SpikeRecord
    worktree_removed: bool
    branch_deleted: bool


def spikes_file(root: Path) -> Path:
    """Return the clone-wide path for active discovery spikes."""
    return git_ops.common_dir(root) / "gauntlet" / SPIKES_FILE


def validate_slug(slug: str) -> str:
    """Validate `slug` against the safe lowercase spike slug pattern."""
    if not _SLUG.fullmatch(slug):
        fix = "use 1-48 lowercase letters, digits, '-' or '_', starting with a letter or digit"
        raise UsageError(f"'{slug}' is not a valid spike slug", fix)
    return slug


def _malformed(path: Path, problem: str) -> UsageError:
    return UsageError(f"{path} {problem}", f"inspect or remove malformed {path}, then retry")


def _object(path: Path, value: object, what: str) -> dict[str, object]:
    if not isinstance(value, dict):
        raise _malformed(path, f"must hold an object as {what}")
    return cast(dict[str, object], value)


def _text(path: Path, value: object, what: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise _malformed(path, f"must hold a non-empty string as {what}")
    return value


def _pos_int(path: Path, value: object, what: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        raise _malformed(path, f"must hold a whole number of 1 or more as {what}")
    return value


def _nonneg_float(path: Path, value: object, what: str) -> float:
    if isinstance(value, bool) or not isinstance(value, int | float) or not 0 <= value < math.inf:
        raise _malformed(path, f"must hold a finite number of 0 or more as {what}")
    return float(value)


def _parse_record(path: Path, key: str, value: object) -> SpikeRecord:
    e = _object(path, value, f"spike '{key}'")
    slug = _text(path, e.get("slug"), f"slug of '{key}'")
    if slug != key or not _SLUG.fullmatch(slug):
        raise _malformed(path, f"has invalid slug '{slug}' under key '{key}'")
    spike_branch = _text(path, e.get("spikeBranch"), f"spikeBranch of '{key}'")
    if spike_branch != f"{BRANCH_PREFIX}{slug}":
        raise _malformed(path, f"has mismatched spikeBranch '{spike_branch}' for '{slug}'")
    return SpikeRecord(
        slug,
        _text(path, e.get("storyBranch"), f"storyBranch of '{key}'"),
        spike_branch,
        Path(_text(path, e.get("worktree"), f"worktree of '{key}'")),
        _text(path, e.get("baseCommit"), f"baseCommit of '{key}'"),
        _nonneg_float(path, e.get("startedAt"), f"startedAt of '{key}'"),
        _pos_int(path, e.get("maxMinutes"), f"maxMinutes of '{key}'"),
        _pos_int(path, e.get("maxTurns"), f"maxTurns of '{key}'"),
        _pos_int(path, e.get("maxProbes"), f"maxProbes of '{key}'"),
    )


def _read(path: Path) -> dict[str, SpikeRecord]:
    try:
        raw = cast(object, json.loads(path.read_text(encoding="utf-8")))
    except FileNotFoundError:
        return {}
    except (OSError, ValueError) as error:
        raise _malformed(path, f"cannot be read as JSON: {error}") from error
    return {k: _parse_record(path, k, v) for k, v in _object(path, raw, "the whole file").items()}


def _write(path: Path, records: Mapping[str, SpikeRecord]) -> None:
    payload = {
        slug: {
            "slug": r.slug,
            "storyBranch": r.story_branch,
            "spikeBranch": r.spike_branch,
            "worktree": str(r.worktree),
            "baseCommit": r.base_commit,
            "startedAt": r.started_at,
            "maxMinutes": r.max_minutes,
            "maxTurns": r.max_turns,
            "maxProbes": r.max_probes,
        }
        for slug, r in records.items()
    }
    try:
        atomic.write(path, json.dumps(payload, indent=2) + "\n")
    except OSError as error:
        raise UsageError(f"{path} could not be saved: {error}") from error


def _recorded_worktrees(root: Path) -> set[Path]:
    lines = git_ops.git("worktree", "list", "--porcelain", cwd=root).splitlines()
    return {Path(os.path.realpath(s[9:])) for s in lines if s.startswith("worktree ")}


def _branch_exists(root: Path, branch: str) -> bool:
    ref = f"refs/heads/{branch}"
    return git_ops.try_git("show-ref", "--verify", "--quiet", ref, cwd=root) is not None


def _delete_branch(root: Path, branch: str) -> bool:
    if not _branch_exists(root, branch):
        return False
    git_ops.git("branch", "-D", branch, cwd=root)
    return True


def _remove_worktree(root: Path, tree: Path) -> bool:
    recorded = Path(os.path.realpath(tree)) in _recorded_worktrees(root)
    existed = os.path.lexists(tree)
    if recorded and existed:
        git_ops.git("worktree", "remove", "--force", "--force", str(tree), cwd=root)
    elif recorded:
        git_ops.git("worktree", "prune", cwd=root)
    if os.path.lexists(tree):
        shutil.rmtree(tree)
    shutil.rmtree(tree.parent / f".{tree.name}.py", ignore_errors=True)
    with suppress(OSError):
        tree.parent.rmdir()
    return recorded or existed


def _story_branch(root: Path, settings: config.Config) -> str:
    branch = git_ops.current_branch(root)
    fix = "switch to a story branch, then run the same command again"
    if branch is None:
        raise UsageError("HEAD is detached; cannot start a discovery spike", fix)
    if branch == settings.default_branch:
        raise UsageError(f"cannot start a discovery spike on default branch '{branch}'", fix)
    if branch.startswith(BRANCH_PREFIX):
        raise UsageError(f"already on spike branch '{branch}'", fix)
    return branch


def _check_record_conflicts(records: Mapping[str, SpikeRecord], slug: str, story: str) -> None:
    if slug in records:
        fix = f"run gauntlet-next spike finish {slug} first"
        raise UsageError(f"a discovery spike named '{slug}' is already active", fix)
    for existing in records.values():
        if existing.story_branch == story:
            fix = f"run gauntlet-next spike finish {existing.slug} first"
            msg = f"story branch '{story}' already has active spike '{existing.slug}'"
            raise UsageError(msg, fix)


def _check_git_conflicts(root: Path, spike_branch: str, tree: Path) -> None:
    if _branch_exists(root, spike_branch):
        msg = f"branch '{spike_branch}' already exists"
        raise UsageError(msg, f"delete '{spike_branch}' or use another slug")
    if os.path.lexists(tree) or Path(os.path.realpath(tree)) in _recorded_worktrees(root):
        msg = f"spike worktree path already exists at {tree}"
        raise UsageError(msg, f"remove {tree} or use another slug")


def _rollback_start(root: Path, tree: Path, spike_branch: str, dep_dirs: Sequence[str]) -> None:
    if tree.is_dir() and not tree.is_symlink():
        with suppress(UsageError, OSError):
            git_ops.clear_deps(root, tree, dep_dirs)
    with suppress(UsageError, OSError):
        _remove_worktree(root, tree)
    with suppress(UsageError):
        _delete_branch(root, spike_branch)


def _create_and_record(
    root: Path,
    settings: config.Config,
    path: Path,
    records: Mapping[str, SpikeRecord],
    record: SpikeRecord,
) -> None:
    try:
        record.worktree.parent.mkdir(parents=True, exist_ok=True)
        hooks_off = f"core.hooksPath={os.devnull}"
        branch, tree, base = record.spike_branch, str(record.worktree), record.base_commit
        git_ops.git("-c", hooks_off, "worktree", "add", "-b", branch, tree, base, cwd=root)
        git_ops.link_deps(root, record.worktree, settings.dep_dirs)
        git_ops.copy_local(root, record.worktree, settings.link_paths)
        _write(path, {**records, record.slug: record})
    except OSError as error:
        _rollback_start(root, record.worktree, record.spike_branch, settings.dep_dirs)
        raise UsageError(f"could not create spike '{record.slug}': {error}") from error
    except BaseException:
        _rollback_start(root, record.worktree, record.spike_branch, settings.dep_dirs)
        raise


def start(root: Path, settings: config.Config, slug: str) -> SpikeRecord:
    """Create a throwaway worktree and `spike/<slug>` branch for the current story."""
    validate_slug(slug)
    story = _story_branch(root, settings)
    tree = git_ops.tree_path(root, f"{TREE_PREFIX}{slug}")
    path = spikes_file(root)
    with atomic.exclusive(path.with_name(LOCK_FILE)):
        records = _read(path)
        _check_record_conflicts(records, slug, story)
        _check_git_conflicts(root, f"{BRANCH_PREFIX}{slug}", tree)
        base = git_ops.git("rev-parse", "HEAD", cwd=root).strip()
        record = SpikeRecord(
            slug,
            story,
            f"{BRANCH_PREFIX}{slug}",
            tree,
            base,
            state.now(),
            settings.spike_max_minutes,
            settings.spike_max_turns,
            settings.spike_max_probes,
        )
        _create_and_record(root, settings, path, records, record)
    return record


def active_for_branch(root: Path, branch: str | None) -> tuple[SpikeRecord, ...]:
    """Return active spikes matching `branch`, or `()` when detached (`None`)."""
    if branch is None:
        return ()
    return tuple(
        r for r in _read(spikes_file(root)).values() if branch in (r.story_branch, r.spike_branch)
    )


def _snapshot(record: SpikeRecord, at: float) -> SpikeStatus:
    elapsed = max(0.0, at - record.started_at)
    budget = record.max_minutes * 60.0
    return SpikeStatus(
        record, elapsed, max(0.0, budget - elapsed), elapsed > budget, record.worktree.is_dir()
    )


def _matches_status(record: SpikeRecord, root_real: Path | None, branch: str | None) -> bool:
    if root_real is not None:
        return record.worktree.resolve() == root_real
    return branch in (record.story_branch, record.spike_branch)


def status(root: Path, branch: str | None) -> tuple[SpikeStatus, ...]:
    """Return read-only status for `branch`, matching worktree path when detached."""
    root_real = root.resolve() if branch is None else None
    at = state.now()
    return tuple(
        _snapshot(r, at)
        for r in _read(spikes_file(root)).values()
        if _matches_status(r, root_real, branch)
    )


def _validate_worktree_for_finish(root: Path, tree: Path) -> None:
    if tree.is_symlink():
        msg = f"spike worktree path {tree} is a symlink and will not be removed"
        raise UsageError(msg, "inspect and remove the symlink manually, then clean up spikes.json")
    trees = git_ops.trees_dir(root).resolve()
    tree_real = tree.resolve()
    if tree_real.parent != trees:
        msg = f"spike worktree {tree} lies outside {trees}"
        raise UsageError(msg, "do not edit spikes.json manually; remove the invalid entry")
    if root.resolve().is_relative_to(tree_real) or Path.cwd().resolve().is_relative_to(tree_real):
        msg = f"cannot finish spike while running inside its worktree {tree}"
        raise UsageError(msg, "cd back to the story checkout, then run spike finish again")


def finish(root: Path, settings: config.Config, slug: str) -> FinishResult:
    """Verify containment, delete the throwaway worktree and `spike/<slug>`, and clear state."""
    validate_slug(slug)
    path = spikes_file(root)
    with atomic.exclusive(path.with_name(LOCK_FILE)):
        records = _read(path)
        record = records.get(slug)
        if record is None:
            fix = "run gauntlet-next spike status to inspect active spikes"
            raise UsageError(f"no active discovery spike named '{slug}'", fix)
        _validate_worktree_for_finish(root, record.worktree)
        left = git_ops.clear_deps(root, record.worktree, settings.dep_dirs)
        if left:
            raise UsageError(f"{left[0]} could not be removed, so spike '{slug}' is kept")
        worktree_removed = _remove_worktree(root, record.worktree)
        branch_deleted = _delete_branch(root, record.spike_branch)
        _write(path, {k: v for k, v in records.items() if k != slug})
    return FinishResult(record, worktree_removed, branch_deleted)
