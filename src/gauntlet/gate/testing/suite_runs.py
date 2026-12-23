"""The gate's `test` check. It runs the tests once, with coverage when `commands.coverage` is
configured. When that run fails, each test file that failed is run once more, alone: a file
that passes alone is flaky and does not fail the check."""

from collections.abc import Sequence
from contextlib import suppress
from dataclasses import replace
from pathlib import Path, PurePosixPath
from typing import NamedTuple

from gauntlet.core.errors import UsageError
from gauntlet.gate import ast_engine, gate_checks
from gauntlet.gate.gate_checks import Context, Ran, Result
from gauntlet.gate.testing import suite_reports

NAME = "test"
MAX_RERUNS = 10


class Run(NamedTuple):
    """One run of the test command: the command line as it is configured, what it printed and
    the file it was told to write its test report to."""

    line: str
    ran: Ran
    out: Path


def _drop_stale_report(context: Context) -> None:
    # A report an earlier run left behind must never stand for the coverage of this one.
    report = context.settings.coverage_report
    if report:
        with suppress(OSError):
            (context.root / report).unlink()


def run(context: Context) -> Run | str:
    """Run `commands.coverage`, or `commands.test` when there is none. Returns why nothing ran
    when no command is configured or the command names a list of files that is empty."""
    commands = context.settings.commands
    line = commands.coverage or commands.test
    if not line:
        return "no command configured"
    nothing = gate_checks.empty_list(line, context)
    if nothing:
        return nothing
    if commands.coverage:
        _drop_stale_report(context)
    out = context.scratch / f"{NAME}.json"
    expanded = gate_checks.expand(line, context, out)
    return Run(line, gate_checks.run_shell(expanded, context.root, context.settings.env_keep), out)


def _failed_files(context: Context, out: Path) -> list[str]:
    """The test files the report at `out` names as failed, or none when there is no report the
    gate can read."""
    try:
        return suite_reports.failed_files(suite_reports.read(out, context.root))
    except (OSError, ValueError):
        return []


def _alone_line(context: Context) -> str | None:
    """The command line that runs one test file alone and reports on it, when one is
    configured."""
    line = context.settings.commands.scenario_test
    if line and {"tests", "out"} <= gate_checks.placeholders(line):
        return line
    return None


def _passes_alone(context: Context, line: str, file: str, number: int) -> bool:
    out = context.scratch / f"{NAME}-alone-{number}.json"
    alone = replace(context, tests=(file,))
    expanded = gate_checks.expand(line, alone, out)
    gate_checks.run_shell(expanded, context.root, context.settings.env_keep)
    try:
        report = suite_reports.read(out, context.root)
    except (OSError, ValueError):
        return False
    statuses = {test.status for test in report.tests}
    return "passed" in statuses and "failed" not in statuses


def _failed(found: Run, why: str = "", flaky: tuple[str, ...] = ()) -> Result:
    shown = " ".join(found.line.split())
    detail = f"exit code {found.ran.code}: {shown}{why}"
    facts = {"flaky": list(flaky)} if flaky else {}
    return Result(NAME, "fail", detail, gate_checks.tail(found.ran.output), facts=facts)


def _direct_targets(context: Context, path: str) -> list[str]:
    try:
        return [edge.target for edge in ast_engine.resolve_imports(context.root, [path])]
    except (ast_engine.SyntaxEngineError, UsageError):
        return []


def _ancestor_conftests(root: Path, path: str) -> list[str]:
    if not path.endswith(".py"):
        return []
    found: list[str] = []
    for parent in PurePosixPath(path).parents:
        candidate = (
            "conftest.py" if parent == PurePosixPath(".") else f"{parent.as_posix()}/conftest.py"
        )
        if (root / candidate).is_file():
            found.append(candidate)
    return found


def _imports_changed(context: Context, start: str, changed: set[str]) -> bool:
    """Whether `start` (or any ancestor `conftest.py` for a Python test) transitively imports
    any file in `changed`."""
    if not ast_engine.supported(start) or not (context.root / start).is_file():
        return False
    conftests = _ancestor_conftests(context.root, start)
    if any(cf in changed for cf in conftests):
        return True
    queue = [start, *conftests]
    visited = set(queue)
    while queue:
        targets = [t for path in queue for t in _direct_targets(context, path)]
        if any(target in changed for target in targets):
            return True
        queue = [t for t in targets if t not in visited and ast_engine.supported(t)]
        visited.update(queue)
    return False


def _why(
    own: Sequence[str], related: Sequence[str], again: Sequence[str], flaky: Sequence[str]
) -> str:
    labelled = (
        ("changed test file failed", own),
        ("test file importing changed code failed", related),
        ("failed again when run alone", again),
        ("flaky when run together", flaky),
    )
    return "".join(f"; {label}: {', '.join(files)}" for label, files in labelled if files)


def _run_again(context: Context, found: Run, line: str, failed: list[str]) -> Result:
    changed = set(context.changed)
    own = [file for file in failed if file in changed]
    related = [
        file for file in failed if file not in changed and _imports_changed(context, file, changed)
    ]
    unrelated = [file for file in failed if file not in changed and file not in related]
    again = [
        file
        for number, file in enumerate(unrelated, start=1)
        if not _passes_alone(context, line, file, number)
    ]
    flaky = tuple(file for file in unrelated if file not in again)
    why = _why(own, related, again, flaky)
    if own or related or again:
        return _failed(found, why, flaky)
    return Result(NAME, "pass", f"passed{why}", facts={"flaky": list(flaky)})


def check(context: Context, found: Run | str) -> Result:
    """The verdict on the run `found`, as `run` returns it. A run that exits with 0 passes. A
    failed run passes too when its report names the test files that failed, at most
    `MAX_RERUNS`, and each of them passes when `commands.scenarioTest` runs it alone."""
    if isinstance(found, str):
        return Result(NAME, "skip", found)
    if found.ran.code == 0:
        return Result(NAME, "pass", " ".join(found.line.split()))
    failed = _failed_files(context, found.out)
    line = _alone_line(context)
    if not failed or line is None:
        return _failed(found)
    if len(failed) > MAX_RERUNS:
        return _failed(found, f"; {len(failed)} test files failed, too many to run each alone")
    return _run_again(context, found, line, failed)
