"""The gate's checks on the quality of the change itself: `types`, `deps`, `deps-audit`,
`test`, `coverage` and `crap`. Each lives in a module of its own. This one names them, gives
them what they share and runs the one that is asked for."""

from collections.abc import Callable
from dataclasses import dataclass
from functools import cached_property

from gauntlet import coverage_checks, dep_audit, dep_checks, test_runs, type_checks
from gauntlet.anticheat import Scope
from gauntlet.baseline import Baseline
from gauntlet.config import Config
from gauntlet.coverage_checks import NoReport
from gauntlet.coverage_reports import Coverage
from gauntlet.gate_checks import Result
from gauntlet.test_runs import Run

TYPES = type_checks.NAME
DEPS = dep_checks.NAME
DEPS_AUDIT = dep_audit.NAME
TEST = test_runs.NAME
COVERAGE = coverage_checks.COVERAGE
CRAP = coverage_checks.CRAP


@dataclass(frozen=True)
class Session:
    """What the quality checks of one gate run share. `baseline` is what the base commit
    measures, None when the run did not load it. The tests run once, when the first check
    asks for them, and the coverage report is read once."""

    scope: Scope
    baseline: Baseline | None = None

    @cached_property
    def run(self) -> Run | str:
        return test_runs.run(self.scope.context)

    @cached_property
    def lines(self) -> dict[str, list[tuple[int, int]]]:
        return coverage_checks.changed_lines(self.scope.context)

    @cached_property
    def report(self) -> Coverage | NoReport:
        return coverage_checks.read_report(self.scope.context, lambda: self.run)


def _types(session: Session) -> Result:
    if session.baseline is None:
        return type_checks.check(session.scope.context)
    return type_checks.check(session.scope.context, session.baseline.types)


def _deps(session: Session) -> Result:
    if session.baseline is None:
        return dep_checks.check(session.scope)
    return dep_checks.check(session.scope, session.baseline.imports)


def _coverage(session: Session) -> Result:
    return coverage_checks.coverage(session.scope.context, session.lines, lambda: session.report)


def _crap(session: Session) -> Result:
    return coverage_checks.crap_check(session.scope, session.lines, lambda: session.report)


_CHECKS: dict[str, Callable[[Session], Result]] = {
    TYPES: _types,
    DEPS: _deps,
    DEPS_AUDIT: lambda session: dep_audit.check(session.scope),
    TEST: lambda session: test_runs.check(session.scope.context, session.run),
    COVERAGE: _coverage,
    CRAP: _crap,
}
NAMES = tuple(_CHECKS)


def needs_baseline(name: str, settings: Config) -> bool:
    """Whether the check reads the baseline: `deps` its imports, and `types` its type errors
    when a type command is configured."""
    return name == DEPS or (name == TYPES and bool(settings.commands.types))


def check(name: str, session: Session) -> Result:
    """Run the quality check `name`, one of `NAMES`."""
    return _CHECKS[name](session)
