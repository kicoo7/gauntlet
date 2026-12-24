import json
import os
import shlex
import sys
import threading
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import replace
from pathlib import Path

import pytest

from gauntlet.core import config, git_ops, workers
from gauntlet.core.config import Memory
from gauntlet.gate import ast_engine, gate_checks
from gauntlet.gate.gate_checks import Context
from gauntlet.gate.protocol.plan import parse
from gauntlet.gate.testing import scenarios
from gauntlet.gate.testing.suite_reports import Report
from gauntlet.memory import episodes
from gauntlet.memory.episodes import Handoff
from tests.conftest import Repo, Result, RunCli, check_lines, trees
from tests.stories import BRANCH, approve, plan_text

RUNNER = Path(__file__).parents[1] / "fake_runner.py"
SCENARIO_TEST = f"{shlex.quote(sys.executable)} {shlex.quote(str(RUNNER))} {{out}} {{tests}}"

PLAN = """\
# Discounts

```gherkin
Feature: Discounts

  Scenario: S1 — applies the discount
    Then the total is lower

  @passes-on-base
  Scenario: S2 — adds the prices
    Then the total is the sum
```
"""
CART = "export const total = (prices) => discount(prices.reduce((sum, price) => sum + price, 0));\n"
S1 = "test S1 applies the discount | src/cart.ts | discount\n"
S2 = "test S2 adds the prices | src/cart.ts | reduce\n"
TEST_FILE = "spec/discounts/cart.spec.ts"
MODULE = "src/discount.ts"
SCENARIOS = (
    "  Scenario: S1 — applies the discount\n"
    "    Then the total is lower\n\n"
    "  @passes-on-base\n"
    "  Scenario: S2 — adds the prices\n"
    "    Then the total is the sum\n"
)
WHOLE_PLAN = plan_text(SCENARIOS, [TEST_FILE], ["src/cart.ts", MODULE])


def story(
    repo: Repo, tests: str, plan: str | None = PLAN, command: str | None = SCENARIO_TEST
) -> None:
    """A committed story: the cart gets a discount and `tests` is its new test file. The plan
    stays a local file, as in a real run."""
    repo.story_branch()
    repo.write(
        ".gauntlet.json", json.dumps({"commands": {"scenarioTest": command} if command else {}})
    )
    repo.write("src/cart.ts", CART)
    repo.write(MODULE, "export const discount = (total) => total * 0.9;\n")
    repo.write(TEST_FILE, tests)
    repo.commit("Apply the discount")
    if plan is not None:
        repo.write(".gauntlet/plan.md", plan)


def configured_on_the_base(repo: Repo, **commands: str) -> None:
    """Put the commands on main and on origin/main, where the gate lets a story find them."""
    repo.write(".gauntlet.json", json.dumps({"commands": commands}))
    repo.commit("Configure the gate")
    repo.git("push", "origin", "main")


def as_comments(tests: str) -> str:
    """The instructions of a test file as comments, so that the file parses as TypeScript."""
    return "".join(f"// {line}\n" for line in tests.splitlines())


def only_with_the_discount_module(otherwise: str) -> str:
    """A command that runs the tests where the story's new module exists, so on HEAD, and
    `otherwise` on the base commit."""
    return f"if test -f {MODULE}; then {SCENARIO_TEST}; else {otherwise}; fi"


def gate(run_cli: RunCli, repo: Repo) -> Result:
    return run_cli("gate", "--only", "scenarios", cwd=repo.root)


def _approve_plan(repo: Repo, plan_body: str) -> None:
    plan_hash = parse(plan_body).content_hash
    head = repo.head()
    episodes.add_handoff(
        repo.root,
        Handoff(1.0, BRANCH, 1, "planner", "done", "p1", "plan", head, plan_hash, None),
        Memory(),
    )
    episodes.add_handoff(
        repo.root,
        Handoff(2.0, BRANCH, 1, "plan-reviewer", "approved", "r1", "ok", head, plan_hash, None),
        Memory(),
    )
    episodes.add_handoff(
        repo.root,
        Handoff(3.0, BRANCH, 1, "plan-reviewer", "approved", "r2", "ok", head, plan_hash, None),
        Memory(),
    )
    approve(repo, planHash=plan_hash)


def test_scenarios_that_fail_on_the_base_or_are_tagged_as_passing_there_are_proven(
    js_repo: Repo, run_cli: RunCli
) -> None:
    configured_on_the_base(js_repo, scenarioTest=SCENARIO_TEST)
    story(js_repo, as_comments(S1 + S2), plan=WHOLE_PLAN)
    _approve_plan(js_repo, WHOLE_PLAN)

    result = run_cli("gate", "--fast", cwd=js_repo.root)

    assert result.code == 0
    assert result.out.splitlines()[-4:] == [
        "PASS scenarios: 2 scenarios: 1 fail on the base and pass now, 1 pass on both",
        "SKIP mutation: skipped by --fast",
        "SKIP unit-repeat: skipped by --fast",
        "SKIP bench: skipped by --fast",
    ]
    assert check_lines(result)[0] == "PASS clean-tree: nothing uncommitted or untracked"
    assert trees(js_repo) == []


def test_without_a_plan_the_check_is_skipped(js_repo: Repo, run_cli: RunCli) -> None:
    story(js_repo, S1 + S2, plan=None)

    result = gate(run_cli, js_repo)

    assert (result.code, result.out) == (0, "SKIP scenarios: no .gauntlet/plan.md\n")


def test_a_plan_without_a_scenario_fails(js_repo: Repo, run_cli: RunCli) -> None:
    story(js_repo, S1, plan="# Plan\n\nScenario: S1 outside a gherkin block\n", command=None)

    result = gate(run_cli, js_repo)

    assert result.code == 1
    assert result.out == "FAIL scenarios: .gauntlet/plan.md has no scenario in a gherkin block\n"


@pytest.mark.parametrize(
    ("scenario_lines", "detail"),
    [
        (
            "Scenario: applies the discount\n",
            'the scenario "applies the discount" has no id, start its title with one like S1',
        ),
        ("Scenario: S1 one\nScenario: S1 two\n", "S1 names more than one scenario"),
    ],
)
def test_a_scenario_without_an_id_of_its_own_fails(
    js_repo: Repo, run_cli: RunCli, scenario_lines: str, detail: str
) -> None:
    story(js_repo, S1, plan=f"```gherkin\n{scenario_lines}```\n")

    assert gate(run_cli, js_repo).out == f"FAIL scenarios: {detail}\n"


def test_without_a_scenario_test_command_the_check_is_skipped(
    js_repo: Repo, run_cli: RunCli
) -> None:
    story(js_repo, S1 + S2, command=None)

    result = gate(run_cli, js_repo)

    assert (result.code, result.out) == (0, "SKIP scenarios: no command configured\n")


def test_a_story_that_changed_no_test_file_fails(js_repo: Repo, run_cli: RunCli) -> None:
    js_repo.story_branch()
    js_repo.write(".gauntlet.json", json.dumps({"commands": {"scenarioTest": "true"}}))
    js_repo.write("src/cart.ts", CART)
    js_repo.commit("Apply the discount")
    js_repo.write(".gauntlet/plan.md", PLAN)

    result = gate(run_cli, js_repo)

    assert (result.code, result.out) == (1, "FAIL scenarios: no changed test file\n")


def test_a_scenario_id_matches_only_as_a_whole_word(js_repo: Repo, run_cli: RunCli) -> None:
    plan = (
        "```gherkin\n"
        "Scenario: S3 rounds the total\n"
        "Scenario: S4 keeps the currency\n"
        "Scenario: S5 shows the saving\n"
        "```\n"
    )
    tests = (
        "test S30 is another scenario | src/cart.ts | discount\n"
        "test XS3 is no scenario | src/cart.ts | discount\n"
        "test S3_1 is one word | src/cart.ts | discount\n"
        "test cart [S4] keeps the currency | src/cart.ts | discount\n"
        "test the saving is shown (S5) | src/cart.ts | discount\n"
    )
    story(js_repo, tests, plan)

    result = gate(run_cli, js_repo)

    assert (result.code, result.out) == (1, "FAIL scenarios: S3 has no test\n")


def test_every_failing_scenario_is_listed_with_its_reason(js_repo: Repo, run_cli: RunCli) -> None:
    plan = (
        "```gherkin\n"
        "Scenario: S1 adds the prices, as before\n"
        "@passes-on-base\n"
        "Scenario: S2 applies the discount, tagged by mistake\n"
        "Scenario: S3 has no test\n"
        "Scenario: S4 is not delivered\n"
        "Scenario: S5 is skipped\n"
        "Scenario: S6 applies the discount\n"
        "```\n"
    )
    tests = (
        "test S1 adds the prices | src/cart.ts | reduce\n"
        "test S2 applies the discount | src/cart.ts | discount\n"
        "test S4 rounds | src/cart.ts | round\n"
        "skip S5 one day\n"
        "test S6 applies the discount | src/cart.ts | discount\n"
    )
    story(js_repo, tests, plan)

    result = gate(run_cli, js_repo)

    assert result.code == 1
    assert result.out == (
        'FAIL scenarios: S1 must fail on the base, but "S1 adds the prices" passes on the base; '
        'S2 is tagged @passes-on-base, but "S2 applies the discount" fails on the base; '
        "S3 has no test; "
        'S4 must pass now, but "S4 rounds" fails; '
        'S5 must pass now, but "S5 one day" is skipped\n'
    )
    assert "failing 'scenarios' check in product code" in result.next_lines[0]
    assert trees(js_repo) == []


def test_every_test_of_a_scenario_must_fail_on_the_base(js_repo: Repo, run_cli: RunCli) -> None:
    tests = S1 + "test S1 still adds the prices | src/cart.ts | reduce\n" + S2
    story(js_repo, tests)

    assert gate(run_cli, js_repo).out == (
        'FAIL scenarios: S1 must fail on the base, but "S1 still adds the prices" passes on the '
        "base\n"
    )


def test_a_test_file_that_does_not_load_on_the_base_counts_as_failing_there(
    js_repo: Repo, run_cli: RunCli
) -> None:
    plan = "```gherkin\nScenario: S1 applies the discount\nScenario: S2 rounds\n```\n"
    story(js_repo, f"needs {MODULE}\n" + S1, plan)
    js_repo.write("src/round.test.ts", f"test S2 rounds | {MODULE} | total\n")
    js_repo.commit("Test the rounding")

    result = gate(run_cli, js_repo)

    assert result.code == 0
    assert result.out == (
        "PASS scenarios: 2 scenarios: 2 fail on the base and pass now, 0 pass on both "
        "(S1: the test file does not load on the base: Cannot find module 'src/discount.ts')\n"
    )


def test_a_tagged_scenario_whose_test_file_does_not_load_on_the_base_fails(
    js_repo: Repo, run_cli: RunCli
) -> None:
    story(js_repo, f"needs {MODULE}\n" + S1 + S2)

    assert gate(run_cli, js_repo).out == (
        'FAIL scenarios: S2 is tagged @passes-on-base, but "S2 adds the prices" does not load on '
        "the base: Cannot find module 'src/discount.ts'\n"
    )


def test_a_test_file_that_does_not_load_now_fails(js_repo: Repo, run_cli: RunCli) -> None:
    story(js_repo, "needs src/missing.ts\n" + S1 + S2)

    assert gate(run_cli, js_repo).out == (
        f"FAIL scenarios: {TEST_FILE} does not load now: Cannot find module 'src/missing.ts'; "
        "S1 has no test; S2 has no test\n"
    )


def test_a_test_that_did_not_run_on_the_base_proves_nothing(js_repo: Repo, run_cli: RunCli) -> None:
    story(js_repo, S1 + S2, command=only_with_the_discount_module("echo '{}' > {out}"))

    assert gate(run_cli, js_repo).out == (
        'FAIL scenarios: S1 must fail on the base, but "S1 applies the discount" did not run on '
        'the base; S2 is tagged @passes-on-base, but "S2 adds the prices" did not run on the base\n'
    )


def test_a_changed_test_file_reaches_the_base_tree_in_its_present_version(
    js_repo: Repo, run_cli: RunCli
) -> None:
    js_repo.write("src/cart.test.ts", "test S2 adds the prices | src/cart.ts | no such text\n")
    js_repo.commit("Break the test on the base")
    js_repo.git("push", "origin", "main")
    js_repo.story_branch()
    js_repo.write(".gauntlet.json", json.dumps({"commands": {"scenarioTest": SCENARIO_TEST}}))
    js_repo.write("src/cart.ts", CART)
    js_repo.write("src/cart.test.ts", S1 + S2)
    js_repo.commit("Apply the discount")
    js_repo.write(".gauntlet/plan.md", PLAN)

    assert gate(run_cli, js_repo).out == (
        "PASS scenarios: 2 scenarios: 1 fail on the base and pass now, 1 pass on both\n"
    )


def test_a_command_that_writes_no_report_fails_with_its_last_40_lines(
    js_repo: Repo, run_cli: RunCli
) -> None:
    story(js_repo, S1 + S2, command="seq 1 45; echo {tests}")

    result = gate(run_cli, js_repo)

    assert result.code == 1
    assert result.out.splitlines() == [
        "FAIL scenarios: commands.scenarioTest wrote no report, it must write its JSON or JUnit "
        "XML report to {out} (run on HEAD)",
        *[str(number) for number in range(7, 46)],
        TEST_FILE,
    ]
    assert trees(js_repo) == []


def test_a_report_that_is_neither_json_nor_junit_xml_fails(js_repo: Repo, run_cli: RunCli) -> None:
    story(js_repo, S1 + S2, command="echo oops; echo '<html/>' > {out}")

    lines = gate(run_cli, js_repo).out.splitlines()

    assert lines[0].startswith(
        "FAIL scenarios: commands.scenarioTest wrote a report that cannot be read as Jest/Vitest "
        "JSON or pytest JUnit XML ("
    )
    assert lines[0].endswith("(run on HEAD)")
    assert lines[1:] == ["oops"]


def test_a_missing_report_on_the_base_fails_and_the_tree_is_removed(
    js_repo: Repo, run_cli: RunCli
) -> None:
    story(js_repo, S1 + S2, command=only_with_the_discount_module("echo crashed"))

    result = gate(run_cli, js_repo)

    assert result.code == 1
    assert result.out.splitlines() == [
        "FAIL scenarios: commands.scenarioTest wrote no report, it must write its JSON or JUnit "
        "XML report to {out} (run on the base commit)",
        "crashed",
    ]
    assert trees(js_repo) == []


def test_the_base_tree_is_removed_when_the_check_breaks_off(js_repo: Repo, run_cli: RunCli) -> None:
    js_repo.write("spec", "a file where the story has a folder\n")
    js_repo.commit("Add a file named spec")
    js_repo.git("push", "origin", "main")
    js_repo.story_branch()
    js_repo.git("rm", "--quiet", "spec")
    js_repo.write(".gauntlet.json", json.dumps({"commands": {"scenarioTest": SCENARIO_TEST}}))
    js_repo.write("src/cart.ts", CART)
    js_repo.write(TEST_FILE, S1 + S2)
    js_repo.commit("Apply the discount")
    js_repo.write(".gauntlet/plan.md", PLAN)

    result = gate(run_cli, js_repo)

    assert result.code == 2
    assert f"{TEST_FILE} could not be copied into the tree of the base commit" in result.err
    assert trees(js_repo) == []


def test_copying_tests_never_writes_outside_the_base_tree_through_a_symlink(
    js_repo: Repo, run_cli: RunCli, tmp_path: Path
) -> None:
    outside = tmp_path / "outside"
    outside.mkdir()
    victim = outside / "victim.ts"
    victim.write_text("untouched\n", encoding="utf-8")
    (js_repo.root / "spec").mkdir()
    (js_repo.root / "spec" / "discounts").symlink_to(outside)
    js_repo.commit("Symlink discounts outside")
    js_repo.git("push", "origin", "main")
    js_repo.story_branch()
    js_repo.git("rm", "--quiet", "spec/discounts")
    js_repo.write(".gauntlet.json", json.dumps({"commands": {"scenarioTest": SCENARIO_TEST}}))
    js_repo.write("src/cart.ts", CART)
    js_repo.write(TEST_FILE, S1 + S2)
    js_repo.commit("Replace symlink with test folder")
    js_repo.write(".gauntlet/plan.md", PLAN)

    result = gate(run_cli, js_repo)

    assert result.code == 2
    assert f"{TEST_FILE} could not be copied into the tree of the base commit" in result.err
    assert victim.read_text(encoding="utf-8") == "untouched\n"
    assert not (outside / "cart.spec.ts").exists()
    assert trees(js_repo) == []


def test_the_base_run_happens_in_a_tree_of_the_base_commit_with_dependencies_linked(
    js_repo: Repo, run_cli: RunCli, tmp_path: Path
) -> None:
    log = tmp_path / "runs.txt"
    record = f"(pwd; git rev-parse HEAD; ls node_modules) >> {shlex.quote(str(log))}"
    base = js_repo.head()
    story(js_repo, S1 + S2, command=f"{record}; {SCENARIO_TEST}")
    head = js_repo.head()

    result = gate(run_cli, js_repo)
    here, head_commit, _, there, base_commit, linked = log.read_text(encoding="utf-8").split()

    assert result.code == 0
    assert (here, head_commit) == (str(js_repo.root), head)
    assert Path(there).parent == git_ops.trees_dir(js_repo.root)
    assert (base_commit, linked) == (base, "left-pad")
    assert not Path(there).exists()
    assert (js_repo.root / js_repo.dep_file).is_file()


def test_the_tree_of_the_base_commit_gets_the_local_paths_of_link_paths(
    js_repo: Repo, run_cli: RunCli, tmp_path: Path
) -> None:
    log = tmp_path / "runs.txt"
    record = f"cat next-env.d.ts >> {shlex.quote(str(log))}"
    story(js_repo, S1 + S2)
    commands = {"scenarioTest": f"{record}; {SCENARIO_TEST}"}
    js_repo.write(
        ".gauntlet.json", json.dumps({"commands": commands, "linkPaths": ["next-env.d.ts"]})
    )
    js_repo.commit("Name the local file")
    js_repo.write("next-env.d.ts", "local types\n")

    result = gate(run_cli, js_repo)

    assert result.code == 0
    assert log.read_text(encoding="utf-8") == "local types\nlocal types\n"


def test_a_runner_that_finds_no_tests_below_a_git_folder_still_runs_on_the_base(
    js_repo: Repo, run_cli: RunCli
) -> None:
    like_jest = (
        'case "$(pwd -P)/" in */.git/*) echo "No tests found, exiting with code 1"; exit 1;; esac; '
        + SCENARIO_TEST
    )
    story(js_repo, S1 + S2, command=like_jest)

    result = gate(run_cli, js_repo)

    assert result.out == (
        "PASS scenarios: 2 scenarios: 1 fail on the base and pass now, 1 pass on both\n"
    )
    assert result.code == 0


def test_the_check_is_skipped_after_a_failed_command_check(js_repo: Repo, run_cli: RunCli) -> None:
    configured_on_the_base(js_repo, test="false", scenarioTest=SCENARIO_TEST)
    js_repo.story_branch()
    js_repo.write(TEST_FILE, as_comments(S1 + S2))
    js_repo.commit("Add the tests")
    js_repo.write(".gauntlet/plan.md", WHOLE_PLAN)
    _approve_plan(js_repo, WHOLE_PLAN)

    result = run_cli("gate", cwd=js_repo.root)

    assert result.code == 1
    assert [line for line in check_lines(result) if line.startswith("FAIL")] == [
        "FAIL test: exit code 1: false"
    ]
    assert result.out.splitlines()[-4] == "SKIP scenarios: earlier checks failed"
    assert "failing 'test' check" in result.next_lines[0]


def test_the_check_works_in_a_python_repository(python_repo: Repo, run_cli: RunCli) -> None:
    pytest_cmd = (
        f"PYTHONPATH=src {shlex.quote(sys.executable)} -m pytest -q -p no:cacheprovider "
        "--junitxml={out} {tests}"
    )
    python_repo.story_branch()
    python_repo.write(".gauntlet.json", json.dumps({"commands": {"scenarioTest": pytest_cmd}}))
    python_repo.write(
        "src/shop/cart.py",
        "def total(prices: list[float], off: bool = False) -> float:\n"
        "    return sum(prices) * (0.9 if off else 1.0)\n",
    )
    python_repo.write(
        "tests/test_discount.py",
        "from shop.cart import total\n\n\n"
        "def test_s1_applies_the_discount() -> None:\n"
        "    assert total([10], off=True) == 9.0\n\n\n"
        "def test_S2_adds_the_prices() -> None:\n"
        "    assert total([1, 2]) == 3\n\n\n"
        "def test_s10_rounds_the_total() -> None:\n"
        "    assert total([1, 2]) == 3\n",
    )
    python_repo.commit("Apply the discount")
    python_repo.write(".gauntlet/plan.md", PLAN)

    assert gate(run_cli, python_repo).out == (
        "PASS scenarios: 2 scenarios: 1 fail on the base and pass now, 1 pass on both\n"
    )


def test_two_tests_with_one_name_and_different_results_on_the_base_prove_nothing(
    js_repo: Repo, run_cli: RunCli
) -> None:
    twice = S1 + "test S1 applies the discount | src/cart.ts | reduce\n" + S2
    story(js_repo, twice)

    assert gate(run_cli, js_repo).out == (
        'FAIL scenarios: S1 must fail on the base, but "S1 applies the discount" has more than '
        "one result on the base\n"
    )
    assert scenarios.NAME == "scenarios"


def two_parts(first: str = " · [S1]", second: str = " · [S2]") -> str:
    """A plan of two parts with one scenario each, with these ends of the part headers."""
    task = (
        "<details>\n<summary><strong>TASK-0{0}</strong> · [S{0}] · Write the test</summary>\n\n"
        "- **Change:** `spec/part{0}.spec.ts`\n\n</details>\n\n"
    )
    return (
        "# Plan: Discounts\n\n- **Branch:** `feat/cart` · **Base:** `origin/main`\n\n"
        "## 1. Problem & Goal\nA cart has no discount.\n\n"
        "## 2. Gherkin Scenarios\n```gherkin\nScenario: S1 — applies the discount\n\n"
        "Scenario: S2 — refuses an unknown code\n```\n\n"
        f"## 3. Tasks\n\n### Part 1 of 2 · Discounts{first}\n\n{task.format(1)}"
        f"### Part 2 of 2 · Codes{second}\n\n{task.format(2)}"
    )


def test_a_named_part_proves_only_the_scenarios_of_that_part(
    js_repo: Repo, run_cli: RunCli
) -> None:
    story(js_repo, as_comments(S1), plan=two_parts())

    whole = gate(run_cli, js_repo)
    first = run_cli("gate", "--only", "scenarios", "--part", "1", cwd=js_repo.root)
    second = run_cli("gate", "--only", "scenarios", "--part", "2", cwd=js_repo.root)

    assert (whole.code, whole.out) == (
        0,
        "PASS scenarios: 1 scenarios: 1 fail on the base and pass now, 0 pass on both\n",
    )
    assert (first.code, first.out) == (
        0,
        "PASS scenarios: 1 scenarios: 1 fail on the base and pass now, 0 pass on both\n",
    )
    assert (second.code, second.out) == (1, "FAIL scenarios: S2 has no test\n")


def test_a_part_header_without_ids_stands_for_the_scenarios_of_its_tasks(
    js_repo: Repo, run_cli: RunCli
) -> None:
    story(js_repo, as_comments(S1), plan=two_parts(first=""))

    first = run_cli("gate", "--only", "scenarios", "--part", "1", cwd=js_repo.root)

    assert first.out == (
        "PASS scenarios: 1 scenarios: 1 fail on the base and pass now, 0 pass on both\n"
    )


def test_a_named_part_whose_header_names_no_scenario_of_the_plan_fails(
    js_repo: Repo, run_cli: RunCli
) -> None:
    story(js_repo, as_comments(S1), plan=two_parts(second=" · [S9]"))

    second = run_cli("gate", "--only", "scenarios", "--part", "2", cwd=js_repo.root)

    assert (second.code, second.out) == (
        1,
        "FAIL scenarios: part 2 names no scenario of the plan\n",
    )


def test_a_problem_with_the_ids_of_the_scenarios_fails_whatever_part_is_named(
    js_repo: Repo, run_cli: RunCli
) -> None:
    story(js_repo, as_comments(S1), plan=two_parts().replace("Scenario: S2", "Scenario: S1"))

    first = run_cli("gate", "--only", "scenarios", "--part", "1", cwd=js_repo.root)

    assert first.out == "FAIL scenarios: S1 names more than one scenario\n"


def test_an_unrelated_base_load_error_fails_even_with_no_product_change(
    js_repo: Repo, run_cli: RunCli
) -> None:
    js_repo.story_branch()
    js_repo.write(".gitignore", "node_modules/\ngenerated/\n")
    js_repo.write(".gauntlet.json", json.dumps({"commands": {"scenarioTest": SCENARIO_TEST}}))
    js_repo.write(
        TEST_FILE,
        "needs generated/client.ts\ntest S1 already true on base | src/cart.ts | reduce\n",
    )
    js_repo.commit("Add test needing ignored generated file")
    js_repo.write("generated/client.ts", "export const ok = true;\n")
    js_repo.write(".gauntlet/plan.md", "```gherkin\nScenario: S1 already true on base\n```\n")

    result = gate(run_cli, js_repo)

    assert result.code == 1
    assert "does not load on the base for an unrelated reason" in result.out
    assert "Cannot find module 'generated/client.ts'" in result.out


def test_a_changed_test_helper_is_copied_into_the_base_tree(js_repo: Repo, run_cli: RunCli) -> None:
    js_repo.story_branch()
    js_repo.write(".gauntlet.json", json.dumps({"commands": {"scenarioTest": SCENARIO_TEST}}))
    js_repo.write("spec/helpers.ts", "export const make = () => 1;\n")
    js_repo.write(
        TEST_FILE,
        "needs spec/helpers.ts\ntest S1 already true on base | src/cart.ts | reduce\n",
    )
    js_repo.commit("Add test with helper and no product change")
    js_repo.write(".gauntlet/plan.md", "```gherkin\nScenario: S1 already true on base\n```\n")

    result = gate(run_cli, js_repo)

    assert result.code == 1
    assert result.out == (
        'FAIL scenarios: S1 must fail on the base, but "S1 already true on base" passes on the '
        "base\n"
    )


def test_a_python_test_importing_a_new_module_passes_and_prints_the_error(
    python_repo: Repo, run_cli: RunCli
) -> None:
    pytest_cmd = (
        f"PYTHONPATH=src {shlex.quote(sys.executable)} -m pytest -q -p no:cacheprovider "
        "--continue-on-collection-errors --junitxml={out} {tests}"
    )
    python_repo.story_branch()
    python_repo.write(".gauntlet.json", json.dumps({"commands": {"scenarioTest": pytest_cmd}}))
    python_repo.write("src/shop/discount.py", "def apply(x: float) -> float:\n    return x * 0.9\n")
    python_repo.write(
        "tests/test_discount.py",
        "from shop.discount import apply\n\n\ndef test_s1_applies() -> None:\n"
        "    assert apply(10) == 9.0\n",
    )
    python_repo.commit("Add discount module")
    python_repo.write(".gauntlet/plan.md", "```gherkin\nScenario: S1 applies\n```\n")

    result = gate(run_cli, python_repo)

    assert result.code == 0
    assert "does not load on the base" in result.out
    assert "No module named 'shop.discount'" in result.out


def test_a_python_test_failing_to_load_an_unrelated_module_fails(
    python_repo: Repo, run_cli: RunCli
) -> None:
    pytest_cmd = (
        f"PYTHONPATH=src {shlex.quote(sys.executable)} -m pytest -q -p no:cacheprovider "
        "--continue-on-collection-errors --junitxml={out} {tests}"
    )
    python_repo.story_branch()
    python_repo.write(".gitignore", ".venv/\nsrc/generated.py\n")
    python_repo.write(".gauntlet.json", json.dumps({"commands": {"scenarioTest": pytest_cmd}}))
    python_repo.write(
        "tests/test_discount.py",
        "import generated\n\n\ndef test_s1_always_passes() -> None:\n    assert generated.OK\n",
    )
    python_repo.commit("Add test importing ignored generated file")
    python_repo.write("src/generated.py", "OK = True\n")
    python_repo.write(".gauntlet/plan.md", "```gherkin\nScenario: S1 always passes\n```\n")

    result = gate(run_cli, python_repo)

    assert result.code == 1
    assert "does not load on the base for an unrelated reason" in result.out
    assert "No module named 'generated'" in result.out
    assert "linkPaths" in result.out


def test_jest_code_frame_and_product_importing_generated_fail(
    js_repo: Repo, run_cli: RunCli, tmp_path: Path
) -> None:
    # A Jest load error whose code frame mentions changed src/discount.ts, while the real error
    # is an unrelated missing module (generated/client) OR imported from src/discount.ts.
    report_script = tmp_path / "jest_like.py"
    report_script.write_text(
        "import json, pathlib, sys\n"
        "out, test_file = pathlib.Path(sys.argv[1]), sys.argv[2]\n"
        "abs_test = str(pathlib.Path(test_file).resolve())\n"
        "if pathlib.Path('src/discount.ts').is_file():\n"
        "    c = {'ancestorTitles': [], 'title': 'S1 ok', 'fullName': 'S1 ok',\n"
        "         'status': 'passed', 'failureMessages': []}\n"
        "    res = {'name': abs_test, 'status': 'passed', 'message': '', 'assertionResults': [c]}\n"
        "else:\n"
        "    msg = (\n"
        '        "● Test suite failed to run\\n\\n"\n'
        "        \"Cannot find module './generated/client' from 'src/discount.ts'\\n\"\n"
        "        \"  1 | import { discount } from '../src/discount';\\n\"\n"
        "    )\n"
        "    res = {'name': abs_test, 'status': 'failed', 'message': msg, 'assertionResults': []}\n"
        "out.write_text(json.dumps({'testResults': [res]}), encoding='utf-8')\n",
        encoding="utf-8",
    )
    cmd = f"{shlex.quote(sys.executable)} {shlex.quote(str(report_script))} {{out}} {{tests}}"
    story(js_repo, S1, plan="```gherkin\nScenario: S1 ok\n```\n", command=cmd)

    result = gate(run_cli, js_repo)

    assert result.code == 1
    assert "does not load on the base for an unrelated reason" in result.out
    assert "linkPaths" in result.out


@pytest.mark.parametrize(
    ("spec", "product_file", "msg_template"),
    [
        (
            "@/lib/discount",
            "src/lib/discount.ts",
            "Failed to load url {spec} (resolved id: {spec}) in {abs_test}. Does the file exist?",
        ),
        (
            "../src/discount.js",
            "src/discount.ts",
            "Failed to load url {spec} (resolved id: {spec}) in {abs_test}. Does the file exist?",
        ),
        (
            "../src/discount",
            "src/discount.ts",
            "Cannot find module '{spec}' imported from '{abs_test}'.",
        ),
        (
            "@/lib/discount",
            "src/lib/discount.ts",
            "Configuration error:\n\nCould not locate module {spec} mapped as:\n/src/lib/$1.",
        ),
    ],
    ids=["vitest2-at-alias", "vitest2-nodenext-js", "vitest-imported-from", "jest-module-mapper"],
)
def test_js_aliases_nodenext_and_runner_formats_are_accepted(
    js_repo: Repo, run_cli: RunCli, tmp_path: Path, spec: str, product_file: str, msg_template: str
) -> None:
    report_script = tmp_path / "runner_like.py"
    report_script.write_text(
        "import json, pathlib, sys\n"
        "out, test_file = pathlib.Path(sys.argv[1]), sys.argv[2]\n"
        "abs_test = str(pathlib.Path(test_file).resolve())\n"
        f"if pathlib.Path({product_file!r}).is_file():\n"
        "    c = {'ancestorTitles': [], 'title': 'S1 ok', 'fullName': 'S1 ok',\n"
        "         'status': 'passed', 'failureMessages': []}\n"
        "    res = {'name': abs_test, 'status': 'passed', 'message': '', 'assertionResults': [c]}\n"
        "else:\n"
        f"    msg = {msg_template!r}.format(spec={spec!r}, abs_test=abs_test)\n"
        "    res = {'name': abs_test, 'status': 'failed', 'message': msg, 'assertionResults': []}\n"
        "out.write_text(json.dumps({'testResults': [res]}), encoding='utf-8')\n",
        encoding="utf-8",
    )
    cmd = f"{shlex.quote(sys.executable)} {shlex.quote(str(report_script))} {{out}} {{tests}}"
    js_repo.story_branch()
    js_repo.write(".gauntlet.json", json.dumps({"commands": {"scenarioTest": cmd}}))
    js_repo.write(product_file, "export const discount = (n: number) => n * 0.9;\n")
    js_repo.write("tests/discount.test.ts", "// test\n")
    js_repo.commit("Add product and test")
    js_repo.write(".gauntlet/plan.md", "```gherkin\nScenario: S1 ok\n```\n")

    result = gate(run_cli, js_repo)

    assert result.code == 0
    assert "does not load on the base" in result.out
    # Throwaway tree path is stripped from the printed error.
    assert "gauntlet/trees/" not in result.out


def test_uv_workspace_python_layout_is_accepted(python_repo: Repo, run_cli: RunCli) -> None:
    pytest_cmd = (
        f"PYTHONPATH=packages/a/src {shlex.quote(sys.executable)} -m pytest -q -p no:cacheprovider "
        "--continue-on-collection-errors --junitxml={out} {tests}"
    )
    python_repo.story_branch()
    python_repo.write(".gauntlet.json", json.dumps({"commands": {"scenarioTest": pytest_cmd}}))
    python_repo.write("packages/a/src/pkg/__init__.py", "")
    python_repo.write("packages/a/src/pkg/discount.py", "def apply(x: int) -> int:\n    return x\n")
    python_repo.write(
        "tests/test_pkg.py",
        "from pkg.discount import apply\n\ndef test_s1_ws() -> None:\n    assert apply(1) == 1\n",
    )
    python_repo.commit("Add workspace package")
    python_repo.write(".gauntlet/plan.md", "```gherkin\nScenario: S1 ws\n```\n")

    result = gate(run_cli, python_repo)

    assert result.code == 0
    assert "No module named 'pkg'" in result.out


def test_src_fixtures_product_file_is_not_copied_to_base_tree(
    js_repo: Repo, run_cli: RunCli
) -> None:
    # src/fixtures/prices.ts is product code (not test support), so it must NOT be copied to base.
    js_repo.story_branch()
    js_repo.write(".gauntlet.json", json.dumps({"commands": {"scenarioTest": SCENARIO_TEST}}))
    js_repo.write("src/fixtures/prices.ts", "export const PRICES = [100];\n")
    js_repo.write(
        TEST_FILE,
        "test S1 reads prices | src/fixtures/prices.ts | PRICES\n",
    )
    js_repo.commit("Add product file under src/fixtures")
    js_repo.write(".gauntlet/plan.md", "```gherkin\nScenario: S1 reads prices\n```\n")

    result = gate(run_cli, js_repo)

    assert result.code == 0


def test_nested_python_submodule_does_not_match_unrelated_root_module(
    python_repo: Repo, run_cli: RunCli
) -> None:
    pytest_cmd = (
        f"PYTHONPATH=packages/a/src {shlex.quote(sys.executable)} -m pytest -q -p no:cacheprovider "
        "--continue-on-collection-errors --junitxml={out} {tests}"
    )
    python_repo.story_branch()
    python_repo.write(".gitignore", ".venv/\npackages/a/src/config.py\n")
    python_repo.write(".gauntlet.json", json.dumps({"commands": {"scenarioTest": pytest_cmd}}))
    python_repo.write("packages/a/src/pkg/__init__.py", "")
    python_repo.write("packages/a/src/pkg/config.py", "VALUE = 1\n")
    python_repo.write(
        "tests/test_pkg.py",
        "import config\n\ndef test_s1_cfg() -> None:\n    assert config.OK\n",
    )
    python_repo.commit("Add nested pkg.config while test imports unrelated root config")
    python_repo.write("packages/a/src/config.py", "OK = True\n")
    python_repo.write(".gauntlet/plan.md", "```gherkin\nScenario: S1 cfg\n```\n")

    result = gate(run_cli, python_repo)

    assert result.code == 1
    assert "does not load on the base for an unrelated reason" in result.out
    assert "No module named 'config'" in result.out


def test_bare_npm_package_name_does_not_match_nested_added_js_file(
    js_repo: Repo, run_cli: RunCli, tmp_path: Path
) -> None:
    report_script = tmp_path / "bare_pkg.py"
    report_script.write_text(
        "import json, pathlib, sys\n"
        "out, test_file = pathlib.Path(sys.argv[1]), sys.argv[2]\n"
        "abs_test = str(pathlib.Path(test_file).resolve())\n"
        "if pathlib.Path('src/lib/utils.ts').is_file():\n"
        "    c = {'ancestorTitles': [], 'title': 'S1 ok', 'fullName': 'S1 ok',\n"
        "         'status': 'passed', 'failureMessages': []}\n"
        "    res = {'name': abs_test, 'status': 'passed', 'message': '', 'assertionResults': [c]}\n"
        "else:\n"
        "    msg = \"Cannot find module 'utils' from 'tests/discount.test.ts'\"\n"
        "    res = {'name': abs_test, 'status': 'failed', 'message': msg, 'assertionResults': []}\n"
        "out.write_text(json.dumps({'testResults': [res]}), encoding='utf-8')\n",
        encoding="utf-8",
    )
    cmd = f"{shlex.quote(sys.executable)} {shlex.quote(str(report_script))} {{out}} {{tests}}"
    js_repo.story_branch()
    js_repo.write(".gauntlet.json", json.dumps({"commands": {"scenarioTest": cmd}}))
    js_repo.write("src/lib/utils.ts", "export const u = 1;\n")
    js_repo.write("tests/discount.test.ts", "// test\n")
    js_repo.commit("Add src/lib/utils.ts")
    js_repo.write(".gauntlet/plan.md", "```gherkin\nScenario: S1 ok\n```\n")

    result = gate(run_cli, js_repo)

    assert result.code == 1
    assert "does not load on the base for an unrelated reason" in result.out


def test_load_error_from_non_test_importer_fails_even_for_added_module(
    js_repo: Repo, run_cli: RunCli, tmp_path: Path
) -> None:
    report_script = tmp_path / "bad_importer.py"
    report_script.write_text(
        "import json, pathlib, sys\n"
        "out, test_file = pathlib.Path(sys.argv[1]), sys.argv[2]\n"
        "abs_test = str(pathlib.Path(test_file).resolve())\n"
        "if pathlib.Path('src/discount.ts').is_file():\n"
        "    c = {'ancestorTitles': [], 'title': 'S1 ok', 'fullName': 'S1 ok',\n"
        "         'status': 'passed', 'failureMessages': []}\n"
        "    res = {'name': abs_test, 'status': 'passed', 'message': '', 'assertionResults': [c]}\n"
        "else:\n"
        "    msg = \"Cannot find module './discount' from 'src/cart.ts'\"\n"
        "    res = {'name': abs_test, 'status': 'failed', 'message': msg, 'assertionResults': []}\n"
        "out.write_text(json.dumps({'testResults': [res]}), encoding='utf-8')\n",
        encoding="utf-8",
    )
    cmd = f"{shlex.quote(sys.executable)} {shlex.quote(str(report_script))} {{out}} {{tests}}"
    js_repo.story_branch()
    js_repo.write(".gauntlet.json", json.dumps({"commands": {"scenarioTest": cmd}}))
    js_repo.write("src/discount.ts", "export const d = 1;\n")
    js_repo.write("tests/discount.test.ts", "// test\n")
    js_repo.commit("Add src/discount.ts")
    js_repo.write(".gauntlet/plan.md", "```gherkin\nScenario: S1 ok\n```\n")

    result = gate(run_cli, js_repo)

    assert result.code == 1
    assert "does not load on the base for an unrelated reason" in result.out


def test_crafted_missing_module_for_existing_base_file_fails(
    js_repo: Repo, run_cli: RunCli, tmp_path: Path
) -> None:
    report_script = tmp_path / "crafted_existing.py"
    report_script.write_text(
        "import json, pathlib, sys\n"
        "out, test_file = pathlib.Path(sys.argv[1]), sys.argv[2]\n"
        "abs_test = str(pathlib.Path(test_file).resolve())\n"
        "if 'touched' in pathlib.Path('src/cart.ts').read_text(encoding='utf-8'):\n"
        "    c = {'ancestorTitles': [], 'title': 'S1 ok', 'fullName': 'S1 ok',\n"
        "         'status': 'passed', 'failureMessages': []}\n"
        "    res = {'name': abs_test, 'status': 'passed', 'message': '', 'assertionResults': [c]}\n"
        "else:\n"
        "    msg = \"Cannot find module '../src/cart' from 'tests/discount.test.ts'\"\n"
        "    res = {'name': abs_test, 'status': 'failed', 'message': msg, 'assertionResults': []}\n"
        "out.write_text(json.dumps({'testResults': [res]}), encoding='utf-8')\n",
        encoding="utf-8",
    )
    cmd = f"{shlex.quote(sys.executable)} {shlex.quote(str(report_script))} {{out}} {{tests}}"
    js_repo.story_branch()
    js_repo.write(".gauntlet.json", json.dumps({"commands": {"scenarioTest": cmd}}))
    js_repo.write("src/cart.ts", "export const touched = true;\n")
    js_repo.write("tests/discount.test.ts", "// test\n")
    js_repo.commit("Modify existing src/cart.ts")
    js_repo.write(".gauntlet/plan.md", "```gherkin\nScenario: S1 ok\n```\n")

    result = gate(run_cli, js_repo)

    assert result.code == 1
    assert "does not load on the base for an unrelated reason" in result.out


def test_python_cannot_import_new_symbol_from_existing_changed_module_passes(
    python_repo: Repo, run_cli: RunCli
) -> None:
    pytest_cmd = (
        f"PYTHONPATH=src {shlex.quote(sys.executable)} -m pytest -q -p no:cacheprovider "
        "--continue-on-collection-errors --junitxml={out} {tests}"
    )
    python_repo.story_branch()
    python_repo.write(".gauntlet.json", json.dumps({"commands": {"scenarioTest": pytest_cmd}}))
    python_repo.write(
        "src/shop/cart.py",
        "def total(prices: list[float]) -> float:\n    return sum(prices)\n\n"
        "def discounted(prices: list[float]) -> float:\n    return sum(prices) * 0.9\n",
    )
    python_repo.write(
        "tests/test_discount.py",
        "from shop.cart import discounted\n\n\n"
        "def test_s1_discounted() -> None:\n    assert discounted([10.0]) == 9.0\n",
    )
    python_repo.commit("Add discounted symbol to existing shop.cart")
    python_repo.write(".gauntlet/plan.md", "```gherkin\nScenario: S1 discounted\n```\n")

    result = gate(run_cli, python_repo)

    assert result.code == 0
    assert "does not load on the base" in result.out
    assert "cannot import name 'discounted' from 'shop.cart'" in result.out


def test_base_run_sets_uv_no_sync_without_setting_it_on_head(
    js_repo: Repo, run_cli: RunCli, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("UV_NO_SYNC", raising=False)
    (js_repo.root / ".venv").mkdir(exist_ok=True)
    (js_repo.root / ".venv" / "pyvenv.cfg").write_text("version = 3.12.0\n", encoding="utf-8")
    log = tmp_path / "uv_env.txt"
    record = f'printf "%s\\n" "${{UV_NO_SYNC:-unset}}" >> {shlex.quote(str(log))}'
    story(js_repo, S1 + S2, command=f"{record}; {SCENARIO_TEST}")

    result = gate(run_cli, js_repo)

    assert result.code == 0
    assert log.read_text(encoding="utf-8").splitlines() == ["unset", "1"]


def test_base_run_omits_uv_no_sync_when_venv_is_not_in_dep_dirs(
    js_repo: Repo, run_cli: RunCli, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("UV_NO_SYNC", raising=False)
    (js_repo.root / ".venv").mkdir(exist_ok=True)
    (js_repo.root / ".venv" / "pyvenv.cfg").write_text("version = 3.12.0\n", encoding="utf-8")
    log = tmp_path / "uv_env.txt"
    record = f'printf "%s\\n" "${{UV_NO_SYNC:-unset}}" >> {shlex.quote(str(log))}'
    js_repo.story_branch()
    js_repo.write(
        ".gauntlet.json",
        json.dumps(
            {
                "commands": {"scenarioTest": f"{record}; {SCENARIO_TEST}"},
                "depDirs": ["node_modules"],
            }
        ),
    )
    js_repo.write("src/cart.ts", CART)
    js_repo.write(MODULE, "export const discount = (total) => total * 0.9;\n")
    js_repo.write(TEST_FILE, S1 + S2)
    js_repo.commit("Implement story without .venv in depDirs")
    js_repo.write(".gauntlet/plan.md", PLAN)

    result = gate(run_cli, js_repo)

    assert result.code == 0
    assert log.read_text(encoding="utf-8").splitlines() == ["unset", "unset"]


def test_locked_story_sets_uv_no_sync_in_both_head_and_base_trees(
    js_repo: Repo, run_cli: RunCli, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("UV_NO_SYNC", raising=False)
    log = tmp_path / "uv_env.txt"
    record = f'printf "%s\\n" "${{UV_NO_SYNC:-unset}}" >> {shlex.quote(str(log))}'
    configured_on_the_base(js_repo, scenarioTest=f"{record}; {SCENARIO_TEST}")
    js_repo.story_branch()
    js_repo.write(
        TEST_FILE,
        as_comments(S1 + S2)
        + 'it("S1 applies the discount", () => {});\nit("S2 adds the prices", () => {});\n',
    )
    js_repo.commit("Write scenario tests before implementation")
    js_repo.write(".gauntlet/plan.md", PLAN)
    locked = run_cli("lock", "tests", cwd=js_repo.root)
    assert locked.code == 0
    js_repo.write("src/cart.ts", CART)
    js_repo.write(MODULE, "export const discount = (total) => total * 0.9;\n")
    js_repo.commit("Implement discount after lock")
    (js_repo.root / ".venv").mkdir(exist_ok=True)
    (js_repo.root / ".venv" / "pyvenv.cfg").write_text("version = 3.12.0\n", encoding="utf-8")

    result = gate(run_cli, js_repo)

    assert result.code == 0
    assert log.read_text(encoding="utf-8").splitlines() == ["1", "1"]


def test_ast_grep_rule_tests_added_after_the_lock_stay_in_the_locked_head_tree(
    js_repo: Repo, run_cli: RunCli, tmp_path: Path
) -> None:
    rule_test = "rules/__tests__/no-eval-test.yml"
    helper = "rules/__tests__/helper.js"
    log = tmp_path / "seen.txt"
    record = " ".join(
        f'{{ test -f {name} && echo "{name} present" || echo "{name} absent"; }} >> {log};'
        for name in (rule_test, helper)
    )
    configured_on_the_base(js_repo, scenarioTest=f"{record} {SCENARIO_TEST}")
    js_repo.write("sgconfig.yml", "ruleDirs: [rules]\ntestConfigs:\n  - testDir: rules/__tests__\n")
    js_repo.commit("Configure ast-grep")
    js_repo.git("push", "origin", "main")
    js_repo.story_branch()
    js_repo.write(
        TEST_FILE,
        as_comments(S1 + S2)
        + 'it("S1 applies the discount", () => {});\nit("S2 adds the prices", () => {});\n',
    )
    js_repo.commit("Write scenario tests before implementation")
    js_repo.write(".gauntlet/plan.md", PLAN)
    assert run_cli("lock", "tests", cwd=js_repo.root).code == 0
    js_repo.write("src/cart.ts", CART)
    js_repo.write(MODULE, "export const discount = (total) => total * 0.9;\n")
    js_repo.write("rules/no-eval.yml", "id: no-eval\nlanguage: JavaScript\n")
    js_repo.write(rule_test, "id: no-eval\nvalid: []\ninvalid: []\n")
    js_repo.write(helper, "export const helper = 1;\n")
    js_repo.commit("Implement discount and add a rule after lock")

    result = gate(run_cli, js_repo)

    assert result.code == 0
    assert log.read_text(encoding="utf-8").splitlines() == [
        f"{rule_test} present",
        f"{helper} absent",
        f"{rule_test} absent",
        f"{helper} absent",
    ]


def test_locked_ast_grep_rule_tests_are_rewound_and_later_ones_are_kept(
    js_repo: Repo, run_cli: RunCli, tmp_path: Path
) -> None:
    locked = "rules/__tests__/no-x-test.yml"
    later = "rules/__tests__/no-eval-test.yml"
    log = tmp_path / "seen.txt"
    record = " ".join(
        f'{{ cat {name} 2>/dev/null || echo "{name} absent"; }} >> {log};'
        for name in (locked, later)
    )
    configured_on_the_base(js_repo, scenarioTest=f"{record} {SCENARIO_TEST}")
    js_repo.write("sgconfig.yml", "ruleDirs: [rules]\ntestConfigs:\n  - testDir: rules/__tests__\n")
    js_repo.commit("Configure ast-grep")
    js_repo.git("push", "origin", "main")
    js_repo.story_branch()
    js_repo.write(
        TEST_FILE,
        as_comments(S1 + S2)
        + 'it("S1 applies the discount", () => {});\nit("S2 adds the prices", () => {});\n',
    )
    js_repo.write(locked, "locked no-x\n")
    js_repo.commit("Write scenario tests before implementation")
    js_repo.write(".gauntlet/plan.md", PLAN)
    assert run_cli("lock", "tests", cwd=js_repo.root).code == 0
    js_repo.write("src/cart.ts", CART)
    js_repo.write(MODULE, "export const discount = (total) => total * 0.9;\n")
    js_repo.write(locked, "weakened no-x\n")
    js_repo.write(later, "later no-eval\n")
    js_repo.commit("Implement discount, weaken the locked rule test, add a rule test")

    result = gate(run_cli, js_repo)

    assert result.code == 0
    assert log.read_text(encoding="utf-8").splitlines() == [
        "locked no-x",
        "later no-eval",
        "locked no-x",
        f"{later} absent",
    ]


def test_base_run_imports_base_tree_code_even_when_linked_venv_pth_points_at_checkout(
    python_repo: Repo, run_cli: RunCli, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("PYTHONPATH", raising=False)
    monkeypatch.delenv("UV_NO_SYNC", raising=False)
    site_dir = python_repo.root / ".venv" / "lib" / "python3.12" / "site-packages"
    site_dir.mkdir(parents=True, exist_ok=True)
    pth = site_dir / "shop.pth"
    pth_content = f"{(python_repo.root / 'src').resolve()}\n"
    pth.write_text(pth_content, encoding="utf-8")

    # Simulates `uv run pytest`: site.addsitedir loads the linked `.venv`'s `.pth` (pointing at the
    # checkout), while PYTHONPATH (set by git_ops.tree_env) comes earlier on sys.path.
    runner = tmp_path / "run_pytest_with_venv.py"
    runner.write_text(
        "import pathlib, site, sys, pytest\n"
        "site.addsitedir(str((pathlib.Path('.venv') / 'lib' / 'python3.12' / 'site-packages')"
        ".resolve()))\n"
        "sys.exit(pytest.main(['-q', '-p', 'no:cacheprovider', *sys.argv[1:]]))\n",
        encoding="utf-8",
    )
    cmd = f"{shlex.quote(sys.executable)} {shlex.quote(str(runner))} --junitxml={{out}} {{tests}}"
    python_repo.story_branch()
    python_repo.write(".gauntlet.json", json.dumps({"commands": {"scenarioTest": cmd}}))
    python_repo.write(
        "src/shop/cart.py",
        "def total(prices: list[float]) -> float:\n    return sum(prices) * 0.9\n",
    )
    python_repo.write(
        "tests/test_discount.py",
        "from shop.cart import total\n\n\n"
        "def test_s1_applies_discount() -> None:\n    assert total([10.0]) == 9.0\n",
    )
    python_repo.commit("Apply 10% discount in shop.cart")

    # Honest story must pass (base returns 10.0 -> fails on base; HEAD returns 9.0 -> passes).
    python_repo.write(".gauntlet/plan.md", "```gherkin\nScenario: S1 applies discount\n```\n")
    honest = gate(run_cli, python_repo)
    assert honest.code == 0
    assert pth.read_text(encoding="utf-8") == pth_content

    # False @passes-on-base tag must fail because the base tree actually fails the test.
    python_repo.write(
        ".gauntlet/plan.md",
        "```gherkin\n@passes-on-base\nScenario: S1 applies discount\n```\n",
    )
    false_tag = gate(run_cli, python_repo)
    assert false_tag.code == 1
    assert "fails on the base" in false_tag.out


def test_sitecustomize_shim_rewrites_sys_path_and_finder_maps_and_chains_project_sc(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import os
    import subprocess

    monkeypatch.delenv("PYTHONPATH", raising=False)
    root = tmp_path / "root"
    tree = tmp_path / "tree"
    project_extra = tmp_path / "project_extra"
    for folder in (root / "src", root / "only_on_head", root / "ns", tree / "src", project_extra):
        folder.mkdir(parents=True)
    (root / "src" / "mod.py").write_text("X = 'head'\n", encoding="utf-8")
    (tree / "src" / "mod.py").write_text("X = 'base'\n", encoding="utf-8")
    (root / "only_on_head" / "ghost.py").write_text("Y = 1\n", encoding="utf-8")
    (project_extra / "sitecustomize.py").write_text(
        "import os; os.environ['PROJECT_SC_RAN'] = 'yes'\n", encoding="utf-8"
    )
    (root / ".venv").mkdir()
    (root / ".venv" / "pyvenv.cfg").write_text("version = 3.12.0\n", encoding="utf-8")
    (tree / ".venv").symlink_to((root / ".venv").resolve())

    monkeypatch.setenv(
        "PYTHONPATH",
        f"{root / 'only_on_head'}{os.pathsep}{root / 'src'}{os.pathsep}{project_extra}",
    )
    env = {**os.environ, **git_ops.tree_env(root, tree)}
    shim_file = Path(env["PYTHONPATH"].split(os.pathsep)[0]) / "sitecustomize.py"
    # Pin all three shim mechanisms: dropping absent sys.path, rewriting MAPPING/NAMESPACES,
    # and rewriting editables' class-attribute _redirections.
    probe = tmp_path / "probe.py"
    probe.write_text(
        "import json, os, runpy, sys, types\n"
        f"root = {str(root.resolve())!r}\n"
        "fmod = types.ModuleType('_fake_setuptools_finder')\n"
        "fmod.MAPPING = {'mod': f'{root}/src/mod.py', 'ghost': f'{root}/only_on_head/ghost.py'}\n"
        "fmod.NAMESPACES = {\n"
        "    'ns': [f'{root}/src', f'{root}/ns'], 'dead': [f'{root}/only_on_head'],\n"
        "}\n"
        "sys.modules['_fake_setuptools_finder'] = fmod\n"
        "class FakeSetuptoolsFinder:\n"
        "    __module__ = '_fake_setuptools_finder'\n"
        "class FakeRedirectingFinder:\n"
        "    _redirections = {\n"
        "        'mod': f'{root}/src/mod.py', 'ghost': f'{root}/only_on_head/ghost.py',\n"
        "    }\n"
        "sys.meta_path.extend([FakeSetuptoolsFinder, FakeRedirectingFinder])\n"
        f"runpy.run_path({str(shim_file)!r})\n"
        "print(json.dumps({\n"
        "    'sc_ran': os.environ.get('PROJECT_SC_RAN', 'no'),\n"
        "    'dropped_head_path': all('only_on_head' not in p for p in sys.path),\n"
        "    'mapping': fmod.MAPPING,\n"
        "    'namespaces': fmod.NAMESPACES,\n"
        "    'redirections': FakeRedirectingFinder._redirections,\n"
        "}))\n",
        encoding="utf-8",
    )
    ran = subprocess.run(
        [sys.executable, str(probe)],
        cwd=tree,
        env=env,
        capture_output=True,
        text=True,
        check=True,
    )
    data = json.loads(ran.stdout)
    tree_str = str(tree.resolve())
    assert data["sc_ran"] == "yes"
    assert data["dropped_head_path"] is True
    assert data["mapping"] == {"mod": f"{tree_str}/src/mod.py"}
    assert data["namespaces"] == {"ns": [f"{tree_str}/src"]}
    assert data["redirections"] == {"mod": f"{tree_str}/src/mod.py"}


def _gate_context(repo: Repo, scratch: Path) -> Context:
    scratch.mkdir(exist_ok=True)
    base = repo.git("merge-base", "HEAD", "origin/main").strip()
    return gate_checks.context(repo.root, config.load(repo.root), base, scratch)


def test_promoted_support_is_worked_out_once_per_context_and_never_shared_with_a_copy(
    js_repo: Repo, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    js_repo.story_branch()
    js_repo.write("tests/support/rate.ts", "export const rate = 0.9;\n")
    js_repo.write(
        MODULE,
        'import { rate } from "../tests/support/rate";\n'
        "export const discount = (total: number): number => total * rate;\n",
    )
    js_repo.commit("Apply the rate")
    calls: list[Sequence[str]] = []
    real = gate_checks.product_support_files

    def counting(root: Path, settings: config.Config, changed: Sequence[str]) -> frozenset[str]:
        calls.append(changed)
        return real(root, settings, changed)

    monkeypatch.setattr(gate_checks, "product_support_files", counting)
    context = _gate_context(js_repo, tmp_path / "scratch")
    shown = repr(context)

    first = gate_checks.promoted_support(context)

    assert first == frozenset({"tests/support/rate.ts"})
    assert "_memo" not in shown
    assert repr(context) == shown
    assert replace(context) == context
    assert gate_checks.promoted_support(context) is first
    assert len(calls) == 1
    assert gate_checks.promoted_support(replace(context, tests=())) == first
    assert len(calls) == 2
    assert gate_checks.promoted_support(_gate_context(js_repo, tmp_path / "scratch")) == first
    assert len(calls) == 3


@pytest.mark.parametrize("cpus", [1, 2, 8])
def test_a_group_runs_head_then_base_on_the_calling_thread_with_the_same_command_and_tmpdir(
    js_repo: Repo, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, cpus: int
) -> None:
    configured_on_the_base(js_repo, scenarioTest=SCENARIO_TEST)
    story(js_repo, as_comments(S1 + S2))
    monkeypatch.setattr(workers, "usable_cpus", lambda: cpus)
    seen: list[tuple[str, int, str, str | None]] = []

    def recording(
        context: Context,
        line: str,
        cwd: Path,
        side: str,
        tag: str,
        env: Mapping[str, str] | None = None,
    ) -> Report:
        tmpdir = (env or {}).get("TMPDIR", os.environ.get("TMPDIR"))
        seen.append((side, threading.get_ident(), line, tmpdir))
        return Report(0, 0, 0, 0, (), (), ())

    monkeypatch.setattr(scenarios, "_run", recording)
    context = _gate_context(js_repo, tmp_path / "scratch")
    run_group: Callable[..., object] = vars(scenarios)["_run_group"]

    for lock_sha, files in ((None, ()), (js_repo.head(), (TEST_FILE,))):
        seen.clear()
        run_group(context, SCENARIO_TEST, lock_sha, files, frozenset())

        assert [side for side, _, _, _ in seen] == ["HEAD", "the base commit"]
        assert {thread for _, thread, _, _ in seen} == {threading.get_ident()}
        assert len({(line, tmpdir) for _, _, line, tmpdir in seen}) == 1
    assert trees(js_repo) == []


def test_test_support_imports_traverses_helpers_and_tests_with_cycles_not_product(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    files = {
        "tests/a.test.js": (
            'import "./support/a.js";\n'
            'import "./support/data.json";\n'
            'import "../src/helper.test.js";\n'
            'import "../src/discount.js";\n'
        ),
        "tests/support/a.js": 'import "./b.js";\nexport const a = 1;\n',
        "tests/support/b.js": 'import "./a.js";\nexport const b = 2;\n',
        "tests/support/data.json": '{"ok": true}\n',
        "src/helper.test.js": 'import "./__fixtures__/data.js";\nexport const h = 1;\n',
        "src/__fixtures__/data.js": "export const d = 3;\n",
        "src/discount.js": 'import "../tests/support/shared.js";\nexport const x = 4;\n',
        "tests/support/shared.js": "export const s = 5;\n",
    }
    for rel, content in files.items():
        path = tmp_path / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")

    seen: list[str] = []
    real_resolve = ast_engine.resolve_imports

    def spy_resolve(
        root: str | Path, targets: Iterable[str], *, nearest: bool = False
    ) -> list[ast_engine.Edge]:
        items = list(targets)
        seen.extend(items)
        return real_resolve(root, items, nearest=nearest)

    monkeypatch.setattr(ast_engine, "resolve_imports", spy_resolve)
    settings = config.load(tmp_path)

    found = gate_checks.test_support_imports(
        tmp_path,
        settings,
        ["tests/missing.js", "tests/support/data.json", "tests/a.test.js"],
    )

    assert found == frozenset(
        {
            "tests/support/a.js",
            "tests/support/b.js",
            "tests/support/data.json",
            "src/__fixtures__/data.js",
        }
    )
    assert "tests/missing.js" not in seen
    assert "tests/support/data.json" not in seen
    assert "src/discount.js" not in seen
    assert "tests/support/shared.js" not in seen


def test_only_locked_helpers_resolve_a_python_import_from_the_folder_beside_the_importer(
    tmp_path: Path,
) -> None:
    files = {
        "src/shop/cart.py": "from __mocks__ import api\n",
        "src/shop/__mocks__/api.py": "VALUE = 1\n",
        "src/shop/tests/test_cart.py": "from __mocks__ import api\n",
        "src/shop/tests/__mocks__/api.py": "VALUE = 2\n",
    }
    for rel, content in files.items():
        path = tmp_path / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")
    settings = config.load(tmp_path)

    promoted = gate_checks.product_support_files(tmp_path, settings, ["src/shop/cart.py"])
    locked = gate_checks.test_support_imports(tmp_path, settings, ["src/shop/tests/test_cart.py"])

    assert promoted == frozenset()
    assert "src/shop/tests/__mocks__/api.py" in locked


def test_locked_helpers_hold_a_basedir_module_shadowed_by_a_decoy_in_the_test_package(
    tmp_path: Path,
) -> None:
    files = {
        "tests/pkg/__init__.py": "",
        "tests/pkg/test_x.py": "from helpers import E\n",
        "tests/pkg/helpers.py": "E = 1\n",
        "tests/helpers.py": "E = 2\n",
    }
    for rel, content in files.items():
        path = tmp_path / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")
    settings = config.load(tmp_path)

    locked = gate_checks.test_support_imports(tmp_path, settings, ["tests/pkg/test_x.py"])
    product_edges = ast_engine.resolve_imports(tmp_path, ["tests/pkg/test_x.py"])

    assert {"tests/pkg/helpers.py", "tests/helpers.py"} <= locked
    assert product_edges == []


def test_locked_helpers_skips_extra_tree_when_promoted_is_empty(
    js_repo: Repo, run_cli: RunCli, monkeypatch: pytest.MonkeyPatch
) -> None:
    configured_on_the_base(js_repo, scenarioTest=SCENARIO_TEST)
    js_repo.story_branch()
    js_repo.write(TEST_FILE, f"{as_comments(S1)}test('S1', () => {{}});\n")
    js_repo.commit("Add locked scenario test")
    js_repo.write("src/cart.ts", CART)
    js_repo.commit("Implement discount")
    js_repo.write(".gauntlet/plan.md", plan_text("  Scenario: S1\n    Then ok\n", [TEST_FILE], []))

    created: list[str] = []
    real_create = git_ops.create_tree

    def spy_create(
        root: Path,
        commit_sha: str,
        name: str,
        dep_dirs: tuple[str, ...],
        link_paths: tuple[str, ...] = (),
    ) -> Path:
        created.append(name)
        return real_create(root, commit_sha, name, dep_dirs, link_paths)

    monkeypatch.setattr(git_ops, "create_tree", spy_create)

    result = gate(run_cli, js_repo)

    assert result.code == 0
    assert any(name.startswith("gate-head-") for name in created)
    assert not any(name.startswith("gate-lock-") for name in created)
    assert trees(js_repo) == []


def test_locked_helpers_cleans_up_throwaway_tree_when_inspection_raises(
    js_repo: Repo, run_cli: RunCli, monkeypatch: pytest.MonkeyPatch
) -> None:
    js_repo.write("tests/support/expected.js", "export const EXPECTED = 90;\n")
    configured_on_the_base(js_repo, scenarioTest=SCENARIO_TEST)
    js_repo.story_branch()
    js_repo.write(
        TEST_FILE,
        f'{as_comments(S1)}import "../../tests/support/expected.js";\ntest("S1", () => {{}});\n',
    )
    js_repo.commit("Add locked scenario test")
    js_repo.write("src/cart.ts", f'import "../tests/support/expected.js";\n{CART}')
    js_repo.commit("Product imports test helper")
    js_repo.write(".gauntlet/plan.md", plan_text("  Scenario: S1\n    Then ok\n", [TEST_FILE], []))

    def boom(*_args: object, **_kwargs: object) -> frozenset[str]:
        raise RuntimeError("boom")

    monkeypatch.setattr(scenarios, "test_support_imports", boom)

    result = gate(run_cli, js_repo)

    assert result.code == 2
    assert "boom" in result.err
    assert trees(js_repo) == []


def test_base_env_preserves_tree_env_when_continue_flag_is_already_set(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    tree_env = {"UV_NO_SYNC": "1", "PYTHONPATH": str(tmp_path / "shim")}

    def fake_tree_env(_root: Path, _tree: Path, _deps: Sequence[str] = ()) -> dict[str, str]:
        return dict(tree_env)

    monkeypatch.setattr(git_ops, "tree_env", fake_tree_env)
    ctx = Context(tmp_path, config.Config(), "a" * 40, (), (), (), tmp_path)
    base_env: Callable[[Context, Path], dict[str, str]] = vars(scenarios)["_base_env"]

    monkeypatch.setenv("PYTEST_ADDOPTS", "-s --continue-on-collection-errors")
    assert base_env(ctx, tmp_path) == tree_env

    monkeypatch.delenv("PYTEST_ADDOPTS", raising=False)
    assert base_env(ctx, tmp_path) == {
        **tree_env,
        "PYTEST_ADDOPTS": "--continue-on-collection-errors",
    }
