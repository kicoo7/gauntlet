import contextvars
import json
import os
import sys
import tempfile
import time
from collections.abc import Callable, Sequence
from concurrent.futures import FIRST_EXCEPTION, Future, ThreadPoolExecutor, wait
from dataclasses import astuple
from pathlib import Path
from typing import NamedTuple

from gauntlet.agents.shared import contracts
from gauntlet.core import approvals, brand, caps, git_ops, live_card, workers
from gauntlet.core.approvals import Approvals, Given
from gauntlet.core.caps import GateCaps
from gauntlet.core.config import Config
from gauntlet.core.errors import UsageError
from gauntlet.gate import baseline, gate_checks, harden, sabotage, tiers
from gauntlet.gate.baseline import Baseline
from gauntlet.gate.gate_checks import Context, Result
from gauntlet.gate.protocol import locks, memory_check, plan_checks, review_quotes
from gauntlet.gate.protocol import plan as plan_file
from gauntlet.gate.protocol.plan import Absent, Plan
from gauntlet.gate.protocol.plan_checks import Story
from gauntlet.gate.static import conventions, linters
from gauntlet.gate.testing import anticheat, quality, scenarios
from gauntlet.gate.testing.anticheat import Scope
from gauntlet.gate.testing.quality import Session
from gauntlet.gate.tiers import Tier
from gauntlet.memory import gate_runs

LINT = "lint"
_PLAN = (*plan_checks.NAMES, locks.NAME)
CHECKS = (
    "clean-tree",
    *anticheat.NAMES,
    *_PLAN,
    memory_check.NAME,
    contracts.ROLE_RECEIPTS,
    *conventions.NAMES,
    LINT,
    linters.NAME,
    *quality.NAMES,
    scenarios.NAME,
    *harden.NAMES,
)
ONLY = (*CHECKS, review_quotes.NAME, contracts.REVIEW_RECEIPT)
CI_LOCAL_ONLY = (
    plan_checks.PLAN_UNCHANGED,
    locks.NAME,
    contracts.ROLE_RECEIPTS,
    conventions.BRANCH_NAME,
    conventions.PR_TEMPLATE,
)
CI_WAIVABLE = frozenset(
    {
        anticheat.CHECKS_UNCHANGED,
        memory_check.NAME,
        plan_checks.PLAN_DRIFT,
        plan_checks.PART_SIZE,
        quality.DEPS_AUDIT,
        harden.MUTATION,
        anticheat.TEST_COUNT,
        anticheat.ASSERTIONS_KEPT,
        anticheat.TEST_ISOLATION,
        "scenarios-lock",
    }
)
_CI_SKIP_REASON = "ci mode (local-only check)"
# A broken convention or role check says nothing about whether the code works, so it skips nothing.
_NON_BLOCKING = (*conventions.NAMES, contracts.ROLE_RECEIPTS)
_STOP_SCENARIOS = tuple(
    name for name in CHECKS[1 : CHECKS.index(scenarios.NAME)] if name not in _NON_BLOCKING
)
_BEFORE_SLOW = tuple(
    name for name in CHECKS[: CHECKS.index(harden.NAMES[0])] if name not in _NON_BLOCKING
)
_AGAIN = "gauntlet-next gate"
# The read-only checks before `test`, run together as one batch. The project's own commands
# keep their order in one lane, and Gauntlet's `rules` and `deps` run in lanes of their own.
_READ_ONLY = (LINT, linters.NAME, quality.TYPES, quality.DEPS, quality.DEPS_AUDIT)
_LANES = ((LINT, quality.TYPES, quality.DEPS_AUDIT), (linters.NAME,), (quality.DEPS,))
_GRACE = 2.0
_MUTATED = "the pre-test checks changed the working tree:"


class Verdict(NamedTuple):
    """Whether no check failed, what the agent does next, and whether it must stop and ask the
    user because the Coder spent more than its caps."""

    ok: bool
    next_step: str
    stop: bool = False


class _Run(NamedTuple):
    """What the checks of one gate run work with: the story, what the quality checks share,
    whether `--fast` leaves out the slow checks and the risk tier, None for a run of one
    check."""

    story: Story
    session: Session
    fast: bool = False
    tier: Tier | None = None
    ci: bool = False
    waived: frozenset[str] = frozenset()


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


def _memory(name: str, run: _Run) -> Result:
    plan = run.story.plan
    part = plan_file.select_part(plan, run.story.part) if isinstance(plan, Plan) else 1
    valid = plan_file.part_numbers(plan) if isinstance(plan, Plan) else (part,)
    return memory_check.check(
        run.story.scope,
        run.story.branch,
        part,
        valid,
        waive_edits=memory_check.NAME in run.story.waived,
    )


def _role_receipts(name: str, run: _Run) -> Result:
    ctx = run.story.scope.context
    return contracts.role_receipts(
        contracts.evidence(ctx.root, run.story.part, ctx.base), run.story.scope
    )


def _review_receipt(name: str, run: _Run) -> Result:
    ctx, part = run.story.scope.context, run.story.part
    if part is None and (head := git_ops.try_git("rev-parse", "HEAD", cwd=ctx.root)):
        part = contracts.pushed_part(ctx.root, head.strip())
    return contracts.review_receipt(
        contracts.evidence(ctx.root, part, contracts.default_base(ctx.root) or "")
    )


_RUNNERS: tuple[tuple[tuple[str, ...], Callable[[str, _Run], Result]], ...] = (
    (("clean-tree",), lambda name, run: gate_checks.clean_tree(run.story.scope.context)),
    (anticheat.NAMES, lambda name, run: anticheat.check(name, run.story.scope)),
    (plan_checks.NAMES, lambda name, run: plan_checks.check(name, run.story)),
    ((locks.NAME,), lambda name, run: locks.check(run.story)),
    ((memory_check.NAME,), _memory),
    ((contracts.ROLE_RECEIPTS,), _role_receipts),
    ((contracts.REVIEW_RECEIPT,), _review_receipt),
    ((review_quotes.NAME,), lambda name, run: review_quotes.check(run.story.scope)),
    ((linters.NAME,), lambda name, run: linters.check(run.story.scope.context)),
    ((LINT,), _lint),
    (quality.NAMES, lambda name, run: quality.check(name, run.session)),
    (conventions.NAMES, lambda name, run: conventions.check(name, run.story.scope)),
)


def _dispatch(name: str, run: _Run, done: Sequence[Result]) -> Result:
    if name == scenarios.NAME:
        return _scenarios(run.story, done)
    if name in harden.NAMES:
        return _slow(name, run, done)
    return next(r for names, r in _RUNNERS if name in names)(name, run)


def _waive(r: Result, waived: frozenset[str]) -> Result:
    if r.status == "fail" and r.name in waived and r.name != memory_check.NAME:
        return Result(r.name, "pass", f"{r.detail} (waived in CI)", r.output, r.approvals, r.facts)
    return r


def _check(name: str, run: _Run, done: Sequence[Result]) -> Result:
    if run.ci and name in CI_LOCAL_ONLY:
        return Result(name, "skip", _CI_SKIP_REASON)
    return _waive(_dispatch(name, run, done), run.waived)


_STATUS_COLOURS = {"pass": brand.GREEN, "fail": brand.RED, "skip": brand.DIM_YELLOW}


def _show(result: Result, on: bool) -> None:
    """Print the check's line; `on` colours its status word."""
    word = brand.paint(result.status.upper(), _STATUS_COLOURS[result.status], on)
    with live_card.paused():
        print(f"{word} {result.name}: {result.detail}", flush=True)
        if result.output:
            print(result.output, flush=True)


def _approvals_used(
    done: Sequence[Result], approved: Approvals, extensions: Sequence[Given]
) -> list[Given]:
    """Each approval a check used, with the commit it was given at, then the extensions of the
    caps in force for the part."""
    ids = dict.fromkeys(used for result in done for used in result.approvals)
    found = [approved.latest(item) or Given(item, "") for item in ids]
    return found + list(extensions)


def _show_approvals(used: Sequence[Given]) -> None:
    if used:
        lines = [caps.approval_line(given) for given in used]
        live_card.emit("\n".join(["Approvals used:", *lines]))


def _used_entry(given: Given) -> dict[str, str]:
    entry = {"id": given.id, "commit": given.commit}
    return {**entry, "correction": given.correction} if given.correction else entry


def _unmeasured_parts(found: Baseline) -> dict[str, str]:
    """{part: why} for each part of the baseline that could not be measured. Types left
    unmeasured because no type command is configured are no failure and are left out."""
    parts = {
        "tests": found.tests.unmeasured,
        "imports": found.imports.unmeasured,
        "types": found.types.unmeasured,
    }
    return {
        name: why
        for name, why in parts.items()
        if why is not None and why != baseline.NO_TYPES_COMMAND
    }


def _measured(found: Baseline) -> str:
    how = "cached" if found.cached else f"measured in {found.seconds:.1f}s"
    missing = _unmeasured_parts(found)
    shown = f" (unmeasured: {', '.join(missing)})" if missing else ""
    return f"baseline {found.sha[:12]}: {how}{shown}"


def _baseline_json(measured: Baseline | None) -> dict[str, object] | None:
    if measured is None:
        return None
    found: dict[str, object] = {"sha": measured.sha, "cached": measured.cached}
    missing = _unmeasured_parts(measured)
    return {**found, "unmeasured": missing} if missing else found


def _entry(result: Result) -> dict[str, object]:
    entry: dict[str, object] = {
        "name": result.name,
        "status": result.status,
        "detail": result.detail,
    }
    if result.output is not None:
        entry["output"] = result.output
    return {**entry, **result.facts}


class _Shown(NamedTuple):
    """What a gate run prints besides its checks."""

    measured: Baseline | None
    tier: Tier | None
    used: Sequence[Given]
    limits: GateCaps
    stop: Sequence[str]
    reached: str | None = None
    proof: sabotage.Proof | None = None


def _as_json(context: Context, shown: _Shown, done: Sequence[Result]) -> dict[str, object]:
    measured, tier, proof = shown.measured, shown.tier, shown.proof
    found: dict[str, object] = {
        "ok": all(result.status != "fail" for result in done),
        "base": context.base,
        "baseline": _baseline_json(measured),
        "sabotage": (
            {
                "cached": proof.cached,
                "proved": list(proof.proved),
                "unproved": dict(sorted(proof.unproved.items())),
                "notCovered": list(proof.not_covered),
            }
            if proof is not None
            else None
        ),
        "tier": {"level": tier.level, "files": list(tier.files)} if tier else None,
        "checks": [_entry(result) for result in done],
        "approvalsUsed": [_used_entry(given) for given in shown.used],
        "caps": shown.limits.source,
        "envScrubbed": len(gate_checks.scrubbed(os.environ, context.settings.env_keep)),
        "notes": [note for note in (shown.limits.notice, shown.reached) if note] or None,
        "stop": list(shown.stop) or None,
    }
    return {key: value for key, value in found.items() if value is not None}


_UNDO = "undo what the failing '{name}' check names"
_ASK = f"{_UNDO}, or stop and ask the user to approve it"
_FIXES = {
    "clean-tree": "commit, stash, or remove the files the failing '{name}' check names",
    **dict.fromkeys((*anticheat.NAMES, *_PLAN, memory_check.NAME, quality.DEPS_AUDIT), _ASK),
    conventions.BRANCH_NAME: (
        "stop and ask the user to approve the branch name the failing '{name}' check names, or "
        "to have it renamed, which needs the plan approved again"
    ),
    conventions.COMMIT_FORMAT: (
        "reword the commit subjects the failing '{name}' check names to the form it expects"
    ),
    conventions.PR_TEMPLATE: (
        f"add the headings the failing '{{name}}' check names to {conventions.PR_BODY}"
    ),
    scenarios.NAME: (
        "fix the cause of the failing '{name}' check in product code, or, when a locked "
        "scenario test is wrong itself, stop and ask the user to approve its unlock-test id"
    ),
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
    contracts.ROLE_RECEIPTS: (
        "run the missing role as its own gauntlet subagent, as the failing 'role-receipts' check "
        "names, or stop and ask the user to approve an unattributed commit in their own terminal"
    ),
    contracts.REVIEW_RECEIPT: (
        "start a fresh gauntlet-code-reviewer on HEAD after a full gate passed"
    ),
}
_PRODUCT = "fix the cause of the failing '{name}' check in product code"
_PLAN_BLOCKER_FIX = (
    "stop and ask the user: a reviewer found that the plan cannot be followed; send its receipt "
    "to a fresh Planner, have the Plan Reviewer review it and the user approve it"
)
_DETAIL_FIXES: tuple[tuple[str, Callable[[str], bool], str], ...] = (
    (
        plan_checks.PLAN_UNCHANGED,
        lambda detail: detail == plan_checks.PLAN_NOT_APPROVED,
        "stop and ask the user to run gauntlet-next approve plan",
    ),
    (
        LINT,
        lambda detail: detail.startswith(_MUTATED),
        "make the configured pre-test commands leave the working tree unchanged (drop --fix and "
        "the like) and restore the files the failing '{name}' check names",
    ),
    (
        "clean-tree",
        lambda detail: detail.startswith("local Gauntlet path is tracked by git:"),
        "remove the tracked local Gauntlet paths with git rm --cached and commit that",
    ),
    (
        "clean-tree",
        lambda detail: detail.startswith(gate_checks.OPEN_SPIKE_PREFIX),
        "finish or abort the open discovery spike named by the failing '{name}' check "
        "(run gauntlet-next spike finish <slug> --summary <findings> or --abort)",
    ),
    (
        linters.NAME,
        lambda detail: linters.MISSING_NOTE in detail,
        "install the missing configured linter the failing '{name}' check names",
    ),
    (
        harden.MUTATION,
        lambda detail: harden.MUTATION_IN_TREE in detail,
        "make the tests the failing '{name}' check could not use pass on their own in a "
        "throwaway tree of HEAD, as its detail says, or stop and ask the user to set that up",
    ),
    (
        contracts.ROLE_RECEIPTS,
        lambda detail: contracts.PLAN_BLOCKER_MSG in detail,
        _PLAN_BLOCKER_FIX,
    ),
    (
        contracts.REVIEW_RECEIPT,
        lambda detail: contracts.PLAN_BLOCKER_MSG in detail,
        _PLAN_BLOCKER_FIX,
    ),
    (
        contracts.ROLE_RECEIPTS,
        lambda detail: contracts.AGENT_NOTE in detail,
        "record the missing role receipt as the failing 'role-receipts' check names "
        "(on Claude Code, run gauntlet-next install-agents)",
    ),
    (
        contracts.REVIEW_RECEIPT,
        lambda detail: contracts.AGENT_NOTE in detail,
        "record a code-reviewer approved receipt on HEAD after a full gate passed "
        "(on Claude Code, run gauntlet-next install-agents)",
    ),
)
_ONLY_PASS = {
    review_quotes.NAME: "work on the bugs of the review, each one quotes a changed line",
    contracts.REVIEW_RECEIPT: (
        "run gauntlet-next retro --part <n>, then push the branch and open the draft pull request"
    ),
}


def _fix(result: Result) -> str:
    for name, matches, fix in _DETAIL_FIXES:
        if result.name == name and matches(result.detail):
            return fix.format(name=name)
    return _FIXES.get(result.name, _PRODUCT).format(name=result.name)


def _again(only: str | None) -> str:
    if only in (review_quotes.NAME, contracts.REVIEW_RECEIPT):
        return f"{_AGAIN} --only {only}"
    return _AGAIN


_UNCONFIGURED_NEXT = (
    "no command is configured in .gauntlet.json; configure commands before continuing to review"
)


def _has_configured_command(settings: Config) -> bool:
    """Whether .gauntlet.json configures any command, linter, or benchmark for the gate."""
    return any((*astuple(settings.commands), settings.linters, settings.bench))


def _pass_step(only: str | None, configured: bool) -> str:
    if only:
        fallback = f"run {_AGAIN} without --only, the '{only}' check alone is not the whole gate"
        return _ONLY_PASS.get(only, fallback)
    return "the gate passed, continue to review" if configured else _UNCONFIGURED_NEXT


def _verdict(
    done: Sequence[Result],
    only: str | None,
    stop: Sequence[str],
    part: int,
    configured: bool = True,
) -> Verdict:
    if stop:
        return Verdict(False, caps.stop_step(part), stop=True)
    if failed := [r for r in done if r.status == "fail"]:
        return Verdict(False, f"{_fix(failed[0])}, then run {_again(only)} again")
    return Verdict(True, _pass_step(only, configured))


class Options(NamedTuple):
    """How one gate run was asked for. `base_ref` moves the comparison to where HEAD left that
    ref, `only` names the one check to run, `fresh_baseline` measures the base commit again
    instead of reading its cached baseline, `part` names the part of the plan to check,
    `fast` leaves out the slow checks and `ci` runs read-only without recording runs."""

    base_ref: str | None = None
    only: str | None = None
    as_json: bool = False
    fresh_baseline: bool = False
    part: int | None = None
    fast: bool = False
    ci: bool = False
    waived: frozenset[str] = frozenset()


def _reads_baseline(name: str, settings: Config) -> bool:
    return name in anticheat.NEED_BASELINE or quality.needs_baseline(name, settings)


def _touched(root: Path, base: str) -> tuple[str, ...]:
    """Every path the branch touched since `base`: changed, deleted and renamed away."""
    present, deleted = git_ops.changed_files(root, base)
    return tuple(sorted({*present, *deleted, *git_ops.renamed(root, base)}))


def _baseline(root: Path, settings: Config, base: str, options: Options) -> Baseline | None:
    # A run of one check that does not read the baseline does not pay for measuring it.
    if options.only and not _reads_baseline(options.only, settings):
        return None
    live_card.update("Measuring baseline")
    args = (root, settings, base, options.fresh_baseline, _touched(root, base))
    found = baseline.load(*args, save=False) if options.ci else baseline.load(*args)
    if not options.as_json:
        live_card.emit(_measured(found))
    return found


def _scope(context: Context, approved: Approvals, measured: Baseline | None) -> Scope:
    given = {given.id: given.commit for given in approved.given}
    if measured is None:
        return Scope(context, approved.items, approved.local_files, given=given)
    return Scope(context, approved.items, approved.local_files, measured.tests, given)


def _ci_branch(root: Path, ci: bool) -> str | None:
    br = git_ops.current_branch(root)
    return os.environ.get("GITHUB_HEAD_REF", "").strip() or None if br is None and ci else br


def _ci_part(root: Path, cfg: Config, base: str, plan: Plan) -> int:
    new = locks.new_scenario_ids(root, cfg, base, plan)
    hit = [n for n in plan_file.part_numbers(plan) if new & set(plan_file.scenario_ids_of(plan, n))]
    if len(hit) == 1:
        return hit[0]
    hint = "pass --part <n> (or add the gauntlet:part-<n> label on the PR)"
    if not hit:
        raise UsageError(f"could not determine plan part in --ci mode: {plan_file.PLAN_FILE}", hint)
    raise UsageError(f"ambiguous plan part in --ci mode: parts {', '.join(map(str, hit))}", hint)


def _planned(
    root: Path, cfg: Config, base: str, br: str | None, opt: Options
) -> tuple[Plan | Absent, int]:
    plan = plan_file.read(root, br)
    if not isinstance(plan, Plan):
        return plan, 1
    if opt.ci and opt.part is None and len(plan_file.part_numbers(plan)) > 1:
        return plan, _ci_part(root, cfg, base, plan)
    return plan, plan_file.select_part(plan, opt.part)


def _tier(scope: Scope, options: Options) -> Tier | None:
    # A run of one check says nothing about the change as a whole.
    if options.only:
        return None
    tier = tiers.classify(scope)
    if not options.as_json:
        live_card.emit(tiers.line(tier))
    return tier


def _limits(root: Path, branch: str | None, options: Options) -> GateCaps:
    found = (
        caps.for_gate(root, branch, options.part, read_only=True)
        if options.ci
        else caps.for_gate(root, branch, options.part)
    )
    # Like the risk tier, where the caps came from is said for the change as a whole only.
    if not (options.as_json or options.only):
        live_card.emit(found.source)
    if found.notice and not options.as_json:
        live_card.emit(f"note: {found.notice}")
    return found


def _shown(
    done: Sequence[Result],
    measured: Baseline | None,
    tier: Tier | None,
    used: Sequence[Given],
    limits: GateCaps,
    proof: sabotage.Proof | None = None,
) -> _Shown:
    """What the run prints after its checks. The Coder's caps stop only a run where a check
    failed: a passing gate ends the loop of returns that the caps are there to stop."""
    if any(result.status == "fail" for result in done):
        return _Shown(measured, tier, used, limits, limits.over, proof=proof)
    reached = f"{'; '.join(limits.over)}, but every check passed" if limits.over else None
    return _Shown(measured, tier, used, limits, (), reached, proof)


def _show_end(shown: _Shown) -> None:
    _show_approvals(shown.used)
    if shown.reached:
        live_card.emit(f"note: {shown.reached}")
    if shown.stop:
        live_card.emit(f"STOP: {'; '.join(shown.stop)}")


def _ensure_sabotage(root: Path, settings: Config, options: Options) -> sabotage.Proof | None:
    if options.only:
        return None
    live_card.update("Running sabotage proofs")
    proof = (
        sabotage.prove(root, settings, include_slow=False, save=False)
        if options.ci
        else sabotage.prove(root, settings, include_slow=False)
    )
    if not options.as_json:
        live_card.emit(sabotage.summary_line(proof))
    return proof


type _Timed = tuple[Result, float]


def _lane(names: Sequence[str], run: _Run, groups: gate_checks.Groups) -> dict[str, _Timed]:
    """Run the checks one after the other, stopping before the next once `groups` is stopped,
    with the shell runs tracked in `groups`."""
    found: dict[str, _Timed] = {}
    with gate_checks.with_groups(groups):
        for name in names:
            with groups.held() as going:
                if not going:
                    break
            t0 = time.monotonic()
            found[name] = (_check(name, run, ()), time.monotonic() - t0)
    return found


def _lanes(run: _Run) -> dict[str, _Timed]:
    """Each read-only check's result and seconds: the lanes in a worker each, or with 1 CPU
    all five in one. An interruption stops every shell run of the lanes and waits up to
    `_GRACE` seconds for the lanes to end before it goes on."""
    cpus = workers.usable_cpus()
    lanes = _LANES if cpus >= 2 else (_READ_ONLY,)
    groups = gate_checks.Groups()
    pool = ThreadPoolExecutor(max_workers=min(len(lanes), cpus))
    jobs: list[Future[dict[str, _Timed]]] = []
    try:
        for lane in lanes:
            jobs.append(pool.submit(contextvars.copy_context().run, _lane, lane, run, groups))
        return _results(jobs)
    except BaseException:
        groups.stop(_GRACE)
        raise
    finally:
        pool.shutdown(wait=False, cancel_futures=True)
        wait(jobs, timeout=_GRACE)


def _results(jobs: Sequence[Future[dict[str, _Timed]]]) -> dict[str, _Timed]:
    """What every lane found, raising at once what the first lane to fail raised."""
    ended, _ = wait(jobs, return_when=FIRST_EXCEPTION)
    for job in ended:
        job.result()
    return {name: timed for job in jobs for name, timed in job.result().items()}


type _State = dict[str, tuple[str, tuple[int, int] | None]]


def _stat(path: Path) -> tuple[int, int] | None:
    try:
        found = path.lstat()
    except OSError:
        return None
    return found.st_size, found.st_mtime_ns


def _tree_state(root: Path) -> _State:
    """{path: (its git status record, its size and mtime)} for every path git status names."""
    state: _State = {}
    for record in git_ops.status_records(root):
        name = record[3:].split("\0")[0]
        state[name] = (record, _stat(root / name))
    return state


def _mutated(before: _State, after: _State) -> str:
    changed = sorted(name for name in {*before, *after} if before.get(name) != after.get(name))
    return f"{_MUTATED} {', '.join(changed)}"


def _batch(run: _Run) -> list[_Timed]:
    """The read-only checks in `_READ_ONLY` order. When the working tree is not the same after
    them, every one of them fails and none runs again."""
    root = run.story.scope.context.root
    before = _tree_state(root)
    found = _lanes(run)
    after = _tree_state(root)
    if before != after:
        detail = _mutated(before, after)
        return [(Result(name, "fail", detail), found[name][1]) for name in _READ_ONLY]
    return [found[name] for name in _READ_ONLY]


def _steps(only: str | None) -> list[tuple[str, ...]]:
    """What a run does one after the other: the check `--only` names, or every check, with the
    read-only ones before `test` as one batch."""
    if only:
        return [(only,)]
    steps: list[tuple[str, ...]] = []
    for name in CHECKS:
        if name == _READ_ONLY[0]:
            steps.append(_READ_ONLY)
        elif name not in _READ_ONLY:
            steps.append((name,))
    return steps


def _step(names: tuple[str, ...], run: _Run, done: Sequence[Result]) -> list[_Timed]:
    if names == _READ_ONLY:
        return _batch(run)
    t0 = time.monotonic()
    return [(_check(name, run, done), time.monotonic() - t0) for name in names]


def _step_label(names: tuple[str, ...]) -> str:
    return f"Running {', '.join(names)}"


def _progress_line(done: Sequence[Result]) -> tuple[str, ...]:
    passed = sum(result.status == "pass" for result in done)
    failed = sum(result.status == "fail" for result in done)
    return (f"✓ {passed} passed · {failed} failed",)


def _run_checks(run: _Run, options: Options) -> tuple[list[Result], float, dict[str, float]]:
    done: list[Result] = []
    timings: dict[str, float] = {}
    started = time.monotonic()
    on = brand.coloured(sys.stdout, options.as_json)
    for names in _steps(options.only):
        live_card.update(_step_label(names), body=_progress_line(done))
        for result, seconds in _step(names, run, done):
            done.append(result)
            timings[result.name] = seconds
            if not options.as_json:
                _show(result, on)
    live_card.update(body=_progress_line(done))
    return done, time.monotonic() - started, timings


def _record_failure(root: Path, options: Options, part: int, done: Sequence[Result]) -> None:
    failed = [r for r in done if r.status == "fail"]
    reason = f"{failed[0].name}: {failed[0].detail}"
    gate_runs.maybe_record_failure(root, options.only, part, [r.name for r in failed], reason)


def _record_run(
    root: Path,
    options: Options,
    part: int,
    verdict: Verdict,
    done: Sequence[Result],
    duration_s: float,
    timings: dict[str, float],
    base: str,
) -> None:
    if options.ci:
        return
    if verdict.ok:
        gate_runs.maybe_record(
            root, options.only, part, options.fast, True, duration_s, timings, base
        )
    else:
        _record_failure(root, options, part, done)


def _prepare(root: Path, settings: Config, ci: bool) -> None:
    if not ci:
        git_ops.exclude_local_paths(root)
    git_ops.sweep_stale_trees(root, settings.dep_dirs)


def _load_approvals(root: Path, br: str | None, ci: bool) -> Approvals:
    return Approvals() if ci else approvals.load(root, br)


def _make_story(
    sc: Scope,
    pl: Plan | Absent,
    br: str | None,
    pt: int,
    app: Approvals,
    tr: Tier | None,
    o: Options,
) -> Story:
    return Story(
        sc, pl, br, pt if o.ci else o.part, app.plan_hash, o.ci, tr.level if tr else 0, o.waived
    )


def run(root: Path, settings: Config, options: Options) -> Verdict:
    """Load the plan and the approvals of the branch and the baseline of the base commit, run
    the checks in order, print one line for the baseline, one for the risk tier, one per check
    and the approvals that were used (or one JSON object) on stdout and say whether any
    failed."""
    _prepare(root, settings, options.ci)
    base = git_ops.base_commit(root, settings.default_branch, options.base_ref)
    branch = _ci_branch(root, options.ci)
    approved = _load_approvals(root, branch, options.ci)
    plan, part = _planned(root, settings, base, branch, options)
    measured = _baseline(root, settings, base, options)
    with tempfile.TemporaryDirectory(prefix="gauntlet-gate-") as scratch:
        context = gate_checks.context(root, settings, base, Path(scratch).resolve())
        scope = _scope(context, approved, measured)
        tier = _tier(scope, options)
        story = _make_story(scope, plan, branch, part, approved, tier, options)
        limits = _limits(root, branch, options)
        proof = _ensure_sabotage(root, settings, options)
        if proof is not None and not proof.ok:
            missed = ", ".join(proof.failed)
            if options.as_json:
                print(json.dumps({"ok": False, "sabotage": {"failed": list(proof.failed)}}))
            else:
                live_card.emit(f"FAIL sabotage: planted violations were not caught: {missed}")
            return Verdict(
                False,
                f"fix why the gate missed the planted violation for {missed}, "
                f"then run {_AGAIN} again",
            )
        done, duration_s, timings = _run_checks(
            _Run(story, Session(scope, measured), options.fast, tier, options.ci, options.waived),
            options,
        )
    # A check can record a test correction on an approval, so the approvals are read again.
    used = _approvals_used(done, _load_approvals(root, branch, options.ci), limits.extensions)
    shown = _shown(done, measured, tier, used, limits, proof)
    if options.as_json:
        print(json.dumps(_as_json(context, shown, done)))
    else:
        _show_end(shown)
    v = _verdict(done, options.only, shown.stop, part, _has_configured_command(settings))
    _record_run(root, options, part, v, done, duration_s, timings, base)
    return v
