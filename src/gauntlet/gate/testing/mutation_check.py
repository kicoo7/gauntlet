"""The gate's `mutation` check. It makes one small change at a time to the changed lines of
the product code, such as `>=` into `>`, runs the tests about that file on each change in a
throwaway tree of HEAD and wants every change caught: a test that still passes on a broken
line does not test it."""

import secrets
import time
from collections import Counter
from collections.abc import Callable, Iterable, Mapping, Sequence
from collections.abc import Set as AbstractSet
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field, replace
from itertools import chain
from pathlib import Path
from queue import Queue
from threading import Event, Lock
from typing import NamedTuple

from gauntlet.core import git_ops, workers
from gauntlet.core.errors import UsageError
from gauntlet.gate import ast_engine, related
from gauntlet.gate.ast_engine import Edge, Mutant
from gauntlet.gate.gate_checks import (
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
from gauntlet.gate.static import dep_checks, secret_scan
from gauntlet.gate.testing import mutation_trees, suite_reports
from gauntlet.gate.testing.anticheat import Scope, many
from gauntlet.gate.testing.suite_reports import Report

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
UNJUDGED = "unjudged"
NO_PASS = "its tests ran no test"
# A stage of at most this many test files runs in one process, as a mutant's stage does.
SOLO = 2
_POLL = 0.05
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
type _OptFiles = Sequence[str] | None
type _OptGraph = related.Graph | None
type Stage = tuple[str, ...]
type _Pair = tuple[AbstractSet[str], AbstractSet[str]]
type _Need = tuple[AbstractSet[str], AbstractSet[str], AbstractSet[Stage]]
type _Reqs = Mapping[str, _Pair | _Need] | None
type _Bases = Mapping[str, Baseline]
type _Key = tuple[Stage, str]
type _OneReqs = dict[str, tuple[dict[str, None], set[str], dict[Stage, float], dict[Stage, None]]]


@dataclass(frozen=True)
class Target:
    """One changed file to mutate: its text in the checkout, the tests about it, its mutants,
    the approval id of each mutant and the stages its tests run in on a mutant, `(tests,)`
    when none are given."""

    file: str
    text: str
    tests: tuple[str, ...]
    mutants: tuple[Mutant, ...]
    ids: tuple[str, ...]
    stages: tuple[Stage, ...] = ()


class Baseline(NamedTuple):
    """A run of tests without a mutant: how long it took, why those tests cannot judge a
    mutant, `untested` when the time ran out first, what to show of the run (the failures its
    report holds and what it printed), and whether a test of it passed."""

    seconds: float
    problem: str | None = None
    output: str = ""
    passed: bool = True


class Outcome(NamedTuple):
    """What became of one mutant: `status` is one of `killed`, `timed out` (which kills it
    too), `survived`, `no report`, `not started`, `untested` and `unconfirmed`. `tree` is
    the tree its test run took place in."""

    file: str
    mutant: Mutant
    status: str
    approval: str
    tree: Path | None = None
    kill_files: tuple[str, ...] = ()
    failed_files: tuple[str, ...] = ()
    baseline: Baseline | None = None
    stage: Stage = ()


class Findings(NamedTuple):
    """What `run` found: the outcome of each mutant tried, the run of each target's tests
    without a mutant, and the files whose tests no longer pass without a mutant in a tree
    once its mutants ran there, with that run."""

    outcomes: list[Outcome]
    baselines: dict[str, Baseline]
    rechecks: dict[str, Baseline]


@dataclass
class Lazy:
    """What the runs of one `mutate` share: the baseline of each (stage, command line) a
    mutant reached, measured once, the runs measuring one, the spec that last killed a mutant
    of each file, and the files whose spec of that kind does not pass alone."""

    lock: Lock = field(default_factory=Lock)
    found: dict[_Key, Baseline] = field(default_factory=dict[_Key, Baseline])
    going: dict[_Key, Event] = field(default_factory=dict[_Key, Event])
    killers: dict[str, str] = field(default_factory=dict[str, str])
    off: set[str] = field(default_factory=set[str])


@dataclass(frozen=True)
class Trees:
    """The throwaway trees the test runs share, each used by one run at a time, the command
    line of a run, the environment of a run in each tree, the moment the check runs out of
    time, the process groups of the runs going on and the file of every target, which a
    reset of a tree keeps even when git does not track it."""

    context: Context
    line: str
    envs: Mapping[Path, Mapping[str, str]]
    free: Queue[Path]
    deadline: float
    groups: Groups
    mutant_line: str = ""
    raw_line: str = ""
    solo_line: str = ""
    solo_mutant_line: str = ""
    targets: tuple[str, ...] = ()
    lazy: Lazy = field(default_factory=Lazy, compare=False)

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


def targets(
    context: Context, lines: Lines, files: _OptFiles = None, graph: _OptGraph = None
) -> list[Target]:
    """The files to mutate, each with its mutants and the tests about it: the related test
    files, or every changed test file when none is related. `lines` are the changed lines of
    the product files, as the coverage check takes them. Raises SyntaxEngineError for a file
    that does not parse."""
    found = _mutants(context, lines)
    if not found:
        return []
    stages = _stager(context, files, graph)
    return [_target(file, text, made, stages(file)) for file, (text, made) in found.items()]


def _stager(
    context: Context, files: _OptFiles, graph: _OptGraph
) -> Callable[[str], tuple[Stage, ...]]:
    """The stages of the tests about a file, or every changed test file when none is related."""
    files = list(files) if files is not None else dep_checks.source_files(context)
    is_test = matches_any(context.settings.test_globs)
    graph = graph if graph is not None else related.importers(context.root, files)
    promoted = _promoted(context, files, graph)
    every = (tuple(context.tests),) if context.tests else ()
    return lambda file: (
        related.staged_specs(context.root, file, files, is_test, graph, promoted) or every
    )


def _target(file: str, text: str, mutants: Sequence[Mutant], stages: tuple[Stage, ...]) -> Target:
    tests = tuple(spec for stage in stages for spec in stage)
    return Target(file, text, tests, tuple(mutants), tuple(approvals(file, mutants)), stages)


def _promoted(context: Context, files: Sequence[str], graph: related.Graph) -> frozenset[str]:
    """The test-support files product code imports at run time, read off the import graph,
    as the coverage check takes them."""
    edges = tuple(Edge(source, target, "", 0) for target, by in graph.items() for source in by)
    scan = dep_checks.ImportScan(edges, {}, frozenset(files))
    return dep_checks.promoted_from_edges(context.root, context.settings, files, scan)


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
        return Ran(timed, suite_reports.read(out, tree))
    except (OSError, ValueError):
        return Ran(timed, None)


def _reset(trees: Trees, tree: Path, target: Target) -> None:
    with trees.groups.held() as going:
        if going:
            mutation_trees.write(tree, target.file, target.text)
            mutation_trees.clean(tree, trees.context.settings, trees.targets)


def run_at(
    trees: Trees,
    tree: Path,
    target: Target,
    text: str,
    timeout: float,
    line: str | None = None,
    tests: Sequence[str] | None = None,
) -> Ran:
    """Run the target's tests, or `tests`, in `tree` with the target file holding `text`, and
    leave the tree with the file as it was and nothing git does not track that the run made.
    Once the runs are stopped, the tree is no longer touched: it is being removed."""
    with trees.groups.held() as going:
        if not going:
            return Ran(None, None)
        mutation_trees.write(tree, target.file, text)
    try:
        return _report(trees, tree, target.tests if tests is None else tests, timeout, line)
    finally:
        _reset(trees, tree, target)


def _run_in(
    trees: Trees,
    target: Target,
    text: str,
    timeout: float,
    line: str | None = None,
    tests: Sequence[str] | None = None,
) -> tuple[Ran, Path]:
    tree = trees.free.get()
    try:
        return run_at(trees, tree, target, text, timeout, line, tests), tree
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
        return NO_PASS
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


def _stages(target: Target) -> tuple[Stage, ...]:
    return target.stages or ((target.tests,) if target.tests else ())


def stage_lines(trees: Trees, stage: Stage) -> tuple[str, str]:
    """(the command line of a run of `stage` without a mutant, of one with a mutant): in one
    process for a stage of at most `SOLO` files, else on the trees' share of the CPUs."""
    if len(stage) <= SOLO and trees.solo_line:
        return trees.solo_line, trees.solo_mutant_line or trees.solo_line
    return trees.line, trees.mutant_line or trees.line


def _measure(trees: Trees, target: Target, stage: Stage, line: str) -> Baseline:
    """A stage that passes without running a test can still judge a mutant: what its target
    needs is a test that passes in one of its stages."""
    if trees.left() <= 0:
        return Baseline(0.0, UNTESTED)
    ran, _ = _run_in(trees, target, target.text, trees.left(), line, stage)
    found = _measured(ran, cut_short=True)
    return found._replace(problem=None, passed=False) if found.problem == NO_PASS else found


def _claim(lazy: Lazy, key: _Key) -> tuple[Baseline | None, Event, bool]:
    with lazy.lock:
        found = lazy.found.get(key)
        mine = found is None and key not in lazy.going
        return found, lazy.going.setdefault(key, Event()), mine


def _await(trees: Trees, key: _Key, event: Event) -> Baseline:
    """The baseline another thread measures, waited for without holding a tree: no longer
    than the check has time left, and not once the runs are stopped."""
    while not event.wait(max(0.0, min(_POLL, trees.left()))):
        with trees.groups.held() as going:
            if not going or trees.left() <= 0:
                return Baseline(0.0, UNTESTED)
    with trees.lazy.lock:
        return trees.lazy.found.get(key, Baseline(0.0, UNTESTED))


def stage_baseline(trees: Trees, target: Target, stage: Stage, line: str) -> Baseline:
    """The run of `stage` without a mutant on the command `line`, measured once for each
    (stage, line) and shared by every target and thread that reaches it."""
    key = (stage, line)
    found, event, mine = _claim(trees.lazy, key)
    if found is not None:
        return found
    if not mine:
        return _await(trees, key, event)
    try:
        found = _measure(trees, target, stage, line)
        with trees.lazy.lock:
            trees.lazy.found[key] = found
        return found
    finally:
        event.set()


def _baseline(trees: Trees, target: Target, link: str | None) -> Baseline:
    stages = _stages(target)
    if not stages:
        return Baseline(0.0, NO_TESTS)
    if link is not None:
        return Baseline(0.0, _stale(link))
    return stage_baseline(trees, target, stages[0], stage_lines(trees, stages[0])[0])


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


def _allowed(names: Iterable[str], allowed: set[str], fallback: tuple[str, ...]) -> tuple[str, ...]:
    return tuple(dict.fromkeys(f for f in names if f in allowed)) or fallback


def _kill_files(tests: Stage, ran: Ran, found: str) -> tuple[tuple[str, ...], tuple[str, ...]]:
    if found not in _KILLS:
        return (), ()
    if found == TIMED_OUT or ran.report is None:
        return tests, tests
    allowed = set(tests)
    executed = _allowed(ran.report.files, allowed, tests)
    return executed, _allowed(suite_reports.failed_files(ran.report), allowed, executed)


def _try_at(trees: Trees, job: Job, stage: Stage, base: Baseline) -> Outcome:
    """The run of the mutant on one stage, held to the limit of that stage's own baseline."""
    target, mutant, approval, _ = job
    left, most = trees.left(), limit(base)
    if left <= 0:
        return Outcome(target.file, mutant, UNTESTED, approval)
    line = stage_lines(trees, stage)[1]
    ran, tree = _run_in(trees, target, mutant.apply(), min(most, left), line, stage)
    found = status(ran)
    if found == TIMED_OUT and left < most:
        return Outcome(target.file, mutant, UNTESTED, approval, tree)
    ex, fl = _kill_files(stage, ran, found)
    if found == KILLED:
        with trees.lazy.lock:
            trees.lazy.killers[target.file] = fl[0]
    return Outcome(target.file, mutant, found, approval, tree, ex, fl, base, stage)


def _prestage(trees: Trees, target: Target, stages: Sequence[Stage]) -> Stage | None:
    """The spec that last killed a mutant of the target's file, as a stage of its own."""
    with trees.lazy.lock:
        killer = trees.lazy.killers.get(target.file)
        off = target.file in trees.lazy.off
    if killer is None or off or (killer,) in stages:
        return None
    return (killer,)


def _try_pre(trees: Trees, job: Job, pre: Stage) -> Outcome | None:
    """A kill by the pre-stage, run alone on its own baseline; once that spec does not pass
    alone, its file runs no pre-stage again."""
    base = stage_baseline(trees, job.target, pre, stage_lines(trees, pre)[0])
    if base.problem is not None or not base.passed:
        with trees.lazy.lock:
            trees.lazy.off.add(job.target.file)
        return None
    found = _try_at(trees, job, pre, base)
    return found if found.status in _KILLS else None


def _try_stages(trees: Trees, job: Job, stages: Sequence[Stage]) -> Outcome:
    """The mutant through each stage in turn until one does not pass: it survives only when
    every stage passes, and a stage that cannot judge it leaves it unjudged."""
    passed = False
    for stage in stages:
        base = stage_baseline(trees, job.target, stage, stage_lines(trees, stage)[0])
        if base.problem is not None:
            return _cannot_judge(job, stage, base)
        passed = passed or base.passed
        outcome = _try_at(trees, job, stage, base)
        if outcome.status != SURVIVED:
            return outcome
    return _every_stage_passed(job, passed)


def _cannot_judge(job: Job, stage: Stage, base: Baseline) -> Outcome:
    found = UNTESTED if base.problem == UNTESTED else UNJUDGED
    return Outcome(job.target.file, job.mutant, found, job.approval, baseline=base, stage=stage)


def _every_stage_passed(job: Job, passed: bool) -> Outcome:
    """A survivor when a test passed in one of the stages, else unjudged: no test ran."""
    if passed:
        return Outcome(job.target.file, job.mutant, SURVIVED, job.approval)
    blind = Baseline(0.0, NO_PASS)
    return Outcome(job.target.file, job.mutant, UNJUDGED, job.approval, baseline=blind)


def _try(trees: Trees, job: Job) -> Outcome:
    stages = _stages(job.target)
    pre = _prestage(trees, job.target, stages)
    if pre is not None and (found := _try_pre(trees, job, pre)) is not None:
        return found
    return _try_stages(trees, job, stages)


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


def _recheck_ran(
    trees: Trees, tree: Path, checked: Sequence[Target], kill_files: _OptFiles, timeout: float
) -> Ran:
    with trees.groups.held() as going:
        if not going:
            return Ran(None, None)
    raw = kill_files or (f for t in checked for f in t.tests)
    return _report(trees, tree, tuple(dict.fromkeys(raw)), timeout)


def _bad_files(ran: Ran, found: Baseline) -> set[str] | None:
    if ran.timed is None or ran.timed.code is None or ran.report is None:
        return None
    bad = set(suite_reports.failed_files(ran.report))
    return None if found.problem is not None and not bad else bad


def _target_err(
    t: Target, ran: Ran, bad: set[str], passed: set[str], reqs: _Reqs, found: Baseline
) -> Baseline | None:
    if bad & set(t.tests):
        return found
    assert ran.report is not None and ran.timed is not None
    if _holds(set(ran.report.files), passed, _need(t, reqs)):
        return None
    return Baseline(ran.timed.seconds, NO_PASS, _printed(ran))


def _holds(files: AbstractSet[str], passed: AbstractSet[str], need: _Need) -> bool:
    """Whether a recheck that reported `files` and passed a test in `passed` holds `need`."""
    executed, failed, late = need
    return executed <= files and failed <= passed and all(passed & set(st) for st in late)


def _need(t: Target, reqs: _Reqs) -> _Need:
    """What the recheck must hold for `t`: (the specs it must report, the specs that must each
    pass a test, the timed-out stages that must each pass a test in one of their specs). A
    target without an entry needs its every test reported and passed."""
    tests, no_stages = set(t.tests), frozenset[Stage]()
    found = reqs.get(t.file) if reqs else None
    if found is None:
        return tests, tests, no_stages
    return found if len(found) == 3 else (*found, no_stages)


def _per_target(
    checked: Sequence[Target], ran: Ran, bad: set[str], found: Baseline, reqs: _Reqs
) -> dict[str, Baseline]:
    assert ran.report is not None
    passed = {c.file for c in ran.report.tests if c.status == "passed"}
    return {t.file: e for t in checked if (e := _target_err(t, ran, bad, passed, reqs, found))}


def _recheck_failed(
    checked: Sequence[Target], ran: Ran, cut: bool, reqs: _Reqs = None
) -> dict[str, Baseline]:
    found = _measured(ran, cut)
    bad = _bad_files(ran, found)
    if bad is None or (bad - {f for t in checked for f in t.tests}):
        return {t.file: found for t in checked}
    return _per_target(checked, ran, bad, found, reqs)


def recheck(
    trees: Trees,
    tree: Path,
    checked: Sequence[Target],
    baselines: _Bases,
    kill_files: _OptFiles = None,
    reqs: _Reqs = None,
) -> dict[str, Baseline]:
    """Run deduplicated executed killing specs unmutated in `tree`, returning failing runs. Each
    entry of `reqs` is (the specs to report, the specs to pass), and may add the timed-out
    stages that need a passed test in one of their specs."""
    most, left = sum(limit(baselines[t.file]) for t in checked), trees.left()
    if left <= 0:
        return {t.file: Baseline(0.0, UNTESTED) for t in checked}
    ran = _recheck_ran(trees, tree, checked, kill_files, min(most, left))
    return _recheck_failed(checked, ran, left < most, reqs)


def _dropped(outcome: Outcome, failed: Mapping[Path, Mapping[str, Baseline]]) -> Outcome:
    found = failed.get(outcome.tree) if outcome.tree else None
    if outcome.status not in _KILLS or not found or outcome.file not in found:
        return outcome
    cut = found[outcome.file].problem == UNTESTED
    return outcome._replace(status=UNTESTED if cut else UNCONFIRMED)


def _tree_kills(by_file: Mapping[str, Target], outcomes: Sequence[Outcome]) -> dict[Path, _OneReqs]:
    per_tree: dict[Path, _OneReqs] = {}
    for o in outcomes:
        if o.status in _KILLS and o.tree is not None:
            _note_kill(per_tree.setdefault(o.tree, {}), o, by_file[o.file].tests)
    return per_tree


def _note_kill(per_file: _OneReqs, o: Outcome, tests: Stage) -> None:
    """Note what the recheck needs for a kill: a `killed` one its executed specs reported and
    its failed specs passed, a `timed out` one a passed test in one spec of its stage."""
    ex = o.kill_files or tests
    seen, bad, secs, late = per_file.setdefault(o.file, ({}, set(), {}, {}))
    secs.update({o.stage: o.baseline.seconds} if o.baseline else {})
    if o.status == TIMED_OUT:
        late[ex] = None
        return
    seen.update(dict.fromkeys(ex))
    bad.update(o.failed_files or ex)


def _recheck_one(
    sc: Trees, by_f: Mapping[str, Target], base: _Bases, tree: Path, raw: _OneReqs
) -> tuple[Path, dict[str, Baseline]]:
    ran = (s for ex, _, _, late in raw.values() for s in (*ex, *chain.from_iterable(late)))
    specs = tuple(dict.fromkeys(ran))
    reqs = {f: (set(ex), fl, set(late)) for f, (ex, fl, _, late) in raw.items()}
    bases = {**base, **_staged(raw)}
    return tree, recheck(sc, tree, [by_f[f] for f in raw], bases, specs, reqs)


def _staged(raw: _OneReqs) -> dict[str, Baseline]:
    """Each file's recheck baseline: the summed seconds of the stages that killed its mutants."""
    return {f: Baseline(sum(secs.values())) for f, (_, _, secs, _) in raw.items() if secs}


def _run_rechecks(
    trees: Trees, found: Sequence[Target], outcomes: list[Outcome], base: _Bases
) -> dict[Path, dict[str, Baseline]]:
    by_f = {t.file: t for t in found}
    per_tree = _tree_kills(by_f, outcomes)
    if not per_tree:
        return {}
    share = max(1, workers.usable_cpus() // len(per_tree))
    line, env = workers.capped(trees.raw_line or trees.line, trees.context.root, share)
    sc = replace(trees, line=line, envs={t: {**e, **env} for t, e in trees.envs.items()})
    return dict(_each(trees, list(per_tree.items()), lambda p: _recheck_one(sc, by_f, base, *p)))


def _confirmed(
    trees: Trees, found: Sequence[Target], outcomes: list[Outcome], baselines: dict[str, Baseline]
) -> Findings:
    """Drop the kills of a tree whose tests no longer pass without a mutant once the mutants
    ran there: a test that fails on what earlier runs left behind kills every mutant. A
    `killed` mutant needs each of its failed specs to pass a test again; a `timed out` one
    needs a passed test in one spec of its stage, as a spec may only skip or hold no test."""
    failed = _run_rechecks(trees, found, outcomes, baselines)
    checks = list(failed.values())
    rechecks = {
        file: run for runs in checks for file, run in runs.items() if run.problem != UNTESTED
    }
    return Findings([_dropped(o, failed) for o in outcomes], baselines, rechecks)


def mutate(trees: Trees, found: Sequence[Target], stale: Mapping[str, str]) -> Findings:
    """Run the tests of each target once without a mutant, then on each mutant of the targets
    whose tests pass without one, then once more without a mutant in each tree a mutant was
    killed in. Each mutant runs on the spec that last killed one of its file's first, alone,
    then on each stage of its target's tests in turn, each judged by its own baseline."""
    trees = replace(trees, lazy=Lazy())
    measured = _each(trees, found, lambda target: _baseline(trees, target, stale.get(target.file)))
    baselines = {target.file: one for target, one in zip(found, measured, strict=True)}
    jobs = [
        Job(target, mutant, approval, limit(baselines[target.file]))
        for target in found
        if baselines[target.file].problem is None
        for mutant, approval in zip(target.mutants, target.ids, strict=True)
    ]
    outcomes = _each(trees, jobs, lambda job: _try(trees, job))
    _blame(baselines, outcomes)
    return _confirmed(trees, found, outcomes, baselines)


def _blame(baselines: dict[str, Baseline], outcomes: Sequence[Outcome]) -> None:
    """Show the stage run that could not judge a mutant as the run of its target's tests."""
    for o in outcomes:
        if o.status == UNJUDGED and o.baseline and baselines[o.file].problem is None:
            baselines[o.file] = o.baseline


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
    fast = workers.fail_fast(line, context.root)
    mutant_capped, _ = workers.capped(fast, context.root, share)
    solo, solo_mutant = (workers.capped(one, context.root, 1)[0] for one in (line, fast))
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
        trees = Trees(
            context,
            capped,
            envs,
            free,
            deadline,
            Groups(),
            mutant_capped,
            line,
            solo,
            solo_mutant,
            tuple(texts),
        )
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


def _unjudged_line(target: Target, problem: str, findings: Findings) -> str:
    where = "" if problem == NO_TESTS else f" {IN_TREE}"
    blind = sum(o.file == target.file and o.status == UNJUDGED for o in findings.outcomes)
    count = many(blind or len(target.mutants), "mutant")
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
        _unjudged_line(target, problem, findings)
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
    left = [o for o in outcomes if o.status not in (*_KILLS, UNTESTED, UNCONFIRMED, UNJUDGED)]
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


def check(scope: Scope, lines: Lines, files: _OptFiles = None, graph: _OptGraph = None) -> Result:
    """Every mutant of the changed lines of the product code is killed by the tests about its
    file, or approved by the user as one no test can catch."""
    context = scope.context
    line = scenario_line(context)
    if line is None:
        return Result(NAME, "skip", NO_COMMAND)
    if not lines:
        return Result(NAME, "skip", "no added line in a changed source file")
    try:
        found = targets(context, lines, files, graph)
    except ast_engine.SyntaxEngineError as error:
        return ast_engine.failed_check(NAME, error)
    if not found:
        return Result(NAME, "pass", "no code to mutate on the changed lines")
    return verdict(scope, found, run(context, line, found))
