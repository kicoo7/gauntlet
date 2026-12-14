"""Locked scenario tests. A scenario test is a test whose name carries a scenario id of the
plan as a whole word. It is written before the product code and must stay as written, so that
the code is made to fit the test and never the test to fit the code.

The lock of a test covers its formatter-normalised body hash, the setup statements and mock/hook
calls present in its file when locked, and any in-repo test helpers it imports. It is taken from
`gauntlet-next lock tests` while no product file differs from the base commit, or from the last
test-only commit before the first product edit."""

import json
import os
import posixpath
from collections import Counter
from collections.abc import Iterable, Mapping, Sequence
from contextlib import suppress
from dataclasses import dataclass
from pathlib import Path
from typing import NamedTuple, cast

from gauntlet import approvals, ast_engine, atomic, git_ops
from gauntlet import plan as plan_file
from gauntlet.anticheat import Item, Scope, many
from gauntlet.config import Config
from gauntlet.errors import UsageError
from gauntlet.gate_checks import NAMED_FILES, Result, is_test_support, matches_any
from gauntlet.git_ops import Commit
from gauntlet.plan import Absent, Plan
from gauntlet.plan_checks import Story, is_renamed_or_ancestor

NAME = "scenario-tests-locked"
LOCKS_FILE = "locks.json"
LOCK = "gauntlet-next lock tests"
ALONE = f"commit the tests alone, or run {LOCK} before any product edit"

_FIELDS = {"scenario": "scenario", "file": "file", "fullName": "full_name", "hash": "hash"}
_HELPER_EXTS = ("", ".ts", ".tsx", ".js", ".jsx", ".mts", ".cts", ".mjs", ".cjs", ".py")
_HELPER_INDEX = ("/index.ts", "/index.js", "/__init__.py")
_WALK_SKIP_DIRS = frozenset({".git", "node_modules", ".venv", "venv", ".tox", "dist", "build"})


@dataclass(frozen=True)
class Locked:
    """One scenario test: its scenario id, file, full name, formatter-normalised body hash,
    enclosing-scope setup digests, named-import digests, and imported test helper digests."""

    scenario: str
    file: str
    full_name: str
    hash: str
    setup: tuple[str, ...] = ()
    imports: tuple[str, ...] = ()
    helpers: tuple[tuple[str, str], ...] = ()
    has_scope: bool = False

    @property
    def place(self) -> tuple[str, str, str]:
        return (self.scenario, self.file, self.full_name)

    @property
    def content(self) -> tuple[str, str]:
        return (self.scenario, self.hash)


class _First(NamedTuple):
    """A scenario test as the first commit that holds it wrote it. `product` are the files
    that are no test files and that the commit changes too."""

    test: Locked
    commit: str
    product: tuple[str, ...]


class Verdict(NamedTuple):
    ok: bool
    next_step: str


def locks_file(root: Path) -> Path:
    """The file that holds the lock records of every branch of the clone. It lies in the git
    directory, so every worktree of the clone shares it and no checkout shows it."""
    return git_ops.state_dir(root) / LOCKS_FILE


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


def _str_tuple(value: object) -> tuple[str, ...]:
    if isinstance(value, list) and all(isinstance(x, str) for x in cast(list[object], value)):
        return tuple(cast(list[str], value))
    return ()


def _helper_tuple(value: object) -> tuple[tuple[str, str], ...]:
    if not isinstance(value, dict):
        return ()
    items = cast(dict[object, object], value).items()
    return tuple(sorted((k, v) for k, v in items if isinstance(k, str) and isinstance(v, str)))


def _locked(path: Path, branch: str, value: object) -> Locked:
    entry = cast(dict[str, object], value) if isinstance(value, dict) else {}
    fields = {name: entry.get(key) for key, name in _FIELDS.items()}
    if not all(isinstance(field, str) for field in fields.values()):
        raise _malformed(
            path, f"must hold scenario, file, fullName and hash for each test of '{branch}'"
        )
    return Locked(
        **cast(dict[str, str], fields),
        setup=_str_tuple(entry.get("setup")),
        imports=_str_tuple(entry.get("imports")),
        helpers=_helper_tuple(entry.get("helpers")),
        has_scope="setup" in entry or "imports" in entry,
    )


def recorded(root: Path, branch: str | None) -> tuple[Locked, ...]:
    """The scenario tests `gauntlet-next lock tests` recorded for the branch. A missing file, a
    branch without a record and a detached HEAD give none. A file that cannot be read as lock
    records stops the command."""
    path = locks_file(root)
    records = _records(path)
    if branch not in records:
        return ()
    tests = records[branch]
    if not isinstance(tests, list):
        raise _malformed(path, f"must hold a list of locked tests for the branch '{branch}'")
    return tuple(_locked(path, branch, test) for test in cast(list[object], tests))


def _helper_bases(test_path: str, spec: str) -> list[str]:
    folder = posixpath.dirname(test_path)
    if spec.startswith("."):
        return [posixpath.normpath(posixpath.join(folder, spec)).removeprefix("./")]
    if not test_path.endswith(".py"):
        return []
    dotted = spec.replace(".", "/")
    extra = (
        [posixpath.normpath(posixpath.join(folder, dotted)).removeprefix("./")] if folder else []
    )
    return [dotted, *extra]


def _resolve_helper(test_path: str, spec: str, available: Mapping[str, str]) -> str | None:
    for base in _helper_bases(test_path, spec):
        for suffix in (*_HELPER_EXTS, *_HELPER_INDEX):
            cand = base + suffix
            if cand != test_path and cand in available:
                return cand
    return None


def _helper_digests(
    test_path: str, source: str, available: Mapping[str, str]
) -> tuple[tuple[str, str], ...]:
    if not available:
        return ()
    found: dict[str, str] = {}
    for imp in ast_engine.imports(test_path, source):
        target = _resolve_helper(test_path, imp.specifier, available)
        if target and target not in found and ast_engine.supported(target):
            with suppress(ast_engine.SyntaxEngineError):
                found[target] = ast_engine.file_digest(target, available[target])
    return tuple(sorted(found.items()))


def _in_source(
    name: str,
    source: str,
    ids: Iterable[str],
    available: Mapping[str, str] = (),  # type: ignore[assignment]
) -> list[Locked]:
    helpers = _helper_digests(name, source, available) if available else ()
    found: list[Locked] = []
    for scenario in ids:
        for test in ast_engine.scenario_tests(name, source, scenario):
            tlock = ast_engine.test_lock(name, source, test)
            found.append(
                Locked(
                    scenario,
                    name,
                    test.full_name,
                    tlock.body,
                    tlock.setup,
                    tlock.imports,
                    helpers,
                    has_scope=True,
                )
            )
    return found


def _in_history(
    name: str, source: str, ids: Iterable[str], available: Mapping[str, str] | None = None
) -> list[Locked]:
    try:
        return _in_source(name, source, ids, available or {})
    except ast_engine.SyntaxEngineError:
        # A version that does not parse holds no test: the commit that makes the file parse
        # is the first one that holds its tests.
        return []


def _checkout_helpers(root: Path, settings: Config) -> dict[str, str]:
    """Read every in-repo test and test-support source file in the checkout (pruning dependency
    and build folders) so relative helpers such as `./support/cart` or `../fixtures/cart`
    resolve identically to `_commit_helpers`."""
    is_test = matches_any(settings.test_globs)
    skip = _WALK_SKIP_DIRS | {Path(d).name for d in settings.dep_dirs}
    texts: dict[str, str] = {}
    for folder, dirs, names in os.walk(root):
        dirs[:] = [d for d in dirs if d not in skip]
        here = Path(folder)
        for name in names:
            entry = here / name
            if entry.is_symlink():
                continue
            rel = entry.relative_to(root).as_posix()
            if ast_engine.supported(rel) and (is_test(rel) or is_test_support(rel)):
                texts[rel] = entry.read_text(encoding="utf-8", errors="replace")
    return texts


def current(
    root: Path, files: Iterable[str], ids: Sequence[str], settings: Config | None = None
) -> list[Locked]:
    """The scenario tests the files of the checkout hold now. Raises SyntaxEngineError for a
    file that does not parse."""
    file_list = list(files)
    helpers = _checkout_helpers(root, settings) if settings is not None else {}
    found: list[Locked] = []
    for name in file_list:
        source = (root / name).read_text(encoding="utf-8", errors="replace")
        found += _in_source(name, source, ids, helpers)
    return found


def _scenario_ids(plan: Plan) -> list[str]:
    return list(dict.fromkeys(scenario.id for scenario in plan.scenarios if scenario.id))


def _is_test_file(settings: Config, path: str) -> bool:
    return matches_any(settings.test_globs)(path) and ast_engine.supported(path)


def _is_test_or_support(settings: Config, path: str) -> bool:
    return matches_any(settings.test_globs)(path) or is_test_support(path)


def _commit_helpers(root: Path, settings: Config, sha: str) -> dict[str, str]:
    tree_files = git_ops.files_at(root, sha)
    wanted = sorted(
        path
        for path in tree_files
        if ast_engine.supported(path) and _is_test_or_support(settings, path)
    )
    if not wanted:
        return {}
    blobs = git_ops.read_blobs(root, [tree_files[path] for path in wanted])
    return {
        path: blob.decode("utf-8", errors="replace")
        for path, blob in zip(wanted, blobs, strict=True)
    }


def _base_tests(scope: Scope, commits: Sequence[Commit], ids: Sequence[str]) -> list[Locked]:
    """The scenario tests the base commit holds in the test files the commits touch."""
    settings = scope.context.settings
    touched = {path for commit in commits for path in commit.files}
    texts = scope.base_texts(path for path in touched if _is_test_file(settings, path))
    return [test for path, text in texts.items() for test in _in_history(path, text, ids)]


def _first_commits(scope: Scope, ids: Sequence[str], known: Sequence[Locked]) -> list[_First]:
    """Each scenario test the branch adds, as the first of its commits that holds it wrote it.
    A test of the base commit or of `known`, in the same place or with the same content in
    another, is not added by the branch."""
    context = scope.context
    settings = context.settings
    commits = git_ops.commits_since(context.root, context.base)
    changes = [
        (commit, path, blob)
        for commit in commits
        for path, blob in commit.files.items()
        if blob and _is_test_file(settings, path)
    ]
    blobs = git_ops.read_blobs(context.root, [blob for _, _, blob in changes])
    seen = [*known, *_base_tests(scope, commits, ids)]
    places, contents = {test.place for test in seen}, {test.content for test in seen}
    found: list[_First] = []
    helper_cache: dict[str, dict[str, str]] = {}
    for (commit, path, _), blob in zip(changes, blobs, strict=True):
        if commit.sha not in helper_cache:
            helper_cache[commit.sha] = _commit_helpers(context.root, settings, commit.sha)
        helpers = helper_cache[commit.sha]
        for test in _in_history(path, blob.decode("utf-8", errors="replace"), ids, helpers):
            if test.place not in places and test.content not in contents:
                product = tuple(
                    sorted(name for name in commit.files if not _is_test_or_support(settings, name))
                )
                found.append(_First(test, commit.sha, product))
            places.add(test.place)
            contents.add(test.content)
    return found


def _helpers_match(locked: Locked, candidate: Locked) -> bool:
    if not locked.helpers:
        return True
    now_helpers = dict(candidate.helpers)
    return all(now_helpers.get(hpath) == hdigest for hpath, hdigest in locked.helpers)


def _lock_matches(locked: Locked, candidate: Locked) -> bool:
    if candidate.content != locked.content or not _helpers_match(locked, candidate):
        return False
    if not locked.has_scope:
        return True
    return Counter(candidate.setup) == Counter(locked.setup) and set(locked.imports).issubset(
        candidate.imports
    )


def _change(locked: Locked, now: Sequence[Locked]) -> str | None:
    """What happened to a locked test, or None when the checkout holds it as it was locked,
    in its file or moved to another one."""
    if any(_lock_matches(locked, test) for test in now):
        return None
    here = any(test.place == locked.place for test in now)
    return "changed after it was locked" if here else "is gone, or was moved and changed"


def _changes(locked: Sequence[Locked], now: Sequence[Locked]) -> list[Item]:
    return [
        Item(
            f"unlock-test:{test.scenario}",
            f'scenario test {test.scenario} "{test.full_name}" in {test.file} {change}',
        )
        for test in locked
        if (change := _change(test, now))
    ]


def _mixed(first: _First) -> str:
    test = first.test
    return (
        f'scenario test {test.scenario} "{test.full_name}" in {test.file} was first committed '
        f"together with product code ({', '.join(first.product[:NAMED_FILES])} in "
        f"{first.commit[:12]}): {ALONE}"
    )


def _verdict(story: Story, mixed: Sequence[str], changed: Sequence[Item], locked: int) -> Result:
    approved = story.scope.approved
    used = tuple(dict.fromkeys(item.approval for item in changed if item.approval in approved))
    left = [f"{item.text} [{item.approval}]" for item in changed if item.approval not in approved]
    if mixed or left:
        return Result(NAME, "fail", "; ".join([*mixed, *left]), approvals=used)
    note = f", {len(used)} approved" if used else ""
    return Result(NAME, "pass", f"{many(locked, 'scenario test')} as locked{note}", approvals=used)


def _test_files(story: Story, locked: Sequence[Locked]) -> list[str]:
    context = story.scope.context
    named = [test.file for test in locked if (context.root / test.file).is_file()]
    return [name for name in dict.fromkeys([*context.tests, *named]) if ast_engine.supported(name)]


def _has_renamed_lock_or_approval(story: Story, plan: Absent) -> bool:
    root, base = story.scope.context.root, story.scope.context.base
    hashes = approvals.plan_hashes(root)
    if plan.branch is not None:
        if not is_renamed_or_ancestor(root, base, plan.branch):
            return False
        return bool(recorded(root, plan.branch)) or plan.branch in hashes
    lock_branches: set[str] = set()
    with suppress(UsageError):
        lock_branches = set(_records(locks_file(root)))
    for other in sorted((lock_branches | set(hashes)) - {story.branch}):
        if is_renamed_or_ancestor(root, base, other):
            return True
    return False


def check(story: Story) -> Result:
    """Every scenario test is as it was locked: by the lock record of the branch, else by the
    first commit of the branch that holds the test, which must change no product file. A test
    with neither is not committed yet, and a scenario without a test is left to the scenarios
    check."""
    plan, scope = story.plan, story.scope
    if isinstance(plan, Absent):
        root = scope.context.root
        if recorded(root, story.branch) or _has_renamed_lock_or_approval(story, plan):
            return Result(
                NAME,
                "fail",
                f"scenario tests are locked for this branch, and now {plan.reason}: restore "
                f"{plan_file.PLAN_FILE}",
            )
        return Result(NAME, "skip", plan.reason)
    ids = _scenario_ids(plan)
    record = [test for test in recorded(scope.context.root, story.branch) if test.scenario in ids]
    firsts = _first_commits(scope, ids, record)
    mixed = [first for first in firsts if first.product]
    locked = [*record, *(first.test for first in firsts if not first.product)]
    if not locked and not mixed:
        return Result(NAME, "skip", "no scenario test is committed or locked yet")
    try:
        now = current(scope.context.root, _test_files(story, locked), ids, scope.context.settings)
    except ast_engine.SyntaxEngineError as error:
        return ast_engine.failed_check(NAME, error)
    return _verdict(story, [_mixed(first) for first in mixed], _changes(locked, now), len(locked))


def _product_files(root: Path, settings: Config, base: str) -> tuple[list[str], list[str]]:
    """(the files that are no test or test-support files and differ from the base commit, the
    test files the syntax engine reads that differ from it and exist)."""
    present, deleted = git_ops.changed_files(root, base)
    touched = sorted({*present, *deleted, *git_ops.renamed(root, base)})
    tests = [name for name in present if _is_test_file(settings, name) and (root / name).is_file()]
    return [name for name in touched if not _is_test_or_support(settings, name)], tests


def _refused(reason: str, next_step: str) -> Verdict:
    print(f"FAIL lock tests: {reason}", flush=True)
    return Verdict(False, next_step)


def _dump_locked(test: Locked) -> dict[str, object]:
    entry: dict[str, object] = {key: getattr(test, name) for key, name in _FIELDS.items()}
    if test.has_scope:
        entry["setup"] = list(test.setup)
        entry["imports"] = list(test.imports)
    if test.helpers:
        entry["helpers"] = dict(test.helpers)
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


def lock(root: Path, settings: Config, base_ref: str | None = None) -> Verdict:
    """Record the body hash of every scenario test in the changed test files as the lock of
    the branch, in place of an earlier record. Refused once a file that is no test file differs
    from the base commit, committed or not: from then on the tests could have been fitted to
    the code."""
    git_ops.exclude_local_paths(root)
    branch, plan = _plan_of(root, git_ops.current_branch(root))
    base = git_ops.base_commit(root, settings.default_branch, base_ref)
    product, files = _product_files(root, settings, base)
    if product:
        more = f", and {len(product) - NAMED_FILES} more" if len(product) > NAMED_FILES else ""
        named = ", ".join(product[:NAMED_FILES]) + more
        differ = "differs" if len(product) == 1 else "differ"
        return _refused(
            f"{many(len(product), 'non-test file')} already {differ} from the base commit: {named}",
            "keep the scenario tests as they are: they can be locked only before the first "
            "product edit, and without a lock record they must be committed alone, before any "
            "product file",
        )
    try:
        tests = current(root, files, _scenario_ids(plan), settings)
    except ast_engine.SyntaxEngineError as error:
        return _refused(str(error), f"make the file parse, then run {LOCK} again")
    if not tests:
        return _refused(
            "no changed test file holds a scenario test",
            "write the scenario tests with the scenario id in each name, as in 'S1 — applies "
            f"the discount', then run {LOCK} again",
        )
    _save(root, branch, tests)
    print(f"locked {many(len(tests), 'scenario test')} of the branch '{branch}':", flush=True)
    for test in tests:
        print(f'  {test.scenario} {test.file} "{test.full_name}"', flush=True)
    return Verdict(True, "commit the test files, then write the product code")
