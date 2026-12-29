"""Locked scenario tests. A scenario test is a test whose name carries a scenario id of the
plan as a whole word. It is locked at a commit: either the first commit of the branch that adds
it (which must change no product file), or the commit recorded by `gauntlet-next lock tests`.
Each commit that first holds a test of a scenario locks that test, so a scenario whose tests
were added in several commits has one lock point for each of them.

The `scenarios` check proves every locked scenario by running the locked commit's test and
test-support files against the base commit and against a throwaway tree of HEAD. Later edits to
test files are free: they cannot weaken the proof because the proof runs the locked version.

Approving `unlock-test:<scenario>` while HEAD is on commit A allows one correction: the
scenario is locked again at the first commit after A that changes one of the scenario's test
files, or at A itself until there is one. That commit must change no product file. The first
run that sees it records it on the approval in `.gauntlet/approvals.json`, with a digest of
every test and test-support file that differs between A and it. From then on it holds like any
lock: edits after it are not part of the proof, and a rewritten history without it fails until
the user approves again, unless the first commit after A that changes the scenario's test
files leaves every test and test-support file as the recorded correction did.

A rebase onto a newer base commit keeps the approval: it then counts from the commit of HEAD's
history that makes the same change as A, with the same test and test-support files. Each
recorded correction is mirrored in `corrections.json` in the git directory, which no checkout
shows, and the mirror wins over what `.gauntlet/approvals.json` says of it. A new approval of
the same id, given with `gauntlet-next approve`, drops its mirrored correction; a hand edit of
`.gauntlet/approvals.json` drops nothing."""

import hashlib
import json
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, replace
from pathlib import Path
from typing import NamedTuple, cast

from gauntlet.core import approvals, atomic, git_ops
from gauntlet.core.approvals import Given
from gauntlet.core.config import Config
from gauntlet.core.errors import UsageError
from gauntlet.core.git_ops import Commit
from gauntlet.gate import ast_engine
from gauntlet.gate.gate_checks import (
    NAMED_FILES,
    Result,
    is_test_support,
    matches_any,
    product_support_files,
    promoted_support,
)
from gauntlet.gate.protocol import plan as plan_file
from gauntlet.gate.protocol.plan import Absent, Plan
from gauntlet.gate.protocol.plan_checks import Story, continues_record
from gauntlet.gate.testing.anticheat import Scope, many

NAME = "scenario-tests-locked"
LOCKS_FILE = "locks.json"
CORRECTIONS_FILE = "corrections.json"
LOCK = "gauntlet-next lock tests"
ALONE = f"commit the tests alone, or run {LOCK} before any product edit"

_FIELDS = {"scenario": "scenario", "file": "file", "fullName": "full_name", "commit": "commit"}


@dataclass(frozen=True)
class Locked:
    """One scenario test locked at a commit: its scenario id, file, full name, the commit SHA
    that holds the locked test and test-support files, and the optional plan hash."""

    scenario: str
    file: str
    full_name: str
    commit: str
    plan_hash: str | None = None


class _First(NamedTuple):
    """A scenario test as the first commit that holds it wrote it. `product` are the files
    that are no test or test-support files and that the commit changes too."""

    test: Locked
    commit: str
    product: tuple[str, ...]


type _Points = dict[str, tuple[tuple[str, tuple[str, ...]], ...]]


@dataclass(frozen=True)
class Resolved:
    """Lock resolution for a story with a valid Plan. `by_scenario` holds, for each scenario,
    one `(commit, test files)` point for each commit that locks one of its tests, in the
    order first seen."""

    locked: tuple[Locked, ...]
    mixed: tuple[_First, ...]
    invalid: tuple[str, ...]
    unlocked: tuple[str, ...]
    by_scenario: Mapping[str, tuple[tuple[str, tuple[str, ...]], ...]]
    notes: tuple[str, ...] = ()


class Verdict(NamedTuple):
    ok: bool
    next_step: str


def locks_file(root: Path, *, create: bool = True) -> Path:
    """The file that holds the lock records of every branch of the clone. It lies in the git
    directory, so every worktree of the clone shares it and no checkout shows it."""
    return git_ops.state_dir(root, create=create) / LOCKS_FILE


def _malformed(path: Path, problem: str) -> UsageError:
    return UsageError(
        f"{path} {problem}",
        f"delete {path}, then run the same command again: the scenario tests are then locked as "
        "their first commits hold them",
    )


def _records(path: Path) -> dict[str, object]:
    try:
        raw = cast(object, json.loads(path.read_text(encoding="utf-8")))
    except FileNotFoundError:
        return {}
    except (OSError, ValueError) as error:
        raise _malformed(path, f"cannot be read as JSON: {error}") from error
    if not isinstance(raw, dict):
        raise _malformed(path, "must hold one JSON object with the locked tests of each branch")
    return cast(dict[str, object], raw)


def _locked(path: Path, branch: str, value: object) -> Locked:
    entry = cast(dict[str, object], value) if isinstance(value, dict) else {}
    fields = {name: entry.get(key) for key, name in _FIELDS.items()}
    if not all(isinstance(field, str) for field in fields.values()):
        raise _malformed(
            path, f"must hold scenario, file, fullName and commit for each test of '{branch}'"
        )
    raw_hash = entry.get("planHash")
    plan_hash = raw_hash if isinstance(raw_hash, str) else None
    return Locked(**cast(dict[str, str], fields), plan_hash=plan_hash)


def recorded(root: Path, branch: str | None) -> tuple[Locked, ...]:
    """The scenario tests `gauntlet-next lock tests` recorded for the branch. A missing file, a
    branch without a record and a detached HEAD give none. A file that cannot be read as lock
    records stops the command."""
    path = locks_file(root, create=False)
    records = _records(path)
    if branch not in records:
        return ()
    tests = records[branch]
    if not isinstance(tests, list):
        raise _malformed(path, f"must hold a list of locked tests for the branch '{branch}'")
    return tuple(_locked(path, branch, test) for test in cast(list[object], tests))


def _in_source(
    name: str, source: str, ids: Sequence[str], commit: str, plan_hash: str | None = None
) -> list[Locked]:
    return [
        Locked(scenario, name, test.full_name, commit, plan_hash)
        for scenario in ids
        for test in ast_engine.scenario_tests(name, source, scenario)
    ]


def _in_source_quiet(
    name: str, source: str, ids: Sequence[str], commit: str, plan_hash: str | None = None
) -> list[Locked]:
    try:
        return _in_source(name, source, ids, commit, plan_hash)
    except ast_engine.SyntaxEngineError:
        return []


def current(
    root: Path, files: Iterable[str], ids: Sequence[str], commit: str, plan_hash: str | None = None
) -> list[Locked]:
    """The scenario tests the files of the checkout hold now, tagged with `commit`. Raises
    SyntaxEngineError for a file that does not parse."""
    found: list[Locked] = []
    for name in files:
        source = (root / name).read_text(encoding="utf-8", errors="replace")
        found += _in_source(name, source, ids, commit, plan_hash)
    return found


def _scenario_ids(plan: Plan) -> list[str]:
    return list(dict.fromkeys(scenario.id for scenario in plan.scenarios if scenario.id))


def _part_scenario_ids(plan: Plan, part: int | None) -> list[str]:
    """The scenario ids of the part a run looks at, picked as the `scenarios` check picks them:
    every id of a plan without parts when no part is named, else the ids of the selected part."""
    ids = _scenario_ids(plan)
    if part is None and not plan.parts:
        return ids
    wanted = set(plan_file.scenario_ids_of(plan, plan_file.select_part(plan, part)))
    return [scenario for scenario in ids if scenario in wanted]


def _is_test_file(settings: Config, path: str) -> bool:
    return matches_any(settings.test_globs)(path) and ast_engine.supported(path)


def _is_test_or_support(
    settings: Config, path: str, promoted: frozenset[str] = frozenset()
) -> bool:
    return matches_any(settings.test_globs)(path) or (
        is_test_support(path) and path not in promoted
    )


def _is_product_file(settings: Config, path: str, promoted: frozenset[str] = frozenset()) -> bool:
    return not _is_test_or_support(settings, path, promoted) and not git_ops.is_gauntlet_artifact(
        path
    )


def _is_ancestor(root: Path, older: str, newer: str) -> bool:
    return git_ops.try_git("merge-base", "--is-ancestor", older, newer, cwd=root) is not None


def _history_product_files(
    root: Path, settings: Config, base: str, end: str, promoted: frozenset[str]
) -> list[str]:
    """Non-test/support files touched by any commit from `base` to `end`."""
    found: set[str] = set()
    for commit in git_ops.commits_since(root, base, end):
        for path in commit.files:
            if _is_product_file(settings, path, promoted):
                found.add(path)
    return sorted(found)


def _read_at(root: Path, commit: str, paths: Sequence[str]) -> list[tuple[str, str]]:
    blobs = git_ops.files_at(root, commit)
    wanted = [(name, blobs[name]) for name in paths if name in blobs]
    if not wanted:
        return []
    raw = git_ops.read_blobs(root, [sha for _, sha in wanted])
    return [
        (name, data.decode("utf-8", errors="replace"))
        for (name, _), data in zip(wanted, raw, strict=True)
    ]


def _at_base(
    root: Path, settings: Config, base: str, commits: Sequence[Commit], ids: Sequence[str]
) -> set[tuple[str, str]]:
    """(scenario, full_name) for every scenario test the base commit already holds in any file
    the branch touched."""
    present, deleted = git_ops.changed_files(root, base)
    from_commits = {path for commit in commits for path in commit.files}
    files = sorted(
        path
        for path in {*present, *deleted, *git_ops.renamed(root, base), *from_commits}
        if _is_test_file(settings, path)
    )
    seen: set[tuple[str, str]] = set()
    for name, source in _read_at(root, base, files):
        for test in _in_source_quiet(name, source, ids, base):
            seen.add((test.scenario, test.full_name))
    return seen


def _tests_in_commit(
    root: Path, settings: Config, commit: Commit, ids: Sequence[str]
) -> list[Locked]:
    wanted = [name for name in commit.files if _is_test_file(settings, name)]
    found: list[Locked] = []
    for name, source in _read_at(root, commit.sha, wanted):
        found += _in_source_quiet(name, source, ids, commit.sha)
    return found


def _first_commits(
    scope: Scope, ids: Sequence[str], record: Sequence[Locked], promoted: frozenset[str]
) -> list[_First]:
    """First commit on the branch that adds each scenario test not already on the base or in the
    lock record."""
    root, settings, base = scope.context.root, scope.context.settings, scope.context.base
    commits = git_ops.commits_since(root, base)
    seen = _at_base(root, settings, base, commits, ids) | {
        (t.scenario, t.full_name) for t in record
    }
    found: list[_First] = []
    for commit in commits:
        product = tuple(path for path in commit.files if _is_product_file(settings, path, promoted))
        for test in _tests_in_commit(root, settings, commit, ids):
            key = (test.scenario, test.full_name)
            if key not in seen:
                seen.add(key)
                found.append(_First(test, commit.sha, product))
    return found


def _add_scenario_point(by_scenario: _Points, test: Locked) -> None:
    """Add the file of `test` to the point of its lock commit, made when the scenario has
    none at that commit yet."""
    points = dict(by_scenario.get(test.scenario, ()))
    points[test.commit] = tuple(dict.fromkeys((*points.get(test.commit, ()), test.file)))
    by_scenario[test.scenario] = tuple(points.items())


def _is_merged_old(root: Path, base: str, test: Locked, plan_hash: str) -> bool:
    """Whether `test` is a stale lock record from an earlier merged story on the same branch."""
    if not _is_ancestor(root, test.commit, base):
        return False
    if test.plan_hash is not None:
        return test.plan_hash != plan_hash
    return test.commit != base


def _support_delta(
    root: Path, settings: Config, base_sha: str, target_sha: str, promoted: frozenset[str]
) -> tuple[dict[str, str], set[str]]:
    base_blobs = {
        p: sha
        for p, sha in git_ops.files_at(root, base_sha).items()
        if _is_test_or_support(settings, p, promoted)
    }
    target_blobs = {
        p: sha
        for p, sha in git_ops.files_at(root, target_sha).items()
        if _is_test_or_support(settings, p, promoted)
    }
    changed = {p: sha for p, sha in target_blobs.items() if base_blobs.get(p) != sha}
    deleted = {p for p in base_blobs if p not in target_blobs}
    return changed, deleted


def _first_test_only_commits(
    root: Path, settings: Config, base: str, promoted: frozenset[str]
) -> list[Commit]:
    found: list[Commit] = []
    for commit in git_ops.commits_since(root, base):
        if any(_is_product_file(settings, p, promoted) for p in commit.files):
            break
        found.append(commit)
    return found


def _rebased_commit(
    root: Path, settings: Config, base: str, recorded_sha: str, promoted: frozenset[str]
) -> str | None:
    """If `recorded_sha` was rebased onto `base` without changing its test/support files,
    return the matching pure test-only commit SHA in `base..HEAD`."""
    if git_ops.try_git("cat-file", "-e", f"{recorded_sha}^{{commit}}", cwd=root) is None:
        return None
    old_base = git_ops.try_git("merge-base", recorded_sha, base, cwd=root)
    if old_base is None:
        return None
    old_base_sha = old_base.strip()
    if _history_product_files(root, settings, old_base_sha, recorded_sha, promoted):
        return None
    wanted = _support_delta(root, settings, old_base_sha, recorded_sha, promoted)
    for commit in _first_test_only_commits(root, settings, base, promoted):
        if _support_delta(root, settings, base, commit.sha, promoted) == wanted:
            return commit.sha
    return None


def _record_problem(
    root: Path, settings: Config, base: str, test: Locked, promoted: frozenset[str]
) -> tuple[str | None, str | None]:
    """Return `(effective_commit, error_message)` for a recorded lock."""
    if _is_ancestor(root, test.commit, base):
        return None, (
            f'scenario test {test.scenario} "{test.full_name}" in {test.file} was locked at '
            f"{test.commit[:12]}, which is not in the history of HEAD [unlock-test:{test.scenario}]"
        )
    if not _is_ancestor(root, test.commit, "HEAD"):
        rebased = _rebased_commit(root, settings, base, test.commit, promoted)
        if rebased is not None:
            return rebased, None
        return None, (
            f'scenario test {test.scenario} "{test.full_name}" in {test.file} was locked at '
            f"{test.commit[:12]}, which is not in the history of HEAD [unlock-test:{test.scenario}]"
        )
    touched = _history_product_files(root, settings, base, test.commit, promoted)
    if touched:
        return None, (
            f'scenario test {test.scenario} "{test.full_name}" in {test.file} was locked at '
            f"{test.commit[:12]}, after product code was already changed ({_format_many(touched)}) "
            f"[unlock-test:{test.scenario}]"
        )
    return test.commit, None


def _is_stale_record(
    root: Path,
    settings: Config,
    base: str,
    test: Locked,
    plan_hash: str,
    promoted: frozenset[str],
) -> bool:
    """Whether `test` is a stale record: one an earlier story on the same branch name delivered
    onto the default branch, merged into the base or squashed onto where HEAD left
    `origin/<default branch>`. A changed plan alone never makes a record stale."""
    if _is_merged_old(root, base, test, plan_hash):
        return True
    return (
        test.plan_hash is not None
        and test.plan_hash != plan_hash
        and base == _default_base(root, settings)
        and _is_squash_delivered(root, settings, base, test, promoted)
    )


def _default_base(root: Path, settings: Config) -> str | None:
    """Where HEAD left the default branch of the `origin` remote, or None without one."""
    target = f"refs/remotes/origin/{settings.default_branch}"
    found = git_ops.try_git("merge-base", "HEAD", target, cwd=root)
    return found.strip() if found else None


def _holds_test(root: Path, commit: str, test: Locked) -> bool:
    """Whether `commit` holds `test` in its file under its scenario and full name."""
    names = [
        found.full_name
        for name, source in _read_at(root, commit, [test.file])
        for found in _in_source_quiet(name, source, [test.scenario], commit)
    ]
    return test.full_name in names


def _fork_lacks_test(root: Path, default_base: str, test: Locked) -> bool:
    fork = git_ops.try_git("merge-base", test.commit, default_base, cwd=root)
    return fork is not None and not _holds_test(root, fork.strip(), test)


def _is_squash_delivered(
    root: Path, settings: Config, default_base: str, test: Locked, promoted: frozenset[str]
) -> bool:
    """Whether the lock commit of `test` reached `default_base` squashed: it left HEAD, was not
    rebased onto the base, still exists, and the test is on `default_base` but was not where
    the lock commit forked from it."""
    exists = git_ops.try_git("cat-file", "-e", f"{test.commit}^{{commit}}", cwd=root)
    return (
        exists is not None
        and not _is_ancestor(root, test.commit, "HEAD")
        and _rebased_commit(root, settings, default_base, test.commit, promoted) is None
        and _holds_test(root, default_base, test)
        and _fork_lacks_test(root, default_base, test)
    )


def _is_delivered_to_base(
    root: Path, settings: Config, base: str, test: Locked, promoted: frozenset[str]
) -> bool:
    """Whether `test`'s lock commit is delivered onto the default branch of `origin`, merged or
    squashed. Never with a base other than where HEAD left that branch, so `--base` cannot
    drop a lock record."""
    return base == _default_base(root, settings) and (
        _is_ancestor(root, test.commit, base)
        or _is_squash_delivered(root, settings, base, test, promoted)
    )


def _undelivered(
    root: Path,
    settings: Config,
    base: str,
    tests: Sequence[Locked],
    promoted: frozenset[str],
    selected: Iterable[str] = (),
) -> list[Locked]:
    """`tests` without the records outside the `selected` scenarios that are delivered."""
    keep = set(selected)
    return [
        t
        for t in tests
        if t.scenario in keep or not _is_delivered_to_base(root, settings, base, t, promoted)
    ]


def _sync_records(
    root: Path,
    settings: Config,
    base: str,
    branch: str | None,
    plan_hash: str,
    pure_firsts: Sequence[Locked],
    resolved_scenarios: set[str],
    promoted: frozenset[str],
    selected: set[str],
) -> None:
    if branch is None:
        return
    raw_existing = recorded(root, branch)
    fresh = [
        t
        for t in raw_existing
        if not _is_stale_record(root, settings, base, t, plan_hash, promoted)
    ]
    kept = _undelivered(root, settings, base, fresh, promoted, selected)
    retagged = [
        Locked(t.scenario, t.file, t.full_name, t.commit, plan_hash)
        if t.scenario in resolved_scenarios and t.plan_hash != plan_hash
        else t
        for t in kept
    ]
    known = {(t.scenario, t.full_name) for t in retagged}
    added = [
        Locked(t.scenario, t.file, t.full_name, t.commit, plan_hash)
        for t in pure_firsts
        if (t.scenario, t.full_name) not in known
        and not _history_product_files(root, settings, base, t.commit, promoted)
    ]
    updated = [*retagged, *added]
    if updated != list(raw_existing):
        _save(root, branch, updated)


class _Found(NamedTuple):
    """Where an approval locks a scenario again, or why it cannot."""

    point: str | None
    refused: str | None


class _Correction(NamedTuple):
    commit: str
    product: tuple[str, ...]


def _correction(
    root: Path, settings: Config, given: str, files: Sequence[str], promoted: frozenset[str]
) -> _Correction | None:
    """The first commit after `given` that changes one of the scenario's test `files`, with
    the product files it changes too."""
    for commit in git_ops.commits_since(root, given):
        if any(path in commit.files for path in files):
            product = (p for p in commit.files if _is_product_file(settings, p, promoted))
            return _Correction(commit.sha, tuple(product))
    return None


def _tests_digest(root: Path, settings: Config, given: str, commit: str) -> str:
    """The SHA-256 of every test and test-support file that differs between the approval
    commit `given` and `commit`: the same for a correction reworded, rebased or moved past
    product commits, and different once any test or helper around it changed. Every
    test-support file counts, whatever product code imports at HEAD."""
    changed, deleted = _support_delta(root, settings, given, commit, frozenset())
    summary = json.dumps([sorted(changed.items()), sorted(deleted)])
    return hashlib.sha256(summary.encode()).hexdigest()


def _is_from_base(root: Path, base: str, given: str) -> bool:
    return _is_ancestor(root, base, given) and _is_ancestor(root, given, "HEAD")


class _Unlock(NamedTuple):
    """One `unlock-test` approval of a locked scenario, the scenario's test files and the
    commit of HEAD's history the approval counts from: its own, or the one a rebase made of
    it."""

    scenario: str
    given: Given
    files: tuple[str, ...]
    commit: str


def _gone(unlock: _Unlock, correction: str) -> str:
    scenario = unlock.scenario
    return (
        f"scenario test {scenario} was locked again at {correction[:12]} by "
        f"unlock-test:{scenario}, which is not in the history of HEAD, and no commit after the "
        f"approval makes the same change [unlock-test:{scenario}]"
    )


def _saved_point(scope: Scope, unlock: _Unlock, promoted: frozenset[str]) -> _Found:
    """Where a recorded correction locks the scenario now: the correction itself, or a commit
    that makes the same change when the history was rewritten."""
    root, settings, base = scope.context.root, scope.context.settings, scope.context.base
    correction = unlock.given.correction or ""
    if _is_ancestor(root, correction, "HEAD") and not _is_ancestor(root, correction, base):
        return _Found(correction, None)
    found = _correction(root, settings, unlock.commit, unlock.files, promoted)
    if (
        found
        and not found.product
        and _tests_digest(root, settings, unlock.commit, found.commit) == unlock.given.tests
    ):
        return _Found(found.commit, None)
    return _Found(None, _gone(unlock, correction))


def _new_point(
    scope: Scope, branch: str | None, unlock: _Unlock, promoted: frozenset[str]
) -> _Found:
    """Where an approval without a recorded correction locks the scenario. The correction is
    recorded on the approval the first time it is seen."""
    root, settings, scenario = scope.context.root, scope.context.settings, unlock.scenario
    found = _correction(root, settings, unlock.commit, unlock.files, promoted)
    if found is None:
        point = git_ops.git("rev-parse", "--verify", f"{unlock.commit}^{{commit}}", cwd=root)
        return _Found(point.strip(), None)
    if found.product:
        return _Found(
            None,
            f"the correction of scenario test {scenario} in {found.commit[:12]} also changes "
            f"product code ({_format_many(found.product)}): commit the corrected test alone "
            f"[unlock-test:{scenario}]",
        )
    if branch is not None:
        digest = _tests_digest(root, settings, unlock.commit, found.commit)
        approvals.record_correction(root, branch, unlock.given, found.commit, digest)
        _mirror_correction(root, branch, unlock.given, found.commit, digest)
    return _Found(found.commit, None)


def _mirror_file(root: Path, *, create: bool = True) -> Path:
    return git_ops.state_dir(root, create=create) / CORRECTIONS_FILE


def _mirror(root: Path) -> dict[str, object]:
    path = _mirror_file(root, create=False)
    try:
        raw = cast(object, json.loads(path.read_text(encoding="utf-8")))
    except FileNotFoundError:
        return {}
    except (OSError, ValueError) as error:
        raise UsageError(f"{path} cannot be read as JSON: {error}", approvals.FIX) from error
    return cast(dict[str, object], raw) if isinstance(raw, dict) else {}


def _mirror_entries(records: Mapping[str, object], branch: str) -> list[dict[str, object]]:
    found = records.get(branch)
    entries = cast(list[object], found) if isinstance(found, list) else []
    return [cast(dict[str, object], entry) for entry in entries if isinstance(entry, dict)]


def _mirror_correction(root: Path, branch: str, given: Given, correction: str, tests: str) -> None:
    """Keep the correction recorded on the approval `given` where no checkout shows it."""
    entry = {"id": given.id, "commit": given.commit, "correction": correction, "tests": tests}
    with atomic.exclusive(git_ops.state_dir(root) / approvals.LOCK_FILE):
        records = _mirror(root)
        records[branch] = [*_mirror_entries(records, branch), entry]
        atomic.write(_mirror_file(root), json.dumps(records, indent=2) + "\n")


def forget_corrections(root: Path, branch: str, item: str) -> None:
    """Drop the corrections mirrored for the approval id `item` on the branch: the user
    approved it again, so the new approval allows a new correction."""
    with atomic.exclusive(git_ops.state_dir(root) / approvals.LOCK_FILE):
        records = _mirror(root)
        entries = _mirror_entries(records, branch)
        kept = [entry for entry in entries if entry.get("id") != item]
        if len(kept) < len(entries):
            records[branch] = kept
            atomic.write(_mirror_file(root), json.dumps(records, indent=2) + "\n")


def _mirrored(root: Path, branch: str | None, given: Given) -> Given:
    """`given` with the correction the mirror holds for it, whatever `.gauntlet/approvals.json`
    says of it now."""
    entries = _mirror_entries(_mirror(root), branch) if branch is not None else []
    for entry in entries:
        correction, tests = entry.get("correction"), entry.get("tests")
        same = (entry.get("id"), entry.get("commit")) == (given.id, given.commit)
        if same and isinstance(correction, str) and isinstance(tests, str):
            return replace(given, correction=correction, tests=tests)
    return given


def _patch_id(root: Path, sha: str) -> str | None:
    """The stable patch id of the commit, None for an empty, merge or root commit."""
    diff = git_ops.git("diff-tree", "-p", "--no-color", "--no-renames", sha, cwd=root)
    found = git_ops.git("patch-id", "--stable", cwd=root, stdin=diff).split()
    return found[0] if found else None


def _old_base(root: Path, base: str, given: str) -> str | None:
    """Where the approval commit `given` left an older base commit, when HEAD was rebased onto
    `base` since; None when `given` is gone, on the base or on top of it."""
    found = (git_ops.try_git("merge-base", given, base, cwd=root) or "").strip()
    if found in ("", base) or _is_ancestor(root, given, base):
        return None
    return found


def _same_correction(root: Path, settings: Config, commit: str, unlock: _Unlock) -> bool:
    """Whether the recorded correction of the approval follows `commit` unchanged."""
    found = _correction(root, settings, commit, unlock.files, frozenset())
    return (
        found is not None
        and not found.product
        and _tests_digest(root, settings, commit, found.commit) == unlock.given.tests
    )


def _is_rebased_copy(
    root: Path, settings: Config, commit: str, patch: str | None, unlock: _Unlock
) -> bool:
    if patch is not None:
        return _patch_id(root, commit) == patch
    return unlock.given.correction is not None and _same_correction(root, settings, commit, unlock)


def _rebased_approval(scope: Scope, unlock: _Unlock) -> str | None:
    """The commit of HEAD's history a rebase onto the base commit made of the approval commit:
    the same patch (or, for an empty commit, the same recorded correction after it) with the
    same test and test-support files changed since the base."""
    root, settings, base = scope.context.root, scope.context.settings, scope.context.base
    old_base = _old_base(root, base, unlock.given.commit)
    if old_base is None:
        return None
    wanted = _support_delta(root, settings, old_base, unlock.given.commit, frozenset())
    patch = _patch_id(root, unlock.given.commit)
    for commit in git_ops.commits_since(root, base):
        if _support_delta(
            root, settings, base, commit.sha, frozenset()
        ) == wanted and _is_rebased_copy(root, settings, commit.sha, patch, unlock):
            return commit.sha
    return None


def _counts_from(scope: Scope, unlock: _Unlock) -> str | None:
    """The commit of HEAD's history the approval counts from, None when it does not count."""
    root, base = scope.context.root, scope.context.base
    if _is_from_base(root, base, unlock.given.commit):
        return unlock.given.commit
    return _rebased_approval(scope, unlock)


def _scenario_files(
    root: Path, settings: Config, base: str, commit: str, scenario: str
) -> tuple[str, ...]:
    """The test files that differ from the base commit at `commit` and hold a test of the
    scenario there."""
    before = git_ops.files_at(root, base)
    changed = [
        path
        for path, blob in git_ops.files_at(root, commit).items()
        if before.get(path) != blob and _is_test_file(settings, path)
    ]
    found = [
        test.file
        for name, source in _read_at(root, commit, changed)
        for test in _in_source_quiet(name, source, [scenario], commit)
    ]
    return tuple(dict.fromkeys(found))


class _Relocked(NamedTuple):
    """The scenarios `unlock-test` approvals lock again, with their new lock commits and test
    files, why an approval cannot lock its scenario again, and notes on approvals that do not
    count."""

    points: _Points
    refused: dict[str, str]
    notes: list[str]


def _point(scope: Scope, branch: str | None, unlock: _Unlock, promoted: frozenset[str]) -> _Found:
    """Where the approval locks the scenario again: at its recorded correction, mirrored or
    not, else at the correction first seen now."""
    if unlock.given.correction:
        return _saved_point(scope, unlock, promoted)
    return _new_point(scope, branch, unlock, promoted)


def _relocked(
    scope: Scope, branch: str | None, locked: Sequence[Locked], promoted: frozenset[str]
) -> _Relocked:
    root, settings, base = scope.context.root, scope.context.settings, scope.context.base
    approved = approvals.load(root, branch)
    found = _Relocked({}, {}, [])
    for scenario in dict.fromkeys(test.scenario for test in locked):
        given = approved.latest(f"unlock-test:{scenario}")
        if given is None:
            continue
        old = tuple(dict.fromkeys(test.file for test in locked if test.scenario == scenario))
        unlock = _Unlock(scenario, _mirrored(root, branch, given), old, given.commit)
        commit = _counts_from(scope, unlock)
        if commit is None:
            found.notes.append(
                f"unlock-test:{scenario} was given at {given.commit[:12]}, which is not a commit "
                "from the base commit to HEAD, so it does not count"
            )
            continue
        point, refused = _point(scope, branch, unlock._replace(commit=commit), promoted)
        if point is None:
            found.refused[scenario] = refused or ""
            continue
        files = _scenario_files(root, settings, base, point, scenario) or old
        found.points[scenario] = ((point, tuple(dict.fromkeys(files))),)
    return found


def _settle_locked(
    scope: Scope,
    record: Sequence[Locked],
    pure_firsts: Sequence[Locked],
    promoted: frozenset[str],
    relocked: _Relocked,
) -> tuple[list[str], list[str], _Points]:
    root, settings, base = scope.context.root, scope.context.settings, scope.context.base
    invalid = list(dict.fromkeys(relocked.refused.values()))
    unlocked: list[str] = []
    by_scenario: _Points = {}
    for is_recorded, test in [*((True, t) for t in record), *((False, t) for t in pure_firsts)]:
        if test.scenario in relocked.points:
            unlocked.append(f"unlock-test:{test.scenario}")
            by_scenario[test.scenario] = relocked.points[test.scenario]
        elif is_recorded:
            effective, problem = _record_problem(root, settings, base, test, promoted)
            if problem is not None:
                invalid.append(problem)
            elif effective is not None:
                _add_scenario_point(
                    by_scenario,
                    Locked(test.scenario, test.file, test.full_name, effective, test.plan_hash),
                )
        else:
            _add_scenario_point(by_scenario, test)
    return invalid, unlocked, by_scenario


def _test_files(root: Path, cfg: Config, base: str) -> list[str]:
    return [
        p
        for p in git_ops.changed_files(root, base)[0]
        if _is_test_file(cfg, p) and (root / p).is_file()
    ]


def _base_keys(
    root: Path, base: str, files: Sequence[str], ids: Sequence[str]
) -> set[tuple[str, str]]:
    old = [o for o, n in git_ops.renamed(root, base).items() if n in files]
    return {
        (t.scenario, t.full_name)
        for n, s in _read_at(root, base, sorted({*files, *old}))
        for t in _in_source_quiet(n, s, ids, base)
    }


def new_scenario_ids(root: Path, cfg: Config, base: str, plan: Plan) -> set[str]:
    files, ids = _test_files(root, cfg, base), _scenario_ids(plan)
    seen = _base_keys(root, base, files, ids)
    return {
        t.scenario
        for n in files
        for t in _in_source_quiet(n, (root / n).read_text("utf-8", "replace"), ids, "HEAD")
        if (t.scenario, t.full_name) not in seen
    }


def _active_rec(story: Story, ph: str, ids: Sequence[str], prom: frozenset[str]) -> list[Locked]:
    c = story.scope.context
    return (
        []
        if story.ci
        else [
            t
            for t in recorded(c.root, story.branch)
            if t.scenario in ids and not _is_stale_record(c.root, c.settings, c.base, t, ph, prom)
        ]
    )


def resolve(story: Story, *, persist: bool = False) -> Resolved:
    """Resolve every scenario test lock point of the part `story` looks at (`story` must have a
    valid `Plan`)."""
    plan = story.plan
    assert isinstance(plan, Plan)
    if "scenarios-lock" in story.waived:
        return Resolved((), (), (), (), {})
    scope = story.scope
    root, settings, base = scope.context.root, scope.context.settings, scope.context.base
    promoted = promoted_support(scope.context)
    ids = _part_scenario_ids(plan, story.part)
    record = _active_rec(story, plan.content_hash, ids, promoted)
    firsts = _first_commits(scope, ids, record, promoted)
    mixed = tuple(first for first in firsts if first.product)
    pure_firsts = [first.test for first in firsts if not first.product]
    relocked = (
        _Relocked({}, {}, [])
        if story.ci
        else _relocked(scope, story.branch, [*record, *pure_firsts], promoted)
    )
    invalid, unlocked, by_scenario = _settle_locked(scope, record, pure_firsts, promoted, relocked)
    if persist:
        _sync_records(
            root,
            settings,
            base,
            story.branch,
            plan.content_hash,
            pure_firsts,
            set(by_scenario),
            promoted,
            set(ids),
        )
    return Resolved(
        locked=(*record, *pure_firsts),
        mixed=mixed,
        invalid=tuple(invalid),
        unlocked=tuple(dict.fromkeys(unlocked)),
        by_scenario=by_scenario,
        notes=(
            *(
                f"{scenario} locked again at {points[0][0][:12]} by unlock-test:{scenario}"
                for scenario, points in relocked.points.items()
                if points[0][0]
            ),
            *relocked.notes,
        ),
    )


def _mixed(first: _First) -> str:
    test = first.test
    return (
        f'scenario test {test.scenario} "{test.full_name}" in {test.file} was first committed '
        f"together with product code ({', '.join(first.product[:NAMED_FILES])} in "
        f"{first.commit[:12]}): {ALONE}"
    )


def _lock_sha(root: Path, branch: str) -> str | None:
    tests = recorded(root, branch)
    return tests[0].commit if tests else None


def _has_continued_other(story: Story, app_records: dict[str, tuple[str, str | None]]) -> bool:
    root, base = story.scope.context.root, story.scope.context.base
    for other in sorted(_records(locks_file(root, create=False))):
        if other != story.branch and continues_record(root, base, other, _lock_sha(root, other)):
            return True
    return any(
        other != story.branch and sha is not None and continues_record(root, base, other, sha)
        for other, (_, sha) in sorted(app_records.items())
    )


def _has_renamed_lock_or_approval(story: Story, plan: Absent) -> bool:
    root, base = story.scope.context.root, story.scope.context.base
    app_records = approvals.plan_records(root, base)
    if plan.branch is not None:
        sha = _lock_sha(root, plan.branch) or (
            app_records[plan.branch][1] if plan.branch in app_records else None
        )
        if not continues_record(root, base, plan.branch, sha):
            return False
        return bool(recorded(root, plan.branch)) or plan.branch in app_records
    return _has_continued_other(story, app_records)


def check(story: Story) -> Result:
    """Every locked scenario test was first committed alone (or locked via `lock tests`) at a
    commit in the history of HEAD. Edits after the lock commit are free because `scenarios`
    proves the story using the locked commit's test and test-support files."""
    plan, scope = story.plan, story.scope
    if isinstance(plan, Absent):
        root, base = scope.context.root, scope.context.base
        has_active = any(
            not _is_ancestor(root, t.commit, base) for t in recorded(root, story.branch)
        )
        if has_active or _has_renamed_lock_or_approval(story, plan):
            return Result(
                NAME,
                "fail",
                f"scenario tests are locked for this branch, and now {plan.reason}: restore "
                f"{plan_file.PLAN_FILE}",
            )
        return Result(NAME, "skip", plan.reason)
    resolved = resolve(story, persist=True)
    if not resolved.locked and not resolved.mixed:
        return Result(NAME, "skip", "no scenario test is committed or locked yet")
    failures = [
        *(_mixed(first) for first in resolved.mixed),
        *resolved.invalid,
    ]
    notes = "".join(f"; {note}" for note in resolved.notes)
    if failures:
        return Result(NAME, "fail", "; ".join(failures) + notes, approvals=resolved.unlocked)
    approved = f", {len(resolved.unlocked)} approved" if resolved.unlocked else ""
    return Result(
        NAME,
        "pass",
        f"{many(len(resolved.locked), 'scenario test')} as locked{approved}{notes}",
        approvals=resolved.unlocked,
    )


def _product_files(
    root: Path, settings: Config, base: str, promoted: frozenset[str]
) -> tuple[list[str], list[str]]:
    """(the files that are no test or test-support files and differ from the base commit, the
    test files the syntax engine reads that differ from it and exist)."""
    present, deleted = git_ops.changed_files(root, base)
    touched = sorted({*present, *deleted, *git_ops.renamed(root, base)})
    tests = [name for name in present if _is_test_file(settings, name) and (root / name).is_file()]
    return [name for name in touched if _is_product_file(settings, name, promoted)], tests


def _refused(reason: str, next_step: str) -> Verdict:
    print(f"FAIL lock tests: {reason}", flush=True)
    return Verdict(False, next_step)


def _dump_locked(test: Locked) -> dict[str, object]:
    entry: dict[str, object] = {key: getattr(test, name) for key, name in _FIELDS.items()}
    if test.plan_hash is not None:
        entry["planHash"] = test.plan_hash
    return entry


def _save(root: Path, branch: str, tests: Sequence[Locked]) -> None:
    path = locks_file(root)
    records = _records(path)
    records[branch] = [_dump_locked(test) for test in tests]
    try:
        atomic.write(path, json.dumps(records, indent=2) + "\n")
    except OSError as error:
        raise UsageError(f"the lock record could not be saved as {path}: {error}") from error


def _plan_of(root: Path, branch: str | None) -> tuple[str, Plan]:
    if branch is None:
        raise UsageError(
            "HEAD is on no branch, and scenario tests are locked for a branch",
            f"switch to the story branch, then run {LOCK} again",
        )
    plan = plan_file.read(root, branch)
    if isinstance(plan, Absent):
        raise UsageError(
            f"{plan.reason}, so the scenarios of this branch are not known",
            f"write the plan of this branch to {plan_file.PLAN_FILE}, then run {LOCK} again",
        )
    return branch, plan


def _format_many(names: Sequence[str]) -> str:
    more = f", and {len(names) - NAMED_FILES} more" if len(names) > NAMED_FILES else ""
    return ", ".join(names[:NAMED_FILES]) + more


def _lock_precheck(
    root: Path, settings: Config, base: str, promoted: frozenset[str]
) -> tuple[Verdict | None, list[str]]:
    product, files = _product_files(root, settings, base, promoted)
    if product:
        differ = "differs" if len(product) == 1 else "differ"
        return (
            _refused(
                f"{many(len(product), 'non-test file')} already {differ} from the base commit: "
                f"{_format_many(product)}",
                "keep the scenario tests as they are: they can be locked only before the first "
                "product edit, and without a lock record they must be committed alone, before any "
                "product file",
            ),
            [],
        )
    history_product = _history_product_files(root, settings, base, "HEAD", promoted)
    if history_product:
        return (
            _refused(
                f"{many(len(history_product), 'non-test file')} already touched in branch history "
                f"since the base commit: {_format_many(history_product)}",
                "keep the scenario tests as they are: they can be locked only before any product "
                "commit on the branch",
            ),
            [],
        )
    dirty = git_ops.uncommitted(root)
    if dirty:
        return (
            _refused(
                f"uncommitted or untracked files exist: {_format_many(dirty)}",
                f"commit the test files first, then run {LOCK} again",
            ),
            [],
        )
    return None, files


def _save_new_locks(
    root: Path,
    settings: Config,
    branch: str,
    base: str,
    plan_hash: str,
    tests: Sequence[Locked],
    promoted: frozenset[str],
) -> Verdict:
    fresh = [
        t
        for t in recorded(root, branch)
        if not _is_stale_record(root, settings, base, t, plan_hash, promoted)
    ]
    active = _undelivered(root, settings, base, fresh, promoted)
    known_scenarios = {t.scenario for t in active}
    added = [t for t in tests if t.scenario not in known_scenarios]
    if not added:
        return _refused(
            f"scenario tests already locked for branch '{branch}': changing a locked test "
            "requires unlock-test:<scenario>",
            "keep the locked scenario tests as they are, or ask the user for "
            "unlock-test:<scenario>",
        )
    _save(root, branch, [*active, *added])
    print(f"locked {many(len(added), 'scenario test')} of the branch '{branch}':", flush=True)
    for test in added:
        print(f'  {test.scenario} {test.file} "{test.full_name}"', flush=True)
    return Verdict(True, "write the product code")


def _new_tests(root: Path, base: str, files: Sequence[str], plan: Plan, head: str) -> list[Locked]:
    """The scenario tests the changed `files` hold now, tagged with `head`, without the ones the
    base commit holds already in the same file under the same scenario and name."""
    ids = _scenario_ids(plan)
    on_base = {
        (t.file, t.scenario, t.full_name)
        for name, source in _read_at(root, base, files)
        for t in _in_source_quiet(name, source, ids, base)
    }
    return [
        t
        for t in current(root, files, ids, head, plan.content_hash)
        if (t.file, t.scenario, t.full_name) not in on_base
    ]


def lock(root: Path, settings: Config, base_ref: str | None = None) -> Verdict:
    """Record the current HEAD commit as the lock point of every unrecorded scenario test in the
    changed test files of the branch. Refused once a file that is no test or test-support file
    differs from the base commit, was touched in branch history since base, or while uncommitted
    files exist. Existing active lock records are never overwritten."""
    git_ops.exclude_local_paths(root)
    branch, plan = _plan_of(root, git_ops.current_branch(root))
    base = git_ops.base_commit(root, settings.default_branch, base_ref)
    present, _ = git_ops.changed_files(root, base)
    promoted = product_support_files(root, settings, present)
    stop, files = _lock_precheck(root, settings, base, promoted)
    if stop is not None:
        return stop
    head = git_ops.git("rev-parse", "HEAD", cwd=root).strip()
    if _is_ancestor(root, head, base):
        return _refused(
            "HEAD has no commit since the base commit",
            f"commit the test files first, then run {LOCK} again",
        )
    try:
        tests = _new_tests(root, base, files, plan, head)
    except ast_engine.SyntaxEngineError as error:
        return _refused(str(error), f"make the file parse, then run {LOCK} again")
    if not tests:
        return _refused(
            "no changed test file holds a scenario test",
            "write the scenario tests with the scenario id in each name, as in 'S1 — applies "
            f"the discount', then run {LOCK} again",
        )
    return _save_new_locks(root, settings, branch, base, plan.content_hash, tests, promoted)
