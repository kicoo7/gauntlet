import json
import tempfile
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import NamedTuple

from gauntlet import (
    anticheat,
    approvals,
    baseline,
    gate_checks,
    git_ops,
    linters,
    locks,
    plan_checks,
    review_quotes,
    scenarios,
    tiers,
)
from gauntlet import plan as plan_file
from gauntlet.anticheat import Scope
from gauntlet.approvals import Approvals
from gauntlet.baseline import Baseline
from gauntlet.config import Config
from gauntlet.gate_checks import Context, Result
from gauntlet.plan import Absent, Plan
from gauntlet.plan_checks import Story
from gauntlet.tiers import Tier

_COMMANDS = ("lint", "types", "test")
_PLAN = (*plan_checks.NAMES, locks.NAME)
CHECKS = (
    "clean-tree",
    *anticheat.NAMES,
    *_PLAN,
    "lint",
    linters.NAME,
    "types",
    "test",
    scenarios.NAME,
)
ONLY = (*CHECKS, review_quotes.NAME)
_STOP_SCENARIOS = CHECKS[1:-1]
_AGAIN = "gauntlet-next gate"


class Verdict(NamedTuple):
    ok: bool
    next_step: str


def _scenarios(story: Story, done: Sequence[Result]) -> Result:
    if any(result.status == "fail" and result.name in _STOP_SCENARIOS for result in done):
        return Result(scenarios.NAME, "skip", "earlier checks failed")
    return scenarios.check(story.scope.context, story.plan, story.part)


def _command(name: str, story: Story) -> Result:
    context = story.scope.context
    commands = context.settings.commands
    lines = {"lint": commands.lint, "types": commands.types, "test": commands.test}
    return gate_checks.command(context, name, lines[name])


_RUNNERS: tuple[tuple[tuple[str, ...], Callable[[str, Story], Result]], ...] = (
    (("clean-tree",), lambda name, story: gate_checks.clean_tree(story.scope.context)),
    (anticheat.NAMES, lambda name, story: anticheat.check(name, story.scope)),
    (plan_checks.NAMES, plan_checks.check),
    ((locks.NAME,), lambda name, story: locks.check(story)),
    ((review_quotes.NAME,), lambda name, story: review_quotes.check(story.scope)),
    ((linters.NAME,), lambda name, story: linters.check(story.scope.context)),
    (_COMMANDS, _command),
)


def _check(name: str, story: Story, done: Sequence[Result]) -> Result:
    if name == scenarios.NAME:
        return _scenarios(story, done)
    run = next(run for names, run in _RUNNERS if name in names)
    return run(name, story)


def _show(result: Result) -> None:
    print(f"{result.status.upper()} {result.name}: {result.detail}", flush=True)
    if result.output:
        print(result.output, flush=True)


def _approvals_used(done: Sequence[Result]) -> list[str]:
    return list(dict.fromkeys(used for result in done for used in result.approvals))


def _show_approvals(done: Sequence[Result]) -> None:
    used = _approvals_used(done)
    if used:
        print("\n".join(["Approvals used:", *(f"  {approval}" for approval in used)]), flush=True)


def _measured(found: Baseline) -> str:
    how = "cached" if found.cached else f"measured in {found.seconds:.1f}s"
    return f"baseline {found.sha[:12]}: {how}"


def _as_json(
    base: str, measured: Baseline | None, tier: Tier | None, done: Sequence[Result]
) -> dict[str, object]:
    checks: list[dict[str, str]] = []
    for result in done:
        entry = {"name": result.name, "status": result.status, "detail": result.detail}
        if result.output is not None:
            entry["output"] = result.output
        checks.append(entry)
    found: dict[str, object] = {
        "ok": all(result.status != "fail" for result in done),
        "base": base,
        "baseline": {"sha": measured.sha, "cached": measured.cached} if measured else None,
        "tier": {"level": tier.level, "files": list(tier.files)} if tier else None,
        "checks": checks,
        "approvalsUsed": _approvals_used(done),
    }
    return {key: value for key, value in found.items() if value is not None}


_UNDO = "undo what the failing '{name}' check names"
_ASK = f"{_UNDO}, or stop and ask the user to approve it"
_FIXES = {
    **dict.fromkeys((*anticheat.NAMES, *_PLAN), _ASK),
    **dict.fromkeys(anticheat.NEVER_APPROVED, _UNDO),
    plan_checks.PLAN: (
        f"correct {plan_file.PLAN_FILE} as the failing '{{name}}' check says and ask the user to "
        "confirm the plan"
    ),
    review_quotes.NAME: (
        "drop each bug the failing '{name}' check names, or have its reviewer quote the line as "
        "the branch wrote it"
    ),
}
_PRODUCT = "fix the cause of the failing '{name}' check in product code"


def _again(only: str | None) -> str:
    return f"{_AGAIN} --only {only}" if only == review_quotes.NAME else _AGAIN


def _verdict(done: Sequence[Result], only: str | None) -> Verdict:
    failed = [result.name for result in done if result.status == "fail"]
    if failed:
        fix = _FIXES.get(failed[0], _PRODUCT).format(name=failed[0])
        return Verdict(False, f"{fix}, then run {_again(only)} again")
    if only == review_quotes.NAME:
        return Verdict(True, "work on the bugs of the review, each one quotes a changed line")
    if only:
        step = f"run {_AGAIN} without --only, the '{only}' check alone is not the whole gate"
        return Verdict(True, step)
    return Verdict(True, "the gate passed, continue to review")


class Options(NamedTuple):
    """How one gate run was asked for. `base_ref` moves the comparison to where HEAD left that
    ref, `only` names the one check to run, `fresh_baseline` measures the base commit again
    instead of reading its cached baseline and `part` names the part of the plan to check."""

    base_ref: str | None = None
    only: str | None = None
    as_json: bool = False
    fresh_baseline: bool = False
    part: int | None = None


def _baseline(root: Path, settings: Config, base: str, options: Options) -> Baseline | None:
    # A run of one check that does not read the baseline does not pay for measuring it.
    if options.only and options.only not in anticheat.NEED_BASELINE:
        return None
    found = baseline.load(root, settings, base, options.fresh_baseline)
    if not options.as_json:
        print(_measured(found), flush=True)
    return found


def _scope(context: Context, approved: Approvals, measured: Baseline | None) -> Scope:
    if measured is None:
        return Scope(context, approved.items, approved.local_files)
    return Scope(context, approved.items, approved.local_files, measured.tests)


def _planned(root: Path, branch: str | None, part: int | None) -> Plan | Absent:
    """The plan of the branch, with the part the run names checked to be one of its parts."""
    plan = plan_file.read(root, branch)
    if isinstance(plan, Plan):
        plan_file.select_part(plan, part)
    return plan


def _tier(scope: Scope, options: Options) -> Tier | None:
    # A run of one check says nothing about the change as a whole.
    if options.only:
        return None
    tier = tiers.classify(scope)
    if not options.as_json:
        print(tiers.line(tier), flush=True)
    return tier


def run(root: Path, settings: Config, options: Options) -> Verdict:
    """Load the plan and the approvals of the branch and the baseline of the base commit, run
    the checks in order, print one line for the baseline, one for the risk tier, one per check
    and the approvals that were used (or one JSON object) on stdout and say whether any
    failed."""
    git_ops.exclude_local_paths(root)
    base = git_ops.base_commit(root, settings.default_branch, options.base_ref)
    branch = git_ops.current_branch(root)
    approved = approvals.load(root, branch)
    plan = _planned(root, branch, options.part)
    measured = _baseline(root, settings, base, options)
    done: list[Result] = []
    with tempfile.TemporaryDirectory(prefix="gauntlet-gate-") as scratch:
        context = gate_checks.context(root, settings, base, Path(scratch).resolve())
        scope = _scope(context, approved, measured)
        story = Story(scope, plan, branch, options.part, approved.plan_hash)
        tier = _tier(scope, options)
        for name in [options.only] if options.only else CHECKS:
            done.append(_check(name, story, done))
            if not options.as_json:
                _show(done[-1])
    if options.as_json:
        print(json.dumps(_as_json(base, measured, tier, done)))
    else:
        _show_approvals(done)
    return _verdict(done, options.only)
