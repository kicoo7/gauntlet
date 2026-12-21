import json
import shlex
from pathlib import Path

import pytest

from gauntlet.gate.testing import suite_runs
from tests.conftest import Repo, Result, RunCli, check_lines
from tests.stories import checks, only, publish, story
from tests.tools import RUNNER, lines, settings

SPEC = "src/cart.spec.ts"
MODAL = "src/other/modal.spec.tsx"
PASSING = "// test adds the prices | src/cart.ts | reduce\n"
FAILING = "// test applies the discount | src/cart.ts | discount\n"
FLAKY = "// alone opens the modal\n"
ALONE = f"{RUNNER} {{out}} {{tests}}"
CART = "export const total = (prices) => prices.reduce((sum, price) => sum + price, 0);\n"


def together(*files: str) -> str:
    """The command of a test run over these files, whatever the branch changed."""
    return f"{RUNNER} {{out}} {' '.join(files)}"


def commands(**lines: str) -> dict[str, str]:
    return settings(commands=lines)


@pytest.fixture
def runs(tmp_path_factory: pytest.TempPathFactory, monkeypatch: pytest.MonkeyPatch) -> Path:
    """The file the stand-in test runner lists its runs in."""
    log = tmp_path_factory.mktemp("log") / "runs.jsonl"
    monkeypatch.setenv("FAKE_RUNNER_LOG", str(log))
    return log


def recorded(log: Path) -> list[list[str]]:
    """The test files of each run of the stand-in test runner."""
    return [json.loads(line) for line in lines(log)]


def run_test(run_cli: RunCli, repo: Repo) -> Result:
    return only(run_cli, repo, "test")


def test_scenario_an_unrelated_flaky_test_is_reported_without_failing_the_gate(
    js_repo: Repo, run_cli: RunCli, runs: Path
) -> None:
    publish(
        js_repo,
        {
            **commands(test=together(SPEC, MODAL), scenarioTest=ALONE),
            SPEC: PASSING,
            MODAL: FLAKY,
        },
    )
    story(js_repo, {"src/cart.ts": CART})

    as_lines = run_cli("gate", "--fast", cwd=js_repo.root)
    as_json = run_cli("gate", "--fast", "--json", cwd=js_repo.root)

    assert (as_lines.code, as_json.code) == (0, 0)
    assert f"PASS test: passed; flaky when run together: {MODAL}" in check_lines(as_lines)
    assert checks(as_json)["test"] == {
        "name": "test",
        "status": "pass",
        "detail": f"passed; flaky when run together: {MODAL}",
        "flaky": [MODAL],
    }
    assert json.loads(as_json.out)["ok"] is True
    assert recorded(runs) == [[SPEC, MODAL], [MODAL]] * 2
    assert as_lines.next_lines == ["next: the gate passed, continue to review"]


def test_a_test_file_that_fails_again_alone_fails_the_check(
    js_repo: Repo, run_cli: RunCli, runs: Path
) -> None:
    line = together(SPEC)
    publish(js_repo, {**commands(test=line, scenarioTest=ALONE), SPEC: PASSING + FAILING})
    story(js_repo, {"src/cart.ts": CART})

    result = run_test(run_cli, js_repo)

    assert result.code == 1
    assert result.out.splitlines() == [
        f"FAIL test: exit code 1: {line}; failed again when run alone: {SPEC}",
        f"ran 1 test files in {js_repo.root}",
    ]
    assert recorded(runs) == [[SPEC], [SPEC]]
    assert "flaky" not in checks(only(run_cli, js_repo, "test", "--json"))["test"]


def test_a_changed_test_file_that_fails_together_is_not_excused_as_flaky(
    js_repo: Repo, run_cli: RunCli, runs: Path
) -> None:
    line = together(SPEC, MODAL)
    publish(js_repo, {**commands(test=line, scenarioTest=ALONE), SPEC: PASSING, MODAL: PASSING})
    story(js_repo, {MODAL: FLAKY})

    result = run_test(run_cli, js_repo)

    assert result.code == 1
    assert result.out.splitlines()[0] == (
        f"FAIL test: exit code 1: {line}; changed test file failed: {MODAL}"
    )
    assert recorded(runs) == [[SPEC, MODAL]]


def test_a_flaky_file_beside_one_that_fails_again_is_named_and_the_check_fails(
    js_repo: Repo, run_cli: RunCli, runs: Path
) -> None:
    other = "src/other/menu.spec.ts"
    line = together(MODAL, SPEC, other, "src/cart.test.ts")
    files = {SPEC: FAILING, MODAL: FLAKY, other: FLAKY}
    publish(js_repo, {**commands(test=line, scenarioTest=ALONE), **files})
    story(js_repo, {"src/cart.ts": CART})

    result = run_test(run_cli, js_repo)
    as_json = only(run_cli, js_repo, "test", "--json")

    assert result.code == 1
    assert result.out.splitlines()[0] == (
        f"FAIL test: exit code 1: {line}; failed again when run alone: {SPEC}; "
        f"flaky when run together: {other}, {MODAL}"
    )
    assert recorded(runs)[:4] == [
        [MODAL, SPEC, other, "src/cart.test.ts"],
        [SPEC],
        [other],
        [MODAL],
    ]
    assert checks(as_json)["test"]["flaky"] == [other, MODAL]
    assert checks(as_json)["test"]["output"] == f"ran 4 test files in {js_repo.root}"


def flaky_files(count: int) -> dict[str, str]:
    return {f"src/flaky/f{number:02}.spec.ts": FLAKY for number in range(1, count + 1)}


def test_ten_failed_files_are_each_run_again_and_eleven_are_a_plain_failure(
    js_repo: Repo, run_cli: RunCli, runs: Path
) -> None:
    ten, eleven = flaky_files(10), flaky_files(11)
    line = together("src/flaky/*.spec.ts")
    publish(js_repo, {**commands(test=line, scenarioTest=ALONE), **ten})
    story(js_repo, {"src/cart.ts": CART})

    passed = run_test(run_cli, js_repo)
    js_repo.write("src/flaky/f11.spec.ts", FLAKY)
    failed = run_test(run_cli, js_repo)

    assert passed.code == 0
    assert passed.out == f"PASS test: passed; flaky when run together: {', '.join(ten)}\n"
    assert recorded(runs)[:11] == [list(ten), *([name] for name in ten)]
    assert failed.code == 1
    assert failed.out.splitlines()[0] == (
        f"FAIL test: exit code 1: {line}; 11 test files failed, too many to run each alone"
    )
    assert recorded(runs)[11:] == [list(eleven)]


@pytest.mark.parametrize(
    "alone",
    [None, f"{RUNNER} {{out}} {MODAL}", f"{RUNNER} /dev/null {{tests}}"],
    ids=["no command", "without {tests}", "without {out}"],
)
def test_without_a_command_that_runs_one_file_alone_the_exit_code_decides(
    js_repo: Repo, run_cli: RunCli, runs: Path, alone: str | None
) -> None:
    line = together(MODAL, SPEC)
    lines_ = {"test": line, **({"scenarioTest": alone} if alone else {})}
    publish(js_repo, {**commands(**lines_), SPEC: PASSING, MODAL: FLAKY})
    story(js_repo, {"src/cart.ts": CART})

    result = run_test(run_cli, js_repo)

    assert result.code == 1
    assert result.out.splitlines()[0] == f"FAIL test: exit code 1: {line}"
    assert recorded(runs) == [[MODAL, SPEC]]


@pytest.mark.parametrize(
    "line",
    [
        f"{RUNNER} /dev/null {SPEC} {MODAL}",
        f"{RUNNER} {{out}} {SPEC} {MODAL}; echo 'not a report' > {{out}}; exit 1",
        f"{RUNNER} {{out}} {SPEC}; exit 1",
        "echo '{}' > {out}; exit 1",
    ],
    ids=["no report", "an unreadable report", "a report without a failure", "an empty report"],
)
def test_without_a_report_that_names_the_failed_files_the_exit_code_decides(
    js_repo: Repo, run_cli: RunCli, runs: Path, line: str
) -> None:
    publish(js_repo, {**commands(test=line, scenarioTest=ALONE), SPEC: PASSING, MODAL: FLAKY})
    story(js_repo, {"src/cart.ts": CART})

    result = run_test(run_cli, js_repo)

    assert result.code == 1
    assert result.out.splitlines()[0] == f"FAIL test: exit code 1: {line}"
    assert len(recorded(runs)) <= 1


def test_a_file_that_does_not_load_is_run_again_alone_like_a_failed_one(
    js_repo: Repo, run_cli: RunCli, runs: Path
) -> None:
    unloaded = "// needs src/discount.ts\n" + PASSING
    line = together(SPEC, MODAL)
    publish(js_repo, {**commands(test=line, scenarioTest=ALONE), SPEC: unloaded, MODAL: FLAKY})
    story(js_repo, {"src/cart.ts": CART})

    result = run_test(run_cli, js_repo)

    assert result.out.splitlines()[0] == (
        f"FAIL test: exit code 1: {line}; failed again when run alone: {SPEC}; "
        f"flaky when run together: {MODAL}"
    )
    assert recorded(runs) == [[SPEC, MODAL], [SPEC], [MODAL]]


@pytest.mark.parametrize(
    "alone",
    [
        f"{RUNNER} /dev/null {{tests}}; : {{out}}",
        "echo '{{}}' > {out}; : {tests}",
        "echo 'not a report' > {out}; : {tests}",
        f"{RUNNER} {{out}} src/skipped.spec.ts; : {{tests}}",
    ],
    ids=["no report", "a report without a test", "an unreadable report", "a skipped test only"],
)
def test_a_run_alone_passes_only_with_a_report_of_a_passed_test(
    js_repo: Repo, run_cli: RunCli, alone: str
) -> None:
    line = together(SPEC, MODAL)
    files = {SPEC: PASSING, MODAL: FLAKY, "src/skipped.spec.ts": "// skip waits\n"}
    publish(js_repo, {**commands(test=line, scenarioTest=alone), **files})
    story(js_repo, {"src/cart.ts": CART})

    result = run_test(run_cli, js_repo)

    assert result.code == 1
    assert result.out.splitlines()[0] == (
        f"FAIL test: exit code 1: {line}; failed again when run alone: {MODAL}"
    )


def test_a_skipped_test_beside_a_passed_one_does_not_fail_the_run_alone(
    js_repo: Repo, run_cli: RunCli
) -> None:
    files = {SPEC: PASSING, MODAL: FLAKY + "// skip waits\n"}
    publish(js_repo, {**commands(test=together(SPEC, MODAL), scenarioTest=ALONE), **files})
    story(js_repo, {"src/cart.ts": CART})

    found = run_test(run_cli, js_repo)

    assert found.out == f"PASS test: passed; flaky when run together: {MODAL}\n"


def test_a_pytest_report_names_the_failed_files_too(
    python_repo: Repo, run_cli: RunCli, runs: Path
) -> None:
    modal, broken = "tests/test_modal.py", "tests/test_broken.py"
    line = f"{RUNNER} --junit {{out}} tests/test_cart.py {modal} {broken}"
    publish(
        python_repo,
        {
            **commands(test=line, scenarioTest=f"{RUNNER} --junit {{out}} {{tests}}"),
            modal: "# alone test_opens_the_modal\n",
            broken: "# needs src/shop/discount.py\n# alone test_discount\n",
        },
    )
    story(python_repo, {"src/shop/cart.py": "TOTAL = 0\n"})

    failed = run_test(run_cli, python_repo)
    python_repo.write("src/shop/discount.py", "RATE = 0.1\n")
    passed = run_test(run_cli, python_repo)

    assert failed.out.splitlines()[0] == (
        f"FAIL test: exit code 1: {line}; failed again when run alone: {broken}; "
        f"flaky when run together: {modal}"
    )
    assert recorded(runs)[:3] == [["tests/test_cart.py", modal, broken], [broken], [modal]]
    assert passed.out == f"PASS test: passed; flaky when run together: {broken}, {modal}\n"


def test_the_coverage_command_runs_the_tests_when_it_is_configured(
    js_repo: Repo, run_cli: RunCli, runs: Path
) -> None:
    publish(
        js_repo,
        {
            **commands(test="exit 9", coverage=together(SPEC, MODAL), scenarioTest=ALONE),
            SPEC: PASSING,
            MODAL: FLAKY,
        },
    )
    story(js_repo, {"src/cart.ts": CART})

    result = run_test(run_cli, js_repo)

    assert result.out == f"PASS test: passed; flaky when run together: {MODAL}\n"
    assert recorded(runs) == [[SPEC, MODAL], [MODAL]]


def test_a_run_that_exits_with_0_passes_and_shows_its_command_line(
    js_repo: Repo, run_cli: RunCli, runs: Path
) -> None:
    publish(js_repo, {**commands(coverage=f"{RUNNER}   {{out}}  {SPEC}"), SPEC: PASSING})
    story(js_repo, {"src/cart.ts": CART})

    result = only(run_cli, js_repo, "test", "--json")

    assert result.code == 0
    assert checks(result)["test"] == {
        "name": "test",
        "status": "pass",
        "detail": f"{RUNNER} {{out}} {SPEC}",
    }
    assert recorded(runs) == [[SPEC]]


def test_z3_untouched_test_importing_changed_product_file_is_not_excused_as_flaky(
    js_repo: Repo, run_cli: RunCli
) -> None:
    importing_flaky = 'import { total } from "../cart";\n' + FLAKY + "void total;\n"
    publish(
        js_repo,
        {
            **commands(test=together(SPEC, MODAL), scenarioTest=ALONE),
            SPEC: PASSING,
            MODAL: importing_flaky,
        },
    )
    story(js_repo, {"src/cart.ts": CART})

    result = run_test(run_cli, js_repo)

    assert result.code == 1
    assert f"test file importing changed code failed: {MODAL}" in result.out


def test_aa5_python_test_reaching_changed_code_through_conftest_is_not_excused_as_flaky(
    python_repo: Repo, run_cli: RunCli
) -> None:
    test_file = "tests/test_order.py"
    passing = "tests/test_ok.py"
    publish(
        python_repo,
        {
            **commands(test=together(passing, test_file), scenarioTest=ALONE),
            "src/shop/__init__.py": "",
            "src/shop/cart.py": "def total(): return 0\n",
            "tests/conftest.py": "from shop import cart\n_ = cart\n",
            passing: "# pass S1 passes\n",
            test_file: "# alone S2 fails together\n",
        },
    )
    story(python_repo, {"src/shop/cart.py": "def total(): return 1\n"})

    result = run_test(run_cli, python_repo)

    assert result.code == 1
    assert f"test file importing changed code failed: {test_file}" in result.out


def test_the_test_command_is_skipped_without_a_file_for_the_list_it_names(
    js_repo: Repo, run_cli: RunCli
) -> None:
    publish(js_repo, commands(coverage=f"{RUNNER} {{out}} {{tests}}"))
    story(js_repo, {"src/cart.ts": CART})

    assert run_test(run_cli, js_repo).out == "SKIP test: no changed test file\n"


def test_a_report_of_an_earlier_coverage_run_is_deleted_before_the_run(
    js_repo: Repo, run_cli: RunCli
) -> None:
    show = "ls coverage"
    publish(js_repo, {**settings(commands={"coverage": show}, coverageReport="coverage/out.json")})
    story(js_repo, {"src/cart.ts": CART})
    js_repo.write("coverage/out.json", "{}")
    js_repo.write("coverage/kept.txt", "kept\n")

    result = run_test(run_cli, js_repo)

    assert result.out == f"PASS test: {show}\n"
    assert sorted(path.name for path in (js_repo.root / "coverage").iterdir()) == ["kept.txt"]


def test_the_test_command_alone_leaves_a_coverage_report_where_it_is(
    js_repo: Repo, run_cli: RunCli
) -> None:
    publish(js_repo, settings(commands={"test": "true"}, coverageReport="coverage/out.json"))
    story(js_repo, {"src/cart.ts": CART})
    js_repo.write("coverage/out.json", "{}")

    assert run_test(run_cli, js_repo).out == "PASS test: true\n"
    assert (js_repo.root / "coverage/out.json").exists()


def test_at_most_ten_files_are_run_again() -> None:
    assert suite_runs.MAX_RERUNS == 10


def test_the_report_and_each_run_alone_get_a_file_of_their_own(
    js_repo: Repo, run_cli: RunCli, tmp_path_factory: pytest.TempPathFactory
) -> None:
    seen = shlex.quote(str(tmp_path_factory.mktemp("seen") / "out"))
    other = "src/other/menu.spec.ts"
    alone = f"echo {{out}} >> {seen}; {ALONE}"
    line = f"echo {{out}} >> {seen}; {together(MODAL, other)}"
    publish(js_repo, {**commands(test=line, scenarioTest=alone), MODAL: FLAKY, other: FLAKY})
    story(js_repo, {"src/cart.ts": CART})

    run_test(run_cli, js_repo)

    outs = lines(Path(shlex.split(seen)[0]))
    assert [Path(out).name for out in outs] == [
        "test.json",
        "test-alone-1.json",
        "test-alone-2.json",
    ]
    assert len({Path(out).parent for out in outs}) == 1
