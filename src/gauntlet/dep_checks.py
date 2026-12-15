"""The gate's `deps` check: the branch adds no import cycle and no import that a layer rule
forbids. Imports the base commit has already are left alone."""

from collections.abc import Sequence
from pathlib import PurePosixPath

from gauntlet import ast_engine, git_ops, import_graph
from gauntlet.anticheat import Scope, many
from gauntlet.ast_engine import Edge
from gauntlet.baseline import BaseImports
from gauntlet.errors import UsageError
from gauntlet.gate_checks import (
    Context,
    Result,
    is_test_support,
    matches_any,
    product_support_files,
)

NAME = "deps"
NOT_LOADED = BaseImports(unmeasured="the baseline was not loaded")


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


def _head_edges(context: Context, base: BaseImports) -> list[Edge]:
    # A file that did not parse on the base commit and that the branch left alone is not the
    # story's to repair: it is left out, as the baseline left it out.
    excused = set(base.unparsed) - set(context.changed)
    files = [name for name in source_files(context) if name not in excused]
    return ast_engine.resolve_imports(context.root, files)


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


def _verdict(scope: Scope, edges: Sequence[Edge], base: BaseImports) -> Result:
    context = scope.context
    changed = set(context.changed)
    promoted = product_support_files(context.root, context.settings, context.changed)
    runtime = [edge for edge in edges if not edge.type_only]
    line = {(edge.source, edge.target): edge.line for edge in reversed(runtime)}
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


def check(scope: Scope, base: BaseImports = NOT_LOADED) -> Result:
    """No import of a changed file closes a cycle the base commit did not have, and none that
    the base commit did not have breaks a rule of `layers`. An import that only grows a cycle
    of the base commit passes and is counted. A source file that does not parse fails the
    check."""
    context = scope.context
    if not context.files:
        return Result(NAME, "skip", "no changed source file")
    try:
        edges = _head_edges(context, base)
    except ast_engine.SyntaxEngineError as error:
        return ast_engine.failed_check(NAME, error)
    except UsageError as error:
        return Result(NAME, "fail", str(error))
    return _verdict(scope, edges, base)
