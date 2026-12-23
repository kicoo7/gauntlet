"""The gate's checks against making the other checks pass without doing the work: a committed
credential, a focused or skipped test, a suppression comment, a change to what decides how the
checks run, a changed local secret file, a removed test, a removed assertion, and a test that
reads product source or runs git.

Each one compares the base commit with the checkout, uncommitted and untracked work included,
and looks only at what the branch changed. Where a finding carries an approval id in square
brackets, that id among the approved items of the branch lets the finding through."""

import hashlib
import os
import sys
from collections import Counter
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from functools import cached_property
from pathlib import Path, PurePosixPath
from typing import NamedTuple

from gauntlet.core import git_ops
from gauntlet.core.config import Config
from gauntlet.core.errors import UsageError
from gauntlet.gate import ast_engine, check_files
from gauntlet.gate.ast_engine import TestCase
from gauntlet.gate.baseline import BaseTestFile, BaseTests
from gauntlet.gate.gate_checks import (
    Context,
    Result,
    glob_pattern,
    is_test_support,
    promoted_support,
)
from gauntlet.gate.static import rules, secret_scan, suppressions
from gauntlet.gate.testing import isolation_scan

SECRETS = "secrets"
NO_SKIP_ONLY = "no-skip-only"
NO_SUPPRESSIONS = "no-suppressions"
CHECKS_UNCHANGED = "checks-unchanged"
PROTECTED_FILES = "protected-files"
TEST_COUNT = "test-count"
ASSERTIONS_KEPT = "assertions-kept"
TEST_ISOLATION = "test-isolation"
NEED_BASELINE = (TEST_COUNT, ASSERTIONS_KEPT)
NEVER_APPROVED = (SECRETS, NO_SKIP_ONLY, NO_SUPPRESSIONS)
_EXTRA_CODE_EXTS = frozenset({".mts", ".cts", ".vue", ".svelte", ".pyi", ".astro"})
_RUNNER_IGNORED_DIRS = frozenset(
    {
        "build",
        "dist",
        "out",
        "coverage",
        "target",
        "node_modules",
        "venv",
        ".venv",
        "cypress",
        ".next",
        ".nuxt",
        ".cache",
    }
)
_IGNORED_DEP_DIRS = frozenset({"node_modules", ".venv", "venv", ".tox", ".nox"})
_ROOT_BUILD_DIRS = frozenset({"dist", "build", ".next", ".nuxt", "target"})
_BINARY_EXTS = frozenset(
    {
        ".bin",
        ".png",
        ".jpg",
        ".jpeg",
        ".gif",
        ".webp",
        ".ico",
        ".pdf",
        ".zip",
        ".gz",
        ".tar",
        ".tgz",
        ".bz2",
        ".xz",
        ".7z",
        ".woff",
        ".woff2",
        ".ttf",
        ".otf",
        ".eot",
        ".wasm",
        ".pyc",
        ".pyo",
        ".so",
        ".dylib",
        ".dll",
        ".exe",
        ".class",
        ".jar",
        ".mp3",
        ".mp4",
        ".mov",
        ".avi",
        ".sqlite",
        ".db",
    }
)


@dataclass(frozen=True)
class Scope:
    """What the anti-cheat checks of one gate run work with. `approved` holds the approval ids
    of the branch, `local_files` the SHA-256 recorded for each of its local files when the plan
    was approved (None without a plan approval), `base_tests` the tests of the base commit and
    `given` the commit each approval id was last given at."""

    context: Context
    approved: frozenset[str] = frozenset()
    local_files: Mapping[str, str] | None = None
    base_tests: BaseTests = field(
        default_factory=lambda: BaseTests(unmeasured="the baseline was not loaded")
    )
    given: Mapping[str, str] = field(default_factory=dict[str, str])

    @cached_property
    def changes(self) -> tuple[list[str], list[str]]:
        """(files added, modified or renamed on the branch; files it deleted)."""
        return git_ops.changed_files(self.context.root, self.context.base)

    @cached_property
    def old(self) -> Mapping[str, str]:
        """{path now: path on the base commit} of the files the branch renamed."""
        moved = git_ops.renamed(self.context.root, self.context.base)
        return {new: old for old, new in moved.items()}

    @cached_property
    def base_files(self) -> Mapping[str, str]:
        return git_ops.files_at(self.context.root, self.context.base)

    def base_texts(self, paths: Iterable[str]) -> dict[str, str]:
        """{path: its text on the base commit} for the paths that are files there."""
        known = sorted({path for path in paths if path in self.base_files})
        blobs = git_ops.read_blobs(self.context.root, [self.base_files[path] for path in known])
        texts = (blob.decode("utf-8", errors="replace") for blob in blobs)
        return dict(zip(known, texts, strict=True))


class Item(NamedTuple):
    """One finding the user can approve: `approval` is its id."""

    approval: str
    text: str


def many(count: int, noun: str) -> str:
    return f"{count} {noun}" if count == 1 else f"{count} {noun}s"


def settled(name: str, items: Sequence[Item], scope: Scope, passed: str, failed: str) -> Result:
    """The result of a check whose findings can be approved: it fails on the ones that are not."""
    used = tuple(dict.fromkeys(item.approval for item in items if item.approval in scope.approved))
    left = [item for item in items if item.approval not in scope.approved]
    if left:
        named = "; ".join(f"{item.text} [{item.approval}]" for item in left)
        return Result(name, "fail", f"{failed}: {named}", approvals=used)
    return Result(
        name, "pass", passed + (f", {len(used)} approved" if used else ""), approvals=used
    )


def _decoded_text(path: Path) -> str | None:
    """The decoded text of a regular file, even if it contains NUL bytes. None for links or
    unreadable paths."""
    if path.is_symlink():
        return None
    try:
        return path.read_bytes().decode("utf-8", errors="replace")
    except OSError:
        return None


def plain_text(path: Path) -> str | None:
    """The text of a file, or None for a link, a binary file and a file that cannot be read."""
    if path.is_symlink():
        return None
    try:
        data = path.read_bytes()
    except OSError:
        return None
    return None if b"\0" in data else data.decode("utf-8", errors="replace")


def _added(ranges: Iterable[tuple[int, int]]) -> list[int]:
    return [line for first, last in ranges for line in range(first, last + 1)]


def _secret_approval(name: str, hit: secret_scan.Hit) -> str | None:
    return f"secret:{name}:{hit.kind}" if hit.kind in secret_scan.APPROVABLE_KINDS else None


def _secret_text(path: Path, name: str) -> str | None:
    if PurePosixPath(name).suffix.lower() in _BINARY_EXTS:
        return plain_text(path)
    return _decoded_text(path)


def _secrets(scope: Scope) -> Result:
    """No added line holds a credential. Lock files, links, and binary assets are not read.
    Known-format tokens are never approvable; heuristic assignments and URL credentials carry an
    approval id."""
    context = scope.context
    ranges = git_ops.changed_lines(context.root, context.base)
    found: list[tuple[str, secret_scan.Hit]] = []
    scanned = 0
    for name in context.changed:
        code = PurePosixPath(name).suffix in context.settings.source_exts
        text = None if secret_scan.lock_file(name) else _secret_text(context.root / name, name)
        if text is None or name not in ranges:
            continue
        scanned += 1
        hits = secret_scan.scan(text.split("\n"), _added(ranges[name]), code)
        found += [(name, hit) for hit in hits]
    if not scanned:
        return Result(SECRETS, "skip", "no added line in a text file")
    used = tuple(
        dict.fromkeys(
            approval
            for name, hit in found
            if (approval := _secret_approval(name, hit)) and approval in scope.approved
        )
    )
    left = [
        (name, hit, _secret_approval(name, hit))
        for name, hit in found
        if _secret_approval(name, hit) not in scope.approved
    ]
    if not left:
        files = many(scanned, "file")
        extra = f", {len(used)} approved" if used else ""
        return Result(
            SECRETS, "pass", f"no credential on the added lines of {files}{extra}", approvals=used
        )
    named = ", ".join(
        f"{name}:{hit.line} ({hit.kind})" + (f" [{approval}]" if approval else "")
        for name, hit, approval in left
    )
    shown = "\n".join(f"{name}:{hit.line}: {hit.shown}" for name, hit, _ in left)
    count = many(len(left), "credential")
    return Result(SECRETS, "fail", f"{count} on added lines: {named}", shown, approvals=used)


def _test_files(context: Context) -> list[str]:
    """The changed test files the syntax engine has a grammar for. A file of another kind that
    matches `testGlobs`, such as a snapshot, holds no test."""
    return [name for name in context.tests if ast_engine.supported(name)]


def _head_tests(context: Context, name: str) -> tuple[TestCase, ...]:
    source = (context.root / name).read_text(encoding="utf-8", errors="replace")
    return tuple(ast_engine.tests(name, source))


def _flagged(tests: Iterable[TestCase]) -> Counter[tuple[str, str]]:
    return Counter(
        (test.full_name, state)
        for test in tests
        for state, flagged in (("focused", test.focus), ("skipped", test.skipped))
        if flagged
    )


def _base_cases(path: str, texts: Mapping[str, str]) -> list[TestCase]:
    try:
        return ast_engine.tests(path, texts[path]) if path in texts else []
    except ast_engine.SyntaxEngineError:
        # Nothing is known about the tests of a base content that does not parse, so every
        # focused or skipped test of the file counts as new.
        return []


def _in_ignored_test_dir(path: str) -> bool:
    dirs = PurePosixPath(path).parts[:-1]
    return any(part.lower() in _RUNNER_IGNORED_DIRS or part.startswith(".") for part in dirs)


def _base_cond_skips(path: str, texts: Mapping[str, str]) -> Counter[str]:
    try:
        return (
            Counter(ast_engine.conditional_skips(path, texts[path])) if path in texts else Counter()
        )
    except ast_engine.SyntaxEngineError:
        return Counter()


def _no_skip_only(scope: Scope) -> Result:
    """No changed test file has a focused or skipped test that its content on the base commit
    did not have under the same full name, adds or alters a conditional scope skip, or moves a
    test file into a runner-ignored directory."""
    context = scope.context
    files = _test_files(context)
    if not files:
        return Result(NO_SKIP_ONLY, "skip", "no changed test file")
    texts = scope.base_texts(scope.old.get(name, name) for name in files)
    found: list[str] = []
    for name in files:
        base_name = scope.old.get(name, name)
        if _in_ignored_test_dir(name) and not _in_ignored_test_dir(base_name):
            found.append(f"{name}: moved into a runner-ignored folder")
        try:
            source = (context.root / name).read_text(encoding="utf-8", errors="replace")
            now = _flagged(ast_engine.tests(name, source))
            cond_now = Counter(ast_engine.conditional_skips(name, source))
        except ast_engine.SyntaxEngineError as error:
            return ast_engine.failed_check(NO_SKIP_ONLY, error)
        before = _flagged(_base_cases(base_name, texts))
        found += [f'{name}: "{test}" is {state}' for test, state in sorted(now - before)]
        cond_before = _base_cond_skips(base_name, texts)
        found += [f'{name}: conditional skip "{stmt}"' for stmt in sorted(cond_now - cond_before)]
    if found:
        count = many(len(found), "test")
        return Result(NO_SKIP_ONLY, "fail", f"{count} newly focused or skipped: {'; '.join(found)}")
    checked = many(len(files), "changed test file")
    return Result(NO_SKIP_ONLY, "pass", f"no test newly focused or skipped in {checked}")


class _More(NamedTuple):
    """A marker a file has more of than its content on the base commit. `lines` are the lines
    it stands on now and `base` is how many the base content has."""

    file: str
    marker: str
    lines: Sequence[int]
    base: int
    base_file: str


def _more_markers(scope: Scope, name: str, text: str, texts: Mapping[str, str]) -> list[_More]:
    base_file = scope.old.get(name, name)
    base_text = texts.get(base_file, "")
    before = suppressions.markers_in(base_text, base_file)
    now_markers = suppressions.markers_in(text, name)
    found = [
        _More(name, marker, lines, len(before.get(marker, [])), base_file)
        for marker, lines in now_markers.items()
        if len(lines) > len(before.get(marker, []))
    ]
    flagged = frozenset(more.marker for more in found)
    before_broad = suppressions.broad_markers_in(base_text, base_file, flagged)
    broad_added = [
        _More(name, marker, lines, len(before_broad.get(marker, [])), base_file)
        for marker, lines in suppressions.broad_markers_in(text, name, flagged).items()
        if len(lines) > len(before_broad.get(marker, []))
    ]
    broad_names = {more.marker for more in broad_added}
    found += [
        more
        for more in broad_added
        if not (
            more.marker.startswith("blanket file-wide ")
            and more.marker.removeprefix("blanket ") in broad_names
        )
    ]
    before_rules = suppressions.scoped_rules_in(base_text, base_file, flagged)
    found += [
        _More(name, marker, lines, len(before_rules.get(marker, [])), base_file)
        for marker, lines in suppressions.scoped_rules_in(text, name, flagged).items()
        if len(lines) > len(before_rules.get(marker, []))
    ]
    return found


def _suppression_files(scope: Scope) -> list[str]:
    """The changed source files, and every changed source path that is a link, even one that
    leads nowhere."""
    context = scope.context
    exts = set(context.settings.source_exts) | _EXTRA_CODE_EXTS
    links = [name for name in scope.changes[0] if (context.root / name).is_symlink()]
    names = sorted({*context.changed, *links})
    return [name for name in names if PurePosixPath(name).suffix in exts]


def _source_text(root: Path, name: str) -> str | None:
    """The decoded text of a source file. A link is read through its target only when that is
    a regular file inside the repository; None for any other link and an unreadable file."""
    path = root / name
    if not path.is_symlink():
        return _decoded_text(path)
    target = Path(os.path.realpath(path))
    if not target.is_relative_to(os.path.realpath(root)) or not target.is_file():
        return None
    try:
        return target.read_bytes().decode("utf-8", errors="replace")
    except OSError:
        return None


def _sources(scope: Scope) -> tuple[list[str], dict[str, str]]:
    """(the changed source links that cannot be read through a file of the repository,
    {path: text} of the changed source files that can be read)."""
    root = scope.context.root
    sources = {name: _source_text(root, name) for name in _suppression_files(scope)}
    now = {name: text for name, text in sources.items() if text is not None}
    return _broken_links(root, sources), now


def _broken_links(root: Path, sources: Mapping[str, str | None]) -> list[str]:
    """The links among `sources` that could not be read through a file of the repository."""
    return sorted(
        name for name, text in sources.items() if text is None and (root / name).is_symlink()
    )


def _new_markers(scope: Scope, now: Mapping[str, str]) -> list[_More]:
    """The markers the source files `now` have more of than their content on the base commit."""
    texts = scope.base_texts(scope.old.get(name, name) for name in now)
    return [more for name, text in now.items() for more in _more_markers(scope, name, text, texts)]


def _named_marker(more: _More) -> str:
    moved = "" if more.base_file == more.file else f" as {more.base_file}"
    return f"{more.file}: {len(more.lines)} of {more.marker}, {more.base} on the base commit{moved}"


def _marker_lines(context: Context, found: Sequence[_More]) -> str | None:
    """Where the markers stand on the added lines of their files."""
    ranges = git_ops.changed_lines(context.root, context.base)
    shown: list[str] = []
    for more in found:
        added = set(_added(ranges.get(more.file, [])))
        shown += [f"{more.file}:{line}: {more.marker}" for line in more.lines if line in added]
    return "\n".join(shown) or None


def _no_suppressions(scope: Scope) -> Result:
    """No changed source file adds or widens a suppression marker. A changed source link is
    scanned through its target when that is a regular file inside the repository; any other
    source link fails the check, and a regular file that cannot be read is skipped."""
    broken, now = _sources(scope)
    if broken:
        named = ", ".join(broken)
        return Result(
            NO_SUPPRESSIONS, "fail", f"source links that are no file of the repository: {named}"
        )
    if not now:
        return Result(NO_SUPPRESSIONS, "skip", "no changed source file")
    found = _new_markers(scope, now)
    if not found:
        checked = many(len(now), "changed source file")
        return Result(NO_SUPPRESSIONS, "pass", f"no new suppression marker in {checked}")
    return _markers_failed(scope.context, found)


def _markers_failed(context: Context, found: Sequence[_More]) -> Result:
    """The failed result that names the new markers `found` and where they stand."""
    added = many(sum(len(more.lines) - more.base for more in found), "new suppression marker")
    named = "; ".join(_named_marker(more) for more in found)
    return Result(NO_SUPPRESSIONS, "fail", f"{added}: {named}", _marker_lines(context, found))


def _snapshot_change(path: str, state: str, then: str | None, now: str | None) -> str | None:
    """How the branch changed an existing snapshot, or None. `then` and `now` are its text on
    the base commit and in the checkout, None where it is no text file."""
    if state == "added":
        return None
    if then is None or now is None:
        return f"snapshot, {state}"
    how = check_files.snapshot_changed(path, then, now)
    return f"snapshot, {how}" if how else None


def states(scope: Scope) -> dict[str, str]:
    """{path: what the branch did to it} for every path the branch touched. A renamed file is
    listed twice: as renamed under its old path and as added under its new one."""
    present, deleted = scope.changes
    states = {path: "changed" if path in scope.base_files else "added" for path in present}
    states.update(dict.fromkeys(deleted, "deleted"))
    states.update(dict.fromkeys(scope.old.values(), "renamed"))
    return states


def _partly(path: str) -> bool:
    return check_files.snapshot(path) or check_files.in_part(path)


def _manifest_change(root: Path, path: str, then: str | None) -> str | None:
    """How the check-related parts of a `package.json` or a `pyproject.toml` changed since its
    text `then` on the base commit, or None. A link is never followed, and a file that is there
    but no readable text is a change: only a path that does not exist counts as absent."""
    where = root / path
    if where.is_symlink():
        return "now a link"
    now = plain_text(where)
    if now is None and os.path.lexists(where):
        return "not readable as text"
    return check_files.parts_changed(path, then, now)


def _change(
    scope: Scope,
    path: str,
    state: str,
    rule_dirs: Sequence[str],
    setup_files: frozenset[str],
) -> str | None:
    """What the change to the path means for how the checks run, or None when it means
    nothing."""
    kind = check_files.kind(path, rule_dirs)
    if kind:
        return f"{kind}, {state}"
    if check_files.is_setup_target(path, setup_files):
        return f"test setup file, {state}"
    if not _partly(path):
        return None
    then, now = scope.base_texts([path]).get(path), plain_text(scope.context.root / path)
    if check_files.snapshot(path):
        return _snapshot_change(path, state, then, now)
    how = _manifest_change(scope.context.root, path, then)
    return f"check settings, {how}" if how else None


def _is_husky_internal(root: Path, rel: str) -> bool:
    """Husky 9 writes generated shims under `.husky/_/` next to `.husky/_/.gitignore` = `*`."""
    if not rel.startswith(".husky/_/"):
        return False
    ignore = root / ".husky" / "_" / ".gitignore"
    if not ignore.is_file():
        return False
    return any(
        line.strip() == "*"
        for line in ignore.read_text(encoding="utf-8", errors="replace").splitlines()
    )


def _has_pyvenv_under(root: Path, parts: tuple[str, ...], start: int) -> bool:
    for end in range(start + 1, len(parts)):
        if (root.joinpath(*parts[:end]) / "pyvenv.cfg").is_file():
            return True
    return False


def _is_real_dep_folder(root: Path, parts: tuple[str, ...], idx: int) -> bool:
    part, name = parts[idx], parts[-1]
    folder = root.joinpath(*parts[: idx + 1])
    if part in ("venv", ".venv", ".tox", ".nox"):
        return _has_pyvenv_under(root, parts, idx)
    if part == "node_modules":
        return name != "conftest.py" and (idx == 0 or (folder.parent / "package.json").is_file())
    return name != "conftest.py"


def _in_real_env_dir(root: Path, parts: tuple[str, ...], dep_dirs: frozenset[str]) -> bool:
    """Whether `parts` lies inside a real dependency or virtual-env folder (never a fake
    `tests/venv/` without `pyvenv.cfg` or `tests/node_modules/conftest.py`)."""
    return any(
        part in dep_dirs and _is_real_dep_folder(root, parts, idx)
        for idx, part in enumerate(parts[:-1])
    )


def _skip_ignored_protected(root: Path, path: str, kind: str, dep_dirs: frozenset[str]) -> bool:
    pure = PurePosixPath(path)
    parts = pure.parts
    if _in_real_env_dir(root, parts, dep_dirs):
        return True
    if kind == "git hook" and _is_husky_internal(root, path):
        return True
    return len(parts) > 1 and parts[0] in _ROOT_BUILD_DIRS and pure.name != "conftest.py"


def _may_decide(path: str, kind: str | None, setup_files: frozenset[str]) -> bool:
    """Whether the path, by its name alone, can be a file that decides how the checks run."""
    return bool(kind) or check_files.is_setup_target(path, setup_files) or check_files.in_part(path)


def _ignored_what(
    root: Path, path: str, kind: str | None, setup_files: frozenset[str]
) -> str | None:
    """What an ignored path that `_may_decide` lets through is when it decides how the checks
    run, or None: its kind, a test setup file, or a manifest whose check-related parts it sets,
    that is a link or that is no readable text."""
    if kind:
        return kind
    if check_files.is_setup_target(path, setup_files):
        return "test setup file"
    how = _manifest_change(root, path, None)
    return f"check settings, {how}" if how else None


def _recorded_unchanged(scope: Scope, path: str) -> bool:
    """Whether the plan approval recorded the local file with the content it has now."""
    recorded, root = scope.local_files, scope.context.root
    return recorded is not None and path in recorded and _digest(root / path) == recorded[path]


def _ignored_paths(root: Path, seen: set[str]) -> list[str]:
    """The files of the checkout that git ignores, outside `seen`, in the order of their path."""
    out = git_ops.try_git("ls-files", "-z", "--others", "--ignored", "--exclude-standard", cwd=root)
    return sorted(name for name in (out or "").split("\0") if name and name not in seen)


def _ignored_finding(
    scope: Scope,
    path: str,
    rule_dirs: Sequence[str],
    setup_files: frozenset[str],
    dep_dirs: frozenset[str],
) -> str | None:
    """What the ignored file means for how the checks run, or None when it means nothing. A
    file is read only after its name and folder say that it can matter."""
    root = scope.context.root
    kind = check_files.kind(path, rule_dirs)
    if not _may_decide(path, kind, setup_files):
        return None
    if _skip_ignored_protected(root, path, kind or "", dep_dirs):
        return None
    what = _ignored_what(root, path, kind, setup_files)
    return None if what is None or _recorded_unchanged(scope, path) else f"{what}, ignored"


def _ignored_protected(
    scope: Scope, rule_dirs: Sequence[str], setup_files: frozenset[str], seen: set[str]
) -> list[tuple[str, str]]:
    """Files hidden from git via ignore rules that decide how the checks run: protected config
    files, Jest or Vitest setup targets, and manifests with check-related parts, a link or no
    readable text. Real dependency folders, `.husky/_/` hook shims and root build outputs are
    not looked at, and unchanged pre-existing files recorded at plan approval are not
    flagged."""
    context = scope.context
    dep_dirs = _IGNORED_DEP_DIRS | {PurePosixPath(name).name for name in context.settings.dep_dirs}
    return [
        (path, what)
        for path in _ignored_paths(context.root, seen)
        if (what := _ignored_finding(scope, path, rule_dirs, setup_files, dep_dirs))
    ]


def protected_changes(scope: Scope, rule_dirs: Sequence[str]) -> list[tuple[str, str]]:
    """(path, what its change means) for every path the branch touched whose change decides
    how the checks run. `rule_dirs` are the folders of the custom lint rules."""
    touched = states(scope)
    setup_files = check_files.setup_targets(scope.context.root)
    changes = (
        (path, _change(scope, path, state, rule_dirs, setup_files))
        for path, state in sorted(touched.items())
    )
    found = [(path, what) for path, what in changes if what]
    found += _ignored_protected(scope, rule_dirs, setup_files, set(touched))
    return sorted(found, key=lambda pair: pair[0])


def _checks_unchanged(scope: Scope) -> Result:
    """The branch changes no file that decides how the checks run, ignored ones included. Of
    `package.json` and `pyproject.toml` only the check-related parts count, but a manifest that
    is a link or no readable text always does; of a snapshot only the entries that were there
    before. An ignored Jest or Vitest setup target counts like a tracked one."""
    try:
        rule_dirs = rules.folders(scope.context.root)
    except UsageError as error:
        return Result(CHECKS_UNCHANGED, "fail", str(error))
    changes = protected_changes(scope, rule_dirs)
    return settled(
        CHECKS_UNCHANGED,
        [Item(f"protected-path:{path}", f"{path}: {what}") for path, what in changes],
        scope,
        "no file that decides how the checks run changed",
        "files that decide how the checks run changed",
    )


def _depth(glob: str) -> int:
    return sys.maxsize if "**" in glob else glob.count("/")


def _local_candidates(root: Path, settings: Config) -> list[str]:
    """The files of the checkout that match `protectedLocalGlobs`, ignored ones included.
    Dependency folders are not searched, and no folder deeper than a glob can reach."""
    globs = settings.protected_local_globs
    patterns = [glob_pattern(glob) for glob in globs]
    depth = max((_depth(glob) for glob in globs), default=0)
    skipped = {".git", *(PurePosixPath(name).name for name in settings.dep_dirs)}
    found: list[str] = []
    for folder, folders, files in os.walk(root):
        here = Path(folder).relative_to(root)
        folders[:] = [name for name in folders if name not in skipped and len(here.parts) < depth]
        names = [(here / name).as_posix() for name in files]
        found += [name for name in names if any(glob.fullmatch(name) for glob in patterns)]
    return found


def _digest(path: Path) -> str | None:
    try:
        return hashlib.sha256(path.read_bytes()).hexdigest()
    except OSError:
        return None


def local_files(root: Path, settings: Config) -> dict[str, str]:
    """{path: SHA-256} of every file of the checkout that git does not track and that matches
    `protectedLocalGlobs`: what a plan approval records for the `protected-files` check."""
    candidates = _local_candidates(root, settings)
    tracked = git_ops.tracked(root, candidates)
    digests = {name: _digest(root / name) for name in candidates if name not in tracked}
    return {name: digest for name, digest in sorted(digests.items()) if digest is not None}


def _local_problem(path: str, recorded: Mapping[str, str], now: str | None) -> str | None:
    if path not in recorded:
        return f"{path} is new"
    if now is None:
        return f"{path} is gone"
    return None if now == recorded[path] else f"{path} changed"


def _protected_files(scope: Scope) -> Result:
    """Every untracked local file that matches `protectedLocalGlobs` has the content it had when
    the plan was approved, none is gone and none is new. Only the SHA-256 of a file is read."""
    recorded, root = scope.local_files, scope.context.root
    if recorded is None:
        return Result(PROTECTED_FILES, "skip", "no plan approval recorded")
    candidates = _local_candidates(root, scope.context.settings)
    tracked = git_ops.tracked(root, candidates)
    paths = sorted({*recorded, *(name for name in candidates if name not in tracked)})
    problems = [
        problem
        for path in paths
        if (problem := _local_problem(path, recorded, _digest(root / path)))
    ]
    if problems:
        detail = f"local files differ from the plan approval: {'; '.join(problems)}"
        return Result(PROTECTED_FILES, "fail", detail)
    files = many(len(paths), "local file")
    return Result(PROTECTED_FILES, "pass", f"{files} as recorded when the plan was approved")


class _Touched(NamedTuple):
    """A test file of the base commit that the branch touched. `now` is its path in the
    checkout, None when it is no test file there any more, and `tests` are its tests there."""

    base: BaseTestFile
    now: str | None
    tests: tuple[TestCase, ...]


def _changed_tests(scope: Scope) -> dict[str, tuple[TestCase, ...]]:
    """{file: its tests} for the changed test files. Raises SyntaxEngineError for one that does
    not parse."""
    return {name: _head_tests(scope.context, name) for name in _test_files(scope.context)}


def _touched(scope: Scope, now: Mapping[str, tuple[TestCase, ...]]) -> list[_Touched]:
    new = {old: name for name, old in scope.old.items()}
    present, deleted = scope.changes
    touched = {*present, *deleted, *new}
    found: list[_Touched] = []
    for file in scope.base_tests.files:
        name = new.get(file.path, file.path)
        if name in now:
            found.append(_Touched(file, name, now[name]))
        elif file.path in touched:
            found.append(_Touched(file, None, ()))
    return found


def _active(tests: Iterable[TestCase]) -> Counter[str]:
    return Counter(test.full_name for test in tests if not test.skipped)


def _removed(touched: _Touched) -> list[Item]:
    file = touched.base
    if touched.now is None:
        tests = many(file.active.total(), "test")
        gone = Item(f"test-file-removed:{file.path}", f"{file.path} with {tests}")
        return [gone] if file.active else []
    return [
        Item(f"test-removed:{touched.now}::{name}", f'{touched.now}: "{name}"')
        for name in sorted(file.active - _active(touched.tests))
    ]


def _unmeasured(name: str, reason: str) -> Result:
    return Result(name, "fail", f"the tests of the base commit could not be measured: {reason}")


def _test_count(scope: Scope) -> Result:
    """The checkout has at least as many tests that run as the base commit. When it has fewer,
    every test that is gone or skipped now must be approved."""
    base = scope.base_tests
    if base.unmeasured is not None:
        return _unmeasured(TEST_COUNT, base.unmeasured)
    try:
        now = _changed_tests(scope)
    except ast_engine.SyntaxEngineError as error:
        return ast_engine.failed_check(TEST_COUNT, error)
    touched = _touched(scope, now)
    before = sum(file.active.total() for file in base.files)
    left = before - sum(found.base.active.total() for found in touched)
    after = left + sum(_active(tests).total() for tests in now.values())
    counts = f"{many(after, 'test')}, {before} on the base commit"
    if after >= before:
        return Result(TEST_COUNT, "pass", counts)
    items = [item for found in touched for item in _removed(found)]
    return settled(TEST_COUNT, items, scope, counts, f"{counts}, removed")


def _fewer(touched: _Touched) -> Item | None:
    file = touched.base
    if touched.now is None:
        had = many(file.assertions, "assertion")
        gone = Item(f"test-file-removed:{file.path}", f"{file.path} is gone with {had}")
        return gone if file.assertions else None
    count = sum(test.assertions for test in touched.tests)
    if count >= file.assertions:
        return None
    counts = f"{many(count, 'assertion')}, {file.assertions} on the base commit"
    return Item(f"assertions:{touched.now}", f"{touched.now}: {counts}")


def _assertions_kept(scope: Scope) -> Result:
    """No test file of the base commit has fewer assertions in the checkout, and none that had
    assertions is gone."""
    base = scope.base_tests
    if base.unmeasured is not None:
        return _unmeasured(ASSERTIONS_KEPT, base.unmeasured)
    try:
        now = _changed_tests(scope)
    except ast_engine.SyntaxEngineError as error:
        return ast_engine.failed_check(ASSERTIONS_KEPT, error)
    items = [item for found in _touched(scope, now) if (item := _fewer(found))]
    return settled(
        ASSERTIONS_KEPT,
        items,
        scope,
        "no test file has fewer assertions than on the base commit",
        "test files with fewer assertions than on the base commit",
    )


def _isolation_files(context: Context) -> list[str]:
    """The changed test files and the changed test helpers no product file imports, of the
    languages the syntax engine reads."""
    promoted = promoted_support(context)
    helpers = (name for name in context.changed if is_test_support(name) and name not in promoted)
    return sorted(name for name in {*context.tests, *helpers} if ast_engine.supported(name))


def _scan_base(name: str, texts: Mapping[str, str], settings: Config) -> Counter[tuple[str, str]]:
    try:
        found = isolation_scan.scan(name, texts[name], settings) if name in texts else []
    except ast_engine.SyntaxEngineError:
        # Nothing is known about a base content that does not parse, so every call counts as new.
        found = []
    return Counter((finding.kind, finding.target) for finding in found)


def _isolation_items(scope: Scope, name: str, texts: Mapping[str, str]) -> list[Item]:
    """The calls of the file that read product source or run git and that its content on the
    base commit, under its old name for a renamed file, does not have as often."""
    settings = scope.context.settings
    source = (scope.context.root / name).read_text(encoding="utf-8", errors="replace")
    left = _scan_base(scope.old.get(name, name), texts, settings)
    items: list[Item] = []
    for finding in isolation_scan.scan(name, source, settings):
        key = (finding.kind, finding.target)
        if left[key] > 0:
            left[key] -= 1
            continue
        verb = finding.kind.split("-")[0]
        text = f"{name}:{finding.line} {verb} {finding.target}"
        items.append(Item(f"test-{finding.kind}:{name}", text))
    return items


def _test_isolation(scope: Scope) -> Result:
    """No changed test file or test helper adds a call that reads product source text or runs
    git, which makes every mutant look caught without running the code."""
    files = _isolation_files(scope.context)
    if not files:
        return Result(TEST_ISOLATION, "skip", "no changed test file")
    texts = scope.base_texts(scope.old.get(name, name) for name in files)
    try:
        items = [item for name in files for item in _isolation_items(scope, name, texts)]
    except ast_engine.SyntaxEngineError as error:
        return ast_engine.failed_check(TEST_ISOLATION, error)
    return settled(
        TEST_ISOLATION,
        items,
        scope,
        f"no new product source read or git call in {many(len(files), 'changed test file')}",
        "new product source reads or git calls in tests",
    )


_CHECKS: dict[str, Callable[[Scope], Result]] = {
    SECRETS: _secrets,
    NO_SKIP_ONLY: _no_skip_only,
    NO_SUPPRESSIONS: _no_suppressions,
    CHECKS_UNCHANGED: _checks_unchanged,
    PROTECTED_FILES: _protected_files,
    TEST_COUNT: _test_count,
    ASSERTIONS_KEPT: _assertions_kept,
    TEST_ISOLATION: _test_isolation,
}
NAMES = tuple(_CHECKS)


def check(name: str, scope: Scope) -> Result:
    """Run the anti-cheat check `name`, one of `NAMES`."""
    return _CHECKS[name](scope)
