"""The gate's `mutation` check. It makes one small change at a time to the changed lines of
the product code, such as `>=` into `>`, runs the tests about that file on each change in a
throwaway tree of HEAD and wants every change caught: a test that still passes on a broken
line does not test it."""

import secrets
import time
from collections.abc import Callable, Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor
from contextlib import suppress
from dataclasses import dataclass, replace
from pathlib import Path
from queue import Queue
from typing import NamedTuple

from gauntlet import ast_engine, dep_checks, git_ops, related, test_reports, workers
from gauntlet.anticheat import Scope, many
from gauntlet.ast_engine import Mutant
from gauntlet.errors import UsageError
from gauntlet.gate_checks import (
    Context,
    Result,
    Timed,
    expand,
    matches_any,
    placeholders,
    run_shell_timed,
)
from gauntlet.test_reports import Report

NAME = "mutation"
SHOWN = 20
MIN_TIMEOUT = 30.0
TIMEOUT_FACTOR = 3
KILLED = "killed"
SURVIVED = "survived"
TIMED_OUT = "timed out"
NO_REPORT = "no report"
NOT_STARTED = "not started"
UNTESTED = "untested"
_NOTES = {
    SURVIVED: "",
    TIMED_OUT: " (its test run timed out)",
    NO_REPORT: " (its test run wrote no readable report)",
    NOT_STARTED: " (its test run could not start)",
}
NO_COMMAND = "no commands.scenarioTest with {tests} and {out} configured"
# A source changed within the same second as its cached bytecode, and to the same size, would
# run as the cached version.
_ENV = {"PYTHONDONTWRITEBYTECODE": "1"}

type Lines = Mapping[str, Sequence[tuple[int, int]]]


@dataclass(frozen=True)
class Target:
    """One changed file to mutate: its text in the checkout, the tests about it and its
    mutants."""

    file: str
    text: str
    tests: tuple[str, ...]
    mutants: tuple[Mutant, ...]


class Outcome(NamedTuple):
    """What became of one mutant: `status` is one of `killed`, `survived`, `timed out`,
    `no report`, `not started` and `untested`."""

    file: str
    mutant: Mutant
    status: str


class Baseline(NamedTuple):
    """The run of a target's tests without a mutant: how long it took, and why those tests
    cannot judge a mutant, `untested` when the time ran out first."""

    seconds: float
    problem: str | None = None


@dataclass(frozen=True)
class Trees:
    """The throwaway trees the test runs share, each used by one run at a time, the command
    line and environment of a run and the moment the check runs out of time."""

    context: Context
    line: str
    env: Mapping[str, str]
    free: Queue[Path]
    deadline: float

    def left(self) -> float:
        return self.deadline - time.monotonic()


class Ran(NamedTuple):
    """One test run in a tree: None for a run that could not start, and the report it wrote,
    None when there is none to read."""

    timed: Timed | None
    report: Report | None


def scenario_line(context: Context) -> str | None:
    """`commands.scenarioTest` when it names `{tests}` and `{out}`, so that it runs given test
    files and writes a report."""
    line = context.settings.commands.scenario_test
    if line and {"tests", "out"} <= placeholders(line):
        return line
    return None


def _flat(text: str) -> str:
    return " ".join(text.split())


def approval(file: str, mutant: Mutant) -> str:
    """The id that approves a mutant the user accepts as one no test can catch."""
    return f"mutant:{file}:{mutant.line}:{_flat(mutant.original)}->{_flat(mutant.replacement)}"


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
        tests = related.related_specs(context.root, file, files, is_test, graph) or context.tests
        made.append(Target(file, text, tuple(tests), tuple(mutants)))
    return made


def _write(tree: Path, file: str, text: str) -> None:
    path = tree / file
    if not git_ops.existing_parent(path.parent).resolve().is_relative_to(tree.resolve()):
        raise UsageError(f"{file} leads out of the throwaway tree {tree}")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def _report(trees: Trees, tree: Path, tests: Sequence[str], timeout: float) -> Ran:
    context = trees.context
    out = context.scratch / f"{NAME}-{secrets.token_hex(4)}.json"
    expanded = expand(trees.line, replace(context, tests=tuple(tests)), out)
    try:
        timed = run_shell_timed(expanded, tree, context.settings.env_keep, timeout, trees.env)
    except UsageError:
        return Ran(None, None)
    try:
        return Ran(timed, test_reports.read(out, tree))
    except (OSError, ValueError):
        return Ran(timed, None)


def _run_in(trees: Trees, target: Target, text: str, timeout: float) -> Ran:
    """Run the target's tests in a free tree with the target file holding `text`, and give the
    tree back with the file as it was."""
    tree = trees.free.get()
    try:
        _write(tree, target.file, text)
        return _report(trees, tree, target.tests, timeout)
    finally:
        with suppress(OSError, UsageError):
            _write(tree, target.file, target.text)
        trees.free.put(tree)


def _failed(report: Report) -> bool:
    return bool(report.load_errors) or any(test.status == "failed" for test in report.tests)


def _judged(ran: Ran) -> str | None:
    """Why an unchanged run cannot judge a mutant, None when it can: its tests pass."""
    if ran.timed is None:
        return "its tests could not start"
    if ran.report is None:
        return "its tests wrote no readable report"
    if _failed(ran.report):
        return "its tests fail without a mutant"
    if not any(test.status == "passed" for test in ran.report.tests):
        return "its tests ran no test"
    return None


def _baseline(trees: Trees, target: Target) -> Baseline:
    if not target.tests:
        return Baseline(0.0, "no test file is about it")
    if trees.left() <= 0:
        return Baseline(0.0, UNTESTED)
    ran = _run_in(trees, target, target.text, trees.left())
    if ran.timed is not None and ran.timed.code is None:
        return Baseline(ran.timed.seconds, UNTESTED)
    return Baseline(ran.timed.seconds if ran.timed else 0.0, _judged(ran))


def status(ran: Ran) -> str:
    """What a test run on a mutant says of it. Only a readable report with a failed test, or a
    test file that did not load, kills it."""
    if ran.timed is None:
        return NOT_STARTED
    if ran.timed.code is None:
        return TIMED_OUT
    if ran.report is None:
        return NO_REPORT
    return KILLED if _failed(ran.report) else SURVIVED


def _try(trees: Trees, target: Target, mutant: Mutant, most: float) -> Outcome:
    left = trees.left()
    if left <= 0:
        return Outcome(target.file, mutant, UNTESTED)
    found = status(_run_in(trees, target, mutant.apply(), min(most, left)))
    cut_short = found == TIMED_OUT and left < most
    return Outcome(target.file, mutant, UNTESTED if cut_short else found)


def limit(found: Baseline) -> float:
    """How long a run on a mutant may take: three times the run without one, at least
    `MIN_TIMEOUT` seconds."""
    return max(MIN_TIMEOUT, TIMEOUT_FACTOR * found.seconds)


def _each[T, R](trees: Trees, items: Sequence[T], work: Callable[[T], R]) -> list[R]:
    pool = ThreadPoolExecutor(max_workers=trees.free.qsize(), thread_name_prefix=NAME)
    try:
        return list(pool.map(work, items))
    finally:
        pool.shutdown(wait=True, cancel_futures=True)


def mutate(trees: Trees, found: Sequence[Target]) -> tuple[list[Outcome], dict[str, Baseline]]:
    """Run the tests of each target once without a mutant, then on each mutant of the targets
    whose tests pass without one."""
    measured = _each(trees, found, lambda target: _baseline(trees, target))
    baselines = {target.file: one for target, one in zip(found, measured, strict=True)}
    jobs = [(t, m, limit(baselines[t.file])) for t in found for m in t.mutants]
    ready = [job for job in jobs if baselines[job[0].file].problem is None]
    return _each(trees, ready, lambda job: _try(trees, *job)), baselines


def _open(context: Context, found: Sequence[Target], count: int, names: list[str]) -> Queue[Path]:
    settings = context.settings
    head = git_ops.git("rev-parse", "HEAD", cwd=context.root).strip()
    free: Queue[Path] = Queue()
    for number in range(1, count + 1):
        name = f"gate-mutant-{number}-{secrets.token_hex(3)}"
        tree = git_ops.create_tree(context.root, head, name, settings.dep_dirs, settings.link_paths)
        names.append(name)
        for target in found:
            _write(tree, target.file, target.text)
        free.put(tree)
    return free


def run(
    context: Context, line: str, found: Sequence[Target]
) -> tuple[list[Outcome], dict[str, Baseline]]:
    """Test every mutant of `found` in a pool of throwaway trees of HEAD: at most
    `mutation.workers` trees and no more than the usable CPUs, each test run held to its share
    of the CPUs. The tests of each target first run once without a mutant, which sets the time
    limit of its mutants. Every tree is removed afterwards, also when a run breaks off."""
    settings = context.settings
    total = sum(len(target.mutants) for target in found)
    cpus = workers.usable_cpus()
    count = max(1, min(cpus, settings.mutation.workers, total))
    capped, env = workers.capped(line, context.root, max(1, cpus // count))
    deadline = time.monotonic() + settings.mutation.timeout_sec
    names: list[str] = []
    try:
        free = _open(context, found, count, names)
        return mutate(Trees(context, capped, {**env, **_ENV}, free, deadline), found)
    finally:
        for name in names:
            with suppress(UsageError, OSError):
                git_ops.remove_tree(context.root, name, settings.dep_dirs)


def _listed(entries: Sequence[str]) -> str:
    more = [f"and {len(entries) - SHOWN} more"] if len(entries) > SHOWN else []
    return ", ".join([*entries[:SHOWN], *more])


def _shown(outcome: Outcome) -> str:
    mutant = outcome.mutant
    change = f"{_flat(mutant.original)} -> {_flat(mutant.replacement)}"
    note = _NOTES[outcome.status]
    return f"{outcome.file}:{mutant.line}: {change}{note} [{approval(outcome.file, mutant)}]"


def _fact(outcome: Outcome, approved: frozenset[str]) -> dict[str, object]:
    mutant = outcome.mutant
    return {
        "file": outcome.file,
        "line": mutant.line,
        "kind": mutant.kind,
        "original": mutant.original,
        "replacement": mutant.replacement,
        "status": outcome.status,
        "approval": approval(outcome.file, mutant),
        "approved": approval(outcome.file, mutant) in approved,
    }


def _untested(
    found: Sequence[Target], outcomes: Sequence[Outcome], baselines: Mapping[str, Baseline]
) -> int:
    cut = sum(len(t.mutants) for t in found if baselines[t.file].problem == UNTESTED)
    return cut + sum(outcome.status == UNTESTED for outcome in outcomes)


def _unjudged(found: Sequence[Target], baselines: Mapping[str, Baseline]) -> list[str]:
    return [
        f"{many(len(t.mutants), 'mutant')} of {t.file} not tested: {problem}"
        + (f" ({', '.join(t.tests)})" if t.tests else "")
        for t in found
        if (problem := baselines[t.file].problem) not in (None, UNTESTED)
    ]


def _not_killed(failing: Sequence[Outcome], total: int) -> list[str]:
    if not failing:
        return []
    listed = _listed([_shown(outcome) for outcome in failing])
    return [f"{len(failing)} of {many(total, 'mutant')} not killed: {listed}"]


def _out_of_time(untested: int, timeout: int) -> list[str]:
    if not untested:
        return []
    return [f"{many(untested, 'mutant')} not tested: mutation.timeoutSec ({timeout}s) ran out"]


def verdict(
    scope: Scope,
    found: Sequence[Target],
    outcomes: Sequence[Outcome],
    baselines: Mapping[str, Baseline],
) -> Result:
    """The check's result on the outcomes of `run`: it fails for a mutant no test killed
    that the user did not approve, for a target whose tests cannot judge a mutant and for
    mutants the time limit left untested."""
    total = sum(len(target.mutants) for target in found)
    left = [o for o in outcomes if o.status not in (KILLED, UNTESTED)]
    ids = [approval(o.file, o.mutant) for o in left]
    used = tuple(dict.fromkeys(a for a in ids if a in scope.approved))
    failing = [o for o, a in zip(left, ids, strict=True) if a not in scope.approved]
    untested = _untested(found, outcomes, baselines)
    timeout = scope.context.settings.mutation.timeout_sec
    problems = [
        *_not_killed(failing, total),
        *_unjudged(found, baselines),
        *_out_of_time(untested, timeout),
    ]
    killed = sum(outcome.status == KILLED for outcome in outcomes)
    facts = {
        "total": total,
        "killed": killed,
        "untested": untested,
        "mutants": [_fact(o, scope.approved) for o in left],
    }
    if problems:
        return Result(NAME, "fail", "; ".join(problems), approvals=used, facts=facts)
    kept = f", {len(used)} approved" if used else ""
    detail = f"{many(total, 'mutant')} in {many(len(found), 'file')}: {killed} killed{kept}"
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
    outcomes, baselines = run(context, line, found)
    return verdict(scope, found, outcomes, baselines)
