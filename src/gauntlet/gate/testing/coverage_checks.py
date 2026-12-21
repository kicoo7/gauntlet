"""The gate's `coverage` and `crap` checks. Both read the report the coverage command wrote:
`coverage` wants every changed line that can run to be run by a test, and `crap` holds every
function a changed line touches to a limit on complexity that its tests do not make up for."""

from collections.abc import Callable, Iterable, Mapping, Sequence
from pathlib import Path
from typing import NamedTuple

from gauntlet.core import git_ops
from gauntlet.gate import ast_engine
from gauntlet.gate.ast_engine import Function
from gauntlet.gate.ast_engine.syntax import Parsed, first_line, last_line, parse
from gauntlet.gate.gate_checks import Context, Result, is_test_support, matches_any
from gauntlet.gate.static import dep_checks
from gauntlet.gate.testing import coverage_reports
from gauntlet.gate.testing.anticheat import Scope, many
from gauntlet.gate.testing.coverage_reports import Coverage
from gauntlet.gate.testing.suite_runs import Run

COVERAGE = "coverage"
CRAP = "crap"
NOT_CONFIGURED = "no coverage command configured"
SHOWN = 20
NAMED_FILES = 5

type Ranges = Mapping[str, Sequence[tuple[int, int]]]


class NoReport(NamedTuple):
    """Why there is no coverage report to read."""

    reason: str


class Row(NamedTuple):
    """The changed lines of one file as the report sees them: how many can run, and the ones
    among them that no test ran. `missing` marks a file the report does not hold."""

    file: str
    executable: int
    uncovered: tuple[int, ...]
    missing: bool = False


class Score(NamedTuple):
    """One function with its complexity, the share of its executable lines that ran (0 to 1)
    and its CRAP score."""

    file: str
    name: str
    line: int
    complexity: int
    coverage: float
    crap: float


def read_report(context: Context, run: Callable[[], Run | str]) -> Coverage | NoReport:
    """The report `commands.coverage` wrote to `coverageReport`, where `run` runs that command
    when it has not run yet."""
    settings = context.settings
    name = settings.coverage_report
    if not settings.commands.coverage or name is None:
        return NoReport(NOT_CONFIGURED)
    found = run()
    if isinstance(found, str):
        return NoReport(f"commands.coverage did not run: {found}")
    try:
        return coverage_reports.load(context.root / name, context.root)
    except FileNotFoundError:
        return NoReport(f"commands.coverage wrote no report to {name}")
    except (OSError, ValueError) as error:
        return NoReport(f"{name} cannot be read as a coverage report: {error}")


def _importers(src: Sequence[str], is_test: Callable[[str], bool], prom: set[str]) -> set[str]:
    return {n for n in src if not is_test(n) and (not is_test_support(n) or n in prom)}


def _edge_tests(edges: Sequence[ast_engine.Edge], imp: set[str], want: set[str]) -> set[str]:
    return {e.target for e in edges if not e.type_only and e.source in imp and e.target in want}


def _product_imported(
    ctx: Context,
    is_test: Callable[[str], bool],
    files: Sequence[str] | None,
    scan: dep_checks.ImportScan | None,
) -> tuple[set[str], set[str]]:
    """(changed test-glob files, changed test-support files) reachable via runtime imports from
    any non-test, non-support, non-story source file in the checkout (changed or unchanged)."""
    if not any(is_test(n) or is_test_support(n) for n in ctx.files):
        return set(), set()
    sources = dep_checks.source_files(ctx) if files is None else files
    resolved = dep_checks.scan_imports(ctx.root, sources) if scan is None else scan
    promoted = set(dep_checks.promoted_from_edges(ctx.root, ctx.settings, sources, resolved))
    wanted = set(filter(is_test, ctx.files))
    return _edge_tests(resolved.edges, _importers(sources, is_test, promoted), wanted), promoted


def _is_product(n: str, test: Callable[[str], bool], tests: set[str], prom: set[str]) -> bool:
    return (not test(n) or n in tests) and (not is_test_support(n) or n in prom)


def changed_lines(
    context: Context, files: Sequence[str] | None = None, scan: dep_checks.ImportScan | None = None
) -> dict[str, list[tuple[int, int]]]:
    """{file: [(first, last), ...]} of the lines the branch added to the changed source files
    that are product code (excluding test-support files not imported by product, and including
    test-glob files imported at runtime by product code)."""
    is_test = matches_any(context.settings.test_globs)
    imported_tests, promoted = _product_imported(context, is_test, files, scan)
    files = [n for n in context.files if _is_product(n, is_test, imported_tests, promoted)]
    if not files:
        return {}
    ranges = git_ops.changed_lines(context.root, context.base)
    return {name: ranges[name] for name in files if ranges.get(name)}


def _in_ranges(line: int, ranges: Iterable[tuple[int, int]]) -> bool:
    return any(first <= line <= last for first, last in ranges)


_TS_NON_RUNTIME = frozenset(
    {
        "comment",
        "type_alias_declaration",
        "interface_declaration",
        "ambient_declaration",
        "empty_statement",
    }
)
_PY_NON_RUNTIME = frozenset({"comment", "type_alias_statement"})


def _is_ts_type_only_stmt(parsed: Parsed, node: object) -> bool:
    from tree_sitter import Node

    assert isinstance(node, Node)
    if node.type in _TS_NON_RUNTIME:
        return True
    if node.type == "import_statement":
        return any(child.type == "type" for child in node.children)
    if node.type == "export_statement":
        if any(child.type == "type" for child in node.children):
            return True
        decl = node.child_by_field_name("declaration")
        return decl is not None and decl.type in _TS_NON_RUNTIME
    return False


def _is_py_non_runtime_stmt(parsed: Parsed, node: object) -> bool:
    from tree_sitter import Node

    assert isinstance(node, Node)
    if node.type in _PY_NON_RUNTIME:
        return True
    if node.type == "expression_statement" and len(node.named_children) == 1:
        return node.named_children[0].type == "string"
    if node.type == "if_statement":
        cond = node.child_by_field_name("condition")
        return cond is not None and parsed.text(cond).strip() in (
            "TYPE_CHECKING",
            "typing.TYPE_CHECKING",
        )
    return False


def _overlaps(first_l: int, last_l: int, ranges: Sequence[tuple[int, int]]) -> bool:
    return any(first <= last_l and last >= first_l for first, last in ranges)


def _has_runtime_code(root: Path, file: str, ranges: Sequence[tuple[int, int]]) -> bool:
    """Whether `file`'s changed lines contain any executable/runtime syntax."""
    if file.endswith(".pyi"):
        return False
    if not ast_engine.supported(file) or not (root / file).is_file():
        return True
    try:
        parsed = parse(file, (root / file).read_text(encoding="utf-8", errors="replace"))
    except ast_engine.SyntaxEngineError:
        return True
    non_runtime = _is_py_non_runtime_stmt if parsed.python else _is_ts_type_only_stmt
    return any(
        _overlaps(first_line(stmt), last_line(stmt), ranges) and not non_runtime(parsed, stmt)
        for stmt in parsed.root.named_children
    )


def score_changed(
    coverage: Coverage, ranges_by_file: Ranges, root: Path | None = None
) -> list[Row]:
    """One row per changed file, sorted: the changed lines the report knows as executable and
    the ones among them that did not run."""
    rows: list[Row] = []
    for file, ranges in sorted(ranges_by_file.items()):
        lines = coverage.files.get(file)
        if lines is None:
            missing = root is None or _has_runtime_code(root, file, ranges)
            rows.append(Row(file, 0, (), missing=missing))
            continue
        executable = [line for line in lines if _in_ranges(line, ranges)]
        uncovered = tuple(sorted(line for line in executable if lines[line] == 0))
        rows.append(Row(file, len(executable), uncovered))
    return rows


def _spans(lines: Sequence[int]) -> list[str]:
    """Sorted line numbers with each run of neighbours as one `first-last`."""
    spans: list[list[int]] = []
    for line in lines:
        if spans and line == spans[-1][1] + 1:
            spans[-1][1] = line
        else:
            spans.append([line, line])
    return [str(first) if first == last else f"{first}-{last}" for first, last in spans]


def _capped(entries: Sequence[str], limit: int) -> str:
    more = [f"and {len(entries) - limit} more"] if len(entries) > limit else []
    return ", ".join([*entries[:limit], *more])


def _coverage_problems(coverage: Coverage, rows: Sequence[Row], absent: Sequence[str]) -> list[str]:
    entries = [f"{row.file}:{span}" for row in rows for span in _spans(row.uncovered)]
    lines = many(sum(len(row.uncovered) for row in rows), "changed line")
    problems = [f"{lines} not covered: {_capped(entries, SHOWN)}"] if entries else []
    if absent and not coverage.lists_untested:
        problems.append(f"not in the report: {_capped(absent, NAMED_FILES)}")
    return problems


def _coverage_verdict(coverage: Coverage, rows: Sequence[Row]) -> Result:
    absent = [row.file for row in rows if row.missing]
    uncovered = [row for row in rows if row.uncovered]
    facts = {
        "uncovered": [{"file": row.file, "lines": list(row.uncovered)} for row in uncovered],
        "notInReport": absent,
    }
    problems = _coverage_problems(coverage, rows, absent)
    if problems:
        return Result(COVERAGE, "fail", "; ".join(problems), facts=facts)
    executable = many(sum(row.executable for row in rows), "executable changed line")
    files = _capped(absent, NAMED_FILES)
    left_out = f"; not measured by the coverage run: {files}" if absent else ""
    return Result(COVERAGE, "pass", f"{executable}, all covered{left_out}", facts=facts)


def coverage(context: Context, ranges: Ranges, report: Callable[[], Coverage | NoReport]) -> Result:
    """Every changed line that the coverage report knows as executable ran in a test. `ranges`
    are the changed lines, as `changed_lines` gives them, and `report` reads the report. A
    changed file the report leaves out fails the check, unless the report lists untested files
    and so shows that the coverage run does not measure that file."""
    settings = context.settings
    if not settings.commands.coverage or not settings.coverage_report:
        return Result(COVERAGE, "skip", NOT_CONFIGURED)
    if not ranges:
        return Result(COVERAGE, "skip", "no added line in a changed source file")
    found = report()
    if isinstance(found, NoReport):
        return Result(COVERAGE, "fail", found.reason)
    return _coverage_verdict(found, score_changed(found, ranges, context.root))


def crap(complexity: int, coverage: float) -> float:
    """The CRAP score of a function: its complexity squared, times the cube of the share of it
    that no test runs, plus its complexity. Full coverage leaves the complexity itself."""
    return complexity**2 * (1 - coverage) ** 3 + complexity


def _touched(context: Context, file: str, ranges: Sequence[tuple[int, int]]) -> list[Function]:
    source = (context.root / file).read_text(encoding="utf-8", errors="replace")
    return [
        function
        for function in ast_engine.functions(file, source)
        if any(first <= function.end_line and last >= function.start_line for first, last in ranges)
    ]


def changed_functions(context: Context, ranges_by_file: Ranges) -> dict[str, list[Function]]:
    """{file: the functions a changed line touches} for the changed files the syntax engine
    reads. Raises SyntaxEngineError for a file that does not parse."""
    found = {
        file: _touched(context, file, ranges)
        for file, ranges in sorted(ranges_by_file.items())
        if ast_engine.supported(file)
    }
    return {file: functions for file, functions in found.items() if functions}


def _share(lines: Mapping[int, int], function: Function) -> float:
    inside = [
        hits for line, hits in lines.items() if function.start_line <= line <= function.end_line
    ]
    if inside:
        return sum(1 for hits in inside if hits > 0) / len(inside)
    if function.statement_line and function.statement_line in lines:
        return 1.0 if lines[function.statement_line] > 0 else 0.0
    return 0.0


def crap_scores(coverage: Coverage, functions: Mapping[str, Sequence[Function]]) -> list[Score]:
    """The CRAP score of each function, highest first. The coverage of a function is the share
    of the executable lines inside it that ran, falling back to the enclosing statement's line
    for continuation-line lambdas, and 0 when the report knows none there."""
    scores: list[Score] = []
    for file, found in functions.items():
        lines = coverage.files.get(file, {})
        for function in found:
            share = _share(lines, function)
            score = crap(function.complexity, share)
            scores.append(
                Score(file, function.name, function.start_line, function.complexity, share, score)
            )
    return sorted(scores, key=lambda score: (-score.crap, score.file, score.line))


def _line_in_hunk(line: int, old_start: int, old_count: int, new_start: int) -> int | None:
    rel = line - new_start
    return old_start + rel if rel < old_count else None


def _map_to_base_line(line: int, hunks: Sequence[tuple[int, int, int, int]]) -> int | None:
    """Map a HEAD 1-based line number back to its base commit line number through `-U0` hunks.
    Returns None for a purely inserted line."""
    offset = 0
    for old_start, old_count, new_start, new_count in hunks:
        if new_count == 0:
            offset -= old_count if line > new_start else 0
            continue
        if line < new_start:
            break
        if line < new_start + new_count:
            return _line_in_hunk(line, old_start, old_count, new_start)
        offset += new_count - old_count
    return line - offset


def _base_complexity(scope: Scope, files: Iterable[str]) -> dict[str, dict[tuple[str, int], int]]:
    """{file: {(function name, base start_line): its complexity on the base commit}}. A file is
    read under the name it had on the base commit, and one that is new or does not parse there
    has no entry."""
    texts = scope.base_texts(scope.old.get(file, file) for file in files)
    found: dict[str, dict[tuple[str, int], int]] = {}
    for file in files:
        old = scope.old.get(file, file)
        try:
            functions = ast_engine.functions(old, texts[old]) if old in texts else []
        except ast_engine.SyntaxEngineError:
            continue
        entries = found.setdefault(file, {})
        for function in functions:
            key = (function.name, function.start_line)
            entries[key] = min(function.complexity, entries.get(key, function.complexity))
    return found


def _not_grown(
    score: Score,
    was: Mapping[tuple[str, int], int],
    hunks: Sequence[tuple[int, int, int, int]],
    limit: int,
) -> bool:
    """Whether the function's start line maps back to a base function that was already above
    the limit by its complexity alone and is no more complex now."""
    old_line = _map_to_base_line(score.line, hunks)
    if old_line is None:
        return False
    before = was.get((score.name, old_line), 0)
    return before > limit and score.complexity <= before


def _shown(score: Score) -> str:
    return (
        f"{score.file}: {score.name} (line {score.line}): complexity {score.complexity}, "
        f"coverage {round(score.coverage * 100)}%, CRAP {score.crap:.1f}"
    )


def _fact(score: Score) -> dict[str, object]:
    return {
        "file": score.file,
        "name": score.name,
        "line": score.line,
        "complexity": score.complexity,
        "coverage": round(score.coverage * 100),
        "crap": round(score.crap, 1),
    }


def _judged(scope: Scope, scores: Sequence[Score]) -> tuple[list[Score], list[Score]]:
    """(the functions above the limit that fail, the ones above it that are let off because
    they were above it on the base commit and have not grown)."""
    limit = scope.context.settings.crap_max
    over = [score for score in scores if score.crap > limit]
    over_files = sorted({score.file for score in over})
    was = _base_complexity(scope, over_files)
    hunks = (
        git_ops.diff_hunks(scope.context.root, scope.context.base, over_files) if over_files else {}
    )
    kept = [
        score
        for score in over
        if _not_grown(score, was.get(score.file, {}), hunks.get(score.file, ()), limit)
    ]
    return [score for score in over if score not in kept], kept


def _all_shown(scores: Sequence[Score]) -> str:
    return "; ".join(_shown(score) for score in scores)


def _crap_verdict(scope: Scope, scores: Sequence[Score]) -> Result:
    limit = scope.context.settings.crap_max
    grown, kept = _judged(scope, scores)
    facts = {
        "functions": [_fact(score) for score in grown],
        "alreadyOver": [_fact(score) for score in kept],
    }
    note = f"; already over the limit and not grown: {_all_shown(kept)}" if kept else ""
    if grown:
        count = many(len(grown), "changed function")
        detail = f"{count} above CRAP {limit}: {_all_shown(grown)}{note}"
        return Result(CRAP, "fail", detail, facts=facts)
    count = many(len(scores), "changed function")
    return Result(CRAP, "pass", f"{count}, none above CRAP {limit}{note}", facts=facts)


def crap_check(scope: Scope, ranges: Ranges, report: Callable[[], Coverage | NoReport]) -> Result:
    """No function that a changed line touches has a CRAP score above `crapMax`. A function
    whose complexity alone was above the limit on the base commit, and has not grown since,
    cannot be tested under the limit: it passes and is named."""
    context = scope.context
    settings = context.settings
    if not settings.commands.coverage or not settings.coverage_report:
        return Result(CRAP, "skip", NOT_CONFIGURED)
    try:
        functions = changed_functions(context, ranges)
    except ast_engine.SyntaxEngineError as error:
        return ast_engine.failed_check(CRAP, error)
    if not functions:
        return Result(CRAP, "skip", "no function on a changed line")
    found = report()
    if isinstance(found, NoReport):
        return Result(CRAP, "skip", found.reason)
    return _crap_verdict(scope, crap_scores(found, functions))
