"""The gate's `mutation` check. It makes one small change at a time to the changed lines of
the product code, such as `>=` into `>`, runs the tests about that file on each change in a
throwaway tree of HEAD and wants every change caught: a test that still passes on a broken
line does not test it."""

import secrets
import time
from collections import Counter
from collections.abc import Callable, Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, replace
from pathlib import Path
from queue import Queue
from typing import NamedTuple

from gauntlet import (
    ast_engine,
    dep_checks,
    git_ops,
    mutation_trees,
    related,
    secret_scan,
    test_reports,
    workers,
)
from gauntlet.anticheat import Scope, many
from gauntlet.ast_engine import Mutant
from gauntlet.errors import UsageError
from gauntlet.gate_checks import (
    Context,
    Groups,
    Result,
    Timed,
    expand,
    matches_any,
    placeholders,
    run_shell_timed,
    tail,
)
from gauntlet.test_reports import Report

NAME = "mutation"
SHOWN = 20
MIN_TIMEOUT = 30.0
TIMEOUT_FACTOR = 3
GRACE = 2.0
KILLED = "killed"
SURVIVED = "survived"
TIMED_OUT = "timed out"
NO_REPORT = "no report"
NOT_STARTED = "not started"
UNTESTED = "untested"
UNCONFIRMED = "unconfirmed"
_KILLS = (KILLED, TIMED_OUT)
_NOTES = {
    SURVIVED: "",
    NO_REPORT: " (its test run wrote no readable report)",
    NOT_STARTED: " (its test run could not start)",
}
NO_COMMAND = "no commands.scenarioTest with {tests} and {out} configured"
NO_TESTS = "no test file is about it"
STALE = "its tests would import the checkout's copy of it through"
IN_TREE = "in a throwaway tree of HEAD"
SETUP_NOTE = (
    "a throwaway tree holds what HEAD tracks and the linkPaths of .gauntlet.json, so a file the "
    "tests need that git ignores, such as generated code, is missing there unless linkPaths "
    "lists it"
)
DEPS_NOTE = (
    "a throwaway tree links only the depDirs of .gauntlet.json, so it lacks {folders} of the "
    "checkout unless depDirs lists {them}"
)
# A source changed within the same second as its cached bytecode, and to the same size, would
# run as the cached version.
_ENV = {"PYTHONDONTWRITEBYTECODE": "1"}

type Lines = Mapping[str, Sequence[tuple[int, int]]]


@dataclass(frozen=True)
class Target:
    """One changed file to mutate: its text in the checkout, the tests about it, its mutants
    and the approval id of each mutant."""

    file: str
    text: str
    tests: tuple[str, ...]
    mutants: tuple[Mutant, ...]
    ids: tuple[str, ...]


class Outcome(NamedTuple):
    """What became of one mutant: `status` is one of `killed`, `timed out` (which kills it
    too), `survived`, `no report`, `not started`, `untested` and `unconfirmed`. `tree` is
    the tree its test run took place in."""

    file: str
    mutant: Mutant
    status: str
    approval: str
    tree: Path | None = None


class Baseline(NamedTuple):
    """A run of a target's tests without a mutant: how long it took, why those tests cannot
    judge a mutant, `untested` when the time ran out first, and what to show of the run: the
    failures its report holds and what it printed."""

    seconds: float
    problem: str | None = None
    output: str = ""


class Findings(NamedTuple):
    """What `run` found: the outcome of each mutant tried, the run of each target's tests
    without a mutant, and the files whose tests no longer pass without a mutant in a tree
    once its mutants ran there, with that run."""

    outcomes: list[Outcome]
    baselines: dict[str, Baseline]
    rechecks: dict[str, Baseline]


@dataclass(frozen=True)
class Trees:
    """The throwaway trees the test runs share, each used by one run at a time, the command
    line of a run, the environment of a run in each tree, the moment the check runs out of
    time and the process groups of the runs going on."""

    context: Context
    line: str
    envs: Mapping[Path, Mapping[str, str]]
    free: Queue[Path]
    deadline: float
    groups: Groups
    mutant_line: str = ""

    def left(self) -> float:
        return self.deadline - time.monotonic()


class Ran(NamedTuple):
    """One test run in a tree: None for a run that could not start, and the report it wrote,
    None when there is none to read."""

    timed: Timed | None
    report: Report | None


class Job(NamedTuple):
    target: Target
    mutant: Mutant
    approval: str
    most: float


def scenario_line(context: Context) -> str | None:
    """`commands.scenarioTest` when it names `{tests}` and `{out}`, so that it runs given test
    files and writes a report."""
    line = context.settings.commands.scenario_test
    if line and {"tests", "out"} <= placeholders(line):
        return line
    return None


def _flat(text: str) -> str:
    return " ".join(text.split())


def _shown_code(text: str) -> str:
    """Code on one line, with every secret the secret scan finds in it hidden."""
    return secret_scan.redact(_flat(text))


def approvals(file: str, mutants: Sequence[Mutant]) -> list[str]:
    """The id of each mutant that approves it as one the user accepts no test can catch: the
    file, the line, the code the change is made in, which occurrence of that same change in
    that same code on that line it is, counted from 1, and the change. A secret in the code is
    hidden, and the occurrence is counted after that, so two ids never match."""
    seen: Counter[str] = Counter()
    ids: list[str] = []
    for mutant in mutants:
        place = f"mutant:{file}:{mutant.line}:{_shown_code(mutant.expression)}"
        change = f"{_shown_code(mutant.original)}->{_shown_code(mutant.replacement)}"
        seen[f"{place}:{change}"] += 1
        ids.append(f"{place}#{seen[f'{place}:{change}']}:{change}")
    return ids


def _numbers(ranges: Sequence[tuple[int, int]]) -> list[int]:
    return [line for first, last in ranges for line in range(first, last + 1)]


def _mutants(context: Context, lines: Lines) -> dict[str, tuple[str, list[Mutant]]]:
    found: dict[str, tuple[str, list[Mutant]]] = {}
    for file, ranges in sorted(lines.items()):
        if not ast_engine.supported(file):
            continue
        text = (context.root / file).read_text(encoding="utf-8", errors="replace")
        made = ast_engine.mutants(file, text, _numbers(ranges))
        if made:
            found[file] = (text, made)
    return found


def targets(context: Context, lines: Lines) -> list[Target]:
    """The files to mutate, each with its mutants and the tests about it: the related test
    files, or every changed test file when none is related. `lines` are the changed lines of
    the product files, as the coverage check takes them. Raises SyntaxEngineError for a file
    that does not parse."""
    found = _mutants(context, lines)
    if not found:
        return []
    files = dep_checks.source_files(context)
    is_test = matches_any(context.settings.test_globs)
    graph = related.importers(context.root, files)
    made: list[Target] = []
    for file, (text, mutants) in found.items():
        tests = (
            related.prioritized_specs(context.root, file, files, is_test, graph) or context.tests
        )
        ids = tuple(approvals(file, mutants))
        made.append(Target(file, text, tuple(tests), tuple(mutants), ids))
    return made


def _report(
    trees: Trees, tree: Path, tests: Sequence[str], timeout: float, line: str | None = None
) -> Ran:
    context = trees.context
    out = context.scratch / f"{NAME}-{secrets.token_hex(4)}.json"
    expanded = expand(line or trees.line, replace(context, tests=tuple(tests)), out)
    keep = context.settings.env_keep
    try:
        timed = run_shell_timed(expanded, tree, keep, timeout, trees.envs[tree], trees.groups)
    except UsageError:
        return Ran(None, None)
    try:
        return Ran(timed, test_reports.read(out, tree))
    except (OSError, ValueError):
        return Ran(timed, None)


def _reset(trees: Trees, tree: Path, target: Target) -> None:
    with trees.groups.held() as going:
        if going:
            mutation_trees.write(tree, target.file, target.text)
            mutation_trees.clean(tree, trees.context.settings)


def run_at(
    trees: Trees,
    tree: Path,
    target: Target,
    text: str,
    timeout: float,
    line: str | None = None,
) -> Ran:
    """Run the target's tests in `tree` with the target file holding `text`, and leave the
    tree with the file as it was and nothing git does not track that the run made. Once the
    runs are stopped, the tree is no longer touched: it is being removed."""
    with trees.groups.held() as going:
        if not going:
            return Ran(None, None)
        mutation_trees.write(tree, target.file, text)
    try:
        return _report(trees, tree, target.tests, timeout, line)
    finally:
        _reset(trees, tree, target)


def _run_in(
    trees: Trees,
    target: Target,
    text: str,
    timeout: float,
    line: str | None = None,
) -> tuple[Ran, Path]:
    tree = trees.free.get()
    try:
        return run_at(trees, tree, target, text, timeout, line), tree
    finally:
        trees.free.put(tree)


def _failed(report: Report) -> bool:
    return bool(report.load_errors) or any(test.status == "failed" for test in report.tests)


def _judged(report: Report | None) -> str | None:
    """Why a run without a mutant cannot judge one, None when it can: its tests pass."""
    if report is None:
        return "its tests wrote no readable report"
    if _failed(report):
        return "its tests fail without a mutant"
    if not any(test.status == "passed" for test in report.tests):
        return "its tests ran no test"
    return None


def _measured(ran: Ran, cut_short: bool) -> Baseline:
    """What a run without a mutant says: `untested` when it ran out of the check's time."""
    if ran.timed is None:
        return Baseline(0.0, "its tests could not start")
    seconds, output = ran.timed.seconds, _printed(ran)
    if ran.timed.code is None:
        problem = UNTESTED if cut_short else "its tests run past their time limit without a mutant"
        return Baseline(seconds, problem, output)
    return Baseline(seconds, _judged(ran.report), output)


def _failures(report: Report | None) -> list[str]:
    if report is None:
        return []
    loads = [
        f"{error.file} does not load: {error.text or error.message}" for error in report.load_errors
    ]
    failed = [case for case in report.tests if case.status == "failed"]
    return loads + [
        f"{case.file}: {case.full_name}: {case.text or case.message}" for case in failed
    ]


def _printed(ran: Ran) -> str:
    """What to show of a run: the last lines of the failures its report holds, then the last
    lines it printed, as a runner that writes its report to a file prints little else."""
    shown = [tail("\n".join(_failures(ran.report))), tail(ran.timed.output if ran.timed else "")]
    return "\n".join(part for part in shown if part.strip())


def _stale(link: str) -> str:
    return f"{STALE} {link}, not the one"


def _baseline(trees: Trees, target: Target, link: str | None) -> Baseline:
    if not target.tests:
        return Baseline(0.0, NO_TESTS)
    if link is not None:
        return Baseline(0.0, _stale(link))
    if trees.left() <= 0:
        return Baseline(0.0, UNTESTED)
    ran, _ = _run_in(trees, target, target.text, trees.left())
    return _measured(ran, cut_short=True)


def status(ran: Ran) -> str:
    """What a test run on a mutant says of it. A readable report with a failed test, a test
    file that did not load, or a run past its time limit, kills it."""
    if ran.timed is None:
        return NOT_STARTED
    if ran.timed.code is None:
        return TIMED_OUT
    if ran.report is None:
        return NO_REPORT
    return KILLED if _failed(ran.report) else SURVIVED


def _try(trees: Trees, job: Job) -> Outcome:
    target, mutant, approval, most = job
    left = trees.left()
    if left <= 0:
        return Outcome(target.file, mutant, UNTESTED, approval)
    ran, tree = _run_in(
        trees, target, mutant.apply(), min(most, left), trees.mutant_line or trees.line
    )
    found = status(ran)
    cut_short = found == TIMED_OUT and left < most
    return Outcome(target.file, mutant, UNTESTED if cut_short else found, approval, tree)


def limit(found: Baseline) -> float:
    """How long a run on a mutant may take: three times the run without one, at least
    `MIN_TIMEOUT` seconds."""
    return max(MIN_TIMEOUT, TIMEOUT_FACTOR * found.seconds)


def _each[T, R](trees: Trees, items: Sequence[T], work: Callable[[T], R]) -> list[R]:
    """`work` on each item, in as many threads as there are trees. When anything stops this
    thread, every test run is stopped before the exception goes on, and no thread is waited
    for."""
    pool = ThreadPoolExecutor(max_workers=trees.free.qsize(), thread_name_prefix=NAME)
    try:
        futures = [pool.submit(work, item) for item in items]
        return [future.result() for future in futures]
    except BaseException:
        trees.groups.stop(GRACE)
        raise
    finally:
        pool.shutdown(wait=False, cancel_futures=True)


def recheck(
    trees: Trees, tree: Path, checked: Sequence[Target], baselines: Mapping[str, Baseline]
) -> dict[str, Baseline]:
    """Run the tests of each target without a mutant in `tree` once its mutants ran there,
    and return the runs that do not pass by file."""
    failed: dict[str, Baseline] = {}
    for target in checked:
        most, left = limit(baselines[target.file]), trees.left()
        ran = run_at(trees, tree, target, target.text, min(most, left)) if left > 0 else None
        found = _measured(ran, left < most) if ran is not None else Baseline(0.0, UNTESTED)
        if found.problem is not None:
            failed[target.file] = found
    return failed


def _dropped(outcome: Outcome, failed: Mapping[Path, Mapping[str, Baseline]]) -> Outcome:
    found = failed.get(outcome.tree) if outcome.tree else None
    if outcome.status not in _KILLS or not found or outcome.file not in found:
        return outcome
    cut = found[outcome.file].problem == UNTESTED
    return outcome._replace(status=UNTESTED if cut else UNCONFIRMED)


def _confirmed(
    trees: Trees, found: Sequence[Target], outcomes: list[Outcome], baselines: dict[str, Baseline]
) -> Findings:
    """Drop the kills of a tree whose tests no longer pass without a mutant once the mutants
    ran there: a test that fails on what earlier runs left behind kills every mutant."""
    killed: dict[Path, list[Target]] = {}
    for target in found:
        for tree in dict.fromkeys(
            o.tree for o in outcomes if o.file == target.file and o.status in _KILLS
        ):
            if tree is not None:
                killed.setdefault(tree, []).append(target)
    checks = _each(trees, list(killed.items()), lambda pair: recheck(trees, *pair, baselines))
    failed = dict(zip(killed, checks, strict=True))
    rechecks = {
        file: run for runs in checks for file, run in runs.items() if run.problem != UNTESTED
    }
    return Findings([_dropped(o, failed) for o in outcomes], baselines, rechecks)


def mutate(trees: Trees, found: Sequence[Target], stale: Mapping[str, str]) -> Findings:
    """Run the tests of each target once without a mutant, then on each mutant of the targets
    whose tests pass without one, then once more without a mutant in each tree a mutant was
    killed in."""
    measured = _each(trees, found, lambda target: _baseline(trees, target, stale.get(target.file)))
    baselines = {target.file: one for target, one in zip(found, measured, strict=True)}
    jobs = [
        Job(target, mutant, approval, limit(baselines[target.file]))
        for target in found
        if baselines[target.file].problem is None
        for mutant, approval in zip(target.mutants, target.ids, strict=True)
    ]
    outcomes = _each(trees, jobs, lambda job: _try(trees, job))
    return _confirmed(trees, found, outcomes, baselines)


def run(context: Context, line: str, found: Sequence[Target]) -> Findings:
    """Test every mutant of `found` in a pool of throwaway trees of HEAD: at most
    `mutation.workers` trees and no more than the usable CPUs, each test run held to its share
    of the CPUs. The tests of each target first run once without a mutant, which sets the time
    limit of its mutants. Every tree is removed afterwards, also when an exception breaks the
    run off: every test run is stopped first."""
    settings = context.settings
    total = sum(len(target.mutants) for target in found)
    cpus = workers.usable_cpus()
    count = max(1, min(cpus, settings.mutation.workers, total))
    share = max(1, cpus // count)
    capped, env = workers.capped(line, context.root, share)
    mutant_capped, _ = workers.capped(workers.fail_fast(line, context.root), context.root, share)
    deadline = time.monotonic() + settings.mutation.timeout_sec
    texts = {target.file: target.text for target in found}
    names: list[str] = []
    try:
        made = mutation_trees.open_trees(context.root, settings, texts, count, names)
        stale = _stale_links(context, made[0], found)
        free: Queue[Path] = Queue()
        for tree in made:
            free.put(tree)
        envs = {tree: {**env, **_ENV, **_tree_env(context, tree)} for tree in made}
        trees = Trees(context, capped, envs, free, deadline, Groups(), mutant_capped)
        return mutate(trees, found, stale)
    finally:
        mutation_trees.remove_trees(context.root, names, settings.dep_dirs)


def _tree_env(context: Context, tree: Path) -> dict[str, str]:
    return git_ops.tree_env(context.root, tree, context.settings.dep_dirs)


def _stale_links(context: Context, tree: Path, found: Sequence[Target]) -> dict[str, str]:
    dep_dirs = context.settings.dep_dirs
    links = {t.file: mutation_trees.stale_link(context.root, tree, t.file, dep_dirs) for t in found}
    return {file: link for file, link in links.items() if link is not None}


def _listed(entries: Sequence[str]) -> str:
    more = [f"and {len(entries) - SHOWN} more"] if len(entries) > SHOWN else []
    return ", ".join([*entries[:SHOWN], *more])


def _shown(outcome: Outcome) -> str:
    mutant = outcome.mutant
    change = f"{_shown_code(mutant.original)} -> {_shown_code(mutant.replacement)}"
    note = _NOTES[outcome.status]
    return f"{outcome.file}:{mutant.line}: {change}{note} [{outcome.approval}]"


def _fact(outcome: Outcome, approved: frozenset[str]) -> dict[str, object]:
    mutant = outcome.mutant
    return {
        "file": outcome.file,
        "line": mutant.line,
        "kind": mutant.kind,
        "original": secret_scan.redact(mutant.original),
        "replacement": secret_scan.redact(mutant.replacement),
        "status": outcome.status,
        "approval": outcome.approval,
        "approved": outcome.approval in approved,
    }


def _untested(found: Sequence[Target], findings: Findings) -> int:
    cut = sum(len(t.mutants) for t in found if findings.baselines[t.file].problem == UNTESTED)
    return cut + sum(outcome.status == UNTESTED for outcome in findings.outcomes)


def _tests(target: Target) -> str:
    return f" ({', '.join(target.tests)})" if target.tests else ""


def _unjudged_line(target: Target, problem: str) -> str:
    where = "" if problem == NO_TESTS else f" {IN_TREE}"
    count = many(len(target.mutants), "mutant")
    return f"{count} of {target.file} not tested: {problem}{where}{_tests(target)}"


def _setup(problem: str | None) -> bool:
    return problem not in (None, UNTESTED, NO_TESTS) and not problem.startswith(STALE)


def _setup_note(context: Context, failing: Sequence[Target]) -> list[str]:
    """What the trees lack that the tests of `failing` may need: a dependency folder of the
    checkout beside them that depDirs does not list, or else a file git ignores."""
    if not failing:
        return []
    files = [file for target in failing for file in (target.file, *target.tests)]
    dep_dirs = context.settings.dep_dirs
    folders = mutation_trees.missing_dep_dirs(context.root, files, dep_dirs)
    if not folders:
        return [SETUP_NOTE]
    them = "it" if len(folders) == 1 else "them"
    return [DEPS_NOTE.format(folders=", ".join(folders), them=them)]


def _unjudged(context: Context, found: Sequence[Target], findings: Findings) -> list[str]:
    lines = [
        _unjudged_line(target, problem)
        for target in found
        if (problem := findings.baselines[target.file].problem) not in (None, UNTESTED)
    ]
    failing = [t for t in found if _setup(findings.baselines[t.file].problem)]
    return [*lines, *_setup_note(context, failing)]


def _unconfirmed(found: Sequence[Target], findings: Findings) -> list[str]:
    lines: list[str] = []
    for target in found:
        count = sum(o.status == UNCONFIRMED and o.file == target.file for o in findings.outcomes)
        if count:
            problem = findings.rechecks[target.file].problem
            lines.append(
                f"{many(count, 'mutant')} of {target.file} not tested: {problem} {IN_TREE} once "
                f"its mutants ran there, so their kills do not count{_tests(target)}"
            )
    return lines


def _output(found: Sequence[Target], findings: Findings) -> str | None:
    runs = [
        (target.file, run)
        for target in found
        for run in (findings.baselines[target.file], findings.rechecks.get(target.file))
        if run is not None and _setup(run.problem) and run.output.strip()
    ]
    return "\n".join(f"{file}:\n{run.output}" for file, run in runs) or None


def _not_killed(failing: Sequence[Outcome], total: int) -> list[str]:
    if not failing:
        return []
    listed = _listed([_shown(outcome) for outcome in failing])
    return [f"{len(failing)} of {many(total, 'mutant')} not killed: {listed}"]


def _out_of_time(untested: int, timeout: int) -> list[str]:
    if not untested:
        return []
    return [f"{many(untested, 'mutant')} not tested: mutation.timeoutSec ({timeout}s) ran out"]


def _killed(outcomes: Sequence[Outcome]) -> str:
    killed = sum(outcome.status in _KILLS for outcome in outcomes)
    timed_out = sum(outcome.status == TIMED_OUT for outcome in outcomes)
    late = f" ({timed_out} by running past their time limit)" if timed_out else ""
    return f"{killed} killed{late}"


def verdict(scope: Scope, found: Sequence[Target], findings: Findings) -> Result:
    """The check's result on what `run` found: it fails for a mutant no test killed that the
    user did not approve, for a target whose tests cannot judge a mutant, for kills a tree's
    tests cannot confirm and for mutants the time limit left untested. A mutant whose test run
    goes on past its time limit counts as killed: the change made the code hang."""
    outcomes = findings.outcomes
    total = sum(len(target.mutants) for target in found)
    left = [o for o in outcomes if o.status not in (*_KILLS, UNTESTED, UNCONFIRMED)]
    used = tuple(dict.fromkeys(o.approval for o in left if o.approval in scope.approved))
    failing = [o for o in left if o.approval not in scope.approved]
    untested = _untested(found, findings)
    timeout = scope.context.settings.mutation.timeout_sec
    problems = [
        *_not_killed(failing, total),
        *_unjudged(scope.context, found, findings),
        *_unconfirmed(found, findings),
        *_out_of_time(untested, timeout),
    ]
    facts = {
        "total": total,
        "killed": sum(outcome.status in _KILLS for outcome in outcomes),
        "timedOut": sum(outcome.status == TIMED_OUT for outcome in outcomes),
        "untested": untested,
        "unconfirmed": sum(outcome.status == UNCONFIRMED for outcome in outcomes),
        "mutants": [_fact(o, scope.approved) for o in left],
    }
    if problems:
        output = _output(found, findings)
        return Result(NAME, "fail", "; ".join(problems), output, used, facts)
    kept = f", {len(used)} approved" if used else ""
    files = many(len(found), "file")
    detail = f"{many(total, 'mutant')} in {files}: {_killed(outcomes)}{kept}"
    return Result(NAME, "pass", detail, approvals=used, facts=facts)


def check(scope: Scope, lines: Lines) -> Result:
    """Every mutant of the changed lines of the product code is killed by the tests about its
    file, or approved by the user as one no test can catch."""
    context = scope.context
    line = scenario_line(context)
    if line is None:
        return Result(NAME, "skip", NO_COMMAND)
    if not lines:
        return Result(NAME, "skip", "no added line in a changed source file")
    try:
        found = targets(context, lines)
    except ast_engine.SyntaxEngineError as error:
        return ast_engine.failed_check(NAME, error)
    if not found:
        return Result(NAME, "pass", "no code to mutate on the changed lines")
    return verdict(scope, found, run(context, line, found))
