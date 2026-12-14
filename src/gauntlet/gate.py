import json
import tempfile
from collections.abc import Sequence
from pathlib import Path
from typing import NamedTuple

from gauntlet import anticheat, approvals, baseline, gate_checks, git_ops, linters, scenarios
from gauntlet.anticheat import Scope
from gauntlet.approvals import Approvals
from gauntlet.baseline import Baseline
from gauntlet.config import Config
from gauntlet.gate_checks import Context, Result

_COMMANDS = ("lint", linters.NAME, "types", "test")
CHECKS = ("clean-tree", *anticheat.NAMES, *_COMMANDS, scenarios.NAME)
_STOP_SCENARIOS = (*anticheat.NAMES, *_COMMANDS)
_AGAIN = "gauntlet-next gate"


class Verdict(NamedTuple):
    ok: bool
    next_step: str


def _scenarios(scope: Scope, done: Sequence[Result]) -> Result:
    if any(result.status == "fail" and result.name in _STOP_SCENARIOS for result in done):
        return Result(scenarios.NAME, "skip", "earlier checks failed")
    return scenarios.check(scope.context)


def _check(name: str, scope: Scope, done: Sequence[Result]) -> Result:
    context = scope.context
    if name == "clean-tree":
        return gate_checks.clean_tree(context)
    if name in anticheat.NAMES:
        return anticheat.check(name, scope)
    if name == linters.NAME:
        return linters.check(context)
    if name == scenarios.NAME:
        return _scenarios(scope, done)
    commands = context.settings.commands
    lines = {"lint": commands.lint, "types": commands.types, "test": commands.test}
    return gate_checks.command(context, name, lines[name])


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


def _as_json(base: str, measured: Baseline | None, done: Sequence[Result]) -> dict[str, object]:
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
        "checks": checks,
        "approvalsUsed": _approvals_used(done),
    }
    return {key: value for key, value in found.items() if value is not None}


def _fix(name: str) -> str:
    if name in anticheat.NEVER_APPROVED:
        return f"undo what the failing '{name}' check names, then run {_AGAIN} again"
    if name in anticheat.NAMES:
        return (
            f"undo what the failing '{name}' check names, or stop and ask the user to approve "
            f"it, then run {_AGAIN} again"
        )
    return f"fix the cause of the failing '{name}' check in product code, then run {_AGAIN} again"


def _verdict(done: Sequence[Result], only: str | None) -> Verdict:
    failed = [result.name for result in done if result.status == "fail"]
    if failed:
        return Verdict(False, _fix(failed[0]))
    if only:
        step = f"run {_AGAIN} without --only, the '{only}' check alone is not the whole gate"
        return Verdict(True, step)
    return Verdict(True, "the gate passed, continue to review")


class Options(NamedTuple):
    """How one gate run was asked for. `base_ref` moves the comparison to where HEAD left that
    ref, `only` names the one check to run and `fresh_baseline` measures the base commit again
    instead of reading its cached baseline."""

    base_ref: str | None = None
    only: str | None = None
    as_json: bool = False
    fresh_baseline: bool = False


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


def run(root: Path, settings: Config, options: Options) -> Verdict:
    """Load the approvals of the branch and the baseline of the base commit, run the checks in
    order, print one line for the baseline, one per check and the approvals that were used (or
    one JSON object) on stdout and say whether any failed."""
    git_ops.exclude_local_paths(root)
    base = git_ops.base_commit(root, settings.default_branch, options.base_ref)
    approved = approvals.load(root, git_ops.current_branch(root))
    measured = _baseline(root, settings, base, options)
    done: list[Result] = []
    with tempfile.TemporaryDirectory(prefix="gauntlet-gate-") as scratch:
        context = gate_checks.context(root, settings, base, Path(scratch).resolve())
        scope = _scope(context, approved, measured)
        for name in [options.only] if options.only else CHECKS:
            done.append(_check(name, scope, done))
            if not options.as_json:
                _show(done[-1])
    if options.as_json:
        print(json.dumps(_as_json(base, measured, done)))
    else:
        _show_approvals(done)
    return _verdict(done, options.only)
