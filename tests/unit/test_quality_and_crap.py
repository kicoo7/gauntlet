import hashlib
import json
import shlex
from collections.abc import Mapping
from pathlib import Path

import pytest

from gauntlet import ast_engine, config, coverage_checks, gate, gate_checks, quality
from gauntlet.ast_engine import Function
from gauntlet.coverage_checks import NoReport, Row, Score
from gauntlet.coverage_reports import Coverage
from tests.conftest import Repo, Result, RunCli, check_lines
from tests.stories import checks, only, plan_text, publish, story, write_plan
from tests.tools import COVERAGE, PYTHON, lines, settings

REPORT = "coverage/coverage-final.json"
SPEC = "coverage-spec.json"
DISCOUNT = "src/discount.ts"
IGNORED = {".gitignore": "node_modules/\ncoverage/\n"}
NOT_CONFIGURED = "no coverage command configured"

SIMPLE = (
    "export function applyDiscount(total: number, code: string, member: boolean): number {\n"
    '  if (code === "TEN") {\n'
    "    return total * 0.9;\n"
    "  }\n"
    '  if (code === "TWENTY") {\n'
    "    return total * 0.8;\n"
    "  }\n"
    '  if (code === "HALF" && member) {\n'
    "    return total * 0.5;\n"
    "  }\n"
    "  if (total > 100) {\n"
    "    return total - 5;\n"
    "  }\n"
    "  for (const letter of code) {\n"
    "    total -= letter.length;\n"
    "  }\n"
    "  return total;\n"
    "}\n"
)
COMPLEX = SIMPLE.replace("if (total > 100) {", "if (total > 100 || member) {")
HALF_COVERED = {2: 4, 3: 1, 5: 3, 6: 0, 8: 3, 9: 0, 11: 3, 12: 0, 14: 0, 17: 0}


def coverage_settings(
    shape: str = "istanbul", report: str = REPORT, **more: object
) -> dict[str, str]:
    """The settings of a repository whose coverage command writes the report the file
    `coverage-spec.json` describes, in the format `shape`."""
    line = f"{COVERAGE} {shape} {report} {SPEC}"
    return settings(commands={"coverage": line}, coverageReport=report, **more)


def spec(files: Mapping[str, Mapping[int, int | list[int]]]) -> dict[str, str]:
    """The file that tells the stand-in coverage tool which lines ran how often."""
    return {SPEC: json.dumps(files)}


def numbered(count: int, first: int = 1) -> str:
    """A TypeScript file of `count` lines, one statement each."""
    return "".join(f"export const value{line} = {line};\n" for line in range(first, first + count))


def complexity(source: str, name: str = "applyDiscount") -> int:
    found = ast_engine.functions(DISCOUNT, source)
    return next(function.complexity for function in found if function.name == name)


def test_the_gate_runs_the_quality_checks_in_this_order() -> None:
    assert quality.NAMES == ("types", "deps", "deps-audit", "test", "coverage", "crap")
    assert gate.CHECKS[-11:-3] == ("lint", "rules", *quality.NAMES)[1:] + ("scenarios",)
    assert gate.CHECKS.index("lint") + 1 == gate.CHECKS.index("rules")
    assert set(quality.NAMES) < set(gate.ONLY)


def test_scenario_a_changed_function_above_the_crap_threshold_fails_the_gate(
    js_repo: Repo, run_cli: RunCli
) -> None:
    publish(js_repo, {**coverage_settings(), **IGNORED, DISCOUNT: SIMPLE})
    story(js_repo, {DISCOUNT: COMPLEX, **spec({DISCOUNT: HALF_COVERED})})

    result = run_cli("gate", "--json", cwd=js_repo.root)

    found = checks(result)
    assert (complexity(SIMPLE), complexity(COMPLEX)) == (7, 8)
    assert result.code == 1
    assert [name for name, check in found.items() if check["status"] == "fail"] == ["crap"]
    assert found["crap"] == {
        "name": "crap",
        "status": "fail",
        "detail": (
            "1 changed function above CRAP 6: src/discount.ts: applyDiscount (line 1): "
            "complexity 8, coverage 50%, CRAP 16.0"
        ),
        "functions": [
            {
                "file": "src/discount.ts",
                "name": "applyDiscount",
                "line": 1,
                "complexity": 8,
                "coverage": 50,
                "crap": 16.0,
            }
        ],
        "alreadyOver": [],
    }
    assert found["coverage"]["detail"] == "1 executable changed line, all covered"
    assert found["scenarios"]["detail"] == "earlier checks failed"
    assert result.next_lines == [
        "next: simplify the functions the failing 'crap' check names, or write tests that run "
        "them, then run gauntlet-next gate again"
    ]


def digests(repo: Repo, *names: str) -> list[str]:
    return [hashlib.sha256((repo.root / name).read_bytes()).hexdigest() for name in names]


JS_CONFIGS = {
    "vitest.config.ts": 'import { defineConfig } from "vitest/config";\n'
    "export default defineConfig({ test: { coverage: { thresholds: { lines: 10 } } } });\n",
    "jest.config.js": "module.exports = { coverageThreshold: { global: { lines: 10 } } };\n",
    "package.json": '{"name": "shop", "private": true, "scripts": {"test": "vitest run"}}\n',
}
PYTHON_CONFIGS = {
    "pytest.ini": "[pytest]\naddopts = --cov-fail-under=10\n",
    ".coveragerc": "[report]\nfail_under = 10\n",
    "pyproject.toml": '[project]\nname = "shop"\nversion = "0.1.0"\n\n'
    "[tool.coverage.report]\nfail_under = 10\n",
}


@pytest.mark.parametrize(
    ("fixture", "shape", "file", "configs", "line"),
    [
        ("js_repo", "istanbul", DISCOUNT, JS_CONFIGS, "export const value42 = 42;\n"),
        ("python_repo", "coveragepy", "src/shop/discount.py", PYTHON_CONFIGS, "VALUE42 = 42\n"),
    ],
)
def test_scenario_an_uncovered_changed_line_fails_the_gate_and_no_test_config_is_touched(
    request: pytest.FixtureRequest,
    run_cli: RunCli,
    fixture: str,
    shape: str,
    file: str,
    configs: dict[str, str],
    line: str,
) -> None:
    repo: Repo = request.getfixturevalue(fixture)
    before = "".join(line.replace("42", str(number)) for number in range(1, 42))
    ignored = {".gitignore": "node_modules/\n.venv/\n__pycache__/\ncoverage/\n"}
    ran = dict.fromkeys(range(1, 42), 1)
    publish(repo, {**coverage_settings(shape), **ignored, **configs, file: before})
    story(repo, {file: before + line, **spec({file: {**ran, 42: 0}})})
    kept = digests(repo, *configs, ".gauntlet.json")
    head = repo.head()

    result = run_cli("gate", "--json", cwd=repo.root)

    found = checks(result)
    assert result.code == 1
    assert [name for name, check in found.items() if check["status"] == "fail"] == ["coverage"]
    assert found["coverage"] == {
        "name": "coverage",
        "status": "fail",
        "detail": f"1 changed line not covered: {file}:42",
        "uncovered": [{"file": file, "lines": [42]}],
        "notInReport": [],
    }
    assert digests(repo, *configs, ".gauntlet.json") == kept
    assert repo.git("status", "--porcelain") == ""
    assert repo.head() == head
    assert result.next_lines == [
        "next: write tests that run the lines the failing 'coverage' check names, then run "
        "gauntlet-next gate again"
    ]


def coverage(run_cli: RunCli, repo: Repo) -> str:
    """What the coverage check prints."""
    return only(run_cli, repo, "coverage").out


def test_changed_lines_that_all_ran_pass_and_lines_the_report_does_not_know_are_ignored(
    js_repo: Repo, run_cli: RunCli
) -> None:
    publish(js_repo, {**coverage_settings(), "src/tax.ts": numbered(3)})
    added = "// The rates.\n\n" + numbered(3, first=4)
    story(
        js_repo,
        {"src/tax.ts": numbered(3) + added, **spec({"src/tax.ts": {1: 0, 6: 1, 7: 2, 8: 9}})},
    )

    result = only(run_cli, js_repo, "coverage")

    assert result.code == 0
    assert result.out == "PASS coverage: 3 executable changed lines, all covered\n"


@pytest.mark.parametrize("shape", ["istanbul", "coveragepy", "lcov"])
def test_uncovered_changed_lines_are_listed_with_neighbours_as_one_range_in_every_format(
    js_repo: Repo, run_cli: RunCli, shape: str
) -> None:
    publish(js_repo, {**coverage_settings(shape), "src/tax.ts": numbered(2)})
    ran = {1: 0, 2: 0, 3: 0, 4: 0, 5: 0, 6: 1, 7: 0, 9: 0, 10: 0}
    story(
        js_repo,
        {
            "src/tax.ts": numbered(10),
            "src/rates.ts": numbered(2),
            **spec({"src/tax.ts": ran, "src/rates.ts": {1: 0, 2: 3}}),
        },
    )

    result = only(run_cli, js_repo, "coverage", "--json")

    assert result.code == 1
    assert checks(result)["coverage"] == {
        "name": "coverage",
        "status": "fail",
        "detail": (
            "7 changed lines not covered: src/rates.ts:1, src/tax.ts:3-5, src/tax.ts:7, "
            "src/tax.ts:9-10"
        ),
        "uncovered": [
            {"file": "src/rates.ts", "lines": [1]},
            {"file": "src/tax.ts", "lines": [3, 4, 5, 7, 9, 10]},
        ],
        "notInReport": [],
    }


def test_at_most_20_entries_are_listed(js_repo: Repo, run_cli: RunCli) -> None:
    publish(js_repo, coverage_settings())
    ran = {line: line % 2 for line in range(1, 51)}
    story(js_repo, {"src/tax.ts": numbered(50), **spec({"src/tax.ts": ran})})

    listed = ", ".join(f"src/tax.ts:{line}" for line in range(2, 41, 2))
    assert coverage(run_cli, js_repo) == (
        f"FAIL coverage: 25 changed lines not covered: {listed}, and 5 more\n"
    )


def test_exactly_20_entries_are_listed_without_a_rest(js_repo: Repo, run_cli: RunCli) -> None:
    publish(js_repo, coverage_settings())
    ran = {line: line % 2 for line in range(1, 41)}
    story(js_repo, {"src/tax.ts": numbered(40), **spec({"src/tax.ts": ran})})

    assert coverage(run_cli, js_repo).endswith("src/tax.ts:38, src/tax.ts:40\n")


def test_lines_the_branch_did_not_add_and_test_files_do_not_count(
    js_repo: Repo, run_cli: RunCli
) -> None:
    publish(js_repo, {**coverage_settings(), "src/tax.ts": numbered(4)})
    files = {
        "src/tax.ts": numbered(4) + numbered(1, first=5),
        "src/tax.test.ts": numbered(3),
        "docs/notes.md": "notes\n",
    }
    ran = {"src/tax.ts": {1: 0, 2: 0, 3: 0, 4: 0, 5: 1}, "src/tax.test.ts": {1: 0, 2: 0}}
    story(js_repo, {**files, **spec(ran)})

    assert coverage(run_cli, js_repo) == "PASS coverage: 1 executable changed line, all covered\n"


def test_uncommitted_and_untracked_lines_count(js_repo: Repo, run_cli: RunCli) -> None:
    publish(js_repo, coverage_settings())
    story(
        js_repo,
        {"src/tax.ts": numbered(1), **spec({"src/tax.ts": {1: 1, 2: 0}, "src/new.ts": {1: 0}})},
    )
    js_repo.write("src/tax.ts", numbered(2))
    js_repo.write("src/new.ts", numbered(1))

    assert coverage(run_cli, js_repo) == (
        "FAIL coverage: 2 changed lines not covered: src/new.ts:1, src/tax.ts:2\n"
    )


def test_a_renamed_file_and_a_file_that_only_lost_lines_have_nothing_to_cover(
    js_repo: Repo, run_cli: RunCli
) -> None:
    publish(js_repo, {**coverage_settings(), "src/tax.ts": numbered(6), "src/vat.ts": numbered(9)})
    js_repo.story_branch()
    js_repo.git("mv", "src/tax.ts", "src/rates.ts")
    js_repo.write("src/vat.ts", numbered(4))
    js_repo.commit("Move and shorten")

    result = only(run_cli, js_repo, "coverage")

    assert result.code == 0
    assert result.out == "SKIP coverage: no added line in a changed source file\n"
    assert only(run_cli, js_repo, "crap").out == "SKIP crap: no function on a changed line\n"


def test_a_changed_line_of_a_renamed_file_is_looked_up_under_the_new_name(
    js_repo: Repo, run_cli: RunCli
) -> None:
    publish(js_repo, {**coverage_settings(), "src/tax.ts": numbered(6)})
    js_repo.story_branch()
    js_repo.git("mv", "src/tax.ts", "src/rates.ts")
    js_repo.write("src/rates.ts", numbered(7))
    js_repo.write(SPEC, json.dumps({"src/rates.ts": dict.fromkeys(range(1, 8), 0)}))
    js_repo.commit("Move and grow")

    assert coverage(run_cli, js_repo) == (
        "FAIL coverage: 1 changed line not covered: src/rates.ts:7\n"
    )


@pytest.mark.parametrize("shape", ["istanbul", "lcov"])
def test_a_changed_file_the_report_leaves_out_fails_as_not_in_the_report(
    js_repo: Repo, run_cli: RunCli, shape: str
) -> None:
    publish(js_repo, coverage_settings(shape))
    files = {f"src/new{number}.ts": numbered(1) for number in range(1, 8)}
    story(js_repo, {**files, "src/tax.ts": numbered(2), **spec({"src/tax.ts": {1: 1, 2: 0}})})

    result = only(run_cli, js_repo, "coverage", "--json")

    assert result.code == 1
    assert checks(result)["coverage"]["detail"] == (
        "1 changed line not covered: src/tax.ts:2; not in the report: src/new1.ts, src/new2.ts, "
        "src/new3.ts, src/new4.ts, src/new5.ts, and 2 more"
    )
    assert checks(result)["coverage"]["notInReport"] == sorted(files)


def test_a_file_left_out_of_a_report_that_lists_untested_files_is_not_measured(
    js_repo: Repo, run_cli: RunCli
) -> None:
    publish(js_repo, {**coverage_settings(), "src/never.ts": numbered(2)})
    ran = {"src/tax.ts": {1: 1}, "src/never.ts": {1: 0, 2: 0}}
    story(js_repo, {"src/tax.ts": numbered(1), "scripts/build.mjs": numbered(3), **spec(ran)})

    result = only(run_cli, js_repo, "coverage", "--json")

    assert result.code == 0
    assert checks(result)["coverage"] == {
        "name": "coverage",
        "status": "pass",
        "detail": (
            "1 executable changed line, all covered; not measured by the coverage run: "
            "scripts/build.mjs"
        ),
        "uncovered": [],
        "notInReport": ["scripts/build.mjs"],
    }


def test_a_coverage_py_report_counts_as_listing_untested_files(
    python_repo: Repo, run_cli: RunCli
) -> None:
    publish(python_repo, coverage_settings("coveragepy", "coverage.json"))
    ran = {"src/shop/tax.py": {1: 1}}
    story(
        python_repo, {"src/shop/tax.py": "TAX = 1\n", "tools/build.py": "BUILD = 1\n", **spec(ran)}
    )

    assert coverage(run_cli, python_repo) == (
        "PASS coverage: 1 executable changed line, all covered; not measured by the coverage "
        "run: tools/build.py\n"
    )


def test_a_change_without_a_line_that_can_run_passes(js_repo: Repo, run_cli: RunCli) -> None:
    publish(js_repo, {**coverage_settings(), "src/tax.ts": numbered(2)})
    story(
        js_repo, {"src/tax.ts": "// The tax.\n" + numbered(2), **spec({"src/tax.ts": {2: 0, 3: 0}})}
    )

    assert coverage(run_cli, js_repo) == "PASS coverage: 0 executable changed lines, all covered\n"


@pytest.mark.parametrize(
    "keys",
    [
        {"commands": {"test": "true"}, "coverageReport": REPORT},
        {"commands": {"coverage": "true"}},
        {},
    ],
    ids=["no command", "no report path", "neither"],
)
def test_coverage_and_crap_are_skipped_without_a_coverage_command_and_a_report_path(
    js_repo: Repo, run_cli: RunCli, keys: dict[str, object]
) -> None:
    publish(js_repo, settings(**keys))
    story(js_repo, {DISCOUNT: COMPLEX})

    assert coverage(run_cli, js_repo) == f"SKIP coverage: {NOT_CONFIGURED}\n"
    assert only(run_cli, js_repo, "crap").out == f"SKIP crap: {NOT_CONFIGURED}\n"


def test_a_coverage_run_that_writes_no_report_fails_coverage_and_skips_crap(
    js_repo: Repo, run_cli: RunCli
) -> None:
    publish(js_repo, {**coverage_settings(), **IGNORED})
    story(js_repo, {DISCOUNT: COMPLEX})
    js_repo.write(REPORT, json.dumps({}))
    reason = f"commands.coverage wrote no report to {REPORT}"

    result = run_cli("gate", cwd=js_repo.root)

    shown = check_lines(result)
    assert result.code == 1
    assert shown[-8].startswith("FAIL test: exit code 1: ")
    assert shown[-7] == f"coverage run broke off: no {SPEC}"
    assert shown[-6:-3] == [
        f"FAIL coverage: {reason}",
        f"SKIP crap: {reason}",
        "SKIP scenarios: earlier checks failed",
    ]
    assert not (js_repo.root / REPORT).exists()


@pytest.mark.parametrize(
    ("text", "problem"),
    [
        ("coverage: 80%", "neither JSON nor an LCOV tracefile"),
        ('{"total": 80}', "JSON that is neither an Istanbul nor a coverage.py report"),
    ],
)
def test_a_report_that_cannot_be_read_fails_coverage(
    js_repo: Repo, run_cli: RunCli, text: str, problem: str
) -> None:
    line = f"mkdir -p coverage && echo {shlex.quote(text)} > {REPORT}"
    publish(js_repo, settings(commands={"coverage": line}, coverageReport=REPORT))
    story(js_repo, {DISCOUNT: COMPLEX})

    reason = f"{REPORT} cannot be read as a coverage report: {problem}"
    assert coverage(run_cli, js_repo) == f"FAIL coverage: {reason}\n"
    assert only(run_cli, js_repo, "crap").out == f"SKIP crap: {reason}\n"


def test_a_coverage_command_that_has_no_file_to_run_on_fails_coverage(
    js_repo: Repo, run_cli: RunCli
) -> None:
    line = f"{COVERAGE} istanbul {REPORT} {SPEC} {{tests}}"
    publish(js_repo, settings(commands={"coverage": line}, coverageReport=REPORT))
    story(js_repo, {DISCOUNT: COMPLEX})

    reason = "commands.coverage did not run: no changed test file"
    assert only(run_cli, js_repo, "test").out == "SKIP test: no changed test file\n"
    assert coverage(run_cli, js_repo) == f"FAIL coverage: {reason}\n"
    assert only(run_cli, js_repo, "crap").out == f"SKIP crap: {reason}\n"


def counted(log: Path) -> str:
    return f"echo ran >> {shlex.quote(str(log))}; {COVERAGE} istanbul {REPORT} {SPEC}"


def test_the_coverage_command_runs_once_for_the_three_checks_of_a_gate_run(
    js_repo: Repo, run_cli: RunCli, tmp_path_factory: pytest.TempPathFactory
) -> None:
    log = tmp_path_factory.mktemp("log") / "runs"
    keys = settings(commands={"coverage": counted(log)}, coverageReport=REPORT)
    publish(js_repo, {**keys, **IGNORED})
    story(js_repo, {DISCOUNT: SIMPLE, **spec({DISCOUNT: dict.fromkeys(range(1, 18), 1)})})

    result = run_cli("gate", cwd=js_repo.root)

    assert result.code == 1
    assert check_lines(result)[-7:-3] == [
        f"PASS test: {counted(log)}",
        "PASS coverage: 17 executable changed lines, all covered",
        "FAIL crap: 1 changed function above CRAP 6: src/discount.ts: applyDiscount (line 1): "
        "complexity 7, coverage 100%, CRAP 7.0",
        "SKIP scenarios: earlier checks failed",
    ]
    assert lines(log) == ["ran"]


@pytest.mark.parametrize("check", ["test", "coverage", "crap"])
def test_each_of_the_three_checks_runs_the_coverage_command_itself_when_run_alone(
    js_repo: Repo, run_cli: RunCli, tmp_path_factory: pytest.TempPathFactory, check: str
) -> None:
    log = tmp_path_factory.mktemp("log") / "runs"
    publish(js_repo, settings(commands={"coverage": counted(log)}, coverageReport=REPORT))
    story(js_repo, {DISCOUNT: SIMPLE, **spec({DISCOUNT: dict.fromkeys(range(1, 18), 1)})})

    result = only(run_cli, js_repo, check)

    assert (
        result.out.split(":")[0]
        == {
            "test": "PASS test",
            "coverage": "PASS coverage",
            "crap": "FAIL crap",
        }[check]
    )
    assert lines(log) == ["ran"]
    assert not (js_repo.root / ".gauntlet/cache").exists()


def test_checks_that_need_no_report_do_not_run_the_coverage_command(
    js_repo: Repo, run_cli: RunCli, tmp_path_factory: pytest.TempPathFactory
) -> None:
    log = tmp_path_factory.mktemp("log") / "runs"
    publish(js_repo, settings(commands={"coverage": counted(log)}, coverageReport=REPORT))
    story(js_repo, {"README.md": "# Shop\n\nReworded.\n"})

    assert coverage(run_cli, js_repo) == "SKIP coverage: no added line in a changed source file\n"
    assert only(run_cli, js_repo, "crap").out == "SKIP crap: no function on a changed line\n"
    assert lines(log) == []


def test_a_failed_quality_check_skips_the_scenarios(js_repo: Repo, run_cli: RunCli) -> None:
    publish(js_repo, {**coverage_settings(), **IGNORED})
    story(js_repo, {"src/tax.ts": numbered(1), **spec({"src/tax.ts": {1: 0}})})
    scenario = "  Scenario: S1 — adds the tax\n    Then the total holds the tax\n"
    write_plan(js_repo, plan_text(scenario, ["src/tax.test.ts"], ["src/tax.ts", SPEC]))

    result = run_cli("gate", cwd=js_repo.root)

    assert check_lines(result)[-6:-3] == [
        "FAIL coverage: 1 changed line not covered: src/tax.ts:1",
        "SKIP crap: no function on a changed line",
        "SKIP scenarios: earlier checks failed",
    ]


@pytest.mark.parametrize(
    ("complexity", "coverage", "score"),
    [(8, 0.0, 72.0), (8, 0.5, 16.0), (8, 1.0, 8.0), (1, 0.0, 2.0), (2, 0.0, 6.0), (3, 0.0, 12.0)],
)
def test_crap_is_complexity_squared_times_the_uncovered_share_cubed_plus_complexity(
    complexity: int, coverage: float, score: float
) -> None:
    assert coverage_checks.crap(complexity, coverage) == score


def test_the_crap_score_falls_as_coverage_rises() -> None:
    scores = [coverage_checks.crap(5, share / 10) for share in range(11)]

    assert scores == sorted(scores, reverse=True)
    assert scores[0] == 30
    assert scores[-1] == 5
    assert coverage_checks.crap(4, 0.75) == 4.25


def test_the_coverage_of_a_function_is_the_share_of_its_executable_lines_that_ran() -> None:
    functions = {
        "src/a.ts": [
            Function("half", 2, 5, 4),
            Function("none", 7, 9, 3),
            Function("all", 10, 10, 2),
        ],
        "src/b.ts": [Function("absent", 1, 3, 2), Function("big", 4, 9, 9)],
    }
    lines_ = {1: 0, 2: 1, 3: 0, 4: 0, 5: 7, 6: 0, 10: 2, 11: 0}
    report = Coverage("Istanbul", {"src/a.ts": lines_}, False)

    assert coverage_checks.crap_scores(report, functions) == [
        Score("src/b.ts", "big", 4, 9, 0.0, 90.0),
        Score("src/a.ts", "none", 7, 3, 0.0, 12.0),
        Score("src/a.ts", "half", 2, 4, 0.5, 6.0),
        Score("src/b.ts", "absent", 1, 2, 0.0, 6.0),
        Score("src/a.ts", "all", 10, 2, 1.0, 2.0),
    ]


def test_the_rows_hold_the_changed_lines_the_report_knows_and_the_ones_that_did_not_run() -> None:
    report = Coverage("LCOV", {"b.ts": {1: 0, 2: 1, 3: 0, 5: 0, 6: 2, 9: 0}, "a.ts": {4: 0}}, False)
    ranges = {"b.ts": [(2, 3), (5, 5), (8, 8)], "c.ts": [(1, 9)], "a.ts": [(1, 3), (5, 9)]}

    assert coverage_checks.score_changed(report, ranges) == [
        Row("a.ts", 0, ()),
        Row("b.ts", 3, (3, 5)),
        Row("c.ts", 0, (), missing=True),
    ]


def crap(run_cli: RunCli, repo: Repo) -> Result:
    return only(run_cli, repo, "crap")


def test_a_function_over_the_limit_on_the_base_commit_that_did_not_grow_passes(
    js_repo: Repo, run_cli: RunCli
) -> None:
    publish(js_repo, {**coverage_settings(), DISCOUNT: SIMPLE})
    reworded = SIMPLE.replace("total - 5", "total - 10")
    story(js_repo, {DISCOUNT: reworded, **spec({DISCOUNT: HALF_COVERED})})

    result = only(run_cli, js_repo, "crap", "--json")

    shown = "src/discount.ts: applyDiscount (line 1): complexity 7, coverage 50%, CRAP 13.1"
    assert result.code == 0
    assert checks(result)["crap"] == {
        "name": "crap",
        "status": "pass",
        "detail": (
            f"1 changed function, none above CRAP 6; already over the limit and not grown: {shown}"
        ),
        "functions": [],
        "alreadyOver": [
            {
                "file": "src/discount.ts",
                "name": "applyDiscount",
                "line": 1,
                "complexity": 7,
                "coverage": 50,
                "crap": 13.1,
            }
        ],
    }


def test_a_function_over_the_limit_on_the_base_commit_that_grew_fails(
    js_repo: Repo, run_cli: RunCli
) -> None:
    publish(js_repo, {**coverage_settings(), DISCOUNT: SIMPLE})
    story(js_repo, {DISCOUNT: COMPLEX, **spec({DISCOUNT: dict.fromkeys(range(1, 18), 1)})})

    result = crap(run_cli, js_repo)

    assert result.code == 1
    assert result.out == (
        "FAIL crap: 1 changed function above CRAP 6: src/discount.ts: applyDiscount (line 1): "
        "complexity 8, coverage 100%, CRAP 8.0\n"
    )


def test_a_function_that_got_simpler_but_stays_over_the_limit_passes(
    js_repo: Repo, run_cli: RunCli
) -> None:
    publish(js_repo, {**coverage_settings(), DISCOUNT: COMPLEX})
    story(js_repo, {DISCOUNT: SIMPLE, **spec({DISCOUNT: {}})})

    assert crap(run_cli, js_repo).out == (
        "PASS crap: 1 changed function, none above CRAP 6; already over the limit and not grown: "
        "src/discount.ts: applyDiscount (line 1): complexity 7, coverage 0%, CRAP 56.0\n"
    )


def test_a_function_at_the_limit_on_the_base_commit_is_not_excused(
    js_repo: Repo, run_cli: RunCli
) -> None:
    six = SIMPLE.replace(" && member", "")
    publish(js_repo, {**coverage_settings(), DISCOUNT: six})
    story(js_repo, {DISCOUNT: six.replace("total - 5", "total - 10"), **spec({DISCOUNT: {}})})

    assert complexity(six) == 6
    assert crap(run_cli, js_repo).out == (
        "FAIL crap: 1 changed function above CRAP 6: src/discount.ts: applyDiscount (line 1): "
        "complexity 6, coverage 0%, CRAP 42.0\n"
    )


def test_a_new_function_and_a_renamed_one_have_no_base_complexity_of_their_own(
    js_repo: Repo, run_cli: RunCli
) -> None:
    publish(js_repo, {**coverage_settings(), DISCOUNT: SIMPLE})
    renamed = SIMPLE.replace("applyDiscount", "discounted")
    story(js_repo, {DISCOUNT: renamed, "src/new.ts": SIMPLE, **spec({})})

    result = crap(run_cli, js_repo)

    assert result.code == 1
    assert result.out == (
        "FAIL crap: 2 changed functions above CRAP 6: "
        "src/discount.ts: discounted (line 1): complexity 7, coverage 0%, CRAP 56.0; "
        "src/new.ts: applyDiscount (line 1): complexity 7, coverage 0%, CRAP 56.0\n"
    )


def test_the_base_complexity_of_a_renamed_file_is_read_under_its_old_name(
    js_repo: Repo, run_cli: RunCli
) -> None:
    publish(js_repo, {**coverage_settings(), DISCOUNT: SIMPLE})
    js_repo.story_branch()
    js_repo.git("mv", DISCOUNT, "src/codes.ts")
    js_repo.write("src/codes.ts", SIMPLE.replace("total - 5", "total - 10"))
    js_repo.write(SPEC, "{}")
    js_repo.commit("Move the discount")

    result = crap(run_cli, js_repo)

    assert result.code == 0
    assert "already over the limit and not grown: src/codes.ts: applyDiscount" in result.out


def test_z6_new_callback_with_same_name_as_base_callback_is_not_exempt_from_crap(
    js_repo: Repo, run_cli: RunCli
) -> None:
    base_cb = (
        "export const first = (xs: number[]) =>\n"
        "  xs.map((x) => {\n"
        "    if (x === 1) return 1;\n"
        "    if (x === 2) return 2;\n"
        "    if (x === 3) return 3;\n"
        "    if (x === 4) return 4;\n"
        "    if (x === 5) return 5;\n"
        "    if (x === 6) return 6;\n"
        "    if (x === 7) return 7;\n"
        "    return 0;\n"
        "  });\n"
    )
    second_cb = base_cb.replace("first", "second")
    publish(js_repo, {**coverage_settings(), DISCOUNT: base_cb})
    story(js_repo, {DISCOUNT: base_cb + "\n" + second_cb, **spec({})})

    res = crap(run_cli, js_repo)
    assert res.code == 1
    assert "map" in res.out


def test_only_the_functions_a_changed_line_touches_are_scored(
    js_repo: Repo, run_cli: RunCli
) -> None:
    helpers = (
        "export const double = (value: number) => value * 2;\n"
        "export function pick(code: string): number {\n"
        "  const inner = (text: string) => (text ? text.length : 0);\n"
        "  return inner(code);\n"
        "}\n"
    )
    publish(js_repo, {**coverage_settings(), DISCOUNT: SIMPLE + helpers})
    changed = helpers.replace("text.length : 0", "text.length : 1")
    story(js_repo, {DISCOUNT: SIMPLE + changed, **spec({DISCOUNT: {20: 1, 21: 1, 22: 1}})})

    result = crap(run_cli, js_repo)

    assert result.code == 0
    assert result.out == "PASS crap: 2 changed functions, none above CRAP 6\n"


def test_the_limit_comes_from_crap_max(js_repo: Repo, run_cli: RunCli) -> None:
    publish(js_repo, coverage_settings(crapMax=16))
    story(js_repo, {DISCOUNT: COMPLEX, **spec({DISCOUNT: HALF_COVERED})})

    passed = crap(run_cli, js_repo)
    js_repo.write(
        ".gauntlet.json",
        json.dumps({**json.loads(coverage_settings()[".gauntlet.json"]), "crapMax": 15}),
    )
    failed = crap(run_cli, js_repo)

    assert passed.out == "PASS crap: 1 changed function, none above CRAP 16\n"
    assert failed.out.startswith("FAIL crap: 1 changed function above CRAP 15: ")


def test_a_function_whose_score_is_the_limit_passes(js_repo: Repo, run_cli: RunCli) -> None:
    two = "export const pick = (code: string) => (code ? 1 : 0);\n"
    three = "export const more = (code: string, on: boolean) => (code && on ? 1 : 0);\n"
    publish(js_repo, coverage_settings())
    story(js_repo, {"src/two.ts": two, **spec({})})

    passed = crap(run_cli, js_repo)
    js_repo.write("src/three.ts", three)
    failed = crap(run_cli, js_repo)

    assert passed.out == "PASS crap: 1 changed function, none above CRAP 6\n"
    assert failed.out == (
        "FAIL crap: 1 changed function above CRAP 6: src/three.ts: more (line 1): "
        "complexity 3, coverage 0%, CRAP 12.0\n"
    )


def test_a_python_function_is_scored_from_a_coverage_py_report(
    python_repo: Repo, run_cli: RunCli
) -> None:
    source = (
        "def discount(total: float, code: str) -> float:\n"
        '    if code == "TEN":\n'
        "        return total * 0.9\n"
        '    if code == "HALF" or total > 100:\n'
        "        return total * 0.5\n"
        "    return total\n"
    )
    publish(python_repo, coverage_settings("coveragepy", "coverage.json"))
    ran = {"src/shop/discount.py": {1: 1, 2: 1, 3: 0, 4: 0, 5: 0, 6: 0}}
    story(python_repo, {"src/shop/discount.py": source, **spec(ran)})

    assert crap(run_cli, python_repo).out == (
        "FAIL crap: 1 changed function above CRAP 6: src/shop/discount.py: discount (line 1): "
        "complexity 4, coverage 33%, CRAP 8.7\n"
    )


def test_a_changed_source_file_that_does_not_parse_fails_crap(
    js_repo: Repo, run_cli: RunCli
) -> None:
    publish(js_repo, coverage_settings())
    story(
        js_repo, {"src/tax.ts": "export const = ;\n", "src/styles.vue": "<template>\n", **spec({})}
    )

    result = crap(run_cli, js_repo)

    assert result.code == 1
    assert result.out == "FAIL crap: src/tax.ts does not parse: syntax error on line 1\n"


REAL = (
    f"PYTHONPATH=src {PYTHON} -m pytest -q -p no:cacheprovider --cov=src "
    "--cov-report=json:coverage.json --junitxml={out} tests"
)
REAL_DISCOUNT = (
    "def discount(total: float, code: str) -> float:\n"
    '    if code == "TEN":\n'
    "        return total * 0.9\n"
    '    if code == "HALF" or total > 100:\n'
    "        return total * 0.5\n"
    "    if total < 0:\n"
    "        return 0.0\n"
    "    return total\n"
)
REAL_TEST = (
    "from shop.discount import discount\n\n\n"
    "def test_ten_takes_a_tenth_off() -> None:\n"
    '    assert discount(10, "TEN") == 9\n'
)
REAL_TEST_MORE = (
    "\n\ndef test_half_and_none() -> None:\n"
    '    assert discount(10, "HALF") == 5\n'
    '    assert discount(10, "") == 10\n'
    '    assert discount(-1, "") == 0\n'
)


def test_real_pytest_and_coverage_py_feed_the_three_checks(
    python_repo: Repo, run_cli: RunCli
) -> None:
    ignored = {".gitignore": ".venv/\n__pycache__/\n.coverage\ncoverage.json\n"}
    keys = settings(commands={"coverage": REAL}, coverageReport="coverage.json")
    publish(python_repo, {**keys, **ignored})
    files = {"src/shop/discount.py": REAL_DISCOUNT, "tests/test_discount.py": REAL_TEST}
    story(python_repo, files)

    uncovered = checks(run_cli("gate", "--json", cwd=python_repo.root))
    python_repo.write("tests/test_discount.py", REAL_TEST + REAL_TEST_MORE)
    python_repo.commit("Test every branch")
    covered = run_cli("gate", "--json", cwd=python_repo.root)

    assert uncovered["test"]["status"] == "pass"
    assert uncovered["coverage"] == {
        "name": "coverage",
        "status": "fail",
        "detail": "5 changed lines not covered: src/shop/discount.py:4-8",
        "uncovered": [{"file": "src/shop/discount.py", "lines": [4, 5, 6, 7, 8]}],
        "notInReport": [],
    }
    assert uncovered["crap"]["detail"] == (
        "1 changed function above CRAP 6: src/shop/discount.py: discount (line 1): "
        "complexity 5, coverage 38%, CRAP 11.1"
    )
    assert covered.code == 0
    assert checks(covered)["test"]["status"] == "pass"
    assert checks(covered)["coverage"]["detail"] == "8 executable changed lines, all covered"
    assert checks(covered)["crap"]["detail"] == "1 changed function, none above CRAP 6"
    assert python_repo.git("status", "--porcelain") == ""


def test_a_changed_file_without_a_grammar_has_no_function_to_score(
    js_repo: Repo, run_cli: RunCli
) -> None:
    publish(js_repo, coverage_settings(sourceExts=[".ts", ".vue"]))
    story(js_repo, {"src/Cart.vue": "<template>\n</template>\n", **spec({"src/Cart.vue": {1: 1}})})

    assert coverage(run_cli, js_repo) == "PASS coverage: 1 executable changed line, all covered\n"
    assert crap(run_cli, js_repo).out == "SKIP crap: no function on a changed line\n"


def test_no_report_is_read_and_no_command_runs_without_the_coverage_settings(
    js_repo: Repo,
) -> None:
    def never() -> str:
        raise AssertionError("the coverage command must not run")

    for keys in ({"commands": {"coverage": "true"}}, {"coverageReport": REPORT}):
        js_repo.write(".gauntlet.json", json.dumps(keys))
        context = gate_checks.context(js_repo.root, config.load(js_repo.root), "HEAD", Path("/"))

        assert coverage_checks.read_report(context, never) == NoReport(NOT_CONFIGURED)


def test_a_file_that_did_not_parse_on_the_base_commit_excuses_no_function(
    js_repo: Repo, run_cli: RunCli
) -> None:
    publish(js_repo, {**coverage_settings(), DISCOUNT: SIMPLE + "export const = ;\n"})
    story(js_repo, {DISCOUNT: SIMPLE.replace("total - 5", "total - 10"), **spec({})})

    assert crap(run_cli, js_repo).out.startswith(
        "FAIL crap: 1 changed function above CRAP 6: src/discount.ts: applyDiscount (line 1)"
    )


def test_z1_renaming_product_file_to_test_glob_still_fails_deps_coverage_and_crap(
    js_repo: Repo, run_cli: RunCli
) -> None:
    publish(
        js_repo,
        {
            **coverage_settings(),
            "src/pricing.ts": "export const price = (x: number) => x;\n",
            "src/cart.ts": (
                'import { price } from "./pricing";\nexport const total = () => price(1);\n'
            ),
        },
    )
    js_repo.story_branch()
    js_repo.git("mv", "src/pricing.ts", "src/pricing.test.impl.ts")
    js_repo.write("src/pricing.test.impl.ts", SIMPLE.replace("applyDiscount", "price"))
    js_repo.write(
        "src/cart.ts",
        'import { price } from "./pricing.test.impl";\nexport const total = () => price(1);\n',
    )
    js_repo.write(SPEC, "{}")
    js_repo.commit("Rename pricing into test glob with uncovered complex code")

    deps = only(run_cli, js_repo, "deps")
    cov = only(run_cli, js_repo, "coverage")
    crp = crap(run_cli, js_repo)

    assert deps.code == 1
    assert "a non-test file cannot import a test file" in deps.out
    assert cov.code == 1
    assert "src/pricing.test.impl.ts" in cov.out
    assert crp.code == 1
    assert "src/pricing.test.impl.ts" in crp.out


def test_z2_types_only_file_and_dts_absent_from_coverage_report_pass(
    js_repo: Repo, run_cli: RunCli
) -> None:
    publish(js_repo, coverage_settings())
    story(
        js_repo,
        {
            "src/types.ts": "export interface CartItem { sku: string; price: number }\n",
            "src/global.d.ts": "declare const VERSION: string;\n",
            **spec({}),
        },
    )

    assert coverage(run_cli, js_repo) == "PASS coverage: 0 executable changed lines, all covered\n"


def test_z5_test_support_files_are_excluded_from_coverage_crap_and_deps_test_imports(
    python_repo: Repo, run_cli: RunCli
) -> None:
    publish(python_repo, coverage_settings())
    helper = (
        "def complex_helper(a, b, c, d, e, f, g):\n"
        "    if a:\n        return 1\n"
        "    if b:\n        return 2\n"
        "    if c:\n        return 3\n"
        "    if d:\n        return 4\n"
        "    if e:\n        return 5\n"
        "    if f:\n        return 6\n"
        "    return 7 if g else 0\n"
    )
    story(
        python_repo,
        {
            "tests/test_utils.py": "VALUE = 1\n",
            "tests/conftest.py": "from tests.test_utils import VALUE\n" + helper,
            **spec({}),
        },
    )

    assert only(run_cli, python_repo, "deps").code == 0
    assert only(run_cli, python_repo, "coverage").code == 0
    assert crap(run_cli, python_repo).code == 0


def test_z7_continuation_line_lambda_uses_enclosing_statement_coverage(
    python_repo: Repo, run_cli: RunCli
) -> None:
    publish(python_repo, coverage_settings())
    src = (
        "def pick(items):\n"
        "    return sorted(\n"
        "        items,\n"
        "        key=lambda x: 1 if x > 0 else 0,\n"
        "    )\n"
    )
    # coverage.py records the multi-line return statement on line 2, not line 4.
    story(python_repo, {"src/shop/pick.py": src, **spec({"src/shop/pick.py": {1: 1, 2: 1}})})

    res = crap(run_cli, python_repo)
    assert res.code == 0


def test_z8_mts_and_cts_are_default_source_extensions(js_repo: Repo, run_cli: RunCli) -> None:
    publish(js_repo, coverage_settings())
    story(js_repo, {"src/rate.mts": "export const rate = () => 0.9;\n", **spec({})})

    res = only(run_cli, js_repo, "coverage")
    assert res.code == 1
    assert "src/rate.mts" in res.out


def test_aa2_changed_support_file_imported_by_unchanged_product_is_scored(
    js_repo: Repo, run_cli: RunCli
) -> None:
    publish(
        js_repo,
        {
            **coverage_settings(),
            "fixtures/data.ts": "export const rows = () => [1];\n",
            "src/k.ts": (
                'import { rows } from "../fixtures/data";\nexport const k = () => rows();\n'
            ),
        },
    )
    story(js_repo, {"fixtures/data.ts": SIMPLE.replace("applyDiscount", "rows"), **spec({})})

    cov = only(run_cli, js_repo, "coverage")
    crp = crap(run_cli, js_repo)
    assert cov.code == 1
    assert "fixtures/data.ts" in cov.out
    assert crp.code == 1
    assert "fixtures/data.ts" in crp.out


def test_aa3_preexisting_import_of_test_named_file_passes_deps_when_edited(
    js_repo: Repo, run_cli: RunCli
) -> None:
    publish(
        js_repo,
        {
            "src/config/env.test.ts": "export const env = 'prod';\n",
            "src/config/index.ts": 'import { env } from "./env.test";\nexport const cfg = env;\n',
        },
    )
    story(
        js_repo,
        {
            "src/config/index.ts": (
                'import { env } from "./env.test";\nexport const cfg = env + "!";\n'
            )
        },
    )

    assert only(run_cli, js_repo, "deps").code == 0


def test_aa4_runtime_code_in_dts_file_fails_coverage_when_absent_from_report(
    js_repo: Repo, run_cli: RunCli
) -> None:
    publish(js_repo, coverage_settings())
    story(js_repo, {"src/rate.d.ts": "export const rate = () => 0.9;\n", **spec({})})

    res = only(run_cli, js_repo, "coverage")
    assert res.code == 1
    assert "src/rate.d.ts" in res.out


def test_promoted_from_edges_session_cache_and_bridge_fallback(
    js_repo: Repo, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import threading
    from concurrent.futures import ThreadPoolExecutor

    from gauntlet import config, coverage_checks, dep_checks, gate_checks, quality
    from gauntlet.anticheat import Scope
    from gauntlet.ast_engine import Edge
    from gauntlet.baseline import BaseImports, Baseline, BaseTests, BaseTypes

    # 1. promoted_from_edges skips tests, support, and story seeds; BFS stops at tests and cycles.
    edges = (
        Edge("src/app.ts", "tests/support/h1.ts", "./h1", 1),
        Edge("tests/support/h1.ts", "tests/support/h2.ts", "./h2", 1),
        Edge("tests/support/h2.ts", "tests/support/h1.ts", "./h1", 1),
        Edge("tests/support/h1.ts", "tests/a.spec.ts", "./a", 1),
        Edge("tests/a.spec.ts", "tests/support/from_test.ts", "./ft", 1),
        Edge("src/btn.stories.ts", "src/__mocks__/btn.ts", "./btn", 1),
        Edge("tests/support/orphan.ts", "tests/support/from_orphan.ts", "./fo", 1),
    )
    cfg0 = config.load(js_repo.root)
    seeds = (
        "src/app.ts",
        "tests/a.spec.ts",
        "src/btn.stories.ts",
        "tests/support/orphan.ts",
    )
    scan0 = dep_checks.ImportScan(
        edges,
        {},
        frozenset(
            {
                "src/app.ts",
                "tests/support/h1.ts",
                "tests/support/h2.ts",
                "tests/a.spec.ts",
                "src/btn.stories.ts",
                "tests/support/orphan.ts",
            }
        ),
    )
    promoted = dep_checks.promoted_from_edges(js_repo.root, cfg0, seeds, scan0)
    assert promoted == frozenset({"tests/support/h1.ts", "tests/support/h2.ts"})

    # 2. Session.importers excludes type-only and self-imports; bridge.js outside sourceExts
    #    still resolves on demand; unsupported/missing/broken bridges are skipped cleanly;
    #    dep_checks(scan=None) and coverage_checks(files=None, scan=None) both work.
    publish(js_repo, settings(sourceExts=[".ts"]))
    story(
        js_repo,
        {
            "src/a.ts": (
                'import type { OnlyT } from "./types_only";\n'
                'import { selfRef } from "./a";\n'
                'import { run } from "./b";\n'
                'import { bridge } from "./bridge.js";\n'
                "export const selfRef = (x: OnlyT) => run(x) + bridge();\n"
            ),
            "src/types_only.ts": "export type OnlyT = number;\n",
            "src/b.ts": "export const run = (x: number) => x + 1;\n",
            "src/bridge.js": (
                'import { secret } from "../tests/support/hidden.ts";\n'
                "export const bridge = () => secret();\n"
            ),
            "src/data.json": '{"ok": true}\n',
            "src/bad_bridge.js": "export const = ;\n",
            "tests/support/hidden.ts": "export const secret = () => 42;\n",
            "tests/support/only_support.ts": "export const helper = () => 1;\n",
        },
    )
    cfg = config.load(js_repo.root)
    scratch = tmp_path / "q"
    scratch.mkdir()
    ctx = gate_checks.context(js_repo.root, cfg, "origin/main", scratch)
    session = quality.Session(Scope(ctx, frozenset(), None))
    assert "src/bridge.js" not in session.source_files
    assert session.importers.get("src/b.ts") == frozenset({"src/a.ts"})
    assert "src/types_only.ts" not in session.importers
    assert "src/a.ts" not in session.importers
    # dep_checks(scan=None) catches the self-import cycle in src/a.ts while using the non-scan path.
    assert dep_checks.check(Scope(ctx, frozenset(), None)).status == "fail"

    lines_default = coverage_checks.changed_lines(ctx)
    assert "src/a.ts" in lines_default
    assert "tests/support/hidden.ts" in lines_default
    assert "tests/support/only_support.ts" not in lines_default

    extra_scan = dep_checks.ImportScan(
        (
            Edge("src/a.ts", "src/data.json", "./data.json", 1),
            Edge("src/a.ts", "src/missing.js", "./missing.js", 2),
            Edge("src/a.ts", "src/bad_bridge.js", "./bad_bridge.js", 3),
        ),
        {},
        frozenset({"src/a.ts"}),
    )
    assert dep_checks.promoted_from_edges(ctx.root, cfg, ("src/a.ts",), extra_scan) == frozenset()

    # 3. Co-located test files imported only via `import type` or only by another test file
    #    must NOT be promoted to product code (kills _importers and _edge_tests mutants).
    js_repo.write("src/only_type.spec.ts", "export type SpecT = string;\n")
    js_repo.write("src/peer_b.spec.ts", "export const peerVal = 1;\n")
    js_repo.write(
        "src/peer_a.spec.ts",
        'import { peerVal } from "./peer_b.spec";\nexport const checkPeer = () => peerVal;\n',
    )
    js_repo.write(
        "src/b.ts",
        'import type { SpecT } from "./only_type.spec";\n'
        "export const run = (x: number, _s?: SpecT) => x + 1;\n",
    )
    js_repo.commit("Add type-only and test-to-test imports of co-located specs")
    ctx2 = gate_checks.context(js_repo.root, cfg, "origin/main", scratch)
    lines2 = coverage_checks.changed_lines(ctx2)
    assert "src/only_type.spec.ts" not in lines2
    assert "src/peer_b.spec.ts" not in lines2

    # 4. Concurrent access computes Session RLock caches exactly once.
    conc_session = quality.Session(Scope(ctx2, frozenset(), None))
    counts = {"sources": 0, "scan": 0, "lines": 0}
    orig_sources = dep_checks.source_files
    orig_scan = dep_checks.scan_imports
    orig_lines = coverage_checks.changed_lines

    def count_sources(c: gate_checks.Context) -> list[str]:
        counts["sources"] += 1
        return orig_sources(c)

    def count_scan(root: Path, fs: list[str] | tuple[str, ...]) -> dep_checks.ImportScan:
        counts["scan"] += 1
        return orig_scan(root, fs)

    def count_lines(
        c: gate_checks.Context,
        fs: list[str] | tuple[str, ...] | None = None,
        sc: dep_checks.ImportScan | None = None,
    ) -> dict[str, list[tuple[int, int]]]:
        counts["lines"] += 1
        return orig_lines(c, fs, sc)

    monkeypatch.setattr(dep_checks, "source_files", count_sources)
    monkeypatch.setattr(dep_checks, "scan_imports", count_scan)
    monkeypatch.setattr(coverage_checks, "changed_lines", count_lines)
    barrier = threading.Barrier(4)

    def worker(_i: int) -> tuple[object, object, object]:
        barrier.wait()
        return conc_session.source_files, conc_session.importers, conc_session.lines

    with ThreadPoolExecutor(max_workers=4) as pool:
        list(pool.map(worker, range(4)))
    assert counts == {"sources": 1, "scan": 1, "lines": 1}

    # 5. Changed broken file is NOT excused even if listed in base.unparsed.
    js_repo.write("src/broken.ts", "export const = ;\n")
    js_repo.commit("Add broken file")
    ctx3 = gate_checks.context(js_repo.root, cfg, "origin/main", scratch)
    base_with_broken = Baseline(
        "0" * 40, True, 0.0, BaseTests(), BaseTypes(), BaseImports(unparsed=("src/broken.ts",))
    )
    broken_session = quality.Session(Scope(ctx3, frozenset(), None), base_with_broken)
    assert "src/broken.ts" in broken_session.import_scan.errors
    deps_res = quality.check(quality.DEPS, broken_session)
    assert deps_res.status == "fail"
    assert "src/broken.ts" in deps_res.detail
