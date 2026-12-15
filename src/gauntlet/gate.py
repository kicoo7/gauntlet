import json
import os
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
    harden,
    linters,
    locks,
    plan_checks,
    quality,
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
from gauntlet.quality import Session
from gauntlet.tiers import Tier

LINT = "lint"
_PLAN = (*plan_checks.NAMES, locks.NAME)
CHECKS = (
    "clean-tree",
    *anticheat.NAMES,
    *_PLAN,
    LINT,
    linters.NAME,
    *quality.NAMES,
    scenarios.NAME,
    *harden.NAMES,
)
ONLY = (*CHECKS, review_quotes.NAME)
_STOP_SCENARIOS = CHECKS[1 : CHECKS.index(scenarios.NAME)]
_BEFORE_SLOW = CHECKS[: CHECKS.index(harden.NAMES[0])]
_AGAIN = "gauntlet-next gate"


class Verdict(NamedTuple):
    ok: bool
    next_step: str


class _Run(NamedTuple):
    """What the checks of one gate run work with: the story, what the quality checks share,
    whether `--fast` leaves out the slow checks and the risk tier, None for a run of one
    check."""

    story: Story
    session: Session
    fast: bool = False
    tier: Tier | None = None


def _scenarios(story: Story, done: Sequence[Result]) -> Result:
    if any(result.status == "fail" and result.name in _STOP_SCENARIOS for result in done):
        return Result(scenarios.NAME, "skip", "earlier checks failed")
    return scenarios.check(story)


def _slow(name: str, run: _Run, done: Sequence[Result]) -> Result:
    failed = any(result.status == "fail" and result.name in _BEFORE_SLOW for result in done)
    reason = harden.skip_reason(run.fast, failed, run.tier)
    if reason:
        return Result(name, "skip", reason)
    return harden.check(name, run.session)


def _lint(name: str, run: _Run) -> Result:
    context = run.story.scope.context
    return gate_checks.command(context, name, context.settings.commands.lint)


_RUNNERS: tuple[tuple[tuple[str, ...], Callable[[str, _Run], Result]], ...] = (
    (("clean-tree",), lambda name, run: gate_checks.clean_tree(run.story.scope.context)),
    (anticheat.NAMES, lambda name, run: anticheat.check(name, run.story.scope)),
    (plan_checks.NAMES, lambda name, run: plan_checks.check(name, run.story)),
    ((locks.NAME,), lambda name, run: locks.check(run.story)),
    ((review_quotes.NAME,), lambda name, run: review_quotes.check(run.story.scope)),
    ((linters.NAME,), lambda name, run: linters.check(run.story.scope.context)),
    ((LINT,), _lint),
    (quality.NAMES, lambda name, run: quality.check(name, run.session)),
)


def _check(name: str, run: _Run, done: Sequence[Result]) -> Result:
    if name == scenarios.NAME:
        return _scenarios(run.story, done)
    if name in harden.NAMES:
        return _slow(name, run, done)
    runner = next(runner for names, runner in _RUNNERS if name in names)
    return runner(name, run)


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


def _entry(result: Result) -> dict[str, object]:
    entry: dict[str, object] = {
        "name": result.name,
        "status": result.status,
        "detail": result.detail,
    }
    if result.output is not None:
        entry["output"] = result.output
    return {**entry, **result.facts}


def _as_json(
    context: Context, measured: Baseline | None, tier: Tier | None, done: Sequence[Result]
) -> dict[str, object]:
    found: dict[str, object] = {
        "ok": all(result.status != "fail" for result in done),
        "base": context.base,
        "baseline": {"sha": measured.sha, "cached": measured.cached} if measured else None,
        "tier": {"level": tier.level, "files": list(tier.files)} if tier else None,
        "checks": [_entry(result) for result in done],
        "approvalsUsed": _approvals_used(done),
        "envScrubbed": len(gate_checks.scrubbed(os.environ, context.settings.env_keep)),
    }
    return {key: value for key, value in found.items() if value is not None}


_UNDO = "undo what the failing '{name}' check names"
_ASK = f"{_UNDO}, or stop and ask the user to approve it"
_FIXES = {
    **dict.fromkeys((*anticheat.NAMES, *_PLAN, quality.DEPS_AUDIT), _ASK),
    **dict.fromkeys(anticheat.NEVER_APPROVED, _UNDO),
    quality.COVERAGE: "write tests that run the lines the failing '{name}' check names",
    harden.MUTATION: (
        "write tests that fail on each mutant the failing '{name}' check names, or stop and ask "
        "the user to approve a mutant no test can tell from the code"
    ),
    harden.UNIT_REPEAT: (
        "make the tests the failing '{name}' check names give the same outcome on every run"
    ),
    quality.CRAP: (
        "simplify the functions the failing '{name}' check names, or write tests that run them"
    ),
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
_DETAIL_FIXES: tuple[tuple[str, Callable[[str], bool], str], ...] = (
    (
        "clean-tree",
        lambda detail: detail.startswith("local Gauntlet path is tracked by git:"),
        "remove the tracked local Gauntlet paths with git rm --cached and commit that",
    ),
    (
        harden.MUTATION,
        lambda detail: harden.MUTATION_IN_TREE in detail,
        "make the tests the failing '{name}' check could not use pass on their own in a "
        "throwaway tree of HEAD, as its detail says, or stop and ask the user to set that up",
    ),
)


def _fix(result: Result) -> str:
    for name, matches, fix in _DETAIL_FIXES:
        if result.name == name and matches(result.detail):
            return fix.format(name=name)
    return _FIXES.get(result.name, _PRODUCT).format(name=result.name)


def _again(only: str | None) -> str:
    return f"{_AGAIN} --only {only}" if only == review_quotes.NAME else _AGAIN


def _verdict(done: Sequence[Result], only: str | None) -> Verdict:
    failed = [result for result in done if result.status == "fail"]
    if failed:
        return Verdict(False, f"{_fix(failed[0])}, then run {_again(only)} again")
    if only == review_quotes.NAME:
        return Verdict(True, "work on the bugs of the review, each one quotes a changed line")
    if only:
        step = f"run {_AGAIN} without --only, the '{only}' check alone is not the whole gate"
        return Verdict(True, step)
    return Verdict(True, "the gate passed, continue to review")


class Options(NamedTuple):
    """How one gate run was asked for. `base_ref` moves the comparison to where HEAD left that
    ref, `only` names the one check to run, `fresh_baseline` measures the base commit again
    instead of reading its cached baseline, `part` names the part of the plan to check and
    `fast` leaves out the slow checks."""

    base_ref: str | None = None
    only: str | None = None
    as_json: bool = False
    fresh_baseline: bool = False
    part: int | None = None
    fast: bool = False


def _reads_baseline(name: str, settings: Config) -> bool:
    return name in anticheat.NEED_BASELINE or quality.needs_baseline(name, settings)


def _baseline(root: Path, settings: Config, base: str, options: Options) -> Baseline | None:
    # A run of one check that does not read the baseline does not pay for measuring it.
    if options.only and not _reads_baseline(options.only, settings):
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
    git_ops.sweep_stale_trees(root, settings.dep_dirs)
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
        run = _Run(story, Session(scope, measured), options.fast, tier)
        for name in [options.only] if options.only else CHECKS:
            done.append(_check(name, run, done))
            if not options.as_json:
                _show(done[-1])
    if options.as_json:
        print(json.dumps(_as_json(context, measured, tier, done)))
    else:
        _show_approvals(done)
    return _verdict(done, options.only)
