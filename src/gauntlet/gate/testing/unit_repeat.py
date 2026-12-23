"""The gate's `unit-repeat` check. It runs the test files the branch changed, with the tests
about the changed product files, several times in a row, and fails when a test does not give
the same outcome every time: a test that passes by chance proves nothing."""

from collections.abc import Iterable, Sequence
from dataclasses import replace

from gauntlet.gate import related
from gauntlet.gate.gate_checks import Context, Result, expand, matches_any, run_shell, tail
from gauntlet.gate.static import dep_checks
from gauntlet.gate.testing import suite_reports
from gauntlet.gate.testing.anticheat import many
from gauntlet.gate.testing.mutation_check import NO_COMMAND, scenario_line
from gauntlet.gate.testing.suite_reports import Report

NAME = "unit-repeat"
SHOWN = 10

type Outcomes = dict[tuple[str, str], str]


def _unit_specs(names: Iterable[str]) -> list[str]:
    return sorted(name for name in names if not related.is_integration(name))


def _importers(ctx: Context, files: Sequence[str], prod: Sequence[str]) -> related.Graph:
    return related.importers(ctx.root, files) if prod else {}


def test_files(
    context: Context, files: Sequence[str] | None = None, graph: related.Graph | None = None
) -> list[str]:
    """The changed test files and the test files about the changed product files, sorted."""
    files = list(files) if files is not None else dep_checks.source_files(context)
    is_test = matches_any(context.settings.test_globs)
    product = [name for name in context.files if not is_test(name)]
    graph = _importers(context, files, product) if graph is None else graph
    found = set(context.tests)
    for name in product:
        found.update(related.related_specs(context.root, name, files, is_test, graph))
    return _unit_specs(found)


def outcomes(report: Report) -> Outcomes:
    """{(file, full name): outcome} of every test of the report, with `does not load` for each
    file that did not load and `more than one result` for a name reported twice with two."""
    found: Outcomes = {(error.file, ""): "does not load" for error in report.load_errors}
    for case in report.tests:
        key = (case.file, case.full_name)
        seen = found.get(key, case.status)
        found[key] = case.status if seen == case.status else "more than one result"
    return found


def _run(context: Context, line: str, tests: Sequence[str], number: int) -> Report | Result:
    out = context.scratch / f"{NAME}-{number}.json"
    expanded = expand(line, replace(context, tests=tuple(tests)), out)
    ran = run_shell(expanded, context.root, context.settings.env_keep)
    try:
        return suite_reports.read(out, context.root)
    except (OSError, ValueError):
        detail = f"run {number} of commands.scenarioTest wrote no readable report to {{out}}"
        return Result(NAME, "fail", detail, tail(ran.output))


def _differences(runs: Sequence[Outcomes]) -> list[str]:
    keys = sorted({key for run in runs for key in run})
    shown: list[str] = []
    for file, name in keys:
        seen = [run.get((file, name), "absent") for run in runs]
        if len(set(seen)) > 1:
            label = f'{file}: "{name}"' if name else file
            shown.append(f"{label}: {', '.join(seen)}")
    return shown


def verdict(runs: Sequence[Outcomes], tests: Sequence[str]) -> Result:
    """The check's result on the outcomes of each run: it fails when a test has another
    outcome in one run than in another, a test missing from a run counting as `absent`."""
    differ = _differences(runs)
    files = many(len(tests), "test file")
    facts = {"differ": differ, "files": list(tests)}
    if differ:
        more = f", and {len(differ) - SHOWN} more" if len(differ) > SHOWN else ""
        detail = (
            f"{many(len(differ), 'test')} did not give the same outcome in {len(runs)} runs of "
            f"{files}: {'; '.join(differ[:SHOWN])}{more}"
        )
        return Result(NAME, "fail", detail, facts=facts)
    count = len({key for run in runs for key in run})
    detail = f"{len(runs)} runs of {files} gave the same outcome for {many(count, 'test')}"
    return Result(NAME, "pass", detail, facts=facts)


def check(
    context: Context, files: Sequence[str] | None = None, graph: related.Graph | None = None
) -> Result:
    """Run the changed test files and the tests about the changed product files `repeatCount`
    times through `commands.scenarioTest` and compare the outcome of every test."""
    line = scenario_line(context)
    if line is None:
        return Result(NAME, "skip", NO_COMMAND)
    if not context.tests:
        return Result(NAME, "skip", "no changed test file")
    tests = test_files(context, files, graph)
    if not tests:
        return Result(NAME, "skip", "no changed unit test file")
    runs: list[Outcomes] = []
    for number in range(1, context.settings.repeat_count + 1):
        found = _run(context, line, tests, number)
        if isinstance(found, Result):
            return found
        runs.append(outcomes(found))
    return verdict(runs, tests)
