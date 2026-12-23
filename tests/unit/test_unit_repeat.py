import json
import shlex
from pathlib import Path
from typing import cast

import pytest

from gauntlet.gate.testing import unit_repeat
from gauntlet.gate.testing.suite_reports import Case, LoadError, Report
from tests.conftest import Repo, RunCli
from tests.stories import checks, only, publish, story
from tests.tools import RUNNER, lines, settings

SPEC = "src/discount.spec.ts"
ALONE = f"{RUNNER} {{out}} {{tests}}"
STEADY = "// test keeps the boundary | src/discount.ts | total\n"
DISCOUNT = "export const big = (total: number): boolean => total >= 100;\n"
NO_COMMAND = "SKIP unit-repeat: no commands.scenarioTest with {tests} and {out} configured"


@pytest.fixture
def runs(tmp_path_factory: pytest.TempPathFactory, monkeypatch: pytest.MonkeyPatch) -> Path:
    log = tmp_path_factory.mktemp("log") / "runs.jsonl"
    monkeypatch.setenv("FAKE_RUNNER_LOG", str(log))
    return log


def recorded(log: Path) -> list[list[str]]:
    return [json.loads(line) for line in lines(log)]


def flipping(tmp_path_factory: pytest.TempPathFactory) -> tuple[str, str]:
    """(a test file whose test passes on every other run, the command that runs it)."""
    switch = tmp_path_factory.mktemp("switch") / "on"
    quoted = shlex.quote(str(switch))
    line = f"if [ -f {quoted} ]; then rm {quoted}; else echo yes > {quoted}; fi; {ALONE}"
    return f"// test flips | {switch} | yes\n", line


def test_tests_with_the_same_outcome_on_every_run_pass(
    js_repo: Repo, run_cli: RunCli, runs: Path
) -> None:
    publish(js_repo, settings(commands={"scenarioTest": ALONE}))
    story(js_repo, {"src/discount.ts": DISCOUNT, SPEC: STEADY})

    result = only(run_cli, js_repo, "unit-repeat")

    assert result.code == 0
    assert result.out == (
        "PASS unit-repeat: 3 runs of 1 test file gave the same outcome for 1 test\n"
    )
    assert recorded(runs) == [[SPEC]] * 3
    assert js_repo.git("status", "--porcelain") == ""


def test_a_test_that_changes_its_outcome_fails_the_check_with_each_outcome(
    js_repo: Repo, run_cli: RunCli, tmp_path_factory: pytest.TempPathFactory
) -> None:
    test, line = flipping(tmp_path_factory)
    publish(js_repo, settings(commands={"scenarioTest": line}))
    story(js_repo, {SPEC: STEADY + test})

    result = only(run_cli, js_repo, "unit-repeat")
    as_json = only(run_cli, js_repo, "unit-repeat", "--json")

    assert result.code == 1
    assert result.out == (
        "FAIL unit-repeat: 1 test did not give the same outcome in 3 runs of 1 test file: "
        f'{SPEC}: "flips": passed, failed, passed\n'
    )
    assert checks(as_json)["unit-repeat"] == {
        "name": "unit-repeat",
        "status": "fail",
        "detail": (
            "1 test did not give the same outcome in 3 runs of 1 test file: "
            f'{SPEC}: "flips": failed, passed, failed'
        ),
        "differ": [f'{SPEC}: "flips": failed, passed, failed'],
        "files": [SPEC],
    }
    assert result.next_lines == [
        "next: make the tests the failing 'unit-repeat' check names give the same outcome on "
        "every run, then run gauntlet-next gate again"
    ]


def test_repeat_count_sets_the_number_of_runs(
    js_repo: Repo, run_cli: RunCli, runs: Path, tmp_path_factory: pytest.TempPathFactory
) -> None:
    test, line = flipping(tmp_path_factory)
    publish(js_repo, settings(commands={"scenarioTest": line}, repeatCount=2))
    story(js_repo, {SPEC: test})

    result = only(run_cli, js_repo, "unit-repeat")

    assert result.out.startswith(
        "FAIL unit-repeat: 1 test did not give the same outcome in 2 runs of 1 test file: "
    )
    assert recorded(runs) == [[SPEC]] * 2


def test_a_test_that_always_fails_gives_the_same_outcome(js_repo: Repo, run_cli: RunCli) -> None:
    publish(js_repo, settings(commands={"scenarioTest": ALONE}))
    story(js_repo, {SPEC: "// test is broken | src/nothing.ts | x\n"})

    result = only(run_cli, js_repo, "unit-repeat")

    assert result.code == 0


def test_the_tests_about_the_changed_product_files_run_too(
    js_repo: Repo, run_cli: RunCli, runs: Path
) -> None:
    publish(js_repo, settings(commands={"scenarioTest": ALONE}))
    story(js_repo, {"src/cart.ts": "export const total = 0;\n", SPEC: STEADY})

    result = only(run_cli, js_repo, "unit-repeat")

    assert recorded(runs) == [["src/cart.test.ts", SPEC]] * 3
    assert result.out.startswith("PASS unit-repeat: 3 runs of 2 test files gave ")


def test_without_a_changed_test_file_the_check_is_skipped(
    js_repo: Repo, run_cli: RunCli, runs: Path
) -> None:
    publish(js_repo, settings(commands={"scenarioTest": ALONE}))
    story(js_repo, {"src/cart.ts": "export const total = 0;\n"})

    result = only(run_cli, js_repo, "unit-repeat")

    assert result.out == "SKIP unit-repeat: no changed test file\n"
    assert recorded(runs) == []


def test_without_a_scenario_test_command_the_check_is_skipped(
    js_repo: Repo, run_cli: RunCli
) -> None:
    story(js_repo, {SPEC: STEADY})

    assert only(run_cli, js_repo, "unit-repeat").out == f"{NO_COMMAND}\n"


def test_a_scenario_test_command_without_tests_is_skipped(js_repo: Repo, run_cli: RunCli) -> None:
    publish(js_repo, settings(commands={"scenarioTest": f"{RUNNER} {{out}} {SPEC}"}))
    story(js_repo, {SPEC: STEADY})

    assert only(run_cli, js_repo, "unit-repeat").out == f"{NO_COMMAND}\n"


def test_a_run_without_a_readable_report_fails_the_check(js_repo: Repo, run_cli: RunCli) -> None:
    publish(js_repo, settings(commands={"scenarioTest": "echo crashed {out} {tests}; exit 2"}))
    story(js_repo, {SPEC: STEADY})

    result = only(run_cli, js_repo, "unit-repeat")

    assert result.code == 1
    assert result.out.splitlines()[0] == (
        "FAIL unit-repeat: run 1 of commands.scenarioTest wrote no readable report to {out}"
    )
    assert result.out.splitlines()[1].startswith("crashed ")


def test_a_later_run_without_a_report_names_its_number(
    js_repo: Repo, run_cli: RunCli, tmp_path_factory: pytest.TempPathFactory
) -> None:
    count = shlex.quote(str(tmp_path_factory.mktemp("count") / "count"))
    line = f"echo x >> {count}; if [ $(wc -l < {count}) -ge 2 ]; then exit 1; fi; {ALONE}"
    publish(js_repo, settings(commands={"scenarioTest": line}))
    story(js_repo, {SPEC: STEADY})

    result = only(run_cli, js_repo, "unit-repeat")

    assert result.out.startswith("FAIL unit-repeat: run 2 of commands.scenarioTest wrote no ")


def test_junit_reports_are_compared_too(
    python_repo: Repo, run_cli: RunCli, tmp_path_factory: pytest.TempPathFactory
) -> None:
    test, line = flipping(tmp_path_factory)
    junit = line.replace(ALONE, f"{RUNNER} --junit {{out}} {{tests}}")
    publish(python_repo, settings(commands={"scenarioTest": junit}))
    story(python_repo, {"tests/test_flip.py": test.replace("// ", "# ")})

    result = only(run_cli, python_repo, "unit-repeat")

    assert result.out == (
        "FAIL unit-repeat: 1 test did not give the same outcome in 3 runs of 1 test file: "
        'tests/test_flip.py: "tests.test_flip::flips": passed, failed, passed\n'
    )


def report(*tests: Case, unloaded: tuple[str, ...] = ()) -> Report:
    errors = tuple(LoadError(file, "broken") for file in unloaded)
    return Report(len(tests), 0, 0, 0, (), tests, errors)


def test_the_outcomes_of_a_report() -> None:
    found = unit_repeat.outcomes(
        report(
            Case("a.spec.ts", "one", "one", "passed"),
            Case("a.spec.ts", "two", "two", "failed"),
            Case("a.spec.ts", "two", "two", "passed"),
            Case("a.spec.ts", "three", "three", "skipped"),
            Case("a.spec.ts", "three", "three", "skipped"),
            unloaded=("b.spec.ts",),
        )
    )

    assert found == {
        ("b.spec.ts", ""): "does not load",
        ("a.spec.ts", "one"): "passed",
        ("a.spec.ts", "two"): "more than one result",
        ("a.spec.ts", "three"): "skipped",
    }


def test_a_test_missing_from_a_run_or_a_file_that_stops_loading_differs() -> None:
    first = {("a.spec.ts", "one"): "passed", ("b.spec.ts", "two"): "passed"}
    second = {("a.spec.ts", "one"): "passed", ("b.spec.ts", ""): "does not load"}

    result = unit_repeat.verdict([first, second], ["a.spec.ts", "b.spec.ts"])

    assert result.status == "fail"
    assert result.facts["differ"] == [
        "b.spec.ts: absent, does not load",
        'b.spec.ts: "two": passed, absent',
    ]


def test_a_failure_names_at_most_10_tests() -> None:
    first = {("a.spec.ts", f"t{n:02}"): "passed" for n in range(12)}
    second = {("a.spec.ts", f"t{n:02}"): "failed" for n in range(12)}

    result = unit_repeat.verdict([first, second], ["a.spec.ts"])

    assert result.detail.startswith("12 tests did not give the same outcome in 2 runs of 1 ")
    assert result.detail.count('"t') == 10
    assert result.detail.endswith('"t09": passed, failed, and 2 more')
    assert len(cast(list[str], result.facts["differ"])) == 12


def test_integration_and_e2e_tests_are_excluded_from_unit_repeat(
    js_repo: Repo, run_cli: RunCli
) -> None:
    publish(js_repo, settings(commands={"scenarioTest": ALONE}))
    story(
        js_repo,
        {
            "tests/integration/flow.spec.ts": "// test passes | src/cart.ts | cart\n",
            "e2e/checkout.spec.ts": "// test passes | src/cart.ts | cart\n",
        },
    )

    skipped = only(run_cli, js_repo, "unit-repeat")

    assert (skipped.code, skipped.out) == (0, "SKIP unit-repeat: no changed unit test file\n")

    js_repo.write("tests/unit/cart.spec.ts", "// test passes | src/cart.ts | cart\n")
    js_repo.commit("Add unit spec")

    passed = only(run_cli, js_repo, "unit-repeat", "--json")

    assert passed.code == 0
    assert json.loads(passed.out)["checks"][0]["files"] == ["tests/unit/cart.spec.ts"]


def test_unit_repeat_uses_cached_files_and_graph_and_runs_all_passes(
    python_repo: Repo, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from gauntlet.core import config
    from gauntlet.gate import gate_checks, related
    from gauntlet.gate.static import dep_checks
    from gauntlet.gate.testing.suite_reports import Case, Report

    cmd = "pytest -q --junitxml={out} {tests}"
    publish(python_repo, settings(commands={"scenarioTest": cmd}, repeatCount=3))
    story(
        python_repo,
        {
            "src/shop/cart.py": "def total(x: int) -> int:\n    return x + 1\n",
            "tests/test_cart.py": (
                "from shop.cart import total\ndef test_ok() -> None:\n    assert total(1) == 2\n"
            ),
        },
    )
    cfg = config.load(python_repo.root)
    scratch = tmp_path / "ur"
    scratch.mkdir()
    ctx = gate_checks.context(python_repo.root, cfg, "origin/main", scratch)
    files = tuple(dep_checks.source_files(ctx))
    graph = related.importers(ctx.root, files)
    fresh_report = Report(
        total=1,
        passed=1,
        failed=0,
        skipped=0,
        files=("tests/test_cart.py",),
        tests=(Case("tests/test_cart.py", "test_ok", "tests.test_cart::test_ok", "passed"),),
        load_errors=(),
    )
    seen_runs: list[int] = []

    def fake_run(_ctx: object, _line: str, _tests: object, number: int) -> Report:
        seen_runs.append(number)
        return fresh_report

    def boom(*_args: object) -> object:
        raise AssertionError("should reuse cached files and graph")

    monkeypatch.setattr(unit_repeat, "_run", fake_run)
    monkeypatch.setattr(dep_checks, "source_files", boom)
    monkeypatch.setattr(related, "importers", boom)

    res = unit_repeat.check(ctx, files=files, graph=graph)
    assert res.status == "pass"
    assert seen_runs == [1, 2, 3]

    # Test-only branch with graph=None skips related.importers (returns {}).
    test_only_ctx = gate_checks.Context(
        ctx.root,
        cfg,
        ctx.base,
        ("tests/test_cart.py",),
        ("tests/test_cart.py",),
        ("tests/test_cart.py",),
        scratch,
    )
    assert unit_repeat.test_files(test_only_ctx, files=files) == ["tests/test_cart.py"]
