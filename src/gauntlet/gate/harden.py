"""The gate's slow checks, which run after all the others: `mutation`, `unit-repeat` and
`bench`. They take minutes where the others take seconds, so they run only when everything
before them passed, and never with `--fast` or on a change of tier 0."""

from collections.abc import Callable

from gauntlet.gate import bench
from gauntlet.gate.gate_checks import Result
from gauntlet.gate.testing import mutation_check, unit_repeat
from gauntlet.gate.testing.quality import Session
from gauntlet.gate.tiers import Tier

MUTATION = mutation_check.NAME
UNIT_REPEAT = unit_repeat.NAME
BENCH = bench.NAME
MUTATION_IN_TREE = mutation_check.IN_TREE

_CHECKS: dict[str, Callable[[Session], Result]] = {
    MUTATION: lambda s: mutation_check.check(s.scope, s.lines, s.source_files, s.importers),
    UNIT_REPEAT: lambda s: unit_repeat.check(s.scope.context, s.source_files, s.importers),
    BENCH: lambda session: bench.check(session.scope.context),
}
NAMES = tuple(_CHECKS)


def skip_reason(fast: bool, failed: bool, tier: Tier | None) -> str | None:
    """Why the slow checks do not run: `--fast`, a check before them that failed, or a change
    of tier 0. None when they run."""
    if fast:
        return "skipped by --fast"
    if failed:
        return "earlier checks failed"
    if tier is not None and tier.level == 0:
        return "tier 0: docs only"
    return None


def check(name: str, session: Session) -> Result:
    """Run the slow check `name`, one of `NAMES`."""
    return _CHECKS[name](session)
