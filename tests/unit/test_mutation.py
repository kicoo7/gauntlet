import json
import os
import shlex
import sys
import time
from collections.abc import Sequence
from pathlib import Path
from typing import cast

import pytest

from gauntlet import gate_checks, git_ops, mutation_check, workers
from gauntlet.ast_engine import Mutant
from gauntlet.errors import UsageError
from gauntlet.gate_checks import Timed
from gauntlet.mutation_check import Ran
from tests.conftest import Repo, RunCli, trees
from tests.stories import approve, checks, only, publish, story
from tests.tools import PYTHON, RUNNER, lines, settings

DISCOUNT = "src/discount.ts"
SPEC = "src/discount.spec.ts"
BIG = "export const big = (total: number): boolean => total >= 100;\n"
STRONG = "// test keeps the boundary | src/discount.ts | total >= 100\n"
WEAK = "// test names the function | src/discount.ts | export const big\n"
ALONE = f"{RUNNER} {{out}} {{tests}}"
ID = "mutant:src/discount.ts:1:>=->>"
TWO = BIG + "export const large = (total: number): boolean => total >= 200;\n"
TWO_STRONG = STRONG + "// test keeps the other boundary | src/discount.ts | total >= 200\n"
MUTATED = "total > "
NO_COMMAND = "SKIP mutation: no commands.scenarioTest with {tests} and {out} configured"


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
    assert recorded(runs) == [[SPEC], [SPEC]]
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
    approve(js_repo, items=[ID, "mutant:src/discount.ts:1:>->>="])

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
        "[mutant:src/discount.ts:2:*->/]",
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
    assert detail.endswith(f"{DISCOUNT}:20: >= -> > [mutant:src/discount.ts:20:>=->>], and 2 more")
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
    assert recorded(runs) == [[SPEC], [SPEC]]


def test_without_a_related_test_every_changed_test_file_runs(
    js_repo: Repo, run_cli: RunCli, runs: Path
) -> None:
    configured(js_repo)
    unrelated = "src/checks/limits.spec.ts"
    story(js_repo, {DISCOUNT: BIG, unrelated: STRONG})

    result = only(run_cli, js_repo, "mutation")

    assert result.code == 0
    assert recorded(runs) == [[unrelated], [unrelated]]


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


def test_tests_that_fail_without_a_mutant_cannot_judge_one(
    js_repo: Repo, run_cli: RunCli, runs: Path
) -> None:
    configured(js_repo)
    story(js_repo, {DISCOUNT: BIG, SPEC: STRONG + "// test is broken | src/nothing.ts | x\n"})

    result = only(run_cli, js_repo, "mutation")

    assert result.code == 1
    assert result.out == (
        f"FAIL mutation: 1 mutant of {DISCOUNT} not tested: its tests fail without a mutant "
        f"({SPEC})\n"
    )
    assert recorded(runs) == [[SPEC]]


def test_tests_that_run_no_test_cannot_judge_a_mutant(js_repo: Repo, run_cli: RunCli) -> None:
    configured(js_repo)
    story(js_repo, {DISCOUNT: BIG, SPEC: "// skip later\n"})

    result = only(run_cli, js_repo, "mutation")

    assert result.out == (
        f"FAIL mutation: 1 mutant of {DISCOUNT} not tested: its tests ran no test ({SPEC})\n"
    )


def test_tests_that_write_no_report_cannot_judge_a_mutant(js_repo: Repo, run_cli: RunCli) -> None:
    configured(js_repo, "true {out} {tests}")
    story(js_repo, {DISCOUNT: BIG, SPEC: STRONG})

    result = only(run_cli, js_repo, "mutation")

    assert result.out == (
        f"FAIL mutation: 1 mutant of {DISCOUNT} not tested: its tests wrote no readable report "
        f"({SPEC})\n"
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
        f"FAIL mutation: 1 mutant of {DISCOUNT} not tested: its tests could not start ({SPEC})\n"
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
        "[mutant:src/other.ts:1:<-><=]\n"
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


def test_a_mutant_that_runs_past_its_time_limit_is_not_killed(
    js_repo: Repo, run_cli: RunCli, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(mutation_check, "MIN_TIMEOUT", 0.5)
    configured(js_repo, when_mutated("sleep 20"))
    story(js_repo, {DISCOUNT: BIG, SPEC: STRONG})

    started = time.monotonic()
    result = only(run_cli, js_repo, "mutation")

    assert time.monotonic() - started < 10
    assert result.code == 1
    assert result.out == (
        f"FAIL mutation: 1 of 1 mutant not killed: {DISCOUNT}:1: >= -> > (its test run timed "
        f"out) [{ID}]\n"
    )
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
    assert len(lines(places)) == 6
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

    assert len(lines(places)) == 3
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
    assert len(found) == 3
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
    assert len(texts) == 6
    big, large = TWO.splitlines()
    assert texts == [big, large, big.replace(">=", ">"), large, big, large.replace(">=", ">")]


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
        "1 of 2 mutants not killed: src/shop/cart.py:6: >= -> > [mutant:src/shop/cart.py:6:>=->>]"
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
        "[mutant:src/shop/cart.py:6:>=->>]\n"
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


def test_the_approval_id_holds_the_change_on_one_line() -> None:
    mutant = Mutant(3, "return", "compute(\n    a,\n    b)", "null", 0, 0, "")
    assert mutation_check.approval("src/a.ts", mutant) == "mutant:src/a.ts:3:compute( a, b)->null"


def test_a_timed_run_stops_everything_it_started(tmp_path: Path) -> None:
    pid_file = tmp_path / "pid"
    line = f"sleep 30 & echo $! > {shlex.quote(str(pid_file))}; wait"

    timed = gate_checks.run_shell_timed(line, tmp_path, (), 0.5, {})

    assert timed.code is None
    assert 0.4 < timed.seconds < 10
    pid = int(pid_file.read_text(encoding="utf-8"))
    time.sleep(0.2)
    with pytest.raises(ProcessLookupError):
        os.kill(pid, 0)


def test_a_timed_run_gets_the_scrubbed_environment_and_the_extra_variables(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("SHOP_TOKEN", "t0k3n")
    monkeypatch.setenv("SHOP_COLOUR", "blue")
    line = 'echo "${SHOP_TOKEN:-none} $SHOP_COLOUR $EXTRA"; exit 4'

    timed = gate_checks.run_shell_timed(line, tmp_path, (), 10, {"EXTRA": "more"})

    assert (timed.code, timed.output) == (4, "none blue more\n")


def test_a_timed_run_that_cannot_start_is_a_usage_error(tmp_path: Path) -> None:
    with pytest.raises(UsageError, match="the shell could not start"):
        gate_checks.run_shell_timed("true", tmp_path / "missing", (), 10, {})
