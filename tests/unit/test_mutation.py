import json
import os
import shlex
import signal
import subprocess
import sys
import threading
import time
from collections.abc import Sequence
from pathlib import Path
from queue import Queue
from typing import cast

import pytest

from gauntlet.core import git_ops, workers
from gauntlet.core.config import Config
from gauntlet.core.errors import UsageError
from gauntlet.gate import ast_engine
from gauntlet.gate.ast_engine import Mutant
from gauntlet.gate.gate_checks import Context, Groups, Timed
from gauntlet.gate.testing import mutation_check
from gauntlet.gate.testing.mutation_check import Ran
from tests.conftest import Repo, Result, RunCli, trees
from tests.stories import approve, checks, only, publish, story, used, used_json
from tests.tools import RUNNER, lines, settings

DISCOUNT = "src/discount.ts"
SPEC = "src/discount.spec.ts"
BIG = "export const big = (total: number): boolean => total >= 100;\n"
STRONG = "// test keeps the boundary | src/discount.ts | total >= 100\n"
WEAK = "// test names the function | src/discount.ts | export const big\n"
ALONE = f"{RUNNER} {{out}} {{tests}}"
ID = "mutant:src/discount.ts:1:total >= 100#1:>=->>"
TWO = BIG + "export const large = (total: number): boolean => total >= 200;\n"
TWO_STRONG = STRONG + "// test keeps the other boundary | src/discount.ts | total >= 200\n"
MUTATED = "total > "
NO_COMMAND = "SKIP mutation: no commands.scenarioTest with {tests} and {out} configured"
IN_TREE = "in a throwaway tree of HEAD"
SETUP_NOTE = (
    "a throwaway tree holds what HEAD tracks and the linkPaths of .gauntlet.json, so a file the "
    "tests need that git ignores, such as generated code, is missing there unless linkPaths "
    "lists it"
)
SETUP_FIX = (
    "next: make the tests the failing 'mutation' check could not use pass on their own in a "
    "throwaway tree of HEAD, as its detail says, or stop and ask the user to set that up, then "
    "run gauntlet-next gate again"
)


def configured(repo: Repo, line: str = ALONE, **more: object) -> None:
    publish(repo, settings(commands={"scenarioTest": line}, **more))


def when_mutated(action: str, line: str = ALONE) -> str:
    """A test command that does `action` instead of running the tests while the discount file
    holds the mutant."""
    return f"if grep -q '{MUTATED}' {DISCOUNT}; then {action}; fi; {line}"


@pytest.fixture
def runs(tmp_path_factory: pytest.TempPathFactory, monkeypatch: pytest.MonkeyPatch) -> Path:
    log = tmp_path_factory.mktemp("log") / "runs.jsonl"
    monkeypatch.setenv("FAKE_RUNNER_LOG", str(log))
    return log


def recorded(log: Path) -> list[list[str]]:
    return [json.loads(line) for line in lines(log)]


def mutation(run_cli: RunCli, repo: Repo, *options: str) -> dict[str, object]:
    result = only(run_cli, repo, "mutation", "--json", *options)
    found = cast(list[dict[str, object]], json.loads(result.out)["checks"])
    return found[0]


def mutation_facts(result: Result) -> dict[str, object]:
    return cast(list[dict[str, object]], json.loads(result.out)["checks"])[0]


def entries(found: dict[str, object]) -> list[dict[str, object]]:
    return cast(list[dict[str, object]], found["mutants"])


def test_a_strong_boundary_test_kills_the_mutant(
    js_repo: Repo, run_cli: RunCli, runs: Path
) -> None:
    configured(js_repo)
    story(js_repo, {DISCOUNT: BIG, SPEC: STRONG})

    result = only(run_cli, js_repo, "mutation")

    assert result.code == 0
    assert result.out == "PASS mutation: 1 mutant in 1 file: 1 killed\n"
    assert recorded(runs) == [[SPEC], [SPEC], [SPEC]]
    assert trees(js_repo) == []
    assert js_repo.git("status", "--porcelain") == ""


def test_a_weak_test_lets_the_mutant_survive_and_names_file_line_and_change(
    js_repo: Repo, run_cli: RunCli
) -> None:
    configured(js_repo)
    story(js_repo, {DISCOUNT: BIG, SPEC: WEAK})

    result = only(run_cli, js_repo, "mutation")
    found = mutation(run_cli, js_repo)

    assert result.code == 1
    assert result.out == f"FAIL mutation: 1 of 1 mutant not killed: {DISCOUNT}:1: >= -> > [{ID}]\n"
    assert result.next_lines == [
        "next: write tests that fail on each mutant the failing 'mutation' check names, or stop "
        "and ask the user to approve a mutant no test can tell from the code, then run "
        "gauntlet-next gate again"
    ]
    assert found["mutants"] == [
        {
            "file": DISCOUNT,
            "line": 1,
            "kind": "comparison",
            "original": ">=",
            "replacement": ">",
            "status": "survived",
            "approval": ID,
            "approved": False,
        }
    ]
    assert (found["total"], found["killed"], found["untested"]) == (1, 0, 0)
    assert trees(js_repo) == []


def test_an_approved_surviving_mutant_passes_and_is_listed(js_repo: Repo, run_cli: RunCli) -> None:
    configured(js_repo)
    story(js_repo, {DISCOUNT: BIG, SPEC: WEAK})
    approve(js_repo, items=[ID])

    result = only(run_cli, js_repo, "mutation")
    as_json = only(run_cli, js_repo, "mutation", "--json")

    assert result.code == 0
    assert result.out.splitlines() == [
        "PASS mutation: 1 mutant in 1 file: 0 killed, 1 approved",
        *used(js_repo, ID),
    ]
    assert json.loads(as_json.out)["approvalsUsed"] == used_json(js_repo, ID)
    assert checks(as_json)["mutation"]["mutants"] == [
        {
            "file": DISCOUNT,
            "line": 1,
            "kind": "comparison",
            "original": ">=",
            "replacement": ">",
            "status": "survived",
            "approval": ID,
            "approved": True,
        }
    ]


def test_an_approval_of_a_killed_mutant_is_not_used(js_repo: Repo, run_cli: RunCli) -> None:
    configured(js_repo)
    story(js_repo, {DISCOUNT: BIG, SPEC: STRONG})
    approve(js_repo, items=[ID, "mutant:src/discount.ts:1:total >= 100#1:>->>="])

    result = only(run_cli, js_repo, "mutation", "--json")

    assert result.code == 0
    assert json.loads(result.out)["approvalsUsed"] == []
    assert checks(result)["mutation"]["mutants"] == []


def test_an_approval_lets_only_its_own_mutant_through(js_repo: Repo, run_cli: RunCli) -> None:
    configured(js_repo)
    two = BIG + "export const half = (total: number): number => total * 0.5;\n"
    story(js_repo, {DISCOUNT: two, SPEC: WEAK})
    approve(js_repo, items=[ID])

    result = only(run_cli, js_repo, "mutation")

    assert result.code == 1
    assert result.out.splitlines() == [
        f"FAIL mutation: 1 of 2 mutants not killed: {DISCOUNT}:2: * -> / "
        "[mutant:src/discount.ts:2:total * 0.5#1:*->/]",
        *used(js_repo, ID),
    ]


def test_a_failure_lists_at_most_20_mutants_and_json_lists_all(
    js_repo: Repo, run_cli: RunCli
) -> None:
    configured(js_repo)
    many = "".join(
        f"export const big{n} = (total: number): boolean => total >= {n};\n" for n in range(22)
    )
    story(js_repo, {DISCOUNT: many, SPEC: WEAK.replace("export const big", "export const big0")})

    result = only(run_cli, js_repo, "mutation")
    found = mutation(run_cli, js_repo)

    assert result.code == 1
    detail = result.out.splitlines()[0]
    assert detail.startswith("FAIL mutation: 22 of 22 mutants not killed: src/discount.ts:1: ")
    assert detail.count("[mutant:") == 20
    assert detail.endswith(
        f"{DISCOUNT}:20: >= -> > [mutant:src/discount.ts:20:total >= 19#1:>=->>], and 2 more"
    )
    assert [entry["line"] for entry in entries(found)] == list(range(1, 23))


def test_without_a_scenario_test_command_the_check_is_skipped(
    js_repo: Repo, run_cli: RunCli
) -> None:
    story(js_repo, {DISCOUNT: BIG, SPEC: WEAK})

    result = only(run_cli, js_repo, "mutation")

    assert (result.code, result.out) == (0, f"{NO_COMMAND}\n")


def test_a_scenario_test_command_without_out_is_skipped(js_repo: Repo, run_cli: RunCli) -> None:
    configured(js_repo, f"{RUNNER} report.json {{tests}}")
    story(js_repo, {DISCOUNT: BIG, SPEC: WEAK})

    assert only(run_cli, js_repo, "mutation").out == f"{NO_COMMAND}\n"


def test_a_story_without_an_added_source_line_is_skipped(js_repo: Repo, run_cli: RunCli) -> None:
    configured(js_repo)
    story(js_repo, {SPEC: WEAK, "README.md": "# Shop\n\nMore.\n"})

    result = only(run_cli, js_repo, "mutation")

    assert result.out == "SKIP mutation: no added line in a changed source file\n"


def test_changed_lines_without_code_to_mutate_pass(
    js_repo: Repo, run_cli: RunCli, runs: Path
) -> None:
    configured(js_repo)
    story(js_repo, {DISCOUNT: 'export const name = "shop";\n', SPEC: WEAK})

    result = only(run_cli, js_repo, "mutation")

    assert result.out == "PASS mutation: no code to mutate on the changed lines\n"
    assert recorded(runs) == []


def test_only_the_changed_lines_are_mutated(js_repo: Repo, run_cli: RunCli) -> None:
    configured(js_repo)
    publish(js_repo, {DISCOUNT: "export const half = (total: number): number => total * 0.5;\n"})
    story(
        js_repo,
        {
            DISCOUNT: "export const half = (total: number): number => total * 0.5;\n" + BIG,
            SPEC: STRONG.replace("total >= 100", "total >= 100;"),
        },
    )

    found = mutation(run_cli, js_repo)

    assert (found["status"], found["total"], found["killed"]) == ("pass", 1, 1)


def test_a_source_that_does_not_parse_fails_the_check(js_repo: Repo, run_cli: RunCli) -> None:
    configured(js_repo)
    story(js_repo, {DISCOUNT: "export const big = (total: number => total >= 100;\n", SPEC: WEAK})

    result = only(run_cli, js_repo, "mutation")

    assert result.code == 1
    assert result.out == f"FAIL mutation: {DISCOUNT} does not parse: syntax error on line 1\n"


def test_only_the_tests_about_the_mutated_file_run(
    js_repo: Repo, run_cli: RunCli, runs: Path
) -> None:
    configured(js_repo)
    other = "src/other.spec.ts"
    story(js_repo, {DISCOUNT: BIG, SPEC: STRONG, other: "// test fails | src/nothing.ts | x\n"})

    result = only(run_cli, js_repo, "mutation")

    assert result.code == 0
    assert recorded(runs) == [[SPEC], [SPEC], [SPEC]]


def test_without_a_related_test_every_changed_test_file_runs(
    js_repo: Repo, run_cli: RunCli, runs: Path
) -> None:
    configured(js_repo)
    unrelated = "src/checks/limits.spec.ts"
    story(js_repo, {DISCOUNT: BIG, unrelated: STRONG})

    result = only(run_cli, js_repo, "mutation")

    assert result.code == 0
    assert recorded(runs) == [[unrelated], [unrelated], [unrelated]]


def test_a_file_no_test_is_about_fails_without_running_anything(
    js_repo: Repo, run_cli: RunCli, runs: Path
) -> None:
    configured(js_repo)
    story(js_repo, {DISCOUNT: BIG})

    result = only(run_cli, js_repo, "mutation")

    assert result.code == 1
    assert result.out == (
        f"FAIL mutation: 1 mutant of {DISCOUNT} not tested: no test file is about it\n"
    )
    assert recorded(runs) == []


def test_tests_that_fail_without_a_mutant_cannot_judge_one_and_their_output_is_shown(
    js_repo: Repo, run_cli: RunCli, runs: Path
) -> None:
    printing = "; ".join(f"echo line {n}" for n in range(1, 46))
    configured(js_repo, f"{printing}; {ALONE}")
    story(js_repo, {DISCOUNT: BIG, SPEC: STRONG + "// test is broken | src/nothing.ts | x\n"})

    result = only(run_cli, js_repo, "mutation")
    found = mutation(run_cli, js_repo)

    assert result.code == 1
    detail, file, *output = result.out.splitlines()
    assert detail == (
        f"FAIL mutation: 1 mutant of {DISCOUNT} not tested: its tests fail without a mutant "
        f"{IN_TREE} ({SPEC}); {SETUP_NOTE}"
    )
    assert file == f"{DISCOUNT}:"
    assert output[:2] == [
        f"{SPEC}: is broken: Error: src/nothing.ts lacks x",
        "    at src/nothing.ts:1",
    ]
    assert len(output) == 42
    assert output[2] == "line 7"
    assert output[-1].startswith("ran 1 test files in ")
    assert cast(str, found["output"]).splitlines()[:-1] == [file, *output[:-1]]
    assert result.next_lines == [SETUP_FIX]
    assert recorded(runs) == [[SPEC], [SPEC]]


def test_tests_that_run_no_test_cannot_judge_a_mutant(js_repo: Repo, run_cli: RunCli) -> None:
    configured(js_repo)
    story(js_repo, {DISCOUNT: BIG, SPEC: "// skip later\n"})

    result = only(run_cli, js_repo, "mutation")

    assert result.out.splitlines()[0] == (
        f"FAIL mutation: 1 mutant of {DISCOUNT} not tested: its tests ran no test {IN_TREE} "
        f"({SPEC}); {SETUP_NOTE}"
    )
    assert result.next_lines == [SETUP_FIX]


def test_tests_that_write_no_report_cannot_judge_a_mutant(js_repo: Repo, run_cli: RunCli) -> None:
    configured(js_repo, "true {out} {tests}")
    story(js_repo, {DISCOUNT: BIG, SPEC: STRONG})

    result = only(run_cli, js_repo, "mutation")

    assert result.out == (
        f"FAIL mutation: 1 mutant of {DISCOUNT} not tested: its tests wrote no readable report "
        f"{IN_TREE} ({SPEC}); {SETUP_NOTE}\n"
    )


def test_a_test_run_that_cannot_start_never_counts_as_a_kill(
    js_repo: Repo, run_cli: RunCli, monkeypatch: pytest.MonkeyPatch
) -> None:
    configured(js_repo)
    story(js_repo, {DISCOUNT: BIG, SPEC: STRONG})

    def broken(*args: object) -> Timed:
        raise UsageError("the shell could not start")

    monkeypatch.setattr(mutation_check, "run_shell_timed", broken)
    result = only(run_cli, js_repo, "mutation")

    assert result.out == (
        f"FAIL mutation: 1 mutant of {DISCOUNT} not tested: its tests could not start {IN_TREE} "
        f"({SPEC}); {SETUP_NOTE}\n"
    )
    assert trees(js_repo) == []


def test_a_mutant_that_keeps_a_test_file_from_loading_is_killed(
    js_repo: Repo, run_cli: RunCli
) -> None:
    broken = "src/broken.spec.ts"
    configured(js_repo, when_mutated(f"{RUNNER} {{out}} {broken}; exit 1"))
    story(js_repo, {DISCOUNT: BIG, SPEC: WEAK, broken: "// needs src/nowhere.ts\n"})

    result = only(run_cli, js_repo, "mutation")

    assert result.out == "PASS mutation: 1 mutant in 1 file: 1 killed\n"


def test_each_file_gets_its_text_back_before_the_next_run_in_the_tree(
    js_repo: Repo, run_cli: RunCli
) -> None:
    configured(js_repo, mutation={"workers": 1})
    other = "src/other.ts"
    story(
        js_repo,
        {
            DISCOUNT: BIG,
            SPEC: STRONG,
            other: "export const small = (total: number): boolean => total < 10;\n",
            "src/other.spec.ts": STRONG + "// test names it | src/other.ts | small\n",
        },
    )

    result = only(run_cli, js_repo, "mutation")

    assert result.out == (
        "FAIL mutation: 1 of 2 mutants not killed: src/other.ts:1: < -> <= "
        "[mutant:src/other.ts:1:total < 10#1:<-><=]\n"
    )


def test_a_mutant_whose_run_cannot_start_is_not_killed() -> None:
    timed = Timed(1, "", 0.1)
    assert mutation_check.status(Ran(None, None)) == "not started"
    assert mutation_check.status(Ran(Timed(None, "", 9.0), None)) == "timed out"
    assert mutation_check.status(Ran(timed, None)) == "no report"


def test_a_runner_that_crashes_on_the_mutant_does_not_kill_it(
    js_repo: Repo, run_cli: RunCli
) -> None:
    configured(js_repo, when_mutated("echo crashed; exit 3"))
    story(js_repo, {DISCOUNT: BIG, SPEC: STRONG})

    result = only(run_cli, js_repo, "mutation")
    found = mutation(run_cli, js_repo)

    assert result.code == 1
    assert result.out == (
        f"FAIL mutation: 1 of 1 mutant not killed: {DISCOUNT}:1: >= -> > (its test run wrote no "
        f"readable report) [{ID}]\n"
    )
    assert [entry["status"] for entry in entries(found)] == ["no report"]


def test_a_mutant_that_makes_its_tests_hang_is_killed_and_the_detail_says_so(
    js_repo: Repo, run_cli: RunCli, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(mutation_check, "MIN_TIMEOUT", 0.5)
    configured(js_repo, when_mutated("sleep 20"))
    story(js_repo, {DISCOUNT: BIG, SPEC: WEAK})

    started = time.monotonic()
    result = only(run_cli, js_repo, "mutation")
    found = mutation(run_cli, js_repo)

    assert time.monotonic() - started < 15
    assert result.code == 0
    assert result.out == (
        "PASS mutation: 1 mutant in 1 file: 1 killed (1 by running past their time limit)\n"
    )
    assert (found["killed"], found["timedOut"], found["mutants"]) == (1, 1, [])
    assert trees(js_repo) == []


def test_the_time_limit_of_a_mutant_is_three_unmutated_runs(
    js_repo: Repo, run_cli: RunCli, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(mutation_check, "MIN_TIMEOUT", 0.1)
    configured(js_repo, when_mutated("sleep 1.2", f"sleep 1; {ALONE}"))
    story(js_repo, {DISCOUNT: BIG, SPEC: STRONG})

    result = only(run_cli, js_repo, "mutation")

    assert result.out == "PASS mutation: 1 mutant in 1 file: 1 killed\n"


def test_limits_of_a_mutant() -> None:
    assert mutation_check.limit(mutation_check.Baseline(2.0)) == 30.0
    assert mutation_check.limit(mutation_check.Baseline(20.0)) == 60.0


def test_mutants_left_when_the_time_runs_out_fail_the_check(js_repo: Repo, run_cli: RunCli) -> None:
    configured(js_repo, when_mutated("sleep 20"), mutation={"timeoutSec": 2})
    story(js_repo, {DISCOUNT: TWO, SPEC: TWO_STRONG})

    started = time.monotonic()
    result = only(run_cli, js_repo, "mutation")
    found = mutation(run_cli, js_repo)

    assert time.monotonic() - started < 15
    assert result.code == 1
    assert result.out == ("FAIL mutation: 2 mutants not tested: mutation.timeoutSec (2s) ran out\n")
    assert (found["untested"], found["killed"], found["mutants"]) == (2, 0, [])
    assert trees(js_repo) == []


def test_a_time_limit_spent_before_the_first_run_leaves_every_mutant_untested(
    js_repo: Repo, run_cli: RunCli
) -> None:
    configured(js_repo, f"sleep 20; {ALONE}", mutation={"timeoutSec": 1})
    story(js_repo, {DISCOUNT: BIG, SPEC: STRONG})

    started = time.monotonic()
    result = only(run_cli, js_repo, "mutation")

    assert time.monotonic() - started < 10
    assert result.out == "FAIL mutation: 1 mutant not tested: mutation.timeoutSec (1s) ran out\n"
    assert trees(js_repo) == []


def test_mutants_run_in_a_pool_of_trees_that_are_reused_and_removed(
    js_repo: Repo,
    run_cli: RunCli,
    tmp_path_factory: pytest.TempPathFactory,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(workers, "usable_cpus", lambda: 8)
    places = tmp_path_factory.mktemp("places") / "cwd.txt"
    configured(js_repo, f"pwd >> {shlex.quote(str(places))}; {ALONE}", mutation={"workers": 2})
    five = "".join(
        f"export const big{n} = (total: number): boolean => total >= {n}0;\n" for n in range(1, 6)
    )
    tests = "".join(f"// test {n} | {DISCOUNT} | total >= {n}0;\n" for n in range(1, 6))
    story(js_repo, {DISCOUNT: five, SPEC: tests})

    result = only(run_cli, js_repo, "mutation")

    folders = set(lines(places))
    assert result.out == "PASS mutation: 5 mutants in 1 file: 5 killed\n"
    assert len(lines(places)) == 8
    assert len(folders) == 2
    assert all(Path(folder).parent == git_ops.trees_dir(js_repo.root) for folder in folders)
    assert trees(js_repo) == []


def test_one_worker_runs_every_mutant_in_one_tree(
    js_repo: Repo,
    run_cli: RunCli,
    tmp_path_factory: pytest.TempPathFactory,
) -> None:
    places = tmp_path_factory.mktemp("places") / "cwd.txt"
    configured(js_repo, f"pwd >> {shlex.quote(str(places))}; {ALONE}", mutation={"workers": 1})
    story(js_repo, {DISCOUNT: TWO, SPEC: TWO_STRONG})

    only(run_cli, js_repo, "mutation")

    assert len(lines(places)) == 4
    assert len(set(lines(places))) == 1


def test_no_more_trees_than_the_cpus_allow(
    js_repo: Repo,
    run_cli: RunCli,
    tmp_path_factory: pytest.TempPathFactory,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(workers, "usable_cpus", lambda: 1)
    places = tmp_path_factory.mktemp("places") / "cwd.txt"
    configured(js_repo, f"pwd >> {shlex.quote(str(places))}; {ALONE}")
    story(js_repo, {DISCOUNT: TWO, SPEC: TWO_STRONG})

    only(run_cli, js_repo, "mutation")

    assert len(set(lines(places))) == 1


FAKE_VITEST = """\
import json, os, sys
sys.path.insert(0, {tests!r})
import fake_runner
kept = [arg for arg in sys.argv[1:] if not arg.startswith(("--maxWorkers", "--bail"))]
with open({log!r}, "a") as handle:
    handle.write(json.dumps([sys.argv[1:], os.environ.get("VITEST_MAX_THREADS"),
                             os.environ.get("PYTHONDONTWRITEBYTECODE")]) + "\\n")
sys.exit(fake_runner.main(kept))
"""


def test_each_test_run_gets_its_share_of_the_cpus(
    js_repo: Repo,
    run_cli: RunCli,
    tmp_path_factory: pytest.TempPathFactory,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(workers, "usable_cpus", lambda: 6)
    monkeypatch.delenv("PYTHONDONTWRITEBYTECODE", raising=False)
    folder = tmp_path_factory.mktemp("vitest").resolve()
    log = folder / "log.jsonl"
    program = folder / "vitest"
    source = FAKE_VITEST.format(tests=str(Path(__file__).parents[1]), log=str(log))
    program.write_text(f"#!{sys.executable}\n{source}", encoding="utf-8")
    program.chmod(0o755)
    configured(js_repo, f"{shlex.quote(str(program))} {{out}} {{tests}}", mutation={"workers": 2})
    story(js_repo, {DISCOUNT: TWO, SPEC: TWO_STRONG})

    result = only(run_cli, js_repo, "mutation")

    assert result.code == 0
    found = [json.loads(line) for line in lines(log)]
    assert len(found) == 5
    # A one-file stage runs in one process, within its share; each tree's recheck gets its
    # share of the CPUs.
    assert [args[-1] for args, _, _ in found] == ["--maxWorkers=1"] * 3 + ["--maxWorkers=3"] * 2
    assert all(threads == "3" for _, threads, _ in found)
    assert {dont for _, _, dont in found} == {"1"}


def test_trees_are_removed_when_a_run_breaks_off(
    js_repo: Repo, run_cli: RunCli, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(workers, "usable_cpus", lambda: 8)
    configured(js_repo, mutation={"workers": 3})
    story(js_repo, {DISCOUNT: BIG * 3, SPEC: STRONG})

    def broken(*args: object) -> object:
        assert len(trees(js_repo)) >= 3
        raise RuntimeError("the machine went away")

    monkeypatch.setattr(mutation_check, "mutate", broken)
    result = only(run_cli, js_repo, "mutation")

    assert result.code == 2
    assert "the machine went away" in result.err
    assert trees(js_repo) == []


def test_trees_are_removed_when_creating_one_fails(
    js_repo: Repo, run_cli: RunCli, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(workers, "usable_cpus", lambda: 8)
    configured(js_repo, mutation={"workers": 3})
    story(js_repo, {DISCOUNT: BIG * 3, SPEC: STRONG})
    create = git_ops.create_tree
    made: list[str] = []

    def second_fails(
        root: Path, commit: str, name: str, dep_dirs: Sequence[str], link_paths: Sequence[str]
    ) -> Path:
        if made:
            raise UsageError("no room for another tree")
        made.append(name)
        return create(root, commit, name, dep_dirs, link_paths)

    monkeypatch.setattr(git_ops, "create_tree", second_fails)
    result = only(run_cli, js_repo, "mutation")

    assert result.code == 2
    assert "no room for another tree" in result.err
    assert made and trees(js_repo) == []


def test_the_mutant_runs_on_the_checkout_text_and_the_tree_gets_it_back(
    js_repo: Repo, run_cli: RunCli, tmp_path_factory: pytest.TempPathFactory
) -> None:
    seen = tmp_path_factory.mktemp("seen") / "seen.txt"
    configured(
        js_repo, f"cat {DISCOUNT} >> {shlex.quote(str(seen))}; {ALONE}", mutation={"workers": 1}
    )
    story(js_repo, {DISCOUNT: TWO, SPEC: TWO_STRONG})

    only(run_cli, js_repo, "mutation")

    texts = lines(seen)
    big, large = TWO.splitlines()
    assert texts == [
        *(big, large),
        *(big.replace(">=", ">"), large),
        *(big, large.replace(">=", ">")),
        *(big, large),
    ]


def test_python_mutants_are_judged_from_junit_reports(python_repo: Repo, run_cli: RunCli) -> None:
    configured(python_repo, f"{RUNNER} --junit {{out}} {{tests}}")
    product = "src/shop/cart.py"
    shipping = (
        "def total(prices: list[float]) -> float:\n    return sum(prices)\n\n\n"
        "def free(total: float) -> bool:\n    return total >= 100\n"
    )
    weak = "# test returns | src/shop/cart.py | return total\n"
    story(python_repo, {product: shipping, "tests/test_cart.py": weak})

    found = mutation(run_cli, python_repo)

    assert found["status"] == "fail"
    assert (found["total"], found["killed"]) == (2, 1)
    assert found["detail"] == (
        "1 of 2 mutants not killed: src/shop/cart.py:6: >= -> > "
        "[mutant:src/shop/cart.py:6:total >= 100#1:>=->>]"
    )


def test_the_approval_id_holds_the_code_and_the_change_on_one_line() -> None:
    code = "compute(\n    a,\n    b)"
    mutant = Mutant(3, "return", code, "null", 0, 0, "", code)
    assert mutation_check.approvals("src/a.ts", [mutant]) == [
        "mutant:src/a.ts:3:compute( a, b)#1:compute( a, b)->null"
    ]


BOTH = "export const valid = (len: number, total: number): boolean => len >= 0 && total >= 100;\n"
EITHER = "export const either = (total: number): boolean => total >= 100 || total >= 100;\n"
NAMES_IT = "// test names it | src/discount.ts | export const\n"


def test_two_mutants_on_one_line_are_approved_one_at_a_time(js_repo: Repo, run_cli: RunCli) -> None:
    configured(js_repo)
    story(js_repo, {DISCOUNT: BOTH, SPEC: NAMES_IT})
    equivalent = "mutant:src/discount.ts:1:len >= 0#1:>=->>"
    approve(js_repo, items=[equivalent])

    result = only(run_cli, js_repo, "mutation")

    assert result.code == 1
    assert result.out.splitlines() == [
        f"FAIL mutation: 2 of 3 mutants not killed: {DISCOUNT}:1: && -> || "
        "[mutant:src/discount.ts:1:len >= 0 && total >= 100#1:&&->||], "
        f"{DISCOUNT}:1: >= -> > [mutant:src/discount.ts:1:total >= 100#1:>=->>]",
        *used(js_repo, equivalent),
    ]


def test_the_same_change_twice_in_the_same_code_on_one_line_has_two_ids(
    js_repo: Repo, run_cli: RunCli
) -> None:
    found = ast_engine.mutants(DISCOUNT, EITHER, [1])
    first = "mutant:src/discount.ts:1:total >= 100#1:>=->>"
    second = "mutant:src/discount.ts:1:total >= 100#2:>=->>"
    assert mutation_check.approvals(DISCOUNT, found) == [
        first,
        "mutant:src/discount.ts:1:total >= 100 || total >= 100#1:||->&&",
        second,
    ]
    configured(js_repo)
    story(js_repo, {DISCOUNT: EITHER, SPEC: NAMES_IT})
    approve(
        js_repo, items=[first, "mutant:src/discount.ts:1:total >= 100 || total >= 100#1:||->&&"]
    )

    result = only(run_cli, js_repo, "mutation")

    assert result.code == 1
    assert result.out.splitlines()[0] == (
        f"FAIL mutation: 1 of 3 mutants not killed: {DISCOUNT}:1: >= -> > [{second}]"
    )


def gone(group: int) -> bool:
    ends = time.monotonic() + 5
    while time.monotonic() < ends:
        try:
            os.killpg(group, 0)
        except ProcessLookupError:
            return True
        time.sleep(0.05)
    return False


def wait_for_runs(folder: Path, count: int, gate: subprocess.Popen[bytes]) -> None:
    ends = time.monotonic() + 30
    while len(list(folder.glob("*.pid"))) < count and time.monotonic() < ends:
        assert gate.poll() is None, gate.communicate()
        time.sleep(0.02)
    time.sleep(0.3)


@pytest.mark.parametrize("number", [signal.SIGTERM, signal.SIGINT], ids=["SIGTERM", "SIGINT"])
def test_a_signal_to_the_gate_stops_every_test_run_and_removes_the_trees(
    js_repo: Repo, tmp_path_factory: pytest.TempPathFactory, number: signal.Signals
) -> None:
    folder = tmp_path_factory.mktemp("groups")
    line = f"echo $$ > {shlex.quote(str(folder))}/$$.pid; sleep 30; {ALONE}"
    configured(js_repo, line, mutation={"workers": 2})
    other = {"src/other.ts": BIG, "src/other.spec.ts": STRONG}
    story(js_repo, {DISCOUNT: TWO, SPEC: TWO_STRONG, **other})
    program = "import sys; from gauntlet.cli import main; sys.exit(main(sys.argv[1:]))"
    gate = subprocess.Popen(
        [sys.executable, "-c", program, "gate", "--only", "mutation"],
        cwd=js_repo.root,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )
    wait_for_runs(folder, 2, gate)

    started = time.monotonic()
    gate.send_signal(number)
    _, err = gate.communicate(timeout=20)

    assert time.monotonic() - started < 15
    assert gate.returncode == 128 + int(number)
    assert f"next: interrupted by signal {int(number)}" in err.decode()
    groups = [int(path.stem) for path in folder.glob("*.pid")]
    assert len(groups) == 2
    assert all(gone(group) for group in groups)
    assert trees(js_repo) == []


def test_an_interruption_while_a_tree_is_made_leaves_no_tree(
    js_repo: Repo, run_cli: RunCli, monkeypatch: pytest.MonkeyPatch
) -> None:
    configured(js_repo)
    story(js_repo, {DISCOUNT: BIG, SPEC: STRONG})
    create = git_ops.create_tree

    def interrupted(
        root: Path, commit: str, name: str, dep_dirs: Sequence[str], link_paths: Sequence[str]
    ) -> Path:
        create(root, commit, name, dep_dirs, link_paths)
        raise KeyboardInterrupt

    monkeypatch.setattr(git_ops, "create_tree", interrupted)
    with pytest.raises(KeyboardInterrupt):
        only(run_cli, js_repo, "mutation")

    assert trees(js_repo) == []


def test_kills_do_not_count_when_the_tests_fail_without_a_mutant_once_its_mutants_ran(
    js_repo: Repo, run_cli: RunCli, tmp_path_factory: pytest.TempPathFactory
) -> None:
    state = tmp_path_factory.mktemp("state") / "state.txt"
    state.write_text("clean\n", encoding="utf-8")
    configured(js_repo, when_mutated(f"echo dirty > {shlex.quote(str(state))}"))
    story(js_repo, {DISCOUNT: BIG, SPEC: WEAK + f"// test starts clean | {state} | clean\n"})

    result = only(run_cli, js_repo, "mutation", "--json")

    found = checks(result)["mutation"]
    assert result.code == 1
    assert found["detail"] == (
        f"1 mutant of {DISCOUNT} not tested: its tests fail without a mutant {IN_TREE} once its "
        f"mutants ran there, so their kills do not count ({SPEC})"
    )
    assert found["output"].startswith(
        f"{DISCOUNT}:\n{SPEC}: starts clean: Error: {state} lacks clean"
    )
    assert (found["killed"], found["unconfirmed"], found["mutants"]) == (0, 1, [])
    assert result.next_lines == [SETUP_FIX]


def test_a_kill_by_a_hang_counts_only_when_the_tests_still_pass_in_that_tree(
    js_repo: Repo,
    run_cli: RunCli,
    tmp_path_factory: pytest.TempPathFactory,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(mutation_check, "MIN_TIMEOUT", 0.5)
    state = tmp_path_factory.mktemp("state") / "state.txt"
    state.write_text("clean\n", encoding="utf-8")
    configured(js_repo, when_mutated(f"echo dirty > {shlex.quote(str(state))}; sleep 20"))
    story(js_repo, {DISCOUNT: BIG, SPEC: WEAK + f"// test starts clean | {state} | clean\n"})

    result = only(run_cli, js_repo, "mutation", "--json")

    found = checks(result)["mutation"]
    assert result.code == 1
    assert (found["killed"], found["timedOut"], found["unconfirmed"]) == (0, 0, 1)


def test_files_a_test_run_leaves_are_gone_before_the_next_run(
    js_repo: Repo, run_cli: RunCli, tmp_path_factory: pytest.TempPathFactory
) -> None:
    seen = tmp_path_factory.mktemp("seen") / "seen.txt"
    left = "left.txt run.log made/deep.txt"
    kept = "node_modules/left-pad/index.js .env.local"
    line = (
        f"for f in {left}; do [ -e $f ] && echo $f >> {shlex.quote(str(seen))}; done; "
        f"for f in {kept}; do [ -e $f ] || echo $f >> {shlex.quote(str(seen))}; done; "
        f"mkdir -p made; touch {left}; {ALONE}"
    )
    configured(js_repo, line, mutation={"workers": 1}, linkPaths=[".env.local"])
    js_repo.write(".env.local", "SHOP=1\n")
    story(
        js_repo, {".gitignore": "node_modules/\n*.log\n*.local\n", DISCOUNT: TWO, SPEC: TWO_STRONG}
    )

    result = only(run_cli, js_repo, "mutation")

    assert result.out == "PASS mutation: 2 mutants in 1 file: 2 killed\n"
    assert not seen.exists()


def test_a_test_run_cannot_tell_the_mutant_from_git(
    js_repo: Repo, run_cli: RunCli, tmp_path_factory: pytest.TempPathFactory
) -> None:
    seen = tmp_path_factory.mktemp("seen") / "seen.txt"
    asks = f"git diff --quiet HEAD || echo changed >> {shlex.quote(str(seen))}"
    lists = f"git status --porcelain >> {shlex.quote(str(seen))}"
    configured(js_repo, when_mutated(f"{asks}; {lists}"))
    story(js_repo, {DISCOUNT: BIG, SPEC: STRONG})

    result = only(run_cli, js_repo, "mutation")

    assert result.out == "PASS mutation: 1 mutant in 1 file: 1 killed\n"
    assert seen.read_text(encoding="utf-8") == ""


CACHES = (".vite/vitest", ".vitest", ".cache/babel")


def test_caches_a_test_run_writes_below_node_modules_stay_out_of_the_checkout(
    js_repo: Repo, run_cli: RunCli
) -> None:
    olds = [js_repo.root / f"node_modules/{cache}/old.json" for cache in CACHES]
    for old in olds:
        old.parent.mkdir(parents=True)
        old.write_text('{"old": true}\n', encoding="utf-8")
    folders = " ".join(f"node_modules/{cache}" for cache in CACHES)
    line = (
        f"test -e node_modules/left-pad/index.js && for f in {folders}; do test ! -e $f/old.json "
        f"&& mkdir -p $f && touch $f/new.json || exit 1; done && {ALONE}"
    )
    configured(js_repo, line)
    story(js_repo, {DISCOUNT: BIG, SPEC: STRONG})

    result = only(run_cli, js_repo, "mutation")

    assert result.out == "PASS mutation: 1 mutant in 1 file: 1 killed\n"
    assert sorted(path.name for path in (js_repo.root / "node_modules").iterdir()) == [
        ".cache",
        ".vite",
        ".vitest",
        "left-pad",
    ]
    assert [[path.name for path in old.parent.iterdir()] for old in olds] == [["old.json"]] * 3


def test_a_workspace_package_the_checkout_links_in_is_the_trees_copy(
    js_repo: Repo, run_cli: RunCli
) -> None:
    core = "packages/core/src/discount.ts"
    spec = "packages/web/src/checkout.spec.ts"
    linked = js_repo.root / "node_modules/@shop/core"
    linked.parent.mkdir(parents=True)
    linked.symlink_to("../../packages/core")
    through_link = (
        "// test keeps the boundary | node_modules/@shop/core/src/discount.ts | total >= 100\n"
    )
    configured(js_repo)
    story(
        js_repo,
        {"packages/core/package.json": '{"name": "@shop/core"}\n', core: BIG, spec: through_link},
    )

    result = only(run_cli, js_repo, "mutation")

    assert result.out == "PASS mutation: 1 mutant in 1 file: 1 killed\n"
    assert os.readlink(linked) == "../../packages/core"
    assert trees(js_repo) == []


def one_tree(tmp_path: Path, deadline: float = 60) -> tuple[mutation_check.Trees, Path]:
    tree = tmp_path / "tree"
    (tree / "src").mkdir(parents=True)
    (tree / DISCOUNT).write_text(BIG, encoding="utf-8")
    context = Context(tmp_path, Config(), "HEAD", (DISCOUNT,), (DISCOUNT,), (SPEC,), tmp_path)
    free: Queue[Path] = Queue()
    free.put(tree)
    line = f"touch ran; {ALONE}"
    envs: dict[Path, dict[str, str]] = {tree: {}}
    return mutation_check.Trees(
        context, line, envs, free, time.monotonic() + deadline, Groups()
    ), tree


TARGET = mutation_check.Target(DISCOUNT, BIG, (SPEC,), (), ())


def test_a_tree_is_left_alone_once_the_runs_are_stopped(tmp_path: Path) -> None:
    trees, tree = one_tree(tmp_path)
    trees.groups.stop(0.1)

    ran = mutation_check.run_at(trees, tree, TARGET, BIG.replace(">=", ">"), 10)

    assert ran == Ran(None, None)
    assert (tree / DISCOUNT).read_text(encoding="utf-8") == BIG
    assert not (tree / "ran").exists()


def test_a_tree_the_runs_were_stopped_in_meanwhile_is_not_restored(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    trees, tree = one_tree(tmp_path)

    def stopped_meanwhile(*args: object) -> Ran:
        trees.groups.stop(0.1)
        return Ran(None, None)

    monkeypatch.setattr(mutation_check, "_report", stopped_meanwhile)
    mutation_check.run_at(trees, tree, TARGET, BIG.replace(">=", ">"), 10)

    assert (tree / DISCOUNT).read_text(encoding="utf-8") == BIG.replace(">=", ">")


def test_a_tree_whose_confirming_run_the_time_limit_cuts_off_confirms_nothing(
    tmp_path: Path,
) -> None:
    trees, tree = one_tree(tmp_path, deadline=-1)

    failed = mutation_check.recheck(trees, tree, [TARGET], {DISCOUNT: mutation_check.Baseline(1.0)})

    assert failed == {DISCOUNT: mutation_check.Baseline(0.0, "untested")}
    assert not (tree / "ran").exists()


def test_failures_a_runner_writes_only_into_its_report_are_shown(
    js_repo: Repo, run_cli: RunCli
) -> None:
    configured(
        js_repo, f"{RUNNER} {{out}} {{tests}} > /dev/null; echo JSON report written to {{out}}"
    )
    other = "src/discount.test.ts"
    broken = "// test is broken | src/nothing.ts | x\n"
    story(js_repo, {DISCOUNT: BIG, SPEC: "// needs src/nowhere.ts\n", other: broken})

    result = only(run_cli, js_repo, "mutation")

    assert result.code == 1
    assert result.out.splitlines()[1:3] == [
        f"{DISCOUNT}:",
        f"{SPEC} does not load: ● Test suite failed to run",
    ]
    assert f"{other}: is broken: Error: src/nothing.ts lacks x" in result.out
    assert "Cannot find module 'src/nowhere.ts'" in result.out
    assert result.out.splitlines()[-1].startswith("JSON report written to ")


def test_a_dependency_folder_the_trees_lack_is_named_with_dep_dirs(
    js_repo: Repo, run_cli: RunCli
) -> None:
    spec = "packages/web/src/discount.spec.ts"
    core = "packages/web/src/discount.ts"
    package = js_repo.root / "packages/web/node_modules/left-pad"
    package.mkdir(parents=True)
    (package / "index.js").write_text("module.exports = 1;\n", encoding="utf-8")
    configured(js_repo)
    needs = "// needs packages/web/node_modules/left-pad/index.js\n"
    story(js_repo, {core: BIG, spec: needs + STRONG.replace(DISCOUNT, core)})

    result = only(run_cli, js_repo, "mutation")

    assert result.out.splitlines()[0] == (
        f"FAIL mutation: 1 mutant of {core} not tested: its tests fail without a mutant "
        f"{IN_TREE} ({spec}); a throwaway tree links only the depDirs of .gauntlet.json, so it "
        "lacks packages/web/node_modules of the checkout unless depDirs lists it"
    )
    assert result.next_lines == [SETUP_FIX]


def test_a_command_of_a_workspace_package_runs_the_trees_copy(
    js_repo: Repo, run_cli: RunCli
) -> None:
    command = "packages/cli/bin/shop.ts"
    linked = js_repo.root / "node_modules/@shop/cli"
    linked.parent.mkdir(parents=True)
    linked.symlink_to("../../packages/cli")
    (js_repo.root / "node_modules/.bin").mkdir()
    (js_repo.root / "node_modules/.bin/shop").symlink_to("../@shop/cli/bin/shop.ts")
    through_command = "// test keeps the boundary | node_modules/.bin/shop | total >= 100\n"
    configured(js_repo)
    package = {
        "packages/cli/package.json": '{"name": "@shop/cli", "bin": {"shop": "bin/shop.ts"}}\n'
    }
    story(js_repo, {**package, command: BIG, "packages/web/src/run.spec.ts": through_command})

    result = only(run_cli, js_repo, "mutation")

    assert result.out == "PASS mutation: 1 mutant in 1 file: 1 killed\n"
    assert os.readlink(js_repo.root / "node_modules/.bin/shop") == "../@shop/cli/bin/shop.ts"


def test_a_command_of_a_build_output_does_not_keep_its_package_from_being_mutated(
    js_repo: Repo, run_cli: RunCli
) -> None:
    product = "packages/cli/src/run.ts"
    linked = js_repo.root / "node_modules/@shop/cli"
    linked.parent.mkdir(parents=True)
    linked.symlink_to("../../packages/cli")
    (js_repo.root / "node_modules/.bin").mkdir()
    (js_repo.root / "node_modules/.bin/shop").symlink_to("../@shop/cli/dist/shop.js")
    configured(js_repo)
    package = {
        ".gitignore": "node_modules/\ndist/\n",
        "packages/cli/package.json": '{"name": "@shop/cli", "bin": {"shop": "dist/shop.js"}}\n',
    }
    spec = STRONG.replace(DISCOUNT, product)
    story(js_repo, {**package, product: BIG, "packages/cli/src/run.spec.ts": spec})
    built = js_repo.write("packages/cli/dist/shop.js", "run()\n")

    result = only(run_cli, js_repo, "mutation")

    assert result.out == "PASS mutation: 1 mutant in 1 file: 1 killed\n"
    assert js_repo.git("status", "--porcelain") == ""
    assert built.read_text(encoding="utf-8") == "run()\n"


SECRETS = (
    'export const known = (key: string): boolean => key === "sk_live_abcdefghijklmnopqrstuvwx" '
    '|| key === "sk_live_bcdefghijklmnopqrstuvwxy";\n'
    "export function fallback(): string {\n"
    '  return "sk_live_cdefghijklmnopqrstuvwxyz";\n'
    "}\n"
)


def test_a_secret_in_the_mutated_code_never_shows_and_the_ids_stay_apart(
    js_repo: Repo, run_cli: RunCli
) -> None:
    configured(js_repo)
    story(js_repo, {DISCOUNT: SECRETS, SPEC: NAMES_IT})

    result = only(run_cli, js_repo, "mutation", "--json")

    found = mutation_facts(result)
    ids = [entry["approval"] for entry in entries(found)]
    assert "sk_live_" not in result.out
    assert ids == [
        'mutant:src/discount.ts:1:key === "[redacted]"#1:===->!==',
        'mutant:src/discount.ts:1:key === "[redacted]" || key === "[redacted]"#1:||->&&',
        'mutant:src/discount.ts:1:key === "[redacted]"#2:===->!==',
        'mutant:src/discount.ts:3:"[redacted]"#1:"[redacted]"->null',
    ]
    assert entries(found)[-1]["original"] == '"[redacted]"'


def test_repo_isolates_heavy_subprocess_tests_under_integration(tmp_path: Path) -> None:
    repo_root = Path(__file__).parents[2]
    sabotage_int = repo_root / "tests/integration/test_sabotage_and_hook.py"
    mutation_int = repo_root / "tests/integration/test_mutation_integration.py"
    assert sabotage_int.is_file()
    assert mutation_int.is_file()
    assert not (repo_root / "tests/unit/test_sabotage_and_hook.py").exists()

    ctx = Context(
        repo_root,
        Config(),
        "HEAD",
        (
            "src/gauntlet/gate/static/linters.py",
            "src/gauntlet/gate/testing/mutation_check.py",
            "src/gauntlet/gate/sabotage.py",
        ),
        (
            "src/gauntlet/gate/static/linters.py",
            "src/gauntlet/gate/testing/mutation_check.py",
            "src/gauntlet/gate/sabotage.py",
        ),
        (),
        tmp_path,
    )
    found = {
        target.file: target.tests
        for target in mutation_check.targets(
            ctx,
            {
                "src/gauntlet/gate/static/linters.py": [(1, 120)],
                "src/gauntlet/gate/testing/mutation_check.py": [(1, 260)],
                "src/gauntlet/gate/sabotage.py": [(1, 120)],
            },
        )
    }

    assert (
        "tests/integration/test_sabotage_and_hook.py"
        not in found["src/gauntlet/gate/static/linters.py"]
    )
    assert (
        "tests/integration/test_mutation_integration.py"
        not in found["src/gauntlet/gate/static/linters.py"]
    )
    assert (
        "tests/integration/test_sabotage_and_hook.py"
        not in found["src/gauntlet/gate/testing/mutation_check.py"]
    )
    assert (
        "tests/integration/test_mutation_integration.py"
        not in found["src/gauntlet/gate/testing/mutation_check.py"]
    )
    assert "tests/unit/test_linters.py" in found["src/gauntlet/gate/static/linters.py"]
    assert "tests/unit/test_mutation.py" in found["src/gauntlet/gate/testing/mutation_check.py"]
    assert (
        found["src/gauntlet/gate/sabotage.py"][0] == "tests/integration/test_sabotage_and_hook.py"
    )
    fail_fast = getattr(workers, "fail_fast", None)
    assert fail_fast is not None
    assert fail_fast("pytest {tests}", repo_root) == "pytest {tests} -x"
    assert fail_fast("npx vitest run {tests}", repo_root) == "npx vitest run {tests} --bail=1"


def test_recheck_boundary_conditions_and_dynamic_worker_cap(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import time as time_mod
    from collections.abc import Callable

    from gauntlet.gate.gate_checks import Timed
    from gauntlet.gate.testing.suite_reports import Case, Report

    trees, tree = one_tree(tmp_path)
    t1 = mutation_check.Target("src/a.ts", "a", ("tests/a.spec.ts",), (), ())
    t2 = mutation_check.Target("src/b.ts", "b", ("tests/b.spec.ts",), (), ())
    baselines = {
        "src/a.ts": mutation_check.Baseline(1.0),
        "src/b.ts": mutation_check.Baseline(1.0),
    }

    # Exact left == 0.0 must return untested without calling _report (kills left <= 0 -> <).
    def _must_not_run(*_args: object, **_kwargs: object) -> Ran:
        raise AssertionError("recheck must not run when left <= 0")

    monkeypatch.setattr(mutation_check, "_report", _must_not_run)
    monkeypatch.setattr(time_mod, "monotonic", lambda: trees.deadline)
    at_zero = mutation_check.recheck(trees, tree, [t1, t2], baselines)
    assert at_zero == {
        "src/a.ts": mutation_check.Baseline(0.0, "untested"),
        "src/b.ts": mutation_check.Baseline(0.0, "untested"),
    }

    def _stub_report(ran: Ran) -> Callable[..., Ran]:
        def _call(*_args: object, **_kwargs: object) -> Ran:
            return ran

        return _call

    # Exact left == most on timeout is NOT cut short (kills left < most -> <=).
    most = mutation_check.limit(baselines["src/a.ts"]) + mutation_check.limit(baselines["src/b.ts"])
    monkeypatch.setattr(time_mod, "monotonic", lambda: trees.deadline - most)
    monkeypatch.setattr(mutation_check, "_report", _stub_report(Ran(Timed(None, "", most), None)))
    at_exact_limit = mutation_check.recheck(trees, tree, [t1, t2], baselines)
    assert set(at_exact_limit) == {"src/a.ts", "src/b.ts"}
    assert all(b.problem != mutation_check.UNTESTED for b in at_exact_limit.values())

    # Passing report returns empty dict.
    ok_report = Report(
        total=1,
        passed=1,
        failed=0,
        skipped=0,
        files=("tests/a.spec.ts",),
        tests=(Case("tests/a.spec.ts", "ok", "ok", "passed"),),
        load_errors=(),
    )
    monkeypatch.setattr(mutation_check, "_report", _stub_report(Ran(Timed(0, "", 0.1), ok_report)))
    assert mutation_check.recheck(trees, tree, [t1], baselines) == {}

    # Failure with empty filename fails ALL checked targets.
    anon_fail = Report(
        total=1,
        passed=0,
        failed=1,
        skipped=0,
        files=(),
        tests=(Case("", "anon", "anon", "failed", "err"),),
        load_errors=(),
    )
    monkeypatch.setattr(mutation_check, "_report", _stub_report(Ran(Timed(1, "", 0.1), anon_fail)))
    assert set(mutation_check.recheck(trees, tree, [t1, t2], baselines)) == {"src/a.ts", "src/b.ts"}

    # Stopped groups return "its tests could not start" without calling _report.
    trees.groups.stop(0.1)
    stopped = mutation_check.recheck(trees, tree, [t1], baselines)
    assert stopped["src/a.ts"].problem == "its tests could not start"


def test_recheck_dynamic_worker_cap_and_kill_files_fallback(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from gauntlet.gate.gate_checks import Timed
    from gauntlet.gate.testing.suite_reports import Case, Report

    # mutate() uses raw_line for dynamic recheck worker cap and falls back to target.tests
    # when Outcome.kill_files is empty.
    tree2 = tmp_path / "tree2"
    tree2.mkdir()
    trees2, tree1 = one_tree(tmp_path / "run2")
    raw_trees = mutation_check.Trees(
        trees2.context,
        "pytest -n auto {tests} -n 0",
        {tree1: {}, tree2: {}},
        trees2.free,
        trees2.deadline,
        trees2.groups,
        raw_line="pytest -n auto {tests}",
    )
    trees2.free.put(tree2)
    seen_calls: list[tuple[str, tuple[str, ...]]] = []

    def spy_report(
        ts: mutation_check.Trees,
        _tree: Path,
        specs: tuple[str, ...],
        _timeout: float,
        line: str | None = None,
    ) -> Ran:
        seen_calls.append((line or ts.line, tuple(specs)))
        rep = Report(
            total=len(specs),
            passed=len(specs),
            failed=0,
            skipped=0,
            files=tuple(specs),
            tests=tuple(Case(s, "ok", "ok", "passed") for s in specs),
            load_errors=(),
        )
        return Ran(Timed(0, "", 0.1), rep)

    monkeypatch.setattr(workers, "usable_cpus", lambda: 8)
    monkeypatch.setattr(mutation_check, "_report", spy_report)
    mutant = ast_engine.mutants("src/a.ts", "export const f = (n: number) => n >= 1;\n", [1])[0]
    t1_m = mutation_check.Target("src/a.ts", "a", ("tests/a.spec.ts",), (mutant,), ("m1",))
    t2_m = mutation_check.Target("src/b.ts", "b", ("tests/b.spec.ts",), (mutant,), ("m2",))
    by_target = {
        "src/a.ts": mutation_check.Outcome("src/a.ts", mutant, mutation_check.KILLED, "m1", tree1),
        "src/b.ts": mutation_check.Outcome(
            "src/b.ts", mutant, mutation_check.TIMED_OUT, "m2", tree2, ("tests/b.spec.ts",)
        ),
    }

    def fake_baseline(*_args: object) -> mutation_check.Baseline:
        return mutation_check.Baseline(1.0)

    def fake_try(_ts: mutation_check.Trees, job: mutation_check.Job) -> mutation_check.Outcome:
        return by_target[job.target.file]

    monkeypatch.setattr(mutation_check, "_baseline", fake_baseline)
    monkeypatch.setattr(mutation_check, "_try", fake_try)
    findings = mutation_check.mutate(raw_trees, [t1_m, t2_m], {})
    assert findings.rechecks == {}
    assert {line for line, _ in seen_calls} == {"pytest -n auto {tests} -n 4"}
    assert {specs for _, specs in seen_calls} == {("tests/a.spec.ts",), ("tests/b.spec.ts",)}


def test_survived_outcome_with_tree_skips_recheck(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    trees, tree = one_tree(tmp_path)
    mutant = ast_engine.mutants("src/a.ts", "export const f = (n: number) => n >= 1;\n", [1])[0]
    target = mutation_check.Target("src/a.ts", "a", ("tests/a.spec.ts",), (mutant,), ("m1",))

    def _ok_base(*_args: object) -> mutation_check.Baseline:
        return mutation_check.Baseline(1.0)

    def _no_recheck(*_args: object, **_kwargs: object) -> Ran:
        raise AssertionError("recheck must not run when no mutant was killed")

    def _survived(_ts: mutation_check.Trees, job: mutation_check.Job) -> mutation_check.Outcome:
        return mutation_check.Outcome(job.target.file, mutant, mutation_check.SURVIVED, "m1", tree)

    monkeypatch.setattr(mutation_check, "_baseline", _ok_base)
    monkeypatch.setattr(mutation_check, "_report", _no_recheck)
    monkeypatch.setattr(mutation_check, "_try", _survived)
    findings = mutation_check.mutate(trees, [target], {})
    assert findings.rechecks == {}
    assert findings.outcomes[0].status == mutation_check.SURVIVED


def test_recheck_executed_files_and_false_fail_safeguard(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from gauntlet.gate.gate_checks import Timed
    from gauntlet.gate.testing import mutation_trees
    from gauntlet.gate.testing.suite_reports import Case, Report

    def _no_clean(*_args: object) -> None:
        return None

    monkeypatch.setattr(mutation_trees, "clean", _no_clean)
    trees, tree = one_tree(tmp_path)
    (tree / "src").mkdir(parents=True, exist_ok=True)
    t1 = mutation_check.Target(
        "src/a.ts",
        "export const f = (n: number) => n >= 1;\n",
        ("tests/a_skip.spec.ts", "tests/a_fail.spec.ts"),
        (),
        (),
    )
    t2 = mutation_check.Target("src/b.ts", "b", ("tests/b.spec.ts",), (), ())
    baselines = {
        "src/a.ts": mutation_check.Baseline(1.0),
        "src/b.ts": mutation_check.Baseline(1.0),
    }
    seen_specs: list[tuple[str, ...]] = []
    stub_ran: list[Ran] = []

    def fake_report(
        _ts: mutation_check.Trees,
        _tree: Path,
        specs: tuple[str, ...],
        _timeout: float,
        _line: str | None = None,
    ) -> Ran:
        seen_specs.append(tuple(specs))
        return stub_ran[0]

    monkeypatch.setattr(mutation_check, "_report", fake_report)

    # 1. Empty kill_files=() falls back to all checked target tests.
    all_pass = Report(
        total=3,
        passed=3,
        failed=0,
        skipped=0,
        files=("tests/a_skip.spec.ts", "tests/a_fail.spec.ts", "tests/b.spec.ts"),
        tests=(
            Case("tests/a_skip.spec.ts", "s", "s", "passed"),
            Case("tests/a_fail.spec.ts", "a", "a", "passed"),
            Case("tests/b.spec.ts", "b", "b", "passed"),
        ),
        load_errors=(),
    )
    stub_ran[:] = [Ran(Timed(0, "", 0.1), all_pass)]
    assert mutation_check.recheck(trees, tree, [t1, t2], baselines, kill_files=()) == {}
    assert seen_specs[-1] == ("tests/a_skip.spec.ts", "tests/a_fail.spec.ts", "tests/b.spec.ts")

    # 2. Platform-skipped companion file in executed stays green when failing file passes,
    #    but fails if companion file is missing from report.files or failing file is skipped.
    companion_skipped = Report(
        total=3,
        passed=2,
        failed=0,
        skipped=1,
        files=("tests/a_skip.spec.ts", "tests/a_fail.spec.ts", "tests/b.spec.ts"),
        tests=(
            Case("tests/a_skip.spec.ts", "s", "s", "skipped"),
            Case("tests/a_fail.spec.ts", "a", "a", "passed"),
            Case("tests/b.spec.ts", "b", "b", "passed"),
        ),
        load_errors=(),
    )
    reqs = {
        "src/a.ts": ({"tests/a_skip.spec.ts", "tests/a_fail.spec.ts"}, {"tests/a_fail.spec.ts"}),
        "src/b.ts": ({"tests/b.spec.ts"}, {"tests/b.spec.ts"}),
    }
    stub_ran[:] = [Ran(Timed(0, "", 0.1), companion_skipped)]
    assert mutation_check.recheck(trees, tree, [t1, t2], baselines, reqs=reqs) == {}

    missing_companion = Report(
        total=2,
        passed=2,
        failed=0,
        skipped=0,
        files=("tests/a_fail.spec.ts", "tests/b.spec.ts"),
        tests=(
            Case("tests/a_fail.spec.ts", "a", "a", "passed"),
            Case("tests/b.spec.ts", "b", "b", "passed"),
        ),
        load_errors=(),
    )
    stub_ran[:] = [Ran(Timed(0, "", 0.1), missing_companion)]
    miss_res = mutation_check.recheck(trees, tree, [t1, t2], baselines, reqs=reqs)
    assert set(miss_res) == {"src/a.ts"}
    assert miss_res["src/a.ts"].problem == "its tests ran no test"

    # 3. End-to-end mutate(): executed records both companion and failing file in order,
    #    failed_files records only the failing file so platform-skipped companion passes recheck,
    #    and TIMED_OUT with partial report falls back to full target.tests.
    mutant = ast_engine.mutants("src/a.ts", "export const f = (n: number) => n >= 1;\n", [1])[0]
    t1_m = mutation_check.Target(
        "src/a.ts",
        "export const f = (n: number) => n >= 1;\n",
        ("tests/a_skip.spec.ts", "tests/a_fail.spec.ts"),
        (mutant,),
        ("m1",),
    )
    kill_with_companion = Report(
        total=3,
        passed=0,
        failed=2,
        skipped=1,
        files=("tests/a_skip.spec.ts", "tests/a_fail.spec.ts", "tests/conftest.py"),
        tests=(
            Case("tests/a_skip.spec.ts", "s", "s", "skipped"),
            Case("tests/a_fail.spec.ts", "a", "a", "failed", "boom"),
            Case("tests/conftest.py", "c", "c", "failed", "boom"),
        ),
        load_errors=(),
    )
    outside_only = Report(
        total=1,
        passed=0,
        failed=1,
        skipped=0,
        files=("tests/conftest.py",),
        tests=(Case("tests/conftest.py", "c", "c", "failed", "boom"),),
        load_errors=(),
    )
    recheck_skip_ok = Report(
        total=2,
        passed=1,
        failed=0,
        skipped=1,
        files=("tests/a_skip.spec.ts", "tests/a_fail.spec.ts"),
        tests=(
            Case("tests/a_skip.spec.ts", "s", "s", "skipped"),
            Case("tests/a_fail.spec.ts", "a", "a", "passed"),
        ),
        load_errors=(),
    )
    calls_for_mutate: list[Ran] = []

    def seq_report(
        _ts: mutation_check.Trees,
        _tree: Path,
        specs: tuple[str, ...],
        _timeout: float,
        _line: str | None = None,
    ) -> Ran:
        seen_specs.append(tuple(specs))
        return calls_for_mutate.pop(0)

    monkeypatch.setattr(mutation_check, "_report", seq_report)
    seen_specs.clear()
    calls_for_mutate[:] = [
        Ran(Timed(0, "", 0.1), recheck_skip_ok),
        Ran(Timed(1, "", 0.1), kill_with_companion),
        Ran(Timed(0, "", 0.1), recheck_skip_ok),
    ]
    f1 = mutation_check.mutate(trees, [t1_m], {})
    assert f1.rechecks == {}
    assert f1.outcomes[0].kill_files == ("tests/a_skip.spec.ts", "tests/a_fail.spec.ts")
    assert f1.outcomes[0].failed_files == ("tests/a_fail.spec.ts",)
    assert seen_specs[-1] == ("tests/a_skip.spec.ts", "tests/a_fail.spec.ts")

    calls_for_mutate[:] = [
        Ran(Timed(0, "", 0.1), all_pass),
        Ran(Timed(1, "", 0.1), outside_only),
        Ran(Timed(0, "", 0.1), all_pass),
    ]
    f2 = mutation_check.mutate(trees, [t1_m], {})
    assert f2.outcomes[0].kill_files == ("tests/a_skip.spec.ts", "tests/a_fail.spec.ts")
    assert f2.outcomes[0].failed_files == ("tests/a_skip.spec.ts", "tests/a_fail.spec.ts")

    calls_for_mutate[:] = [
        Ran(Timed(0, "", 0.1), all_pass),
        Ran(Timed(None, "timeout", 5.0), kill_with_companion),
        Ran(Timed(0, "", 0.1), all_pass),
    ]
    f3 = mutation_check.mutate(trees, [t1_m], {})
    assert f3.outcomes[0].status == mutation_check.TIMED_OUT
    assert f3.outcomes[0].kill_files == ("tests/a_skip.spec.ts", "tests/a_fail.spec.ts")
    assert f3.outcomes[0].failed_files == ("tests/a_skip.spec.ts", "tests/a_fail.spec.ts")

    # Exhausted deadline in _try returns UNTESTED without running the mutant.
    from dataclasses import replace as dc_replace

    def _ok_base(*_args: object) -> mutation_check.Baseline:
        return mutation_check.Baseline(1.0)

    expired = dc_replace(trees, deadline=0.0)
    monkeypatch.setattr(mutation_check, "_baseline", _ok_base)
    f4 = mutation_check.mutate(expired, [t1_m], {})
    assert f4.outcomes[0].status == mutation_check.UNTESTED


_ST_FILE = "src/st.ts"
_ST_TEXT = "m0 m1\n"


def _st_trees(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, deadline: float = 600.0, solo: bool = True
) -> mutation_check.Trees:
    from gauntlet.gate.testing import mutation_trees

    def _no_clean(*_args: object) -> None:
        return None

    monkeypatch.setattr(mutation_trees, "clean", _no_clean)
    tree = tmp_path / "st-tree"
    (tree / "src").mkdir(parents=True)
    (tree / _ST_FILE).write_text(_ST_TEXT, encoding="utf-8")
    free: Queue[Path] = Queue()
    free.put(tree)
    ctx = Context(tmp_path, Config(), "HEAD", (_ST_FILE,), (_ST_FILE,), (), tmp_path)
    lines = ("solo {tests}", "solo -x {tests}") if solo else ("", "")
    return mutation_check.Trees(
        ctx,
        "wide {tests}",
        {tree: {}},
        free,
        time.monotonic() + deadline,
        Groups(),
        "wide -x {tests}",
        "raw {tests}",
        *lines,
    )


def _st_target(stages: tuple[tuple[str, ...], ...], count: int = 2) -> mutation_check.Target:
    made = tuple(
        Mutant(1, "literal", f"m{k}", f"K{k}", 3 * k, 3 * k + 2, _ST_TEXT, f"m{k}")
        for k in range(count)
    )
    tests = tuple(spec for stage in stages for spec in stage)
    ids = tuple(mutation_check.approvals(_ST_FILE, made))
    return mutation_check.Target(_ST_FILE, _ST_TEXT, tests, made, ids, stages)


def _st_report(tests: Sequence[str], failing: Sequence[str] = ()) -> Ran:
    from gauntlet.gate.testing.suite_reports import Case, Report

    cases = tuple(
        Case(t, "t", "t", "failed" if t in failing else "passed", "boom" if t in failing else "")
        for t in tests
    )
    report = Report(len(cases), len(cases) - len(failing), len(failing), 0, tuple(tests), cases, ())
    return Ran(Timed(1 if failing else 0, "", 0.5), report)


def _st_spy(
    monkeypatch: pytest.MonkeyPatch, decide: dict[tuple[str, str, tuple[str, ...]], Ran]
) -> list[tuple[str, str, tuple[str, ...]]]:
    calls: list[tuple[str, str, tuple[str, ...]]] = []

    def _report(
        ts: mutation_check.Trees,
        tree: Path,
        specs: Sequence[str],
        _timeout: float,
        line: str | None = None,
    ) -> Ran:
        text = (tree / _ST_FILE).read_text(encoding="utf-8")
        who = next((f"K{k}" for k in range(2) if f"K{k}" in text), "orig")
        key = (line or ts.line, who, tuple(specs))
        calls.append(key)
        return decide.get(key, _st_report(tuple(specs)))

    monkeypatch.setattr(mutation_check, "_report", _report)
    return calls


def test_stage_lines_run_small_stages_in_one_process_and_fall_back_to_the_trees_lines(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    trees = _st_trees(tmp_path / "solo", monkeypatch)
    assert mutation_check.stage_lines(trees, ("a",)) == ("solo {tests}", "solo -x {tests}")
    assert mutation_check.stage_lines(trees, ("a", "b")) == ("solo {tests}", "solo -x {tests}")
    assert mutation_check.stage_lines(trees, ("a", "b", "c")) == ("wide {tests}", "wide -x {tests}")
    plain = _st_trees(tmp_path / "plain", monkeypatch, solo=False)
    assert mutation_check.stage_lines(plain, ("a",)) == ("wide {tests}", "wide -x {tests}")


def test_prestage_runs_the_last_killer_alone_and_falls_through_when_it_does_not_kill(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    trees = _st_trees(tmp_path, monkeypatch)
    stage = ("t/a.spec", "t/b.spec", "t/c.spec")
    target = _st_target((stage,))
    calls = _st_spy(
        monkeypatch,
        {
            ("wide -x {tests}", "K0", stage): _st_report(stage, ("t/b.spec",)),
            ("solo -x {tests}", "K1", ("t/b.spec",)): Ran(Timed(0, "", 0.1), None),
            ("wide -x {tests}", "K1", stage): _st_report(stage, ("t/c.spec",)),
        },
    )

    findings = mutation_check.mutate(trees, [target], {})

    assert [o.status for o in findings.outcomes] == [mutation_check.KILLED] * 2
    assert calls[:5] == [
        ("wide {tests}", "orig", stage),
        ("wide -x {tests}", "K0", stage),
        ("solo {tests}", "orig", ("t/b.spec",)),
        ("solo -x {tests}", "K1", ("t/b.spec",)),
        ("wide -x {tests}", "K1", stage),
    ]
    assert findings.outcomes[1].stage == stage
    assert findings.outcomes[1].baseline == findings.baselines[_ST_FILE]


def test_baselines_are_not_shared_across_command_lines_and_waits_end_with_the_time(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    trees = _st_trees(tmp_path / "keys", monkeypatch)
    target = _st_target((("t/a.spec",),), count=0)
    calls = _st_spy(monkeypatch, {})
    solo = mutation_check.stage_baseline(trees, target, ("t/a.spec",), "solo {tests}")
    wide = mutation_check.stage_baseline(trees, target, ("t/a.spec",), "wide {tests}")
    assert mutation_check.stage_baseline(trees, target, ("t/a.spec",), "solo {tests}") is solo
    assert solo is not wide
    assert [line for line, _, _ in calls] == ["solo {tests}", "wide {tests}"]

    # A key another thread claimed, with no time left: the wait ends at once, untested.
    late = _st_trees(tmp_path / "late", monkeypatch, deadline=-1.0)
    late.lazy.going[(("t/a.spec",), "solo {tests}")] = threading.Event()
    began = time.monotonic()
    found = mutation_check.stage_baseline(late, target, ("t/a.spec",), "solo {tests}")
    assert found.problem == mutation_check.UNTESTED
    assert time.monotonic() - began < 1.0
    # With no time left, the claimer measures nothing.
    assert mutation_check.stage_baseline(late, target, ("t/b.spec",), "solo {tests}") == (
        mutation_check.Baseline(0.0, mutation_check.UNTESTED)
    )
    assert len(calls) == 2


def test_a_stage_that_cannot_judge_a_mutant_mid_target_fails_it_unapprovably(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from gauntlet.gate.testing.anticheat import Scope

    trees = _st_trees(tmp_path, monkeypatch)
    target = _st_target((("t/a.spec",), ("t/b.spec",)))
    _st_spy(
        monkeypatch,
        {
            ("solo -x {tests}", "K0", ("t/a.spec",)): _st_report(("t/a.spec",), ("t/a.spec",)),
            ("solo {tests}", "orig", ("t/b.spec",)): Ran(Timed(0, "", 0.1), None),
        },
    )

    findings = mutation_check.mutate(trees, [target], {})

    statuses = [o.status for o in findings.outcomes]
    assert statuses == [mutation_check.KILLED, mutation_check.UNJUDGED]
    assert findings.baselines[_ST_FILE].problem == "its tests wrote no readable report"
    result = mutation_check.verdict(Scope(trees.context, frozenset(target.ids)), [target], findings)
    assert result.status == "fail"
    assert f"1 mutant of {_ST_FILE} not tested: its tests wrote no readable report" in result.detail
    assert result.facts["mutants"] == []
    assert result.facts["untested"] == 0


def _left(seconds: float) -> object:
    def left(_self: mutation_check.Trees) -> float:
        return seconds

    return left


def test_trees_that_differ_only_in_their_shared_baselines_are_equal(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from dataclasses import replace

    trees = _st_trees(tmp_path, monkeypatch)
    assert replace(trees, lazy=mutation_check.Lazy()) == trees


def test_a_baseline_with_no_time_left_at_all_measures_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    trees = _st_trees(tmp_path, monkeypatch)
    target = _st_target((("t/a.spec",),), count=0)
    calls = _st_spy(monkeypatch, {})
    monkeypatch.setattr(mutation_check.Trees, "left", _left(0.0))

    found = mutation_check.stage_baseline(trees, target, ("t/a.spec",), "solo {tests}")

    assert found == mutation_check.Baseline(0.0, mutation_check.UNTESTED)
    assert calls == []


def test_a_wait_for_a_baseline_ends_once_no_time_at_all_is_left(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    trees = _st_trees(tmp_path, monkeypatch)
    target = _st_target((("t/a.spec",),), count=0)
    key = (("t/a.spec",), "solo {tests}")
    event = threading.Event()
    trees.lazy.going[key] = event
    monkeypatch.setattr(mutation_check.Trees, "left", _left(0.0))

    def measured_late() -> None:
        with trees.lazy.lock:
            trees.lazy.found[key] = mutation_check.Baseline(0.5)
        event.set()

    late = threading.Timer(0.5, measured_late)
    late.start()
    try:
        found = mutation_check.stage_baseline(trees, target, *key)
    finally:
        late.cancel()

    assert found == mutation_check.Baseline(0.0, mutation_check.UNTESTED)


def test_a_kill_with_less_time_left_than_its_limit_still_counts(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    trees = _st_trees(tmp_path, monkeypatch, deadline=20.0)
    target = _st_target((("t/a.spec",),), count=1)
    _st_spy(
        monkeypatch,
        {("solo -x {tests}", "K0", ("t/a.spec",)): _st_report(("t/a.spec",), ("t/a.spec",))},
    )

    findings = mutation_check.mutate(trees, [target], {})

    assert [o.status for o in findings.outcomes] == [mutation_check.KILLED]


def test_a_hang_with_exactly_its_limit_left_kills_the_mutant(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    trees = _st_trees(tmp_path, monkeypatch)
    target = _st_target((("t/a.spec",),), count=1)
    _st_spy(
        monkeypatch,
        {
            ("solo -x {tests}", "K0", ("t/a.spec",)): Ran(
                Timed(None, "", mutation_check.MIN_TIMEOUT), None
            )
        },
    )
    monkeypatch.setattr(mutation_check.Trees, "left", _left(mutation_check.MIN_TIMEOUT))

    findings = mutation_check.mutate(trees, [target], {})

    assert [o.status for o in findings.outcomes] == [mutation_check.TIMED_OUT]


def test_only_the_unjudged_mutants_of_a_target_count_as_not_tested(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from gauntlet.gate.testing.anticheat import Scope

    trees = _st_trees(tmp_path, monkeypatch)
    target = _st_target((("t/a.spec",),), count=3)
    blind = mutation_check.Baseline(0.1, "its tests wrote no readable report")
    statuses = (mutation_check.UNJUDGED, mutation_check.KILLED, mutation_check.KILLED)
    outcomes = [
        mutation_check.Outcome(_ST_FILE, mutant, found, approval)
        for mutant, approval, found in zip(target.mutants, target.ids, statuses, strict=True)
    ]
    findings = mutation_check.Findings(outcomes, {_ST_FILE: blind}, {})

    result = mutation_check.verdict(Scope(trees.context, frozenset()), [target], findings)

    assert f"1 mutant of {_ST_FILE} not tested: {blind.problem}" in result.detail


_RC_A = "src/a.ts"
_RC_B = "src/b.ts"
_RC_TEXT = "export const f = (n: number) => n >= 1;\n"
_RC_SKIP = "tests/a_skip.spec.ts"
_RC_PASS = "tests/a_pass.spec.ts"
_RC_OTHER = "tests/b.spec.ts"


def _rc_report(cases: Sequence[tuple[str, str]], files: Sequence[str] | None = None) -> Ran:
    """A recheck run whose report holds a test of each (spec, status) of `cases`."""
    from gauntlet.gate.testing.suite_reports import Case, Report

    tests = tuple(
        Case(spec, "t", "t", found, "boom" if found == "failed" else "") for spec, found in cases
    )
    count = {found: sum(case.status == found for case in tests) for found in ("passed", "failed")}
    named = tuple(dict.fromkeys(spec for spec, _ in cases)) if files is None else tuple(files)
    report = Report(len(tests), count["passed"], count["failed"], 0, named, tests, ())
    return Ran(Timed(1 if count["failed"] else 0, "", 0.1), report)


def _rc_mutate(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    outcomes: dict[str, tuple[str, tuple[str, ...], tuple[str, ...]]],
    stages: dict[str, tuple[str, ...]],
    rechecked: Ran,
) -> tuple[mutation_check.Findings, list[tuple[str, ...]]]:
    """`mutate` on a target per file of `stages`, its one stage, where each target's mutant
    has the (status, kill_files, failed_files) of `outcomes` and the recheck gives `rechecked`."""
    trees, tree = one_tree(tmp_path)
    mutant = ast_engine.mutants(_RC_A, _RC_TEXT, [1])[0]
    found = [
        mutation_check.Target(file, _RC_TEXT, stage, (mutant,), (f"m-{file}",), (stage,))
        for file, stage in stages.items()
    ]
    asked: list[tuple[str, ...]] = []

    def _base(*_args: object) -> mutation_check.Baseline:
        return mutation_check.Baseline(1.0)

    def _tried(_ts: mutation_check.Trees, job: mutation_check.Job) -> mutation_check.Outcome:
        state, ex, fl = outcomes[job.target.file]
        stage = stages[job.target.file]
        return mutation_check.Outcome(
            job.target.file, mutant, state, job.approval, tree, ex, fl, _base(), stage
        )

    def _recheck(
        _ts: mutation_check.Trees,
        _tree: Path,
        specs: Sequence[str],
        _timeout: float,
        _line: str | None = None,
    ) -> Ran:
        asked.append(tuple(specs))
        return rechecked

    monkeypatch.setattr(mutation_check, "_baseline", _base)
    monkeypatch.setattr(mutation_check, "_try", _tried)
    monkeypatch.setattr(mutation_check, "_report", _recheck)
    return mutation_check.mutate(trees, found, {}), asked


def test_s9_a_timed_out_kill_survives_a_skipped_only_spec_in_its_stage(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    stage = (_RC_SKIP, _RC_PASS)
    rechecked = _rc_report([(_RC_SKIP, "skipped"), (_RC_PASS, "passed")])

    found, asked = _rc_mutate(
        tmp_path,
        monkeypatch,
        {_RC_A: (mutation_check.TIMED_OUT, stage, stage)},
        {_RC_A: stage},
        rechecked,
    )

    assert [o.status for o in found.outcomes] == [mutation_check.TIMED_OUT]
    assert found.rechecks == {}
    assert asked == [stage]


def test_s10_a_timed_out_kill_survives_a_spec_that_holds_no_test(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    stage = (_RC_SKIP, _RC_PASS)
    rechecked = _rc_report([(_RC_PASS, "passed")])

    found, asked = _rc_mutate(
        tmp_path,
        monkeypatch,
        {_RC_A: (mutation_check.TIMED_OUT, stage, stage)},
        {_RC_A: stage},
        rechecked,
    )

    assert [o.status for o in found.outcomes] == [mutation_check.TIMED_OUT]
    assert found.rechecks == {}
    assert asked == [stage]


def test_s11_a_timed_out_kill_is_unconfirmed_when_a_spec_of_its_stage_fails_in_the_recheck(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    stage = (_RC_SKIP, _RC_PASS)
    rechecked = _rc_report([(_RC_SKIP, "failed"), (_RC_PASS, "passed")])

    found, _ = _rc_mutate(
        tmp_path,
        monkeypatch,
        {_RC_A: (mutation_check.TIMED_OUT, stage, stage)},
        {_RC_A: stage},
        rechecked,
    )

    assert [o.status for o in found.outcomes] == [mutation_check.UNCONFIRMED]
    assert set(found.rechecks) == {_RC_A}


def test_s12_a_killed_mutant_still_needs_its_failing_spec_to_pass_in_the_recheck(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    stage = (_RC_SKIP, _RC_PASS)
    rechecked = _rc_report([(_RC_SKIP, "passed"), (_RC_PASS, "skipped")])

    found, _ = _rc_mutate(
        tmp_path,
        monkeypatch,
        {_RC_A: (mutation_check.KILLED, stage, (_RC_PASS,))},
        {_RC_A: stage},
        rechecked,
    )

    assert [o.status for o in found.outcomes] == [mutation_check.UNCONFIRMED]
    assert found.rechecks[_RC_A].problem == mutation_check.NO_PASS


def test_s13_a_timed_out_stage_with_no_passed_test_in_the_recheck_is_unconfirmed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    stage = (_RC_SKIP, _RC_PASS)
    rechecked = _rc_report([(_RC_SKIP, "skipped"), (_RC_PASS, "skipped"), (_RC_OTHER, "passed")])

    found, _ = _rc_mutate(
        tmp_path,
        monkeypatch,
        {
            _RC_A: (mutation_check.TIMED_OUT, stage, stage),
            _RC_B: (mutation_check.KILLED, (_RC_OTHER,), (_RC_OTHER,)),
        },
        {_RC_A: stage, _RC_B: (_RC_OTHER,)},
        rechecked,
    )

    statuses = {o.file: o.status for o in found.outcomes}
    assert statuses == {_RC_A: mutation_check.UNCONFIRMED, _RC_B: mutation_check.KILLED}
    assert set(found.rechecks) == {_RC_A}


FRESH = "src/fresh.ts"
FRESH_SPEC = "src/fresh.spec.ts"
OTHER = "src/other.ts"
OTHER_SPEC = "src/other.spec.ts"
LARGE = "export const large = (total: number): boolean => total >= 200;\n"


def test_s14_the_mutant_of_a_new_file_that_is_not_committed_is_killed(
    js_repo: Repo, run_cli: RunCli
) -> None:
    configured(js_repo)
    story(js_repo, {FRESH_SPEC: "// test keeps the boundary | src/fresh.ts | total >= 100\n"})
    js_repo.write(FRESH, BIG)

    result = only(run_cli, js_repo, "mutation")

    assert result.out == "PASS mutation: 1 mutant in 1 file: 1 killed\n"
    assert trees(js_repo) == []


def test_s15_two_untracked_targets_sharing_one_tree_both_keep_their_files(
    js_repo: Repo, run_cli: RunCli
) -> None:
    configured(js_repo, mutation={"workers": 1})
    story(
        js_repo,
        {
            FRESH_SPEC: "// test keeps the boundary | src/fresh.ts | total >= 100\n",
            OTHER_SPEC: "// test keeps the boundary | src/other.ts | total >= 200\n",
        },
    )
    js_repo.write(FRESH, BIG)
    js_repo.write(OTHER, LARGE)

    result = only(run_cli, js_repo, "mutation")

    assert result.out == "PASS mutation: 2 mutants in 2 files: 2 killed\n"
    assert trees(js_repo) == []
