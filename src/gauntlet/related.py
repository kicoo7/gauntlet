"""Which test files are about a source file: the ones that import it, the ones that import a
file that imports it, and the ones named after it. Used to run only the tests that can catch a
change to one file."""

import re
from collections.abc import Callable, Collection, Iterable, Mapping, Sequence
from collections.abc import Set as AbstractSet
from pathlib import Path, PurePosixPath

from gauntlet import ast_engine
from gauntlet.ast_engine import Edge
from gauntlet.errors import UsageError
from gauntlet.gate_checks import is_test_support

_FOLDER_NAMED = frozenset({"index", "__init__", "mod", "main"})
_TEST_AFFIX = re.compile(r"^test_|_test$|_spec$")
_INTEGRATION_DIRS = frozenset({"integration", "e2e"})

type Graph = Mapping[str, frozenset[str]]
type Promoted = AbstractSet[str] | None
type Stages = tuple[tuple[str, ...], ...]


def _stem(path: str) -> str:
    """The name a source file goes by: its file name up to the first dot, or the name of its
    folder for an `index`, `__init__`, `mod` or `main` file."""
    pure = PurePosixPath(path)
    name = pure.name.split(".")[0]
    if name in _FOLDER_NAMED:
        return pure.parent.name or name
    return name


def _test_stem(path: str) -> str:
    """The name of the source file a test file is named after: `cart` for `cart.spec.ts`,
    `test_cart.py` and `cart_test.py`."""
    return _TEST_AFFIX.sub("", PurePosixPath(path).name.split(".")[0])


def _test_home(path: str) -> str:
    """The folder a test file is beside: its own, or the one its `__tests__` folder is in."""
    folder = PurePosixPath(path).parent
    return folder.parent.as_posix() if folder.name == "__tests__" else folder.as_posix()


def _imports_stem(text: str, stem: str, python: bool) -> bool:
    """Whether the source text imports a module called `stem`, read from the import lines
    alone: for a file the syntax engine cannot resolve."""
    name = re.escape(stem)
    if python:
        pattern = (
            rf"(?m)^\s*(?:from\s+[\w.]*\b{name}\b[\w.]*\s+import|import\s+[\w.]*\b{name}\b"
            rf"|from\s+[\w.]+\s+import\s+.*\b{name}\b)"
        )
    else:
        pattern = (
            r"""(?:from\s+|require\(\s*|import\(\s*|import\s+)['"][^'"]*(?:/|^|['"])"""
            rf"""{name}(?:\.\w+)?(?:/index(?:\.\w+)?)?['"]"""
        )
    return re.search(pattern, text) is not None


def _edges(root: Path, files: Sequence[str]) -> list[Edge]:
    try:
        return ast_engine.resolve_imports(root, files)
    except (ast_engine.SyntaxEngineError, UsageError):
        if len(files) == 1:
            return []
    return [edge for name in files for edge in _edges(root, [name])]


def importers(root: Path, files: Sequence[str]) -> Graph:
    """{file: the files that import it at run time} over `files`, read with the syntax engine.
    A file that does not parse imports nothing."""
    found: dict[str, set[str]] = {}
    for edge in _edges(root, files):
        if not edge.type_only and edge.source != edge.target:
            found.setdefault(edge.target, set()).add(edge.source)
    return {target: frozenset(sources) for target, sources in found.items()}


def _by_graph(graph: Graph, source: str, is_test: Callable[[str], bool]) -> set[str]:
    """The test files that import `source`, or import a non-test file that imports it."""
    direct = graph.get(source, frozenset())
    middle = [name for name in direct if not is_test(name)]
    reached = set(direct).union(*(graph.get(name, frozenset()) for name in middle))
    return {name for name in reached if is_test(name)}


def _in_test_tree(test: str) -> bool:
    """Whether the test file lies in a folder of tests of its own, such as `tests/` or the
    `test/` folder of a workspace package, rather than in a `__tests__` folder beside some
    other source file."""
    return is_test_support(test) and "__tests__" not in PurePosixPath(test).parts


def _named_after(source: str, test: str) -> bool:
    """Whether the test file is named after the source file and stands beside it, in its
    `__tests__` folder or in a folder of tests."""
    if _test_stem(test) != _stem(source):
        return False
    return _test_home(test) == PurePosixPath(source).parent.as_posix() or _in_test_tree(test)


def _frontier(source: str, sources: Iterable[str], read: Callable[[str], str]) -> set[str]:
    """The names of `source` and of every source file whose import lines name it."""
    stem = _stem(source)
    names = {stem}
    for other in sources:
        if _stem(other) != stem and _imports_stem(read(other), stem, other.endswith(".py")):
            names.add(_stem(other))
    return names


def _by_name(
    source: str, tests: Iterable[str], sources: Iterable[str], read: Callable[[str], str]
) -> set[str]:
    names = _frontier(source, sources, read)
    found: set[str] = set()
    for test in tests:
        python = test.endswith(".py")
        if _named_after(source, test) or any(_imports_stem(read(test), n, python) for n in names):
            found.add(test)
    return found


def _reader(root: Path) -> Callable[[str], str]:
    cache: dict[str, str] = {}

    def read(name: str) -> str:
        if name not in cache:
            try:
                cache[name] = (root / name).read_text(encoding="utf-8", errors="ignore")
            except OSError:
                cache[name] = ""
        return cache[name]

    return read


def _product(test: str, is_test: Callable[[str], bool], graph: Graph, promoted: Promoted) -> bool:
    """Whether product code imports the test-glob file `test` at run time, so it is product
    code itself: an importer that is no test and no test-support file unless `promoted`, as
    the coverage check takes product code. None for `promoted` excludes no file."""
    if promoted is None:
        return False
    return any(
        not is_test(name) and (not is_test_support(name) or name in promoted)
        for name in graph.get(test, ())
    )


def related_specs(
    root: Path,
    source: str,
    files: Collection[str],
    is_test: Callable[[str], bool],
    graph: Graph,
    promoted: Promoted = None,
) -> list[str]:
    """The test files among `files` that are about `source`, sorted: the ones the import
    `graph` (from `importers`) shows importing it directly or through one other file, the ones
    named after it, and the ones whose import lines name it or a file whose import lines name
    it, for the imports the syntax engine cannot resolve. Given the test-support files product
    code imports (`promoted`), a test-glob file product code imports is left out."""
    tests = [name for name in files if is_test(name)]
    sources = [name for name in files if not is_test(name)]
    found = _by_graph(graph, source, is_test) | _by_name(source, tests, sources, _reader(root))
    return _kept(found & set(tests), is_test, graph, promoted)


def _kept(
    names: Iterable[str], is_test: Callable[[str], bool], graph: Graph, promoted: Promoted
) -> list[str]:
    return sorted(name for name in names if not _product(name, is_test, graph, promoted))


def is_integration(path: str) -> bool:
    """Whether `path` lies inside an `integration` or `e2e` directory."""
    return any(part.lower() in _INTEGRATION_DIRS for part in PurePosixPath(path).parts[:-1])


def _unit_only(specs: Sequence[str]) -> list[str]:
    return [spec for spec in specs if not is_integration(spec)]


def prefer_unit(specs: Sequence[str]) -> list[str]:
    """Non-integration specs in `specs` when any exist, else `list(specs)`."""
    return _unit_only(specs) or list(specs)


def _direct_specs(
    source: str,
    tests: Iterable[str],
    graph: Graph,
    read: Callable[[str], str],
) -> set[str]:
    stem = _stem(source)
    direct_graph = graph.get(source, frozenset())
    return {
        test
        for test in tests
        if test in direct_graph
        or _named_after(source, test)
        or _imports_stem(read(test), stem, test.endswith(".py"))
    }


def _choose_priority(direct: Sequence[str], indirect: Sequence[str]) -> list[str]:
    direct_unit = _unit_only(direct)
    indirect_unit = _unit_only(indirect)
    if direct_unit:
        return [*direct_unit, *indirect_unit]
    if direct:
        return [*direct, *indirect_unit]
    return prefer_unit(indirect)


def _ordered(
    root: Path,
    source: str,
    files: Collection[str],
    is_test: Callable[[str], bool],
    graph: Graph,
    promoted: Promoted,
) -> tuple[list[str], set[str]]:
    found = related_specs(root, source, files, is_test, graph, promoted)
    direct_set = _direct_specs(source, found, graph, _reader(root))
    direct = [spec for spec in found if spec in direct_set]
    indirect = [spec for spec in found if spec not in direct_set]
    return _choose_priority(direct, indirect), direct_set


def prioritized_specs(
    root: Path,
    source: str,
    files: Collection[str],
    is_test: Callable[[str], bool],
    graph: Graph,
    promoted: Promoted = None,
) -> list[str]:
    """Related specs for `source` ordered direct-first, preferring unit tests without blinding
    modules whose direct tests are all integration tests."""
    return _ordered(root, source, files, is_test, graph, promoted)[0]


def staged_specs(
    root: Path,
    source: str,
    files: Collection[str],
    is_test: Callable[[str], bool],
    graph: Graph,
    promoted: Promoted = None,
) -> Stages:
    """The specs of `prioritized_specs` in the stages a mutant meets them, each left out when
    empty: the ones named after `source`, then the other direct ones, then the indirect ones."""
    chosen, direct = _ordered(root, source, files, is_test, graph, promoted)
    tiers: tuple[list[str], list[str], list[str]] = ([], [], [])
    for spec in chosen:
        tiers[_tier(source, direct, spec)].append(spec)
    return tuple(tuple(tier) for tier in tiers if tier)


def _tier(source: str, direct: AbstractSet[str], spec: str) -> int:
    """0 for a spec named after `source`, 1 for another direct one, 2 for an indirect one."""
    if _named_after(source, spec):
        return 0
    return 1 if spec in direct else 2
