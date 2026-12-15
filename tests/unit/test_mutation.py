import json
import os
import shlex
import shutil
import signal
import subprocess
import sys
import time
from collections.abc import Sequence
from pathlib import Path
from queue import Queue
from typing import cast

import pytest

from gauntlet import ast_engine, git_ops, mutation_check, workers
from gauntlet.ast_engine import Mutant
from gauntlet.config import Config
from gauntlet.errors import UsageError
from gauntlet.gate_checks import Context, Groups, Timed
from gauntlet.mutation_check import Ran
from tests.conftest import Repo, Result, RunCli, trees
from tests.stories import approve, checks, only, publish, story
from tests.tools import PYTHON, RUNNER, lines, settings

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
        "Approvals used:",
        f"  {ID}",
    ]
    assert json.loads(as_json.out)["approvalsUsed"] == [ID]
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
        "Approvals used:",
        f"  {ID}",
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
kept = [arg for arg in sys.argv[1:] if not arg.startswith("--maxWorkers")]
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
    assert all(args[-1] == "--maxWorkers=3" and threads == "3" for args, threads, _ in found)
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


SHIPPING = (
    "def total(prices: list[float]) -> float:\n"
    "    return sum(prices)\n"
    "\n"
    "\n"
    "def free_shipping(total: float) -> bool:\n"
    "    return total >= 100\n"
)
WEAK_PYTEST = (
    "from shop.cart import free_shipping\n"
    "\n"
    "\n"
    "def test_large_orders_ship_free() -> None:\n"
    "    assert free_shipping(150)\n"
    "\n"
    "\n"
    "def test_small_orders_pay() -> None:\n"
    "    assert not free_shipping(50)\n"
)
BOUNDARY_PYTEST = WEAK_PYTEST + (
    "\n\ndef test_an_order_of_exactly_100_ships_free() -> None:\n    assert free_shipping(100)\n"
)
PYTEST = f"PYTHONPATH=src {PYTHON} -m pytest -q -p no:cacheprovider --junitxml={{out}} {{tests}}"


def test_real_pytest_a_weak_test_lets_the_boundary_mutant_survive(
    python_repo: Repo, run_cli: RunCli
) -> None:
    configured(python_repo, PYTEST)
    story(python_repo, {"src/shop/cart.py": SHIPPING, "tests/test_shipping.py": WEAK_PYTEST})

    result = only(run_cli, python_repo, "mutation")

    assert result.code == 1
    assert result.out == (
        "FAIL mutation: 1 of 2 mutants not killed: src/shop/cart.py:6: >= -> > "
        "[mutant:src/shop/cart.py:6:total >= 100#1:>=->>]\n"
    )
    assert trees(python_repo) == []


def test_real_pytest_a_boundary_test_kills_the_mutant_and_the_gate_passes(
    python_repo: Repo, run_cli: RunCli
) -> None:
    configured(python_repo, PYTEST)
    story(python_repo, {"src/shop/cart.py": SHIPPING, "tests/test_shipping.py": BOUNDARY_PYTEST})

    result = run_cli("gate", "--json", cwd=python_repo.root)

    found = checks(result)
    assert result.code == 0, result.out
    assert found["mutation"]["detail"] == "2 mutants in 1 file: 2 killed"
    assert found["unit-repeat"]["status"] == "pass"
    assert found["bench"]["detail"] == "no bench configured"
    assert trees(python_repo) == []
    assert python_repo.git("status", "--porcelain") == ""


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
        "Approvals used:",
        f"  {equivalent}",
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


HATCHLING = (
    "[build-system]\n"
    'requires = ["hatchling"{more}]\n'
    'build-backend = "hatchling.build"\n'
    "[project]\n"
    'name = "shop"\n'
    'version = "0.1.0"\n'
    'requires-python = ">=3.12"\n'
    'dependencies = ["pytest"{more}]\n'
    "[tool.hatch.build.targets.wheel]\n"
    'packages = ["src/shop"]\n'
)
SETUPTOOLS_FLAT = (
    "[build-system]\n"
    'requires = ["setuptools"]\n'
    'build-backend = "setuptools.build_meta"\n'
    "[project]\n"
    'name = "shop"\n'
    'version = "0.1.0"\n'
    'requires-python = ">=3.12"\n'
    'dependencies = ["pytest"]\n'
    "[tool.setuptools]\n"
    'packages = ["shop"]\n'
)
UV_PYTEST = "uv run python -m pytest -q -p no:cacheprovider --junitxml={out} {tests}"
VENV_PYTEST = ".venv/bin/python -m pytest -q -p no:cacheprovider --junitxml={out} {tests}"
UV_LAYOUTS = {
    "hatchling-src": ("src/shop", HATCHLING.format(more=""), UV_PYTEST),
    "hatchling-src-venv-python": ("src/shop", HATCHLING.format(more=""), VENV_PYTEST),
    "hatchling-src-pytest-pythonpath": (
        "src/shop",
        HATCHLING.format(more="") + '[tool.pytest.ini_options]\npythonpath = ["src"]\n',
        UV_PYTEST,
    ),
    "hatchling-dev-mode-exact": (
        "src/shop",
        HATCHLING.format(more=', "editables"') + "[tool.hatch.build]\ndev-mode-exact = true\n",
        VENV_PYTEST,
    ),
    "setuptools-flat": ("shop", SETUPTOOLS_FLAT, UV_PYTEST),
}


def synced(repo: Repo, package: str, pyproject: str, line: str) -> None:
    """Make the checkout a uv project with an editable install of its package in `.venv`,
    or skip the test where uv cannot install it."""
    uv = shutil.which("uv")
    if uv is None:
        pytest.skip("uv is not installed")
    shutil.rmtree(repo.root / ".venv", ignore_errors=True)
    repo.write(".gitignore", ".venv/\n*.egg-info/\nuv.lock\n__pycache__/\n")
    repo.write("pyproject.toml", pyproject)
    if package != "src/shop":
        repo.git("rm", "-r", "-q", "src/shop")
        repo.write(f"{package}/__init__.py", "")
        repo.write(f"{package}/cart.py", SHIPPING.split("\n\n\n")[0] + "\n")
    publish(repo, settings(commands={"scenarioTest": line}))
    try:
        subprocess.run([uv, "sync"], cwd=repo.root, check=True, capture_output=True)
    except subprocess.CalledProcessError:
        pytest.skip("uv sync failed (offline or missing cache)")
    assert installed(repo)


def installed(repo: Repo) -> dict[Path, str]:
    """The editable install files of the checkout's `.venv` with their text."""
    found = (repo.root / ".venv").glob("lib/python*/site-packages/*shop*")
    return {path: path.read_text(encoding="utf-8") for path in found if path.is_file()}


@pytest.mark.parametrize("layout", list(UV_LAYOUTS))
def test_real_uv_editable_installs_are_mutated_in_the_tree(
    python_repo: Repo, run_cli: RunCli, monkeypatch: pytest.MonkeyPatch, layout: str
) -> None:
    monkeypatch.delenv("PYTHONPATH", raising=False)
    monkeypatch.delenv("UV_NO_SYNC", raising=False)
    package, pyproject, line = UV_LAYOUTS[layout]
    synced(python_repo, package, pyproject, line)
    product = f"{package}/cart.py"
    story(python_repo, {product: SHIPPING, "tests/test_shipping.py": WEAK_PYTEST})
    before = installed(python_repo)

    weak = only(run_cli, python_repo, "mutation")
    python_repo.write("tests/test_shipping.py", BOUNDARY_PYTEST)
    python_repo.commit("Test the boundary")
    strong = only(run_cli, python_repo, "mutation")

    assert weak.out == (
        f"FAIL mutation: 1 of 2 mutants not killed: {product}:6: >= -> > "
        f"[mutant:{product}:6:total >= 100#1:>=->>]\n"
    )
    assert strong.out == "PASS mutation: 2 mutants in 1 file: 2 killed\n"
    assert trees(python_repo) == []
    assert not list(git_ops.trees_dir(python_repo.root).parent.glob("*/.*.py"))
    assert installed(python_repo) == before


NODE_TEST = "node --test --test-reporter=junit --test-reporter-destination={out} {tests}"
PNPM_WORKSPACE = {
    "pnpm-workspace.yaml": 'packages:\n  - "packages/*"\n',
    "packages/a/package.json": (
        '{"name": "@shop/a", "version": "1.0.0", "type": "module", "main": "src/discount.js"}\n'
    ),
    "packages/b/package.json": (
        '{"name": "@shop/b", "version": "1.0.0", "type": "module", '
        '"dependencies": {"@shop/a": "workspace:*"}}\n'
    ),
}
NODE_SPEC = (
    'import {{ describe, test }} from "node:test";\n'
    'import assert from "node:assert";\n'
    'import {{ big }} from "@shop/a";\n'
    'describe("big", () => {{\n'
    '  test("a large order is big", () => assert.ok(big(150)));\n'
    "{more}"
    "}});\n"
)
NODE_BOUNDARY = '  test("an order of exactly 100 is big", () => assert.ok(big(100)));\n'


def pnpm_installed(repo: Repo) -> None:
    """Make the checkout a pnpm workspace whose package `@shop/b` depends on `@shop/a`, as
    pnpm installs it, or skip the test where pnpm cannot install it."""
    pnpm, node = shutil.which("pnpm"), shutil.which("node")
    if pnpm is None or node is None:
        pytest.skip("pnpm or node is not installed")
    junit = subprocess.run([node, "--test-reporter=junit", "-e", ""], check=False).returncode == 0
    if not junit:
        pytest.skip("node has no JUnit test reporter")
    shutil.rmtree(repo.root / "node_modules")
    deps = ["node_modules", "packages/b/node_modules"]
    publish(
        repo, {**PNPM_WORKSPACE, **settings(depDirs=deps, commands={"scenarioTest": NODE_TEST})}
    )
    try:
        subprocess.run(
            [pnpm, "install", "--offline", "--config.confirmModulesPurge=false"],
            cwd=repo.root,
            check=True,
            capture_output=True,
        )
    except subprocess.CalledProcessError:
        pytest.skip("pnpm install failed")


def test_real_pnpm_workspace_packages_are_mutated_in_the_tree(
    js_repo: Repo, run_cli: RunCli
) -> None:
    pnpm_installed(js_repo)
    product = "packages/a/src/discount.js"
    spec = "packages/b/test/discount.test.js"
    hoisted = js_repo.root / "node_modules/.pnpm/node_modules/@shop/a"
    story(
        js_repo,
        {product: "export const big = (total) => total >= 100;\n", spec: NODE_SPEC.format(more="")},
    )

    weak = only(run_cli, js_repo, "mutation")
    js_repo.write(spec, NODE_SPEC.format(more=NODE_BOUNDARY))
    js_repo.commit("Test the boundary")
    strong = only(run_cli, js_repo, "mutation")

    assert hoisted.is_symlink()
    assert weak.out == (
        f"FAIL mutation: 1 of 1 mutant not killed: {product}:1: >= -> > "
        f"[mutant:{product}:1:total >= 100#1:>=->>]\n"
    )
    assert strong.out == "PASS mutation: 1 mutant in 1 file: 1 killed\n"
    assert trees(js_repo) == []
