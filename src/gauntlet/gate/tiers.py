"""The risk tier of what a branch changes, which decides how much human review the change
needs. The tier is information for the people who review: it never fails the gate."""

from collections.abc import Sequence
from dataclasses import dataclass

from gauntlet.core import git_ops
from gauntlet.core.errors import UsageError
from gauntlet.gate.gate_checks import matches_any
from gauntlet.gate.static import rules
from gauntlet.gate.testing import anticheat
from gauntlet.gate.testing.anticheat import Scope

REVIEW = {
    0: "docs only, no review needed beyond a glance",
    1: "one owner reviews scenarios and proof",
    2: "two reviewers, and the user confirms before the push",
}
NAMED_FILES = 3


@dataclass(frozen=True)
class Tier:
    """`files` are the changed files that make the change risky, so it is empty below tier 2."""

    level: int
    files: tuple[str, ...] = ()


def _check_files(scope: Scope) -> list[str]:
    try:
        rule_dirs = rules.folders(scope.context.root)
    except UsageError:
        # The checks-unchanged check reports a rules configuration that cannot be read.
        rule_dirs = ("rules",)
    return [path for path, _ in anticheat.protected_changes(scope, rule_dirs)]


def _non_artifacts(paths: Sequence[str]) -> list[str]:
    return [path for path in paths if not git_ops.is_gauntlet_artifact(path)]


def classify(scope: Scope) -> Tier:
    """Tier 2 when a changed file matches `riskGlobs` or decides how the checks run, tier 0
    when every changed file matches `lowRiskGlobs` or is an exempt Gauntlet artifact, else
    tier 1. Changed means added, modified, deleted or renamed since the base commit,
    uncommitted and untracked work included."""
    settings = scope.context.settings
    all_touched = sorted(anticheat.states(scope))
    touched = _non_artifacts(all_touched)
    risky = {*filter(matches_any(settings.risk_globs), touched), *_check_files(scope)}
    if risky:
        return Tier(2, tuple(sorted(risky)))
    low = all(map(matches_any(settings.low_risk_globs), touched))
    return Tier(0 if all_touched and low else 1)


def line(tier: Tier) -> str:
    """The line the gate prints about the tier: the review it asks for, and for tier 2 the
    first files that make the change risky."""
    if tier.level < 2:
        return f"tier {tier.level}: {REVIEW[tier.level]}"
    more = len(tier.files) - NAMED_FILES
    named = ", ".join(tier.files[:NAMED_FILES]) + (f", and {more} more" if more > 0 else "")
    return f"tier 2: risky files changed ({named}): {REVIEW[2]}"
