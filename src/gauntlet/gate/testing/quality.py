"""The gate's checks on the quality of the change itself: `types`, `deps`, `deps-audit`,
`test`, `coverage` and `crap`. Each lives in a module of its own. This one names them, gives
them what they share and runs the one that is asked for."""

import threading
from collections.abc import Callable
from dataclasses import dataclass
from functools import cached_property
from typing import cast

from gauntlet.core.config import Config
from gauntlet.gate import related
from gauntlet.gate.baseline import Baseline
from gauntlet.gate.gate_checks import Result
from gauntlet.gate.static import dep_audit, dep_checks, type_checks
from gauntlet.gate.testing import coverage_checks, suite_runs
from gauntlet.gate.testing.anticheat import Scope
from gauntlet.gate.testing.coverage_checks import NoReport
from gauntlet.gate.testing.coverage_reports import Coverage
from gauntlet.gate.testing.suite_runs import Run

TYPES = type_checks.NAME
DEPS = dep_checks.NAME
DEPS_AUDIT = dep_audit.NAME
TEST = suite_runs.NAME
COVERAGE = coverage_checks.COVERAGE
CRAP = coverage_checks.CRAP


@dataclass(frozen=True)
class Session:
    """What the quality checks of one gate run share. `baseline` is what the base commit
    measures, None when the run did not load it. The tests run once, when the first check
    asks for them, and the coverage report is read once."""

    scope: Scope
    baseline: Baseline | None = None

    def __post_init__(self) -> None:
        self.__dict__["_lock"] = threading.RLock()

    def _cached[T](self, key: str, build: Callable[[], T]) -> T:
        with cast(threading.RLock, self.__dict__["_lock"]):
            if key not in self.__dict__:
                self.__dict__[key] = build()
            return cast(T, self.__dict__[key])

    @cached_property
    def run(self) -> Run | str:
        return suite_runs.run(self.scope.context)

    @property
    def source_files(self) -> tuple[str, ...]:
        return self._cached("_sources", lambda: tuple(dep_checks.source_files(self.scope.context)))

    @property
    def import_scan(self) -> dep_checks.ImportScan:
        root = self.scope.context.root
        return self._cached("_scan", lambda: dep_checks.scan_imports(root, self.source_files))

    @property
    def importers(self) -> related.Graph:
        with cast(threading.RLock, self.__dict__["_lock"]):
            if "_importers" not in self.__dict__:
                found: dict[str, set[str]] = {}
                for e in self.import_scan.edges:
                    if not e.type_only and e.source != e.target:
                        found.setdefault(e.target, set()).add(e.source)
                self.__dict__["_importers"] = {k: frozenset(v) for k, v in found.items()}
            return cast(related.Graph, self.__dict__["_importers"])

    @property
    def lines(self) -> dict[str, list[tuple[int, int]]]:
        c = self.scope.context
        return self._cached(
            "lines", lambda: coverage_checks.changed_lines(c, self.source_files, self.import_scan)
        )

    @cached_property
    def report(self) -> Coverage | NoReport:
        return coverage_checks.read_report(self.scope.context, lambda: self.run)


def _types(session: Session) -> Result:
    if session.baseline is None:
        return type_checks.check(session.scope.context)
    return type_checks.check(session.scope.context, session.baseline.types)


def _deps(session: Session) -> Result:
    base = dep_checks.NOT_LOADED if session.baseline is None else session.baseline.imports
    return dep_checks.check(session.scope, base, session.import_scan)


def _coverage(session: Session) -> Result:
    return coverage_checks.coverage(session.scope.context, session.lines, lambda: session.report)


def _crap(session: Session) -> Result:
    return coverage_checks.crap_check(session.scope, session.lines, lambda: session.report)


_CHECKS: dict[str, Callable[[Session], Result]] = {
    TYPES: _types,
    DEPS: _deps,
    DEPS_AUDIT: lambda session: dep_audit.check(session.scope),
    TEST: lambda session: suite_runs.check(session.scope.context, session.run),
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
