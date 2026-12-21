"""The gate's `deps` check: the branch adds no import cycle and no import that a layer rule
forbids. Imports the base commit has already are left alone."""

import re
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path, PurePosixPath
from typing import NamedTuple

from gauntlet import import_graph
from gauntlet.anticheat import Scope, many
from gauntlet.core import git_ops
from gauntlet.core.config import Config
from gauntlet.core.errors import UsageError
from gauntlet.gate import ast_engine
from gauntlet.gate.ast_engine import Edge
from gauntlet.gate.baseline import BaseImports
from gauntlet.gate_checks import Context, Result, is_test_support, matches_any

NAME = "deps"
NOT_LOADED = BaseImports(unmeasured="the baseline was not loaded")
_STORY_FILE = re.compile(r"\.stor(?:y|ies)\.[^./]+$", re.IGNORECASE)


class ImportScan(NamedTuple):
    edges: tuple[Edge, ...]
    errors: Mapping[str, ast_engine.SyntaxEngineError | UsageError]
    scanned: frozenset[str] = frozenset()


def scan_imports(root: Path, files: Sequence[str]) -> ImportScan:
    kept = tuple(files)
    try:
        return ImportScan(tuple(ast_engine.resolve_imports(root, kept)), {}, frozenset(kept))
    except (ast_engine.SyntaxEngineError, UsageError):
        edges: list[Edge] = []
        errors: dict[str, ast_engine.SyntaxEngineError | UsageError] = {}
        for path in kept:
            try:
                edges.extend(ast_engine.resolve_imports(root, [path]))
            except (ast_engine.SyntaxEngineError, UsageError) as error:
                errors[path] = error
        return ImportScan(tuple(edges), errors, frozenset(kept))


def _extra(root: Path, path: str) -> list[str]:
    try:
        return [e.target for e in ast_engine.resolve_imports(root, [path])]
    except (ast_engine.SyntaxEngineError, UsageError):
        return []


def _step(
    q: Sequence[str],
    test: Callable[[str], bool],
    seen: set[str],
    get: Callable[[str], Sequence[str]],
) -> list[str]:
    nxt = list(dict.fromkeys(t for s in q for t in get(s) if t not in seen and not test(t)))
    seen.update(nxt)
    return nxt


def promoted_from_edges(
    root: Path, settings: Config, seeds: Sequence[str], scan: ImportScan
) -> frozenset[str]:
    is_test = matches_any(settings.test_globs)
    adj: dict[str, list[str]] = {}
    for e in scan.edges:
        adj.setdefault(e.source, []).append(e.target)
    q = [
        p
        for p in seeds
        if not any((is_test(p), is_test_support(p), _STORY_FILE.search(PurePosixPath(p).name)))
    ]
    seen = set(q)
    while q:
        q = _step(
            q, is_test, seen, lambda s: adj.get(s, ()) if s in scan.scanned else _extra(root, s)
        )
    return frozenset(filter(is_test_support, seen))


def source_files(context: Context) -> list[str]:
    """The source files of the checkout: the files git tracks or does not ignore that have an
    extension of `sourceExts` and lie outside every dependency folder."""
    settings = context.settings
    dep_dirs = {PurePosixPath(folder).name for folder in settings.dep_dirs}
    return [
        name
        for name in git_ops.present_files(context.root)
        if PurePosixPath(name).suffix in settings.source_exts
        and not dep_dirs & set(PurePosixPath(name).parts[:-1])
        and (context.root / name).is_file()
    ]


def _from_scan(excused: set[str], scan: ImportScan) -> ImportScan:
    for path in sorted(set(scan.errors) - excused):
        raise scan.errors[path]
    edges = tuple(e for e in scan.edges if e.source not in excused)
    return ImportScan(edges, {}, scan.scanned - excused)


def _head_edges(context: Context, base: BaseImports, scan: ImportScan | None = None) -> ImportScan:
    # A file that did not parse on the base commit and that the branch left alone is not the
    # story's to repair: it is left out, as the baseline left it out.
    excused = set(base.unparsed) - set(context.changed)
    if scan is not None:
        return _from_scan(excused, scan)
    files = [name for name in source_files(context) if name not in excused]
    return ImportScan(tuple(ast_engine.resolve_imports(context.root, files)), {}, frozenset(files))


def _base_edges(scope: Scope, base: BaseImports) -> set[import_graph.Edge]:
    """The imports of the base commit, each file under the name it has now."""
    new = {old: name for name, old in scope.old.items()}
    return {(new.get(source, source), new.get(target, target)) for source, target in base.edges}


def _notes(grown: int, base: BaseImports) -> str:
    notes = f", +{grown} grow an existing cycle" if grown else ""
    if base.unmeasured is None:
        return notes
    return (
        f"{notes}; compared with an empty base, the imports of the base commit could not be "
        f"measured: {base.unmeasured}"
    )


def _test_imports(
    now: Sequence[import_graph.Edge],
    new_edges: set[import_graph.Edge],
    scope: Scope,
    changed: set[str],
    test_globs: Sequence[str],
    promoted: frozenset[str],
) -> list[tuple[str, str, str]]:
    is_test = matches_any(test_globs)
    became_test = {
        path
        for path in changed
        if is_test(path)
        and path not in scope.base_files
        and not (path in scope.old and is_test(scope.old[path]))
    }
    return [
        (source, target, "a non-test file cannot import a test file")
        for source, target in now
        if ((source, target) in new_edges or target in became_test)
        and (source in changed or target in changed)
        and not is_test(source)
        and (not is_test_support(source) or source in promoted)
        and is_test(target)
    ]


def _runtime_lines(edges: Sequence[Edge]) -> dict[import_graph.Edge, int]:
    return {(e.source, e.target): e.line for e in reversed(edges) if not e.type_only}


def _verdict(scope: Scope, scan: ImportScan, base: BaseImports) -> Result:
    context = scope.context
    changed = set(context.changed)
    promoted = promoted_from_edges(context.root, context.settings, context.changed, scan)
    line = _runtime_lines(scan.edges)
    now = sorted(line)
    before = _base_edges(scope, base)
    tangles, grown = import_graph.new_tangles(now, before, changed)
    new = [edge for edge in now if edge not in before]
    violations = import_graph.rule_violations(new, context.settings.layers, changed)
    into_tests = _test_imports(now, set(new), scope, changed, context.settings.test_globs, promoted)
    found = [
        f"{source}:{line[source, target]} imports {target}: {why}"
        for source, target, why in (*tangles, *violations, *into_tests)
    ]
    notes = _notes(grown, base)
    if found:
        named = "; ".join(found)
        return Result(NAME, "fail", f"{many(len(found), 'new import')} not allowed: {named}{notes}")
    return Result(
        NAME, "pass", f"{many(len(now), 'import')}, no new cycle or forbidden import{notes}"
    )


def check(scope: Scope, base: BaseImports = NOT_LOADED, scan: ImportScan | None = None) -> Result:
    """No import of a changed file closes a cycle the base commit did not have, and none that
    the base commit did not have breaks a rule of `layers`. An import that only grows a cycle
    of the base commit passes and is counted. A source file that does not parse fails the
    check."""
    context = scope.context
    if not context.files:
        return Result(NAME, "skip", "no changed source file")
    try:
        found = _head_edges(context, base, scan)
    except ast_engine.SyntaxEngineError as error:
        return ast_engine.failed_check(NAME, error)
    except UsageError as error:
        return Result(NAME, "fail", str(error))
    return _verdict(scope, found, base)
