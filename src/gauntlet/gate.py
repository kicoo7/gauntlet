import json
import tempfile
from collections.abc import Sequence
from pathlib import Path
from typing import NamedTuple

from gauntlet import baseline, gate_checks, git_ops, linters, scenarios
from gauntlet.baseline import Baseline
from gauntlet.config import Config
from gauntlet.gate_checks import Context, Result

CHECKS = ("clean-tree", "lint", linters.NAME, "types", "test", scenarios.NAME)
_STOP_SCENARIOS = ("lint", linters.NAME, "types", "test")
_AGAIN = "gauntlet-next gate"


class Verdict(NamedTuple):
    ok: bool
    next_step: str


def _scenarios(context: Context, done: Sequence[Result]) -> Result:
    if any(result.status == "fail" and result.name in _STOP_SCENARIOS for result in done):
        return Result(scenarios.NAME, "skip", "earlier checks failed")
    return scenarios.check(context)


def _check(name: str, context: Context, done: Sequence[Result]) -> Result:
    if name == "clean-tree":
        return gate_checks.clean_tree(context)
    if name == linters.NAME:
        return linters.check(context)
    if name == scenarios.NAME:
        return _scenarios(context, done)
    commands = context.settings.commands
    lines = {"lint": commands.lint, "types": commands.types, "test": commands.test}
    return gate_checks.command(context, name, lines[name])


def _show(result: Result) -> None:
    print(f"{result.status.upper()} {result.name}: {result.detail}", flush=True)
    if result.output:
        print(result.output, flush=True)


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
    ok = all(result.status != "fail" for result in done)
    if measured is None:
        return {"ok": ok, "base": base, "checks": checks}
    about = {"sha": measured.sha, "cached": measured.cached}
    return {"ok": ok, "base": base, "baseline": about, "checks": checks}


def _verdict(done: Sequence[Result], only: str | None) -> Verdict:
    failed = [result.name for result in done if result.status == "fail"]
    if failed:
        step = (
            f"fix the cause of the failing '{failed[0]}' check in product code, then run "
            f"{_AGAIN} again"
        )
        return Verdict(False, step)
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
    # No check reads the baseline yet, so a run of one check does not pay for measuring it.
    if options.only:
        return None
    found = baseline.load(root, settings, base, options.fresh_baseline)
    if not options.as_json:
        print(_measured(found), flush=True)
    return found


def run(root: Path, settings: Config, options: Options) -> Verdict:
    """Load the baseline of the base commit, run the checks in order, print one line for the
    baseline and one per check (or one JSON object) on stdout and say whether any failed."""
    git_ops.exclude_local_paths(root)
    base = git_ops.base_commit(root, settings.default_branch, options.base_ref)
    measured = _baseline(root, settings, base, options)
    done: list[Result] = []
    with tempfile.TemporaryDirectory(prefix="gauntlet-gate-") as scratch:
        context = gate_checks.context(root, settings, base, Path(scratch).resolve())
        for name in [options.only] if options.only else CHECKS:
            done.append(_check(name, context, done))
            if not options.as_json:
                _show(done[-1])
    if options.as_json:
        print(json.dumps(_as_json(base, measured, done)))
    return _verdict(done, options.only)
