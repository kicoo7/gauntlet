"""The gate's `coverage` and `crap` checks. Both read the report the coverage command wrote:
`coverage` wants every changed line that can run to be run by a test, and `crap` holds every
function a changed line touches to a limit on complexity that its tests do not make up for."""

from collections.abc import Callable, Iterable, Mapping, Sequence
from typing import NamedTuple

from gauntlet import ast_engine, coverage_reports, git_ops
from gauntlet.anticheat import Scope, many
from gauntlet.ast_engine import Function
from gauntlet.coverage_reports import Coverage
from gauntlet.gate_checks import Context, Result, matches_any
from gauntlet.test_runs import Run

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


def changed_lines(context: Context) -> dict[str, list[tuple[int, int]]]:
    """{file: [(first, last), ...]} of the lines the branch added to the changed source files
    that are no test files."""
    is_test = matches_any(context.settings.test_globs)
    files = [name for name in context.files if not is_test(name)]
    if not files:
        return {}
    ranges = git_ops.changed_lines(context.root, context.base)
    return {name: ranges[name] for name in files if ranges.get(name)}


def _in_ranges(line: int, ranges: Iterable[tuple[int, int]]) -> bool:
    return any(first <= line <= last for first, last in ranges)


def score_changed(coverage: Coverage, ranges_by_file: Ranges) -> list[Row]:
    """One row per changed file, sorted: the changed lines the report knows as executable and
    the ones among them that did not run."""
    rows: list[Row] = []
    for file, ranges in sorted(ranges_by_file.items()):
        lines = coverage.files.get(file)
        if lines is None:
            rows.append(Row(file, 0, (), missing=True))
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
    return _coverage_verdict(found, score_changed(found, ranges))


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
    return sum(1 for hits in inside if hits > 0) / len(inside) if inside else 0.0


def crap_scores(coverage: Coverage, functions: Mapping[str, Sequence[Function]]) -> list[Score]:
    """The CRAP score of each function, highest first. The coverage of a function is the share
    of the executable lines inside it that ran, and 0 when the report knows none there."""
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


def _base_complexity(scope: Scope, files: Iterable[str]) -> dict[str, dict[str, int]]:
    """{file: {function name: its complexity on the base commit}}, with the lowest one for a
    name that several functions share. A file is read under the name it had on the base commit,
    and one that is new or does not parse there has no entry."""
    texts = scope.base_texts(scope.old.get(file, file) for file in files)
    found: dict[str, dict[str, int]] = {}
    for file in files:
        old = scope.old.get(file, file)
        try:
            functions = ast_engine.functions(old, texts[old]) if old in texts else []
        except ast_engine.SyntaxEngineError:
            continue
        names = found.setdefault(file, {})
        for function in functions:
            names[function.name] = min(
                function.complexity, names.get(function.name, function.complexity)
            )
    return found


def _not_grown(score: Score, was: Mapping[str, int], limit: int) -> bool:
    """Whether the function was above the limit by its complexity alone on the base commit and
    is no more complex now."""
    before = was.get(score.name, 0)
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
    was = _base_complexity(scope, sorted({score.file for score in over}))
    kept = [score for score in over if _not_grown(score, was.get(score.file, {}), limit)]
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
