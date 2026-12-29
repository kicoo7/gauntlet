"""The gate's checks that hold a story to the plan its user approved: the plan is well formed,
its scenarios and tasks are the approved ones, the branch changes only the files the tasks
list, and one part stays small enough to review.

Checks are skipped while the checkout has no plan for its branch, except `plan-unchanged` which
fails when an approved plan for the branch (or for the branch named in a mismatched plan) is
missing or changed. Where a finding carries an approval id in square brackets, that id among
the approved items of the branch lets the finding through."""

import json
import os
import re
from collections.abc import Callable, Sequence
from contextlib import suppress
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import cast

from gauntlet.core import approvals, git_ops
from gauntlet.core.config import Config
from gauntlet.gate.gate_checks import (
    Result,
    glob_pattern,
    is_test_support,
    matches_any,
    promoted_support,
)
from gauntlet.gate.protocol import plan as plan_file
from gauntlet.gate.protocol import plan_sections
from gauntlet.gate.protocol.plan import PLAN_FILE, SECTIONS, Absent, Plan, Task
from gauntlet.gate.static import secret_scan
from gauntlet.gate.testing import anticheat
from gauntlet.gate.testing.anticheat import Item, Scope, many

PLAN = "plan"
PLAN_UNCHANGED = "plan-unchanged"
PLAN_NOT_APPROVED = "plan not approved yet"
PLAN_DRIFT = "plan-drift"
PART_SIZE = "part-size"
CI_BOT_ACTORS = frozenset({"dependabot[bot]", "renovate[bot]"})

_LOCK_MANIFESTS: dict[str, tuple[str, ...]] = {
    "package-lock.json": ("package.json",),
    "npm-shrinkwrap.json": ("package.json",),
    "yarn.lock": ("package.json",),
    "pnpm-lock.yaml": ("package.json",),
    "pnpm-lock.yml": ("package.json",),
    "bun.lock": ("package.json",),
    "bun.lockb": ("package.json",),
    "uv.lock": ("pyproject.toml",),
    "poetry.lock": ("pyproject.toml",),
    "pdm.lock": ("pyproject.toml",),
    "Pipfile.lock": ("Pipfile",),
    "Cargo.lock": ("Cargo.toml",),
    "Gemfile.lock": ("Gemfile",),
    "composer.lock": ("composer.json",),
    "flake.lock": ("flake.nix",),
    "Podfile.lock": ("Podfile",),
    "mix.lock": ("mix.exs",),
    "pubspec.lock": ("pubspec.yaml",),
    "go.sum": ("go.mod",),
}

_HEADINGS = {
    "problem": "## 1. Problem & Goal",
    "scenarios": "## 2. Gherkin Scenarios",
    "tasks": "## 3. Tasks",
}


@dataclass(frozen=True)
class Story:
    """What the plan checks of one gate run work with. `plan` is the plan of the branch, or why
    the checkout has none, `branch` the branch HEAD is on, `part` the part the run was asked
    for (None when it named none) and `plan_hash` the hash the user approved the plan with
    (None when no approval records one)."""

    scope: Scope
    plan: Plan | Absent
    branch: str | None = None
    part: int | None = None
    plan_hash: str | None = None
    ci: bool = False
    tier_level: int = 0
    waived: frozenset[str] = frozenset()


def part_note(story: Story, plan: Plan) -> str:
    """What to say after the result of a check that looked at one part, when the plan has
    several and the run named none."""
    numbers = plan_file.part_numbers(plan)
    if story.part is not None or len(numbers) == 1:
        return ""
    return f" (part {numbers[0]} of {len(numbers)}, pass --part <n> for another)"


def _section_problems(plan: Plan) -> list[str]:
    return [
        f"the {name.capitalize()} section is missing, add a heading like '{_HEADINGS[name]}'"
        for name in SECTIONS
        if name not in plan.sections
    ]


def _twice(names: Sequence[str]) -> list[str]:
    return [name for name in dict.fromkeys(names) if names.count(name) > 1]


def _task_problems(task: Task, known: set[str], in_parts: bool) -> list[str]:
    unknown = [name for name in task.scenarios if name not in known]
    found = [
        (in_parts and task.part is None, "stands above the first part header"),
        (not task.scenarios, "names no scenario id, write them as [S1, S2] in its summary"),
        (bool(unknown), f"names the unknown scenario {', '.join(unknown)}"),
        (not task.change, "names no file to change, list them in backticks after **Change:**"),
    ]
    return [f"{task.id} {problem}" for wrong, problem in found if wrong]


def _tasks_problems(plan: Plan) -> list[str]:
    known = {scenario.id for scenario in plan.scenarios}
    if "tasks" in plan.sections and not plan.tasks:
        return ["the Tasks section holds no task"]
    problems = [
        problem for task in plan.tasks for problem in _task_problems(task, known, bool(plan.parts))
    ]
    repeated = _twice([task.id for task in plan.tasks])
    return [*problems, *(f"{name} names more than one task" for name in repeated)]


def _part_name(plan: Plan, number: int) -> str:
    return f"part {number}" if plan.parts else "the plan"


def _docs_only(plan: Plan, settings: Config) -> bool:
    changed = [path for task in plan.tasks for path in task.change]
    return bool(changed) and all(map(matches_any(settings.low_risk_globs), changed))


def _first_task_problem(plan: Plan, number: int, settings: Config) -> str | None:
    """The first task of a part writes the scenario tests, so it changes test files only. A
    plan that changes nothing but low-risk files has no test to write."""
    first = plan_file.tasks_of(plan, number)[0]
    is_test = matches_any(settings.test_globs)
    product = [path for path in first.change if not is_test(path)]
    if not product or _docs_only(plan, settings):
        return None
    return (
        f"{first.id}, the first task of {_part_name(plan, number)}, changes "
        f"{', '.join(product)}: it must change test files only"
    )


def _part_problems(plan: Plan, number: int, settings: Config) -> list[str]:
    name, tasks = _part_name(plan, number), plan_file.tasks_of(plan, number)
    if not tasks:
        return [f"{name} has no task"] if plan.parts else []
    limit = settings.max_tasks_per_part
    size = f"{name} has {len(tasks)} tasks, {limit} are allowed (maxTasksPerPart): split it"
    found = [size if len(tasks) > limit else None, _first_task_problem(plan, number, settings)]
    return [problem for problem in found if problem]


def _header_problems(plan: Plan) -> list[str]:
    known = {scenario.id for scenario in plan.scenarios}
    repeated = _twice([str(part.number) for part in plan.parts])
    unknown = [
        f"part {part.number} names the unknown scenario {name}"
        for part in plan.parts
        for name in part.scenarios
        if name not in known
    ]
    return [*(f"part {number} has more than one header" for number in repeated), *unknown]


def _unserved(plan: Plan) -> list[str]:
    served = {name for task in plan.tasks for name in task.scenarios}
    ids = dict.fromkeys(scenario.id for scenario in plan.scenarios if scenario.id)
    return [f"{name} is served by no task" for name in ids if name not in served]


def problems(plan: Plan, settings: Config) -> list[str]:
    """Everything that keeps the plan from being one a story can be held to."""
    parts = [
        problem
        for number in plan_file.part_numbers(plan)
        for problem in _part_problems(plan, number, settings)
    ]
    return [
        *_section_problems(plan),
        *plan_file.scenario_problems(plan.scenarios),
        *_tasks_problems(plan),
        *_header_problems(plan),
        *parts,
        *_unserved(plan),
        *plan_sections.problems(plan),
    ]


def _has_plan_symlink(root: Path) -> bool:
    return (root / ".gauntlet").is_symlink() or (root / PLAN_FILE).is_symlink()


def _is_visible_to_git(root: Path, rel: str) -> bool:
    return bool(git_ops.tracked(root, [rel])) or rel in git_ops.uncommitted(root)


def _plan_file_problem(root: Path) -> str | None:
    if _has_plan_symlink(root):
        return f"{PLAN_FILE} must be a regular file, not a symlink"
    if (root / PLAN_FILE).exists() and not _is_visible_to_git(root, PLAN_FILE):
        return (
            f"{PLAN_FILE} is ignored by git and cannot be committed: remove it from "
            ".gitignore or .git/info/exclude"
        )
    return None


def _ci_absent(story: Story, plan: Absent) -> Result:
    actor = os.environ.get("GAUNTLET_CI_ACTOR", "")
    if story.ci and story.tier_level >= 1 and actor not in CI_BOT_ACTORS:
        msg = f"{plan.reason} (required in CI for tier {story.tier_level} PRs)"
        return Result(PLAN, "fail", msg)
    return Result(PLAN, "skip", plan.reason)


def _plan(story: Story) -> Result:
    """The plan is a regular non-ignored file with its three sections, every scenario has an id
    of its own, every task stands in a part and names scenarios and files, no part has more
    tasks than `maxTasksPerPart`, the first task of a part changes test files only, every
    scenario is served by a task, and any External Boundaries & Spike Check or Plan Review
    Ledger section matches its grammar."""
    context, plan = story.scope.context, story.plan
    if file_err := _plan_file_problem(context.root):
        return Result(PLAN, "fail", file_err)
    if isinstance(plan, Absent):
        return _ci_absent(story, plan)
    found = problems(plan, context.settings)
    if found:
        return Result(PLAN, "fail", "; ".join(found))
    parts = many(len(plan_file.part_numbers(plan)), "part")
    shape = f"{many(len(plan.scenarios), 'scenario')}, {many(len(plan.tasks), 'task')} in {parts}"
    return Result(PLAN, "pass", shape + part_note(story, plan))


def _is_ancestor(root: Path, ancestor: str, descendant: str) -> bool:
    return (
        git_ops.try_git("merge-base", "--is-ancestor", ancestor, descendant, cwd=root) is not None
    )


def continues_record(root: Path, base: str, other: str, recorded_sha: str | None) -> bool:
    """Whether HEAD continues the story recorded under `other`. When a commit SHA was stored
    with the record, HEAD continues it iff that SHA is an ancestor of HEAD and NOT of `base`
    (so merged/deleted earlier stories never false-alarm, while branch-ref rewrites are caught)."""
    if recorded_sha is not None:
        return not _is_ancestor(root, recorded_sha, base) and _is_ancestor(
            root, recorded_sha, "HEAD"
        )
    sha = git_ops.try_git("rev-parse", "--verify", "--quiet", f"refs/heads/{other}", cwd=root)
    if sha is None:
        return True
    return sha.strip() != base and _is_ancestor(root, sha.strip(), "HEAD")


def continues_story_of(root: Path, base: str, branch: str) -> bool:
    """Whether HEAD continues the commit the plan approval or the lock record of `branch`
    holds. Without such a record it does not, whatever the branch refs say."""
    found = approvals.plan_records(root, base).get(branch)
    sha = (found[1] if found else None) or _lock_branch_commits(root).get(branch)
    return sha is not None and continues_record(root, base, branch, sha)


def has_lock_record(root: Path, branch: str) -> bool:
    return branch in _lock_branch_commits(root)


def _entry_commit(entries: object) -> str | None:
    if not isinstance(entries, list) or not entries:
        return None
    first = cast(list[object], entries)[0]
    if not isinstance(first, dict):
        return None
    commit = cast(dict[object, object], first).get("commit")
    return commit if isinstance(commit, str) else None


def _parse_lock_commits(raw: object) -> dict[str, str]:
    items = cast(dict[object, object], raw).items() if isinstance(raw, dict) else ()
    return {b: sha for b, e in items if isinstance(b, str) and (sha := _entry_commit(e))}


def _lock_branch_commits(root: Path) -> dict[str, str]:
    """Read `{branch: commit_sha}` from `<git-common-dir>/gauntlet/locks.json` without failing
    on malformed or missing files."""
    path = git_ops.state_dir(root, create=False) / "locks.json"
    if not path.is_file():
        return {}
    with suppress(OSError, ValueError):
        return _parse_lock_commits(cast(object, json.loads(path.read_text(encoding="utf-8"))))
    return {}


def _renamed_approval(story: Story, plan: Absent) -> str | None:
    root, base = story.scope.context.root, story.scope.context.base
    records = approvals.plan_records(root, base)
    lock_commits = _lock_branch_commits(root)
    if plan.branch is not None:
        sha = (records[plan.branch][1] if plan.branch in records else None) or lock_commits.get(
            plan.branch
        )
        if plan.branch in records and continues_record(root, base, plan.branch, sha):
            return plan.branch
        return None
    for other, (_, sha) in sorted(records.items()):
        effective = sha or lock_commits.get(other)
        if (
            other != story.branch
            and effective is not None
            and continues_record(root, base, other, effective)
        ):
            return other
    return None


def _matches_other_approval(
    root: Path, base: str, other: str, digest: str, effective: str | None, plan_hash: str
) -> bool:
    if digest == plan_hash and (effective is None or not _is_ancestor(root, effective, base)):
        return True
    return effective is not None and continues_record(root, base, other, effective)


def _reheaded_approval(story: Story, plan: Plan) -> str | None:
    root, base = story.scope.context.root, story.scope.context.base
    lock_commits = _lock_branch_commits(root)
    for other, (digest, sha) in sorted(approvals.plan_records(root, base).items()):
        if other != story.branch and _matches_other_approval(
            root, base, other, digest, sha or lock_commits.get(other), plan.content_hash
        ):
            return other
    for other, sha in sorted(lock_commits.items()):
        if other != story.branch and continues_record(root, base, other, sha):
            return other
    return None


def _plan_unchanged(story: Story) -> Result:
    """The scenarios and tasks of the plan are the ones the user approved."""
    plan = story.plan
    if isinstance(plan, Absent):
        if story.plan_hash is not None or _renamed_approval(story, plan) is not None:
            return Result(
                PLAN_UNCHANGED,
                "fail",
                f"a plan was approved for this branch, and now {plan.reason}: restore "
                f"{PLAN_FILE}, or ask the user to approve a new plan",
            )
        return Result(PLAN_UNCHANGED, "skip", plan.reason)
    if story.plan_hash is None:
        if other := _reheaded_approval(story, plan):
            return Result(
                PLAN_UNCHANGED,
                "fail",
                f"the plan was approved under branch '{other}', not '{story.branch}': "
                f"restore the branch name or ask the user to approve {PLAN_FILE} again",
            )
        return Result(PLAN_UNCHANGED, "fail", PLAN_NOT_APPROVED)
    if plan.content_hash == story.plan_hash:
        return Result(PLAN_UNCHANGED, "pass", "the scenarios and tasks are as the user approved")
    return Result(
        PLAN_UNCHANGED,
        "fail",
        f"the scenarios or tasks of {PLAN_FILE} differ from the plan the user approved: restore "
        "them, or ask the user to approve the plan again",
    )


def _covered_lock(path: str, listed: Sequence[re.Pattern[str]]) -> bool:
    pure = PurePosixPath(path)
    manifests = _LOCK_MANIFESTS.get(pure.name, ())
    return any(
        glob.fullmatch(pure.with_name(manifest).as_posix())
        for manifest in manifests
        for glob in listed
    )


def _ignored_change(path: str, deleted_local: set[str]) -> bool:
    return path in deleted_local or git_ops.is_gauntlet_artifact(path)


def _plan_touched(scope: Scope) -> list[str]:
    _, deleted = scope.changes
    deleted_local = {path for path in deleted if git_ops.is_local_path(path)}
    return sorted(
        path for path in anticheat.states(scope) if not _ignored_change(path, deleted_local)
    )


def _is_non_product(path: str, is_test: Callable[[str], bool], promoted: frozenset[str]) -> bool:
    return (
        is_test(path)
        or (is_test_support(path) and path not in promoted)
        or secret_scan.lock_file(path)
    )


def _counted_line(
    path: str,
    deleted_local: set[str],
    is_test: Callable[[str], bool],
    promoted: frozenset[str],
) -> bool:
    return not _ignored_change(path, deleted_local) and not _is_non_product(path, is_test, promoted)


def _unplanned(story: Story, tasks: Sequence[Task]) -> tuple[list[str], int]:
    """(the changed files no task lists, how many files changed). A new test or test-support
    file needs no task, and a lock file counts as listed when its sibling manifest is listed. A
    listed path that ends with `/` stands for every file below it, and one with `*` is a
    glob."""
    scope = story.scope
    listed = [
        glob_pattern(f"{path}**" if path.endswith("/") else path)
        for task in tasks
        for path in task.change
    ]
    context = scope.context
    is_test = matches_any(context.settings.test_globs)
    promoted = promoted_support(context)
    touched = _plan_touched(scope)
    unlisted = [
        path
        for path in touched
        if not any(glob.fullmatch(path) for glob in listed) and not _covered_lock(path, listed)
    ]
    drift = [
        path
        for path in unlisted
        if not (is_test(path) or (is_test_support(path) and path not in promoted))
        or path in scope.base_files
    ]
    return drift, len(touched)


def _plan_drift(story: Story) -> Result:
    """The branch changes no file outside the plan: every changed file that is no test file,
    and every changed test file the base commit has, is listed as a file to change by a task
    of the part."""
    plan = story.plan
    if isinstance(plan, Absent):
        return Result(PLAN_DRIFT, "skip", plan.reason)
    number = plan_file.select_part(plan, story.part)
    where = f" of part {number}" if plan.parts else ""
    unplanned, touched = _unplanned(story, plan_file.tasks_of(plan, number))
    if not touched:
        return Result(PLAN_DRIFT, "skip", "no changed file")
    note = part_note(story, plan)
    return anticheat.settled(
        PLAN_DRIFT,
        [Item(f"plan-drift:{path}", path) for path in unplanned],
        story.scope,
        f"{many(touched, 'changed file')}, each one listed by a task{where} or a new test "
        f"file{note}",
        f"files changed that no task{where} lists{note}",
    )


def _part_size(story: Story) -> Result:
    """The lines added and removed in the changed files that are no test, test-support or lock
    files are no more than `maxDiffLines`."""
    context = story.scope.context
    if isinstance(story.plan, Absent):
        return Result(PART_SIZE, "skip", story.plan.reason)
    is_test = matches_any(context.settings.test_globs)
    promoted = promoted_support(context)
    _, deleted = story.scope.changes
    deleted_local = {path for path in deleted if git_ops.is_local_path(path)}
    counts = git_ops.line_counts(context.root, context.base)
    sizes = [
        count
        for path, count in counts.items()
        if _counted_line(path, deleted_local, is_test, promoted)
    ]
    limit = context.settings.max_diff_lines
    said = (
        f"{many(sum(sizes), 'changed line')} in {many(len(sizes), 'non-test file')}, {limit} "
        "allowed (maxDiffLines)"
    )
    large = [Item(PART_SIZE, f"{said}: split the part")] if sum(sizes) > limit else []
    return anticheat.settled(PART_SIZE, large, story.scope, said, "the part is too large")


_CHECKS: dict[str, Callable[[Story], Result]] = {
    PLAN: _plan,
    PLAN_UNCHANGED: _plan_unchanged,
    PLAN_DRIFT: _plan_drift,
    PART_SIZE: _part_size,
}
NAMES = tuple(_CHECKS)


def check(name: str, story: Story) -> Result:
    """Run the plan check `name`, one of `NAMES`."""
    return _CHECKS[name](story)
