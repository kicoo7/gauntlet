import json
import tempfile
from collections.abc import Sequence
from pathlib import Path
from typing import NamedTuple

from gauntlet import gate_checks, git_ops, linters, scenarios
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


def _as_json(base: str, done: Sequence[Result]) -> dict[str, object]:
    checks: list[dict[str, str]] = []
    for result in done:
        entry = {"name": result.name, "status": result.status, "detail": result.detail}
        if result.output is not None:
            entry["output"] = result.output
        checks.append(entry)
    ok = all(result.status != "fail" for result in done)
    return {"ok": ok, "base": base, "checks": checks}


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


def run(
    root: Path, settings: Config, base_ref: str | None, only: str | None, as_json: bool
) -> Verdict:
    """Run the checks in order, print one line per check (or one JSON object) on stdout and say
    whether any failed. `base_ref` moves the comparison to where HEAD left that ref."""
    git_ops.exclude_local_paths(root)
    base = git_ops.base_commit(root, settings.default_branch, base_ref)
    done: list[Result] = []
    with tempfile.TemporaryDirectory(prefix="gauntlet-gate-") as scratch:
        context = gate_checks.context(root, settings, base, Path(scratch).resolve())
        for name in [only] if only else CHECKS:
            done.append(_check(name, context, done))
            if not as_json:
                _show(done[-1])
    if as_json:
        print(json.dumps(_as_json(base, done)))
    return _verdict(done, only)
