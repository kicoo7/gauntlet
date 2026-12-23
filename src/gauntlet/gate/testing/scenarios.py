import os
import posixpath
import re
import secrets
import shutil
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, replace
from pathlib import Path, PurePosixPath

from gauntlet.core import git_ops
from gauntlet.core.config import Config
from gauntlet.core.errors import UsageError
from gauntlet.gate.gate_checks import (
    Context,
    Result,
    expand,
    is_test_support,
    matches_any,
    promoted_support,
    run_shell,
    tail,
    test_support_imports,
)
from gauntlet.gate.protocol import locks
from gauntlet.gate.protocol import plan as plan_file
from gauntlet.gate.protocol.plan import PASSES_ON_BASE, Absent, Plan, Scenario
from gauntlet.gate.protocol.plan_checks import Story
from gauntlet.gate.static import rules
from gauntlet.gate.testing import suite_reports
from gauntlet.gate.testing.suite_reports import Case, LoadError, Report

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
_ERROR_LINE = re.compile(
    r"^(?:E\s+)?([A-Za-z_]*Error|Cannot find|Could not locate module|"
    r"Failed to (?:load|resolve)|ENOENT)\b"
)
_JS_TO_TS = {".js": ".ts", ".jsx": ".tsx", ".mjs": ".mts", ".cjs": ".cts"}
_ALIAS_PREFIXES = ("@/", "~/", "#/", "#")
_LOAD_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    (
        "js-missing",
        re.compile(
            r"Cannot find module ['\"](?P<spec>[^'\"]+)['\"] from ['\"](?P<importer>[^'\"]+)['\"]"
        ),
    ),
    (
        "js-missing",
        re.compile(
            r"Cannot find (?:module|package) ['\"](?P<spec>[^'\"]+)['\"]"
            r"(?: imported from (?P<importer>\S+))?"
        ),
    ),
    (
        "js-missing",
        re.compile(
            r"Failed to resolve import ['\"](?P<spec>[^'\"]+)['\"] "
            r"from ['\"](?P<importer>[^'\"]+)['\"]"
        ),
    ),
    (
        "js-missing",
        re.compile(r"Could not locate module ['\"]?(?P<spec>[^'\"\s]+)['\"]?(?:\s+mapped as:|\b)"),
    ),
    (
        "js-missing",
        re.compile(r"Failed to load url (?P<spec>\S+).*?(?:imported from|in) (?P<importer>\S+)"),
    ),
    ("py-missing", re.compile(r"No module named ['\"](?P<spec>[^'\"]+)['\"]")),
    (
        "py-symbol",
        re.compile(r"cannot import name ['\"][^'\"]+['\"] from ['\"](?P<spec>[^'\"]+)['\"]"),
    ),
)
_LINK_HINT = " (add gitignored generated files to linkPaths in .gauntlet.json if needed)"
_PYTEST_CONTINUE = "--continue-on-collection-errors"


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


def _product_changes(context: Context, promoted: frozenset[str]) -> tuple[list[str], list[str]]:
    """(all changed product files, newly added product files absent from the base commit)."""
    tests = set(context.tests)
    changed = [
        name
        for name in context.changed
        if name not in tests and (not is_test_support(name) or name in promoted)
    ]
    base_files = set(git_ops.files_at(context.root, context.base))
    added = [name for name in changed if name not in base_files]
    return changed, added


def _strip_tree(text: str, tree_root: Path | None) -> str:
    if tree_root is None:
        return text
    for prefix in dict.fromkeys((f"{tree_root}/", f"{tree_root.resolve()}/")):
        text = text.replace(prefix, "")
    return text


def _main_error_line(error: LoadError, tree_root: Path | None = None) -> str:
    for block in (error.text, error.message):
        if not block:
            continue
        matched = [
            line.strip().removeprefix("E").strip()
            for line in block.splitlines()
            if _ERROR_LINE.match(line.strip())
        ]
        if matched:
            return _strip_tree(matched[-1], tree_root)
    return _strip_tree(error.message.splitlines()[0] if error.message else "", tree_root)


def _clean_importer(raw: str, tree_root: Path | None) -> str:
    cleaned = raw.strip().strip("'\"`(),:;").rstrip(".").strip("'\"`(),:;")
    cleaned = _strip_tree(cleaned, tree_root)
    cleaned = cleaned.removeprefix("file://")
    cleaned = _strip_tree(cleaned, tree_root)
    return cleaned.removeprefix("./")


def _js_stems(path: str) -> set[str]:
    pure = PurePosixPath(path)
    no_ext = path[: -len(pure.suffix)] if pure.suffix else path
    stems = {path, no_ext}
    if pure.stem == "index" and pure.parent != PurePosixPath("."):
        stems.add(pure.parent.as_posix())
    return stems


def _js_spec_variants(spec: str) -> set[str]:
    pure = PurePosixPath(spec)
    variants = {spec}
    if pure.suffix in _JS_TO_TS:
        stem = spec[: -len(pure.suffix)]
        variants.add(stem)
        variants.add(stem + _JS_TO_TS[pure.suffix])
    return variants


def _strip_alias(spec: str) -> tuple[str, bool]:
    for prefix in _ALIAS_PREFIXES:
        if spec.startswith(prefix):
            return spec[len(prefix) :].removeprefix("./"), True
    return spec.removeprefix("./"), False


def _matches_js(spec: str, importer: str, candidates: Sequence[str]) -> bool:
    stems = {stem for path in candidates for stem in _js_stems(path)}
    if spec.startswith("."):
        base_dir = posixpath.dirname(importer)
        return any(
            posixpath.normpath(posixpath.join(base_dir, v)).removeprefix("./") in stems
            for v in _js_spec_variants(spec)
        )
    stripped, aliased = _strip_alias(spec)
    allow_suffix = aliased or "/" in stripped
    return any(
        v in stems or (allow_suffix and any(stem.endswith(f"/{v}") for stem in stems))
        for v in _js_spec_variants(stripped)
    )


def _py_modules(path: str, root: Path) -> set[str]:
    if not path.endswith(".py"):
        return set()
    mod = path[:-3].removesuffix("/__init__")
    parts = [part for part in mod.split("/") if part]
    modules: set[str] = set()
    for index in range(len(parts)):
        parent = root.joinpath(*parts[:index]) if index else root
        if not (parent / "__init__.py").is_file():
            modules.add(".".join(parts[index:]))
    return modules


def _matches_py(spec: str, candidates: Sequence[str], root: Path) -> bool:
    modules = {mod for path in candidates for mod in _py_modules(path, root)}
    return spec in modules or any(mod.startswith(f"{spec}.") for mod in modules)


def _importer_allowed(
    importer: str, test_file: str, changed: set[str], promoted: frozenset[str]
) -> bool:
    if importer == test_file:
        return True
    return importer in changed and is_test_support(importer) and importer not in promoted


def _is_expected_load_error(
    error: LoadError,
    context: Context,
    product_changed: Sequence[str],
    product_added: Sequence[str],
    promoted: frozenset[str],
    tree_root: Path | None,
) -> bool:
    line = _main_error_line(error, tree_root)
    for kind, pattern in _LOAD_PATTERNS:
        match = pattern.search(line)
        if match is None:
            continue
        spec = match.group("spec")
        raw_imp = match.groupdict().get("importer")
        importer = _clean_importer(raw_imp, tree_root) if raw_imp else error.file
        if not _importer_allowed(importer, error.file, set(context.changed), promoted):
            return False
        if kind == "js-missing":
            return _matches_js(spec, importer, product_added)
        if kind == "py-missing":
            return _matches_py(spec, product_added, context.root)
        return _matches_py(spec, product_changed, context.root)
    return False


def _base(
    report: Report,
    context: Context,
    product_changed: Sequence[str],
    product_added: Sequence[str],
    promoted: frozenset[str],
    tree_root: Path | None,
) -> _Base:
    states: dict[tuple[str, str], frozenset[str]] = {}
    for case in report.tests:
        key = (case.file, case.full_name)
        states[key] = states.get(key, frozenset()) | {case.status}
    unloaded = {
        error.file: _main_error_line(error, tree_root)[:_MESSAGE_LIMIT]
        for error in report.load_errors
    }
    accepted = frozenset(
        error.file
        for error in report.load_errors
        if _is_expected_load_error(
            error, context, product_changed, product_added, promoted, tree_root
        )
    )
    return _Base(unloaded, accepted, states)


def _report_problem(error: Exception) -> str:
    if isinstance(error, FileNotFoundError):
        return "wrote no report, it must write its JSON or JUnit XML report to {out}"
    return f"wrote a report that cannot be read as Jest/Vitest JSON or pytest JUnit XML ({error})"


def _run(
    context: Context,
    line: str,
    cwd: Path,
    side: str,
    tag: str,
    env: Mapping[str, str] | None = None,
) -> Report:
    out = context.scratch / f"{NAME}-{tag}.json"
    ran = run_shell(expand(line, context, out), cwd, context.settings.env_keep, env)
    try:
        return suite_reports.read(out, cwd)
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


def _is_rule_config(root: Path) -> Callable[[str], bool]:
    """Whether a path is a YAML file in a folder `sgconfig.yml` names for ast-grep's rules,
    utilities or rule tests. Such a file is rule configuration the story delivers, even inside
    `__tests__`: it is not copied as test support and not deleted from a locked tree, but a
    locked one still gets its locked content back. Without `sgconfig.yml` nothing is."""
    if not (root / rules.CONFIG_FILE).is_file():
        return lambda _path: False
    prefixes = tuple(f"{folder}/" for folder in rules.folders(root))

    def matches(path: str) -> bool:
        return path.startswith(prefixes) and PurePosixPath(path).suffix in (".yml", ".yaml")

    return matches


def _is_support(root: Path, promoted: frozenset[str]) -> Callable[[str], bool]:
    """Whether a path is a test-support file that is neither promoted to product code nor
    ast-grep rule configuration."""
    rule_config = _is_rule_config(root)
    return lambda path: is_test_support(path) and path not in promoted and not rule_config(path)


def _copy_tests(context: Context, tree: Path, promoted: frozenset[str]) -> None:
    inside = tree.resolve()
    is_support = _is_support(context.root, promoted)
    names = dict.fromkeys([*context.tests, *filter(is_support, context.changed)])
    for name in names:
        try:
            _place_test(context.root / name, tree / name, inside)
        except OSError as error:
            raise UsageError(
                f"{name} could not be copied into the tree of the base commit: {error}"
            ) from error


def _base_env(context: Context, tree: Path) -> dict[str, str]:
    env = git_ops.tree_env(context.root, tree, context.settings.dep_dirs)
    existing = env.get("PYTEST_ADDOPTS", os.environ.get("PYTEST_ADDOPTS", "")).strip()
    if _PYTEST_CONTINUE in existing.split():
        return env
    return {**env, "PYTEST_ADDOPTS": f"{existing} {_PYTEST_CONTINUE}".strip()}


def _base_report(context: Context, line: str, promoted: frozenset[str]) -> tuple[Report, Path]:
    name = f"gate-{context.base[:12]}-{secrets.token_hex(3)}"
    settings = context.settings
    tree = git_ops.create_tree(
        context.root, context.base, name, settings.dep_dirs, settings.link_paths
    )
    try:
        _copy_tests(context, tree, promoted)
        return (
            _run(
                context,
                line,
                tree,
                "the base commit",
                "base",
                _base_env(context, tree),
            ),
            tree,
        )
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
    on_base: bool = False,
) -> tuple[Report, Path]:
    settings = context.settings
    name = f"gate-{tag}-{secrets.token_hex(3)}"
    tree = git_ops.create_tree(
        context.root, base_commit, name, settings.dep_dirs, settings.link_paths
    )
    try:
        present = _test_and_support_at(context.root, settings, base_commit, promoted)
        # Rule YAML the story adds after the lock is rule configuration: keep it. Rule YAML
        # in the lock is still in lock_files, so it gets its locked content back.
        rule_config = _is_rule_config(context.root)
        gone = sorted(p for p in present - lock_files if not rule_config(p))
        git_ops.rewind_files(tree, lock_sha, gone, sorted(lock_files))
        env = (
            _base_env(context, tree)
            if on_base
            else git_ops.tree_env(context.root, tree, settings.dep_dirs)
        )
        return (_run(context, line, tree, side, tag, env), tree)
    finally:
        git_ops.remove_tree(context.root, name, settings.dep_dirs)


def _id_pattern(python: bool, scenario_id: str) -> re.Pattern[str]:
    if python:
        return re.compile(
            rf"(?<![A-Za-z0-9]){re.escape(scenario_id)}(?![A-Za-z0-9])", re.IGNORECASE
        )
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
    text = _ON_BASE[state]
    if state in ("unloaded", "unloaded-unrelated") and (message := base.unloaded.get(case.file)):
        hint = _LINK_HINT if state == "unloaded-unrelated" else ""
        return f"{text}: {message}{hint}"
    return text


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
    by_scenario: Mapping[str, tuple[tuple[str, tuple[str, ...]], ...]],
) -> list[tuple[str | None, list[Scenario], tuple[str, ...]]]:
    """(lock commit, its scenarios, their locked test files) groups: a scenario joins the group
    of each of its lock points, or the `None` group, run as HEAD holds it, without one."""
    groups: dict[str | None, list[Scenario]] = {}
    files: dict[str | None, list[str]] = {}
    unlocked: tuple[tuple[str | None, tuple[str, ...]], ...] = ((None, ()),)
    for scenario in found:
        for sha, point_files in by_scenario.get(scenario.id) or unlocked:
            groups.setdefault(sha, []).append(scenario)
            files.setdefault(sha, []).extend(point_files)
    return [(sha, items, tuple(dict.fromkeys(files[sha]))) for sha, items in groups.items()]


def _locked_helpers(
    context: Context, lock_sha: str, group_files: tuple[str, ...], promoted: frozenset[str]
) -> frozenset[str]:
    if not promoted:
        return frozenset()
    name = f"gate-lock-{lock_sha[:8]}-{secrets.token_hex(3)}"
    tree = git_ops.create_tree(context.root, lock_sha, name, (), ())
    try:
        return test_support_imports(tree, context.settings, group_files)
    finally:
        git_ops.remove_tree(context.root, name, ())


def _run_group(
    context: Context,
    line: str,
    lock_sha: str | None,
    group_files: tuple[str, ...],
    promoted: frozenset[str],
) -> tuple[Report, _Base]:
    if lock_sha is None:
        product_changed, product_added = _product_changes(context, promoted)
        head = _run(context, line, context.root, "HEAD", "head")
        base_report, base_tree = _base_report(context, line, promoted)
        return head, _base(
            base_report, context, product_changed, product_added, promoted, base_tree
        )
    effective = promoted - _locked_helpers(context, lock_sha, group_files, promoted)
    product_changed, product_added = _product_changes(context, effective)
    run_ctx = replace(context, tests=group_files)
    lock_support = _test_and_support_at(context.root, context.settings, lock_sha, effective)
    head_sha = git_ops.git("rev-parse", "HEAD", cwd=context.root).strip()
    head, _ = _run_locked_tree(
        run_ctx, line, head_sha, lock_sha, lock_support, effective, "HEAD", f"head-{lock_sha[:8]}"
    )
    base_report, base_tree = _run_locked_tree(
        run_ctx,
        line,
        context.base,
        lock_sha,
        lock_support,
        effective,
        "the base commit",
        f"base-{lock_sha[:8]}",
        on_base=True,
    )
    return head, _base(base_report, context, product_changed, product_added, effective, base_tree)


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
    promoted = promoted_support(context)
    for lock_sha, group_scenarios, group_files in groups:
        head, base = _run_group(context, line, lock_sha, group_files, promoted)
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
        approval = "" if lock_sha is None else " [unlock-test:{}]"
        reasons += [
            reason + approval.format(scenario.id)
            for scenario in group_scenarios
            if (reason := _unproven(scenario, head, base))
        ]
        unloaded += _unloaded_entries(group_scenarios, head, base)
    if reasons:
        return Result(NAME, "fail", "; ".join(dict.fromkeys(reasons)), approvals=used)
    return Result(NAME, "pass", _summary(found, list(dict.fromkeys(unloaded))), approvals=used)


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
