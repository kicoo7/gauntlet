"""The baseline: what the base commit of a story branch measures, taken once per base commit
and kept in the clone's local git state folder (`.git/gauntlet/cache/`), so that a check can
compare the branch with it without measuring the base commit again or writing into the
checkout."""

import hashlib
import json
import os
import re
import secrets
import tempfile
import time
from collections import Counter
from collections.abc import Mapping, Sequence
from contextlib import suppress
from dataclasses import asdict, dataclass
from pathlib import Path, PurePosixPath
from typing import cast

import gauntlet
from gauntlet.core import atomic, git_ops
from gauntlet.core.config import Config
from gauntlet.core.errors import UsageError
from gauntlet.gate import ast_engine, gate_checks
from gauntlet.gate.ast_engine import syntax
from gauntlet.gate.gate_checks import Context
from gauntlet.gate.static import type_reports

SCHEMA = 2
KEPT = 5
OUTPUT_LINES = 20
NO_TYPES_COMMAND = "no commands.types configured"
# The lockfiles at the root of a checkout that say which dependencies it installs.
LOCKFILES = (
    "package-lock.json",
    "npm-shrinkwrap.json",
    "yarn.lock",
    "pnpm-lock.yaml",
    "pnpm-lock.yml",
    "bun.lock",
    "bun.lockb",
    "uv.lock",
    "poetry.lock",
    "pdm.lock",
    "Pipfile.lock",
    "Cargo.lock",
    "go.sum",
)
# The files a package manager writes inside a dependency folder it installed into.
DEP_MARKERS = (".package-lock.json", ".modules.yaml", ".yarn-integrity", "pyvenv.cfg")

_CACHE_NAME = re.compile(r"baseline-[0-9a-f]+(?:-[0-9a-f]{12})?\.json")

type _Record = Mapping[str, object]


@dataclass(frozen=True)
class BaseTestFile:
    """One test file of the base commit: the full name of each of its tests and how many
    assertions they make together. `error` says why the file could not be read as tests, and
    is None for a file that could. `skipped` repeats the names of the tests that are skipped
    there."""

    path: str
    names: tuple[str, ...] = ()
    assertions: int = 0
    error: str | None = None
    skipped: tuple[str, ...] = ()

    @property
    def active(self) -> Counter[str]:
        """How many tests of each name run: the tests that are not skipped."""
        return Counter(self.names) - Counter(self.skipped)


@dataclass(frozen=True)
class BaseTests:
    """The test files of the base commit: every file that matches `testGlobs`. `unmeasured`
    says why they could not be read, and is None when they were."""

    files: tuple[BaseTestFile, ...] = ()
    unmeasured: str | None = None

    @property
    def tests(self) -> int:
        return sum(len(file.names) for file in self.files)

    @property
    def assertions(self) -> int:
        return sum(file.assertions for file in self.files)


@dataclass(frozen=True)
class BaseTypes:
    """The errors `commands.types` reports on the base commit, one fingerprint each.
    `unmeasured` says why they could not be counted, with the last lines the command printed
    in `output` when it ran, and is None when they were."""

    fingerprints: tuple[str, ...] = ()
    unmeasured: str | None = None
    output: str | None = None

    @property
    def count(self) -> int:
        return len(self.fingerprints)


@dataclass(frozen=True)
class BaseImports:
    """The imports between the source files of the base commit, as sorted (importing file,
    imported file) pairs. `unparsed` lists the source files that do not parse and so add no
    pair. `unmeasured` says why the imports could not be read, and is None when they were."""

    edges: tuple[tuple[str, str], ...] = ()
    unparsed: tuple[str, ...] = ()
    unmeasured: str | None = None


@dataclass(frozen=True)
class Baseline:
    """What the commit `sha` measures. `cached` tells a baseline read from the cache from one
    measured just now, and `seconds` is how long measuring it took."""

    sha: str
    cached: bool
    seconds: float
    tests: BaseTests
    types: BaseTypes
    imports: BaseImports


def cache_dir(root: Path, *, create: bool = True) -> Path:
    """Where baseline cache files live: inside the clone's git state folder, outside the
    checkout so linters and formatters never see them and linked worktrees share them."""
    return git_ops.state_dir(root, create=create) / "cache"


def cache_file(
    root: Path, base_sha: str, config: str | None = None, *, create: bool = True
) -> Path:
    suffix = f"-{config[:12]}" if config else ""
    return cache_dir(root, create=create) / f"baseline-{base_sha}{suffix}.json"


def _file_digest(path: Path) -> str | None:
    try:
        return hashlib.sha256(path.read_bytes()).hexdigest()
    except OSError:
        return None


def _dep_dir_state(root: Path, name: str) -> dict[str, object] | None:
    folder = root / name
    if not folder.is_dir():
        return None
    target = folder.resolve()
    markers = {marker: found for marker in DEP_MARKERS if (found := _file_digest(target / marker))}
    return {"path": str(target), "markers": markers}


def _lockfiles(root: Path) -> dict[str, str]:
    return {name: found for name in LOCKFILES if (found := _file_digest(root / name))}


def dep_digest(root: Path, dep_dirs: Sequence[str]) -> str:
    """A hash of the dependency state of the checkout at `root`: the content of its root
    lockfiles and, for each folder of `dep_dirs` it has, the folder it resolves to and the
    content of the markers a package manager left there. Empty for a checkout with none."""
    locks = _lockfiles(root)
    folders = {name: state for name in dep_dirs if (state := _dep_dir_state(root, name))}
    if not (locks or folders):
        return ""
    state = {"lockfiles": locks, "depDirs": folders}
    return hashlib.sha256(json.dumps(state, sort_keys=True).encode()).hexdigest()


def config_hash(settings: Config, root: Path | None = None) -> str:
    """A hash of everything outside the base commit that decides what its baseline holds: the
    settings the measurement reads, the version of this tool and, given the checkout `root`,
    its dependency state, so worktrees with other dependencies keep apart cache entries."""
    parts: dict[str, object] = {
        "commands": asdict(settings.commands),
        "sourceExts": settings.source_exts,
        "testGlobs": settings.test_globs,
        "depDirs": settings.dep_dirs,
        "linkPaths": settings.link_paths,
        "envKeep": settings.env_keep,
        "version": gauntlet.__version__,
    }
    deps = dep_digest(root, settings.dep_dirs) if root is not None else ""
    if deps:
        parts["depDigest"] = deps
    return hashlib.sha256(json.dumps(parts, sort_keys=True).encode()).hexdigest()


def _test_file(path: str, source: str) -> BaseTestFile:
    try:
        found = ast_engine.tests(path, source)
    except ast_engine.SyntaxEngineError as error:
        return BaseTestFile(path, error=str(error))
    names = tuple(test.full_name for test in found)
    skipped = tuple(test.full_name for test in found if test.skipped)
    return BaseTestFile(path, names, sum(test.assertions for test in found), skipped=skipped)


def _test_paths(settings: Config, files: Mapping[str, str]) -> list[str]:
    globs = [gate_checks.glob_pattern(glob) for glob in settings.test_globs]
    return sorted(path for path in files if any(glob.fullmatch(path) for glob in globs))


def _tests(root: Path, settings: Config, files: Mapping[str, str]) -> BaseTests:
    paths = _test_paths(settings, files)
    try:
        contents = git_ops.read_blobs(root, [files[path] for path in paths])
    except UsageError as error:
        return BaseTests(unmeasured=str(error))
    sources = [content.decode("utf-8", errors="replace") for content in contents]
    pairs = zip(paths, sources, strict=True)
    return BaseTests(tuple(_test_file(path, source) for path, source in pairs))


def _parses(tree: Path, name: str) -> bool:
    try:
        syntax.parse(name, (tree / name).read_text(encoding="utf-8", errors="replace"))
    except ast_engine.ParseError:
        return False
    return True


def _imports(tree: Path, settings: Config, paths: Sequence[str]) -> BaseImports:
    sources = [
        path
        for path in paths
        if PurePosixPath(path).suffix in settings.source_exts and ast_engine.supported(path)
    ]
    try:
        unparsed = [name for name in sources if not _parses(tree, name)]
        edges = ast_engine.resolve_imports(tree, [name for name in sources if name not in unparsed])
    except (UsageError, OSError) as error:
        return BaseImports(unmeasured=str(error))
    pairs = sorted({(edge.source, edge.target) for edge in edges if not edge.type_only})
    return BaseImports(tuple(pairs), tuple(unparsed))


def _type_errors(root: Path, tree: Path, settings: Config, base_sha: str, line: str) -> BaseTypes:
    with tempfile.TemporaryDirectory(prefix="gauntlet-baseline-") as scratch:
        context = Context(tree, settings, base_sha, (), (), (), Path(scratch).resolve())
        try:
            expanded = gate_checks.expand(line, context, context.scratch / "types.json")
            ran = gate_checks.run_shell(
                expanded, tree, settings.env_keep, git_ops.tree_env(root, tree, settings.dep_dirs)
            )
        except UsageError as error:
            return BaseTypes(unmeasured=str(error))
    found = type_reports.diagnostics(ran.output, tree, root, settings.dep_dirs)
    if not found and ran.code != 0:
        return BaseTypes(
            unmeasured=f"commands.types printed no error the gate can read and exited with "
            f"code {ran.code}",
            output=gate_checks.tail(ran.output, OUTPUT_LINES),
        )
    return BaseTypes(tuple(type_reports.fingerprint(found)))


def _types(root: Path, tree: Path, settings: Config, base_sha: str) -> BaseTypes:
    line = settings.commands.types
    if not line:
        return BaseTypes(unmeasured=NO_TYPES_COMMAND)
    changed = sorted(gate_checks.placeholders(line) & {"files", "tests"})
    if changed:
        return BaseTypes(
            unmeasured=f"commands.types names {{{changed[0]}}}, the changed files, and a base "
            "commit has none"
        )
    return _type_errors(root, tree, settings, base_sha, line)


def _in_tree(
    root: Path, settings: Config, base_sha: str, paths: Sequence[str]
) -> tuple[BaseTypes, BaseImports]:
    name = f"baseline-{base_sha[:12]}-{secrets.token_hex(3)}"
    try:
        tree = git_ops.create_tree(root, base_sha, name, settings.dep_dirs, settings.link_paths)
    except UsageError as error:
        return BaseTypes(unmeasured=str(error)), BaseImports(unmeasured=str(error))
    try:
        # The imports are read first, from files no command has touched yet.
        imports = _imports(tree, settings, paths)
        return _types(root, tree, settings, base_sha), imports
    finally:
        git_ops.remove_tree(root, name, settings.dep_dirs)


def _measure(
    root: Path, settings: Config, base_sha: str
) -> tuple[BaseTests, BaseTypes, BaseImports]:
    try:
        files = git_ops.files_at(root, base_sha)
    except UsageError as error:
        reason = str(error)
        unmeasured = BaseTests(unmeasured=reason), BaseTypes(unmeasured=reason)
        return *unmeasured, BaseImports(unmeasured=reason)
    tests = _tests(root, settings, files)
    types, imports = _in_tree(root, settings, base_sha, sorted(files))
    return tests, types, imports


def _encoded_test_file(file: BaseTestFile) -> dict[str, object]:
    if file.error is not None:
        return {"path": file.path, "error": file.error}
    return {
        "path": file.path,
        "tests": len(file.names),
        "assertions": file.assertions,
        "names": file.names,
        "skipped": file.skipped,
    }


def _encoded_tests(tests: BaseTests) -> dict[str, object]:
    if tests.unmeasured is not None:
        return {"unmeasured": tests.unmeasured}
    return {
        "files": [_encoded_test_file(file) for file in tests.files],
        "totals": {"tests": tests.tests, "assertions": tests.assertions},
    }


def _encoded_types(types: BaseTypes) -> dict[str, object]:
    if types.unmeasured is None:
        return {"count": types.count, "fingerprints": types.fingerprints}
    if types.output is None:
        return {"unmeasured": types.unmeasured}
    return {"unmeasured": types.unmeasured, "output": types.output}


def _encoded_imports(imports: BaseImports) -> dict[str, object]:
    if imports.unmeasured is not None:
        return {"unmeasured": imports.unmeasured}
    return {"edges": imports.edges, "unparsed": imports.unparsed}


def _encoded(baseline: Baseline, config: str) -> dict[str, object]:
    return {
        "schema": SCHEMA,
        "sha": baseline.sha,
        "configHash": config,
        "seconds": baseline.seconds,
        "tests": _encoded_tests(baseline.tests),
        "types": _encoded_types(baseline.types),
        "imports": _encoded_imports(baseline.imports),
    }


def _record(value: object) -> _Record:
    if not isinstance(value, dict):
        raise ValueError("expected an object")
    return cast(_Record, value)


def _items(value: object) -> list[object]:
    if not isinstance(value, list):
        raise ValueError("expected a list")
    return cast(list[object], value)


def _text(value: object) -> str:
    if not isinstance(value, str):
        raise ValueError("expected a text")
    return value


def _texts(value: object) -> tuple[str, ...]:
    return tuple(_text(item) for item in _items(value))


def _count(value: object) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise ValueError("expected a count")
    return value


def _seconds(value: object) -> float:
    if isinstance(value, bool) or not isinstance(value, int | float) or value < 0:
        raise ValueError("expected a number of seconds")
    return float(value)


def _reason(record: _Record) -> str | None:
    return _text(record["unmeasured"]) if "unmeasured" in record else None


def _decoded_test_file(value: object) -> BaseTestFile:
    record = _record(value)
    path = _text(record["path"])
    if "error" in record:
        return BaseTestFile(path, error=_text(record["error"]))
    names, skipped = _texts(record["names"]), _texts(record["skipped"])
    if _count(record["tests"]) != len(names):
        raise ValueError("the number of tests is not the number of names")
    if Counter(skipped) - Counter(names):
        raise ValueError("a skipped test is not among the names")
    return BaseTestFile(path, names, _count(record["assertions"]), skipped=skipped)


def _decoded_tests(value: object) -> BaseTests:
    record = _record(value)
    reason = _reason(record)
    if reason is not None:
        return BaseTests(unmeasured=reason)
    tests = BaseTests(tuple(_decoded_test_file(item) for item in _items(record["files"])))
    if _record(record["totals"]) != {"tests": tests.tests, "assertions": tests.assertions}:
        raise ValueError("the totals are not the sums of the files")
    return tests


def _decoded_types(value: object) -> BaseTypes:
    record = _record(value)
    reason = _reason(record)
    if reason is not None:
        output = _text(record["output"]) if "output" in record else None
        return BaseTypes(unmeasured=reason, output=output)
    types = BaseTypes(_texts(record["fingerprints"]))
    if _count(record["count"]) != types.count:
        raise ValueError("the count is not the number of fingerprints")
    return types


def _edge(value: object) -> tuple[str, str]:
    source, target = _texts(value)
    return source, target


def _decoded_imports(value: object) -> BaseImports:
    record = _record(value)
    reason = _reason(record)
    if reason is not None:
        return BaseImports(unmeasured=reason)
    edges = tuple(_edge(item) for item in _items(record["edges"]))
    return BaseImports(edges, _texts(record["unparsed"]))


def _read(path: Path, base_sha: str, config: str) -> Baseline | None:
    """The baseline the cache file holds, or None when there is none to use: no file, a file
    that is not a whole baseline, or one of another schema, commit or configuration."""
    try:
        record = _record(json.loads(path.read_text(encoding="utf-8")))
        if (record["schema"], record["sha"], record["configHash"]) != (SCHEMA, base_sha, config):
            return None
        return Baseline(
            sha=base_sha,
            cached=True,
            seconds=_seconds(record["seconds"]),
            tests=_decoded_tests(record["tests"]),
            types=_decoded_types(record["types"]),
            imports=_decoded_imports(record["imports"]),
        )
    except (OSError, ValueError, KeyError, RecursionError):
        return None


def _save(root: Path, path: Path, baseline: Baseline, config: str) -> None:
    try:
        atomic.write(path, json.dumps(_encoded(baseline, config)))
    except OSError as error:
        raise UsageError(
            f"the baseline could not be saved as {path}: {error}",
            f"make {path.parent} a folder you can write to, then run the same command again",
        ) from error


def _used(path: Path) -> float:
    try:
        return path.stat().st_mtime
    except OSError:
        return 0.0


def _worktrees(root: Path) -> int:
    listed = git_ops.try_git("worktree", "list", "--porcelain", cwd=root) or ""
    return sum(1 for line in listed.splitlines() if line.startswith("worktree "))


def _prune(kept: Path, root: Path) -> None:
    """Keep the `KEPT` baselines used last, and one more for each further worktree of the
    clone, so that worktrees on other base commits do not evict each other's baselines."""
    limit = KEPT + max(_worktrees(root) - 1, 0)
    others = [
        path
        for path in kept.parent.glob("baseline-*.json")
        if path != kept and _CACHE_NAME.fullmatch(path.name)
    ]
    for stale in sorted(others, key=_used, reverse=True)[limit - 1 :]:
        with suppress(OSError):
            stale.unlink()
        with suppress(OSError):
            stale.with_suffix(".sha256").unlink()


def _seal_file(path: Path) -> Path:
    return path.with_suffix(".sha256")


def _digest(baseline: Baseline, config: str) -> str:
    payload = _encoded(baseline, config)
    payload.pop("seconds", None)
    return hashlib.sha256(json.dumps(payload, sort_keys=True).encode()).hexdigest()


def _write_seal(path: Path, baseline: Baseline, config: str) -> None:
    seal = _seal_file(path)
    with suppress(OSError):
        seal.parent.mkdir(parents=True, exist_ok=True)
        seal.write_text(_digest(baseline, config), encoding="utf-8")


def _sealed(path: Path, baseline: Baseline, config: str) -> bool:
    """Whether the seal beside the cache file matches its content. The seal catches a cache file
    that was cut short, corrupted or edited by accident; anyone who can write the cache folder
    can write a matching seal too, so it is no proof against tampering. For an authoritative
    measurement, run the gate with --no-baseline-cache."""
    try:
        stored = _seal_file(path).read_text(encoding="utf-8").strip()
    except OSError:
        return False
    return stored == _digest(baseline, config)


def _touched_tests_match(
    root: Path, settings: Config, files: Mapping[str, str], cached: BaseTests, touched: set[str]
) -> bool:
    kept = tuple(file for file in cached.files if file.path in touched)
    if not kept:
        return True
    live = _tests(root, settings, {file.path: files[file.path] for file in kept})
    return live.files == kept


def _touched_match(
    root: Path, settings: Config, files: Mapping[str, str], cached: BaseTests, touched: set[str]
) -> bool:
    same_files = _test_paths(settings, files) == [file.path for file in cached.files]
    return same_files and _touched_tests_match(root, settings, files, cached, touched)


def _tests_match(
    root: Path, settings: Config, base_sha: str, cached: BaseTests, touched: Sequence[str] | None
) -> bool:
    """Whether the cached tests still fit the base commit: the same test files, and the same
    tests in each of them that the branch touched. Untouched test files are not read again."""
    try:
        files = git_ops.files_at(root, base_sha)
    except UsageError:
        return cached.unmeasured is not None
    if cached.unmeasured is not None:
        return _tests(root, settings, files) == cached
    return _touched_match(root, settings, files, cached, set(touched or ()))


def _usable(
    root: Path,
    path: Path,
    settings: Config,
    found: Baseline | None,
    config: str,
    touched: Sequence[str] | None,
) -> bool:
    return (
        found is not None
        and _sealed(path, found, config)
        and _tests_match(root, settings, found.sha, found.tests, touched)
    )


def _maybe_persist(root: Path, path: Path, measured: Baseline, config: str, save: bool) -> None:
    if save:
        _save(root, path, measured, config)
        _write_seal(path, measured, config)
        _prune(path, root)


def load(
    root: Path,
    settings: Config,
    base_sha: str,
    fresh: bool = False,
    touched: Sequence[str] | None = None,
    *,
    save: bool = True,
) -> Baseline:
    """The baseline of the commit `base_sha`: the one in the cache when it was measured from
    this commit with these settings and dependency state by this version, else one measured
    now in a throwaway tree and cached. `fresh` measures in any case. A cached baseline is used
    when its test files are the ones of the commit, and the files among `touched` (the paths
    the branch changed) hold the tests it says. A part that cannot be measured says why in its
    `unmeasured` and never stops the others. The cache keeps the `KEPT` baselines used last,
    and one more for each further worktree of the clone."""
    config = config_hash(settings, root)
    path = cache_file(root, base_sha, config, create=save)
    found = None if fresh else _read(path, base_sha, config)
    if _usable(root, path, settings, found, config, touched) and found is not None:
        if save:
            with suppress(OSError):
                os.utime(path)
        return found
    started = time.monotonic()
    tests, types, imports = _measure(root, settings, base_sha)
    seconds = round(time.monotonic() - started, 3)
    measured = Baseline(base_sha, False, seconds, tests, types, imports)
    _maybe_persist(root, path, measured, config, save)
    return measured
