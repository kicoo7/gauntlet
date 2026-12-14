import os
import posixpath
import re
import secrets
import shutil
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from pathlib import Path, PurePosixPath

from gauntlet import git_ops, locks, test_reports
from gauntlet import plan as plan_file
from gauntlet.config import Config
from gauntlet.errors import UsageError
from gauntlet.gate_checks import (
    Context,
    Result,
    expand,
    is_test_support,
    matches_any,
    product_support_files,
    run_shell,
    tail,
)
from gauntlet.plan import PASSES_ON_BASE, Absent, Plan, Scenario
from gauntlet.plan_checks import Story
from gauntlet.test_reports import Case, LoadError, Report

NAME = "scenarios"

_ON_BASE = {
    "passed": "passes on the base",
    "failed": "fails on the base",
    "skipped": "is skipped on the base",
    "unloaded": "does not load on the base",
    "unloaded-unrelated": "does not load on the base for an unrelated reason",
    "absent": "did not run on the base",
    "mixed": "has more than one result on the base",
}
_NOW = {"failed": "fails", "skipped": "is skipped"}
_MESSAGE_LIMIT = 200
_SUPPORT_DIRS = frozenset(
    {"test", "tests", "spec", "specs", "__tests__", "fixtures", "__fixtures__", "__mocks__"}
)
_SUPPORT_FILES = frozenset({"conftest.py"})
_RELATIVE_SPEC = re.compile(r"(?<![A-Za-z0-9_./-])(\.\.?/[^\s'\"`()[\]{},;:]+)")
_ERROR_LINE = re.compile(r"^(?:E\s+)?([A-Za-z_]*Error|Cannot find|Failed to load|ENOENT)\b")


class _NoReport(Exception):
    def __init__(self, detail: str, output: str) -> None:
        super().__init__(detail)
        self.detail = detail
        self.output = output


@dataclass(frozen=True)
class _Base:
    unloaded: Mapping[str, str]
    accepted_unloaded: frozenset[str]
    states: Mapping[tuple[str, str], frozenset[str]]

    def state(self, case: Case) -> str:
        if case.file in self.unloaded:
            return "unloaded" if case.file in self.accepted_unloaded else "unloaded-unrelated"
        found = self.states.get((case.file, case.full_name), frozenset[str]())
        if len(found) == 1:
            return next(iter(found))
        return "mixed" if found else "absent"


def _is_test_support(path: str) -> bool:
    parts = PurePosixPath(path).parts
    if parts[-1] in _SUPPORT_FILES:
        return True
    return any(part.lower() in _SUPPORT_DIRS for part in parts[:-1])


def _test_support_files(context: Context) -> list[str]:
    tests = set(context.tests)
    return [name for name in context.changed if name not in tests and _is_test_support(name)]


def _product_changes(context: Context) -> list[str]:
    tests = set(context.tests)
    return [name for name in context.changed if name not in tests and not _is_test_support(name)]


def _error_summary(error: LoadError) -> str:
    if error.text:
        matched = [
            line.strip().removeprefix("E").strip()
            for line in error.text.splitlines()
            if _ERROR_LINE.match(line.strip())
        ]
        if matched:
            return matched[-1][:_MESSAGE_LIMIT]
    return error.message[:_MESSAGE_LIMIT]


def _file_identifiers(path: str) -> set[str]:
    pure = PurePosixPath(path)
    no_ext = path[: -len(pure.suffix)] if pure.suffix else path
    names = {path, no_ext}
    if pure.stem == "index" and pure.parent != PurePosixPath("."):
        names.add(pure.parent.as_posix())
    if path.endswith(".py"):
        mod = no_ext.removesuffix("/__init__")
        names.add(mod.replace("/", "."))
        if mod.startswith("src/"):
            names.add(mod[4:].replace("/", "."))
    return {name for name in names if name}


def _names_changed_file(test_file: str, text: str, changed: Sequence[str]) -> bool:
    if not changed:
        return False
    idents = {ident for path in changed for ident in _file_identifiers(path)}
    for ident in idents:
        if re.search(rf"(?<![A-Za-z0-9_./-]){re.escape(ident)}(?![A-Za-z0-9_./-])", text):
            return True
    base_dir = posixpath.dirname(test_file)
    for found in _RELATIVE_SPEC.findall(text):
        resolved = posixpath.normpath(posixpath.join(base_dir, found)).removeprefix("./")
        if resolved in idents:
            return True
    return False


def _base(report: Report, changed: Sequence[str]) -> _Base:
    states: dict[tuple[str, str], frozenset[str]] = {}
    for case in report.tests:
        key = (case.file, case.full_name)
        states[key] = states.get(key, frozenset()) | {case.status}
    unloaded = {error.file: _error_summary(error) for error in report.load_errors}
    accepted = frozenset(
        error.file
        for error in report.load_errors
        if _names_changed_file(error.file, f"{error.message}\n{error.text}", changed)
    )
    return _Base(unloaded, accepted, states)


def _report_problem(error: Exception) -> str:
    if isinstance(error, FileNotFoundError):
        return "wrote no report, it must write its JSON or JUnit XML report to {out}"
    return f"wrote a report that cannot be read as Jest/Vitest JSON or pytest JUnit XML ({error})"


def _run(context: Context, line: str, cwd: Path, side: str, tag: str) -> Report:
    out = context.scratch / f"{NAME}-{tag}.json"
    ran = run_shell(expand(line, context, out), cwd, context.settings.env_keep)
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
    names = dict.fromkeys(
        [
            *context.tests,
            *(n for n in context.changed if is_test_support(n)),
            *_test_support_files(context),
        ]
    )
    for name in names:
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
        return _run(context, line, tree, "the base commit", "base")
    finally:
        git_ops.remove_tree(context.root, name, settings.dep_dirs)


def _test_and_support_at(
    root: Path, settings: Config, commit: str, promoted: frozenset[str] = frozenset()
) -> set[str]:
    is_test = matches_any(settings.test_globs)
    return {
        p
        for p in git_ops.files_at(root, commit)
        if is_test(p) or (is_test_support(p) and p not in promoted)
    }


def _run_locked_tree(
    context: Context,
    line: str,
    base_commit: str,
    lock_sha: str,
    lock_files: set[str],
    promoted: frozenset[str],
    side: str,
    tag: str,
) -> Report:
    settings = context.settings
    name = f"gate-{tag}-{secrets.token_hex(3)}"
    tree = git_ops.create_tree(
        context.root, base_commit, name, settings.dep_dirs, settings.link_paths
    )
    try:
        present = _test_and_support_at(context.root, settings, base_commit, promoted)
        git_ops.rewind_files(tree, lock_sha, sorted(present - lock_files), sorted(lock_files))
        return _run(context, line, tree, side, tag)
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


def _base_detail(case: Case, base: _Base) -> str:
    state = base.state(case)
    label = _ON_BASE[state]
    message = base.unloaded.get(case.file, "")
    return f"{label}: {message}" if message else label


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
    return f'{scenario.id} {rule}, but "{off[0].full_name}" {_base_detail(off[0], base)}'


def _summary(found: Sequence[Scenario], unloaded: Sequence[str]) -> str:
    kept = sum(scenario.passes_on_base for scenario in found)
    text = f"{len(found)} scenarios: {len(found) - kept} fail on the base and pass now"
    note = f" ({'; '.join(unloaded)})" if unloaded else ""
    return f"{text}, {kept} pass on both{note}"


def _group_by_lock(
    found: Sequence[Scenario],
    by_scenario: Mapping[str, tuple[str | None, tuple[str, ...]]],
) -> list[tuple[str | None, list[Scenario], tuple[str, ...]]]:
    groups: dict[str | None, list[Scenario]] = {}
    files: dict[str | None, list[str]] = {}
    for scenario in found:
        point = by_scenario.get(scenario.id)
        sha = point[0] if point is not None else None
        groups.setdefault(sha, []).append(scenario)
        if point is not None and sha is not None:
            files.setdefault(sha, []).extend(point[1])
    return [(sha, items, tuple(dict.fromkeys(files.get(sha, ())))) for sha, items in groups.items()]


def _run_group(
    context: Context, line: str, lock_sha: str | None, group_files: tuple[str, ...]
) -> tuple[Report, _Base]:
    product = _product_changes(context)
    if lock_sha is None:
        return _run(context, line, context.root, "HEAD", "head"), _base(
            _base_report(context, line), product
        )
    promoted = product_support_files(context.root, context.settings, context.changed)
    run_ctx = replace(context, tests=group_files)
    lock_support = _test_and_support_at(context.root, context.settings, lock_sha, promoted)
    head_sha = git_ops.git("rev-parse", "HEAD", cwd=context.root).strip()
    head = _run_locked_tree(
        run_ctx, line, head_sha, lock_sha, lock_support, promoted, "HEAD", f"head-{lock_sha[:8]}"
    )
    base_report = _run_locked_tree(
        run_ctx,
        line,
        context.base,
        lock_sha,
        lock_support,
        promoted,
        "the base commit",
        f"base-{lock_sha[:8]}",
    )
    return head, _base(base_report, product)


def _unloaded_entries(found: Sequence[Scenario], head: Report, base: _Base) -> list[str]:
    notes: list[str] = []
    for scenario in found:
        files = dict.fromkeys(
            case.file for case in _tests_of(scenario, head) if base.state(case) == "unloaded"
        )
        if files:
            first = next(iter(files))
            error = base.unloaded[first]
            detail = f": {error[:_MESSAGE_LIMIT]}" if error else ""
            notes.append(f"{scenario.id}: the test file does not load on the base{detail}")
    return notes


def _prove(story: Story, found: Sequence[Scenario], line: str) -> Result:
    context = story.scope.context
    resolved = locks.resolve(story)
    used = tuple(a for s in found if (a := f"unlock-test:{s.id}") in resolved.unlocked)
    groups = _group_by_lock(found, resolved.by_scenario)
    if any(sha is None for sha, _, _ in groups) and not context.tests:
        return Result(NAME, "fail", "no changed test file", approvals=used)
    reasons: list[str] = []
    unloaded: list[str] = []
    for lock_sha, group_scenarios, group_files in groups:
        head, base = _run_group(context, line, lock_sha, group_files)
        hint = (
            " (runs in a throwaway tree; add gitignored generated files to linkPaths in "
            ".gauntlet.json)"
            if lock_sha is not None
            else ""
        )
        reasons += [
            f"{error.file} does not load now: {error.message[:_MESSAGE_LIMIT]}{hint}"
            for error in head.load_errors
        ]
        reasons += [
            reason for scenario in group_scenarios if (reason := _unproven(scenario, head, base))
        ]
        unloaded += _unloaded_entries(group_scenarios, head, base)
    if reasons:
        return Result(NAME, "fail", "; ".join(reasons), approvals=used)
    return Result(NAME, "pass", _summary(found, unloaded), approvals=used)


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


def check(story: Story) -> Result:
    """Every scenario of the story plan has a test that fails on the base commit and passes now,
    or passes on both when the plan tags the scenario as behaviour that exists already. Locked
    scenarios are proven by running the locked commit's test and test-support files against both
    the base commit and a throwaway tree of HEAD."""
    plan = story.plan
    if isinstance(plan, Absent):
        return Result(NAME, "skip", plan.reason)
    found, problem = _wanted(plan, story.part)
    if problem:
        return Result(NAME, "fail", problem)
    line = story.scope.context.settings.commands.scenario_test
    if not line:
        return Result(NAME, "skip", "no command configured")
    try:
        return _prove(story, found, line)
    except _NoReport as stop:
        return Result(NAME, "fail", stop.detail, stop.output)
