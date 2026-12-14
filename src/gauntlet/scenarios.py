import os
import re
import secrets
import shutil
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path

from gauntlet import git_ops, test_reports
from gauntlet import plan as plan_file
from gauntlet.errors import UsageError
from gauntlet.gate_checks import Context, Result, expand, run_shell, tail
from gauntlet.plan import PASSES_ON_BASE, Absent, Plan, Scenario
from gauntlet.test_reports import Case, Report

NAME = "scenarios"

_ON_BASE = {
    "passed": "passes on the base",
    "failed": "fails on the base",
    "skipped": "is skipped on the base",
    "unloaded": "does not load on the base",
    "absent": "did not run on the base",
    "mixed": "has more than one result on the base",
}
_NOW = {"failed": "fails", "skipped": "is skipped"}
_MESSAGE_LIMIT = 200


class _NoReport(Exception):
    def __init__(self, detail: str, output: str) -> None:
        super().__init__(detail)
        self.detail = detail
        self.output = output


@dataclass(frozen=True)
class _Base:
    unloaded: frozenset[str]
    states: Mapping[tuple[str, str], frozenset[str]]

    def state(self, case: Case) -> str:
        if case.file in self.unloaded:
            return "unloaded"
        found = self.states.get((case.file, case.full_name), frozenset[str]())
        if len(found) == 1:
            return next(iter(found))
        return "mixed" if found else "absent"


def _base(report: Report) -> _Base:
    states: dict[tuple[str, str], frozenset[str]] = {}
    for case in report.tests:
        key = (case.file, case.full_name)
        states[key] = states.get(key, frozenset()) | {case.status}
    return _Base(frozenset(error.file for error in report.load_errors), states)


def _report_problem(error: Exception) -> str:
    if isinstance(error, FileNotFoundError):
        return "wrote no report, it must write its JSON or JUnit XML report to {out}"
    return f"wrote a report that cannot be read as Jest/Vitest JSON or pytest JUnit XML ({error})"


def _run(context: Context, line: str, cwd: Path, side: str) -> Report:
    out = context.scratch / f"{NAME}-{side.replace(' ', '-')}.json"
    ran = run_shell(expand(line, context, out), cwd)
    try:
        return test_reports.read(out, cwd)
    except (OSError, ValueError) as error:
        detail = f"commands.scenarioTest {_report_problem(error)} (run on {side})"
        raise _NoReport(detail, tail(ran.output)) from error


def _place_test(source: Path, target: Path, inside: Path) -> None:
    if not git_ops.existing_parent(target.parent).resolve().is_relative_to(inside):
        raise PermissionError("destination escapes the throwaway tree")
    if os.path.lexists(target) and (target.is_symlink() or not target.is_dir()):
        target.unlink()
    target.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(source, target)


def _copy_tests(context: Context, tree: Path) -> None:
    inside = tree.resolve()
    for name in context.tests:
        try:
            _place_test(context.root / name, tree / name, inside)
        except OSError as error:
            raise UsageError(
                f"{name} could not be copied into the tree of the base commit: {error}"
            ) from error


def _base_report(context: Context, line: str) -> Report:
    name = f"gate-{context.base[:12]}-{secrets.token_hex(3)}"
    settings = context.settings
    tree = git_ops.create_tree(
        context.root, context.base, name, settings.dep_dirs, settings.link_paths
    )
    try:
        _copy_tests(context, tree)
        return _run(context, line, tree, "the base commit")
    finally:
        git_ops.remove_tree(context.root, name, settings.dep_dirs)


def _id_pattern(python: bool, scenario_id: str) -> re.Pattern[str]:
    if python:
        return re.compile(rf"(?<![A-Za-z0-9]){re.escape(scenario_id)}(?![A-Za-z0-9])", re.I)
    return re.compile(rf"(?<!\w){re.escape(scenario_id)}(?!\w)")


def _match_name(case: Case) -> str:
    if not case.file.endswith(".py"):
        return case.full_name
    module = case.file.removesuffix(".py").replace("/", ".")
    return case.full_name.removeprefix(f"{module}::").removeprefix(f"{module}.")


def _tests_of(scenario: Scenario, head: Report) -> list[Case]:
    python = _id_pattern(True, scenario.id)
    script = _id_pattern(False, scenario.id)
    return [
        case
        for case in head.tests
        if (python if case.file.endswith(".py") else script).search(_match_name(case))
    ]


def _unproven(scenario: Scenario, head: Report, base: _Base) -> str | None:
    """Why the scenario's tests do not prove it, or None when they do."""
    cases = _tests_of(scenario, head)
    if not cases:
        return f"{scenario.id} has no test"
    broken = [case for case in cases if case.status != "passed"]
    if broken:
        return f'{scenario.id} must pass now, but "{broken[0].full_name}" {_NOW[broken[0].status]}'
    wanted = {"passed"} if scenario.passes_on_base else {"failed", "unloaded"}
    off = [case for case in cases if base.state(case) not in wanted]
    if not off:
        return None
    rule = f"is tagged {PASSES_ON_BASE}" if scenario.passes_on_base else "must fail on the base"
    return f'{scenario.id} {rule}, but "{off[0].full_name}" {_ON_BASE[base.state(off[0])]}'


def _summary(found: Sequence[Scenario], head: Report, base: _Base) -> str:
    kept = sum(scenario.passes_on_base for scenario in found)
    text = f"{len(found)} scenarios: {len(found) - kept} fail on the base and pass now"
    unloaded = [
        scenario.id
        for scenario in found
        if any(base.state(case) == "unloaded" for case in _tests_of(scenario, head))
    ]
    note = f" ({', '.join(unloaded)}: the test file does not load on the base)" if unloaded else ""
    return f"{text}, {kept} pass on both{note}"


def _prove(context: Context, found: Sequence[Scenario], line: str) -> Result:
    head = _run(context, line, context.root, "HEAD")
    base = _base(_base_report(context, line))
    reasons = [
        f"{error.file} does not load now: {error.message[:_MESSAGE_LIMIT]}"
        for error in head.load_errors
    ]
    reasons += [reason for scenario in found if (reason := _unproven(scenario, head, base))]
    if reasons:
        return Result(NAME, "fail", "; ".join(reasons))
    return Result(NAME, "pass", _summary(found, head, base))


def _wanted(plan: Plan, part: int | None) -> tuple[list[Scenario], str | None]:
    """(the scenarios to prove, or what keeps the plan from naming them)."""
    problems = plan_file.scenario_problems(plan.scenarios)
    if problems:
        return [], problems[0]
    if part is None and not plan.parts:
        return list(plan.scenarios), None
    number = plan_file.select_part(plan, part)
    ids = plan_file.scenario_ids_of(plan, number)
    found = [scenario for scenario in plan.scenarios if scenario.id in ids]
    return found, None if found else f"part {number} names no scenario of the plan"


def check(context: Context, plan: Plan | Absent, part: int | None = None) -> Result:
    """Every scenario of the story plan has a test that fails on the base commit and passes now,
    or passes on both when the plan tags the scenario as behaviour that exists already. With
    `part`, only the scenarios of that part of the plan count."""
    if isinstance(plan, Absent):
        return Result(NAME, "skip", plan.reason)
    found, problem = _wanted(plan, part)
    if problem:
        return Result(NAME, "fail", problem)
    line = context.settings.commands.scenario_test
    if not line:
        return Result(NAME, "skip", "no command configured")
    if not context.tests:
        return Result(NAME, "fail", "no changed test file")
    try:
        return _prove(context, found, line)
    except _NoReport as stop:
        return Result(NAME, "fail", stop.detail, stop.output)
