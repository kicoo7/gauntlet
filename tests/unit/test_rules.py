import json
import shlex
import sys
from pathlib import Path

import pytest

from gauntlet import linters, rules
from gauntlet.errors import UsageError
from tests.conftest import Repo, RunCli, add_program, add_script

FAKE = Path(__file__).parents[1] / "fake_ast_grep.py"
INSTALL = linters.AST_GREP_INSTALL

RULE_FILE = "rules/no-raw-fetch.yml"
TEST_FILE = "rules/__tests__/no-raw-fetch-test.yml"
WHY = "Raw fetch skips the retry and the auth header every call needs."
NOTE = "Call request() from src/http.ts instead."
RULE = f"""\
id: no-raw-fetch
language: TypeScript
severity: error
message: Raw fetch is banned
note: {NOTE}
metadata:
  why: {WHY}
rule:
  pattern: fetch($$$ARGS)
"""
TEST = """\
id: no-raw-fetch
valid:
  - request("/cart")
invalid:
  - fetch("/cart")
"""
CONFIG = "ruleDirs:\n  - rules\ntestConfigs:\n  - testDir: rules/__tests__\n"
PASS = (
    "PASS no-raw-fetch: rules/no-raw-fetch.yml gives a reason and a replacement, its test cases "
    "pass"
)
NO_REPLACEMENT = (
    "rules/no-raw-fetch.yml gives no replacement: name the helper or pattern to use instead in "
    "a 'note', in a 'fix', or in a line of 'message' that starts with \"Fix:\""
)
NO_WHY = "rules/no-raw-fetch.yml has no 'metadata.why': say why the pattern is banned"
NO_IGNORE = (
    "rules/.ignore must hold the line __tests__/ so that ast-grep does not read the test files "
    "in rules/__tests__ as rules"
)


def write_rule(
    repo: Repo, rule: str | None = RULE, test: str | None = TEST, ignore: str | None = "__tests__/"
) -> None:
    files = {RULE_FILE: rule, TEST_FILE: test, "rules/.ignore": ignore}
    for name, text in files.items():
        if text is not None:
            repo.write(name, text)


def without(text: str, *starts: str) -> str:
    """`text` without the lines that start with one of `starts`."""
    lines = text.splitlines(keepends=True)
    return "".join(line for line in lines if not line.lstrip().startswith(starts))


def problems(out: str) -> list[str]:
    prefix = "FAIL no-raw-fetch: "
    return [line.removeprefix(prefix) for line in out.splitlines() if line.startswith(prefix)]


@pytest.fixture
def runs(
    bin_dir: Path, monkeypatch: pytest.MonkeyPatch, tmp_path_factory: pytest.TempPathFactory
) -> Path:
    """Puts the stand-in ast-grep on the PATH and gives the file it lists its runs in."""
    add_program(bin_dir, "ast-grep", f"{shlex.quote(sys.executable)} {shlex.quote(str(FAKE))}")
    log = tmp_path_factory.mktemp("log") / "runs.jsonl"
    monkeypatch.setenv("FAKE_AST_GREP_LOG", str(log))
    return log


def recorded(log: Path) -> list[tuple[str, list[str]]]:
    """(folder, arguments) of each run of the stand-in ast-grep after its version check."""
    lines = log.read_text(encoding="utf-8").splitlines() if log.exists() else []
    found = [(entry["cwd"], entry["arguments"]) for entry in map(json.loads, lines)]
    return [(cwd, arguments) for cwd, arguments in found if arguments != ["--version"]]


@pytest.mark.usefixtures("runs")
def test_a_rule_without_a_replacement_or_a_test_file_is_rejected(
    js_repo: Repo, run_cli: RunCli
) -> None:
    rule = without(RULE, "note:")
    assert "message: Raw fetch is banned\n" in rule
    assert "Fix:" not in rule
    write_rule(js_repo, rule, test=None)

    result = run_cli("rule", "verify", "no-raw-fetch", cwd=js_repo.root)

    assert result.code == 1
    assert result.out.splitlines() == [
        f"FAIL no-raw-fetch: {NO_REPLACEMENT}",
        "FAIL no-raw-fetch: rules/__tests__/no-raw-fetch-test.yml does not exist",
    ]
    assert result.next_lines == [
        "next: fix rules/no-raw-fetch.yml and rules/__tests__/no-raw-fetch-test.yml as the "
        "lines above say, then run gauntlet-next rule verify no-raw-fetch again"
    ]


@pytest.mark.parametrize(
    ("rule", "test", "ignore", "expected"),
    [
        (None, TEST, "__tests__/", ["rules/no-raw-fetch.yml does not exist"]),
        (
            "id: [no-raw-fetch\n",
            TEST,
            "__tests__/",
            ["rules/no-raw-fetch.yml is not valid YAML: while parsing a flow sequence"],
        ),
        (
            "- id: no-raw-fetch\n",
            TEST,
            "__tests__/",
            ["rules/no-raw-fetch.yml is not valid YAML of one mapping with an 'id'"],
        ),
        (
            RULE.replace("id: no-raw-fetch", "id: no-fetch"),
            TEST,
            "__tests__/",
            ['rules/no-raw-fetch.yml: \'id\' is "no-fetch", it must be "no-raw-fetch"'],
        ),
        (
            without(RULE, "id:"),
            TEST,
            "__tests__/",
            ["rules/no-raw-fetch.yml: 'id' is null, it must be \"no-raw-fetch\""],
        ),
        (
            without(RULE, "message:"),
            TEST,
            "__tests__/",
            ["rules/no-raw-fetch.yml has no 'message'"],
        ),
        (
            RULE.replace("message: Raw fetch is banned", 'message: "  "'),
            TEST,
            "__tests__/",
            ["rules/no-raw-fetch.yml has no 'message'"],
        ),
        (
            RULE.replace("message: Raw fetch is banned", "message: 404"),
            TEST,
            "__tests__/",
            ["rules/no-raw-fetch.yml has no 'message'"],
        ),
        (without(RULE, "metadata:", "why:"), TEST, "__tests__/", [NO_WHY]),
        (RULE.replace(f"  why: {WHY}", "  owner: web"), TEST, "__tests__/", [NO_WHY]),
        (
            without(RULE, "metadata:", "why:") + "metadata: Raw fetch skips the retry.\n",
            TEST,
            "__tests__/",
            [NO_WHY],
        ),
        (
            RULE.replace(f"why: {WHY}", "why: ''"),
            TEST,
            "__tests__/",
            [NO_WHY],
        ),
        (without(RULE, "note:"), TEST, "__tests__/", [NO_REPLACEMENT]),
        (RULE.replace(f"note: {NOTE}", "note: ''"), TEST, "__tests__/", [NO_REPLACEMENT]),
        (RULE.replace(f"note: {NOTE}", "note: '  '"), TEST, "__tests__/", [NO_REPLACEMENT]),
        (RULE.replace(f"note: {NOTE}", "note: [request]"), TEST, "__tests__/", [NO_REPLACEMENT]),
        (
            without(RULE, "note:", "message:") + "message: |\n  Raw fetch is banned.\n  Fix:\n",
            TEST,
            "__tests__/",
            [NO_REPLACEMENT],
        ),
        (
            without(RULE, "note:", "message:") + 'message: "Raw fetch is banned. Fix: use it"\n',
            TEST,
            "__tests__/",
            [NO_REPLACEMENT],
        ),
        (without(RULE, "note:") + "fix: ''\n", TEST, "__tests__/", [NO_REPLACEMENT]),
        (without(RULE, "note:") + "fix: '   '\n", TEST, "__tests__/", [NO_REPLACEMENT]),
        (without(RULE, "note:") + "fix: {}\n", TEST, "__tests__/", [NO_REPLACEMENT]),
        (
            without(RULE, "note:") + "fix:\n  template: '  '\n",
            TEST,
            "__tests__/",
            [NO_REPLACEMENT],
        ),
        (RULE, None, "__tests__/", ["rules/__tests__/no-raw-fetch-test.yml does not exist"]),
        (
            RULE,
            "valid: [\n",
            "__tests__/",
            ["rules/__tests__/no-raw-fetch-test.yml is not valid YAML: while parsing a flow node"],
        ),
        (
            RULE,
            TEST.replace("id: no-raw-fetch", "id: no-fetch"),
            "__tests__/",
            [
                "rules/__tests__/no-raw-fetch-test.yml: 'id' is \"no-fetch\", it must be "
                '"no-raw-fetch"'
            ],
        ),
        (
            RULE,
            without(TEST, "valid:", '- request("/cart")'),
            "__tests__/",
            ["rules/__tests__/no-raw-fetch-test.yml has no 'valid' case"],
        ),
        (
            RULE,
            'id: no-raw-fetch\nvalid: []\ninvalid:\n  - fetch("/cart")\n',
            "__tests__/",
            ["rules/__tests__/no-raw-fetch-test.yml has no 'valid' case"],
        ),
        (
            RULE,
            without(TEST, "invalid:", '- fetch("/cart")'),
            "__tests__/",
            ["rules/__tests__/no-raw-fetch-test.yml has no 'invalid' case"],
        ),
        (
            RULE,
            TEST.replace('  - fetch("/cart")\n', "").replace("invalid:", "invalid: fetch()"),
            "__tests__/",
            ["rules/__tests__/no-raw-fetch-test.yml has no 'invalid' case"],
        ),
        (RULE, TEST, None, [NO_IGNORE]),
        (RULE, TEST, "node_modules/\n# __tests__/\n", [NO_IGNORE]),
        (
            without(RULE, "note:", "message:", "metadata:", "why:"),
            "id: no-raw-fetch\n",
            None,
            [
                "rules/no-raw-fetch.yml has no 'message'",
                NO_WHY,
                NO_REPLACEMENT,
                "rules/__tests__/no-raw-fetch-test.yml has no 'valid' case",
                "rules/__tests__/no-raw-fetch-test.yml has no 'invalid' case",
                NO_IGNORE,
            ],
        ),
    ],
)
def test_verify_names_every_problem_of_a_rule_on_a_line_of_its_own(
    js_repo: Repo,
    run_cli: RunCli,
    runs: Path,
    rule: str | None,
    test: str | None,
    ignore: str | None,
    expected: list[str],
) -> None:
    write_rule(js_repo, rule, test, ignore)

    result = run_cli("rule", "verify", "no-raw-fetch", cwd=js_repo.root)

    assert result.code == 1
    found = problems(result.out)
    assert len(found) == len(result.out.splitlines()) == len(expected)
    assert all(line.startswith(start) for line, start in zip(found, expected, strict=True))
    assert recorded(runs) == []
    assert "rule verify no-raw-fetch again" in result.next_lines[0]


@pytest.mark.parametrize(
    "rule",
    [
        RULE,
        without(RULE, "note:") + "fix: request($$$ARGS)\n",
        without(RULE, "note:") + "fix:\n  template: request($$$ARGS)\n",
        without(RULE, "note:") + "fix:\n  - request($$$ARGS)\n",
        without(RULE, "note:", "message:")
        + "message: |\n  Raw fetch is banned.\n  Fix: call request()\n",
        without(RULE, "note:", "message:")
        + 'message: "Raw fetch is banned.\\n   Fix: request()"\n',
    ],
)
@pytest.mark.parametrize("ignore", ["__tests__/", "__tests__", "# tests\n/__tests__/\n"])
@pytest.mark.usefixtures("runs")
def test_a_rule_with_a_reason_a_replacement_and_passing_cases_is_verified(
    js_repo: Repo, run_cli: RunCli, rule: str, ignore: str
) -> None:
    write_rule(js_repo, rule, ignore=ignore)

    result = run_cli("rule", "verify", "no-raw-fetch", cwd=js_repo.root)

    assert result.code == 0
    assert result.out.splitlines() == [PASS, "no existing hit in the repository"]
    assert result.next_lines == [
        "next: commit rules/no-raw-fetch.yml and rules/__tests__/no-raw-fetch-test.yml"
    ]


def test_verify_runs_the_test_cases_of_the_rule_and_then_scans_the_repository(
    js_repo: Repo, run_cli: RunCli, runs: Path
) -> None:
    write_rule(js_repo)

    run_cli("rule", "verify", "no-raw-fetch", cwd=js_repo.root / "src")

    assert recorded(runs) == [
        (
            str(js_repo.root),
            [
                "test",
                "--skip-snapshot-tests",
                "--test-dir",
                "rules/__tests__",
                "--filter",
                r"^no\-raw\-fetch$",
            ],
        ),
        (str(js_repo.root), ["scan", "--rule", "rules/no-raw-fetch.yml", "--json"]),
    ]


def test_a_failing_test_case_fails_the_rule_and_shows_what_ast_grep_printed(
    js_repo: Repo, run_cli: RunCli, runs: Path
) -> None:
    write_rule(js_repo, test=TEST.replace('fetch("/cart")', "MISMATCH"))

    result = run_cli("rule", "verify", "no-raw-fetch", cwd=js_repo.root)

    assert result.code == 1
    assert result.out.splitlines() == [
        "FAIL no-raw-fetch: ast-grep test fails for the rule (exit code 4)",
        "Running 1 tests",
        "[Missing] Expect rule to report issues, but none found in:",
        "",
        "  MISMATCH",
        "",
        "Error: test failed. 0 passed; 1 failed;",
    ]
    assert [arguments[0] for _, arguments in recorded(runs)] == ["test"]


def test_existing_hits_are_counted_per_file_most_first_and_never_fail_the_rule(
    js_repo: Repo, run_cli: RunCli, runs: Path
) -> None:
    write_rule(js_repo)
    js_repo.write("src/api.ts", 'fetch("/a");\nconst b = 1;\nfetch("/b");\nfetch("/c");\n')
    js_repo.write("src/b.ts", 'fetch("/b");\n')
    js_repo.write("src/a.ts", 'fetch("/a");\n')
    js_repo.write("node_modules/left-pad/index.ts", 'fetch("/pad");\n')

    result = run_cli("rule", "verify", "no-raw-fetch", cwd=js_repo.root)

    assert result.code == 0
    assert result.out.splitlines() == [
        PASS,
        "5 existing hits in 3 files, the gate fails only on a new one:",
        "     3 src/api.ts",
        "     1 src/a.ts",
        "     1 src/b.ts",
    ]
    assert len(recorded(runs)) == 2


@pytest.mark.usefixtures("runs")
def test_one_existing_hit_is_named_in_the_singular(js_repo: Repo, run_cli: RunCli) -> None:
    write_rule(js_repo)
    js_repo.write("src/api.ts", 'fetch("/a");\n')

    result = run_cli("rule", "verify", "no-raw-fetch", cwd=js_repo.root)

    assert result.out.splitlines()[1:] == [
        "1 existing hit in 1 file, the gate fails only on a new one:",
        "     1 src/api.ts",
    ]


@pytest.mark.parametrize(("files", "last"), [(20, "     1 src/m19.ts"), (23, "and 3 more files")])
@pytest.mark.usefixtures("runs")
def test_at_most_20_files_with_hits_are_listed(
    js_repo: Repo, run_cli: RunCli, files: int, last: str
) -> None:
    write_rule(js_repo)
    js_repo.write("src/z.ts", 'fetch("/a");\nfetch("/b");\n')
    for number in range(1, files):
        js_repo.write(f"src/m{number:02}.ts", 'fetch("/a");\n')

    result = run_cli("rule", "verify", "no-raw-fetch", cwd=js_repo.root)

    assert result.code == 0
    lines = result.out.splitlines()
    assert (
        lines[1] == f"{files + 1} existing hits in {files} files, the gate fails only on a new one:"
    )
    assert lines[2:4] == ["     2 src/z.ts", "     1 src/m01.ts"]
    assert lines[21] == "     1 src/m19.ts"
    assert lines[-1] == last
    assert len(lines) == min(files, 21) + 2


@pytest.mark.usefixtures("runs")
def test_a_scan_that_prints_no_json_exits_2_with_what_ast_grep_printed(
    js_repo: Repo, run_cli: RunCli
) -> None:
    write_rule(js_repo, RULE + "# BROKEN\n")

    result = run_cli("rule", "verify", "no-raw-fetch", cwd=js_repo.root)

    assert result.code == 2
    assert result.out == ""
    assert result.err.splitlines()[:2] == [
        "gauntlet-next: ast-grep scan --rule rules/no-raw-fetch.yml --json printed no JSON "
        "(exit code 8)",
        "Error: Cannot parse rule",
    ]


@pytest.mark.usefixtures("bin_dir")
def test_without_ast_grep_a_sound_rule_exits_2_with_the_install_command(
    js_repo: Repo, run_cli: RunCli
) -> None:
    write_rule(js_repo)

    result = run_cli("rule", "verify", "no-raw-fetch", cwd=js_repo.root)

    assert result.code == 2
    assert result.out == ""
    assert result.err.splitlines() == [
        "gauntlet-next: ast-grep is not installed, so the test cases of the rule did not run and "
        "its existing hits were not counted",
        f"next: install ast-grep ({INSTALL}), then run gauntlet-next rule verify no-raw-fetch "
        "again",
    ]


@pytest.mark.usefixtures("bin_dir")
def test_without_ast_grep_the_problems_of_the_files_are_still_named(
    js_repo: Repo, run_cli: RunCli
) -> None:
    write_rule(js_repo, without(RULE, "note:"), without(TEST, "invalid:", "- fetch"))

    result = run_cli("rule", "verify", "no-raw-fetch", cwd=js_repo.root)

    assert result.code == 2
    assert problems(result.out) == [
        NO_REPLACEMENT,
        "rules/__tests__/no-raw-fetch-test.yml has no 'invalid' case",
    ]
    assert "npm install --global @ast-grep/cli" in result.next_lines[0]
    assert "brew install ast-grep" in result.next_lines[0]


def test_ast_grep_installed_as_sg_verifies_the_rule(
    js_repo: Repo, run_cli: RunCli, bin_dir: Path
) -> None:
    fake = f"{shlex.quote(sys.executable)} {shlex.quote(str(FAKE))}"
    add_script(bin_dir, "sg", f'exec {fake} "$@"')
    write_rule(js_repo)

    result = run_cli("rule", "verify", "no-raw-fetch", cwd=js_repo.root)

    assert (result.code, result.out.splitlines()[0]) == (0, PASS)


@pytest.mark.parametrize("action", ["verify", "retire"])
@pytest.mark.parametrize("rule_id", ["../no-raw-fetch", "rules/no-raw-fetch", ".rule", "", "a b"])
@pytest.mark.usefixtures("runs")
def test_an_id_that_is_not_a_file_name_exits_2(
    js_repo: Repo, run_cli: RunCli, action: str, rule_id: str
) -> None:
    write_rule(js_repo)
    js_repo.write("no-raw-fetch.yml", RULE)

    result = run_cli("rule", action, rule_id, cwd=js_repo.root)

    assert result.code == 2
    assert result.out == ""
    assert (js_repo.root / "no-raw-fetch.yml").exists()
    assert (js_repo.root / RULE_FILE).exists()


@pytest.mark.usefixtures("runs")
def test_the_folders_come_from_sgconfig(js_repo: Repo, run_cli: RunCli, runs: Path) -> None:
    js_repo.write(
        "sgconfig.yml",
        "ruleDirs:\n  - lint/shared/\n  - ./lint/rules\n"
        "testConfigs:\n  - testDir: lint/cases\n  - testDir: lint/tests/\n    snapshotDir: snaps\n",
    )
    js_repo.write("lint/rules/no-raw-fetch.yml", RULE)
    js_repo.write("lint/tests/no-raw-fetch-test.yml", TEST)
    js_repo.write("lint/tests/snaps/no-raw-fetch-snapshot.yml", "id: no-raw-fetch\n")
    js_repo.write("lint/tests/__snapshots__/no-raw-fetch-snapshot.yml", "id: no-raw-fetch\n")

    verified = run_cli("rule", "verify", "no-raw-fetch", cwd=js_repo.root)

    assert verified.code == 0
    assert verified.out.splitlines()[0] == PASS.replace("rules/", "lint/rules/")
    assert [arguments[:4] for _, arguments in recorded(runs)] == [
        ["test", "--skip-snapshot-tests", "--test-dir", "lint/tests"],
        ["scan", "--rule", "lint/rules/no-raw-fetch.yml", "--json"],
    ]

    retired = run_cli("rule", "retire", "no-raw-fetch", cwd=js_repo.root)

    assert retired.out.splitlines() == [
        "removed lint/rules/no-raw-fetch.yml",
        "removed lint/tests/no-raw-fetch-test.yml",
        "removed lint/tests/snaps/no-raw-fetch-snapshot.yml",
    ]
    assert (js_repo.root / "lint/tests/__snapshots__/no-raw-fetch-snapshot.yml").exists()


@pytest.mark.usefixtures("runs")
def test_the_rule_folders_are_the_rule_utility_and_test_folders_of_sgconfig(
    js_repo: Repo,
) -> None:
    js_repo.write(
        "sgconfig.yml",
        "ruleDirs:\n  - lint/rules\n  - ./more/rules/\nutilDirs:\n  - lint/utils\n"
        "testConfigs:\n  - testDir: lint/tests\n  - testDir: lint/rules\n",
    )

    assert rules.folders(js_repo.root) == ("lint/rules", "more/rules", "lint/utils", "lint/tests")


def test_without_sgconfig_the_rule_folder_is_rules(js_repo: Repo) -> None:
    without = rules.folders(js_repo.root)
    js_repo.write("sgconfig.yml", "testConfigs:\n  - testDir: checks\n")

    assert without == ("rules",)
    assert rules.folders(js_repo.root) == ("rules", "checks")


def test_a_rule_folder_outside_the_repository_or_at_its_root_is_left_out(js_repo: Repo) -> None:
    js_repo.write(
        "sgconfig.yml",
        "ruleDirs:\n  - .\n  - ..\n  - ../shared\n  - /etc/rules\n  - .rules\n  - a/../..\n",
    )

    assert rules.folders(js_repo.root) == (".rules",)


def test_the_rule_folders_of_an_sgconfig_that_is_not_yaml_are_a_usage_error(
    js_repo: Repo,
) -> None:
    js_repo.write("sgconfig.yml", "ruleDirs: [\n")

    with pytest.raises(UsageError, match="sgconfig.yml cannot be read as YAML"):
        rules.folders(js_repo.root)


def test_a_missing_rule_is_looked_for_in_the_first_folders_of_sgconfig(
    js_repo: Repo, run_cli: RunCli
) -> None:
    js_repo.write(
        "sgconfig.yml",
        "ruleDirs: [lint/shared, lint/rules]\ntestConfigs: [{testDir: lint/cases}]\n",
    )

    result = run_cli("rule", "verify", "no-raw-fetch", cwd=js_repo.root)

    assert problems(result.out) == [
        "lint/shared/no-raw-fetch.yml does not exist",
        "lint/cases/no-raw-fetch-test.yml does not exist",
    ]


@pytest.mark.parametrize(
    "config", ["ruleDirs: rules\n", "- rules\n", "testConfigs: [rules, {}]\n", ""]
)
@pytest.mark.usefixtures("runs")
def test_an_sgconfig_without_folders_means_rules_and_its_tests_folder(
    js_repo: Repo, run_cli: RunCli, config: str
) -> None:
    js_repo.write("sgconfig.yml", config)
    write_rule(js_repo)

    result = run_cli("rule", "verify", "no-raw-fetch", cwd=js_repo.root)

    assert (result.code, result.out.splitlines()[0]) == (0, PASS)


@pytest.mark.usefixtures("runs")
def test_a_test_folder_outside_the_rule_folders_needs_no_ignore_file(
    js_repo: Repo, run_cli: RunCli
) -> None:
    js_repo.write("sgconfig.yml", "ruleDirs: [rules]\ntestConfigs: [{testDir: rule-tests}]\n")
    js_repo.write(RULE_FILE, RULE)
    js_repo.write("rule-tests/no-raw-fetch-test.yml", TEST)

    result = run_cli("rule", "verify", "no-raw-fetch", cwd=js_repo.root)

    assert (result.code, result.out.splitlines()[0]) == (0, PASS)


@pytest.mark.usefixtures("runs")
def test_a_test_folder_deeper_inside_a_rule_folder_is_named_by_path_or_by_folder_name(
    js_repo: Repo, run_cli: RunCli
) -> None:
    js_repo.write("sgconfig.yml", "ruleDirs: [lint]\ntestConfigs: [{testDir: lint/checks/cases}]\n")
    js_repo.write("lint/no-raw-fetch.yml", RULE)
    js_repo.write("lint/checks/cases/no-raw-fetch-test.yml", TEST)
    codes: dict[str, int] = {}

    for line in ("lint/checks/cases", "check", "checks/cases", "/checks/", "cases/", "checks"):
        js_repo.write("lint/.ignore", f"{line}\n")
        result = run_cli("rule", "verify", "no-raw-fetch", cwd=js_repo.root)
        codes[line] = result.code
        assert (
            problems(result.out)
            == [
                "lint/.ignore must hold the line checks/cases/ so that ast-grep does not read the "
                "test files in lint/checks/cases as rules"
            ][: result.code]
        )

    assert codes == {
        "lint/checks/cases": 1,
        "check": 1,
        "checks/cases": 0,
        "/checks/": 0,
        "cases/": 0,
        "checks": 0,
    }


@pytest.mark.parametrize("action", ["verify", "retire"])
@pytest.mark.usefixtures("runs")
def test_an_sgconfig_that_is_not_yaml_exits_2(js_repo: Repo, run_cli: RunCli, action: str) -> None:
    js_repo.write("sgconfig.yml", "ruleDirs: [rules\n")
    write_rule(js_repo)

    result = run_cli("rule", action, "no-raw-fetch", cwd=js_repo.root)

    assert result.code == 2
    assert "gauntlet-next: sgconfig.yml cannot be read as YAML: while parsing" in result.err
    assert result.next_lines == [
        "next: correct sgconfig.yml in the repository root, then run the same command again"
    ]
    assert (js_repo.root / RULE_FILE).exists()


@pytest.mark.usefixtures("bin_dir")
def test_retire_deletes_the_rule_its_test_and_its_snapshot_and_asks_for_a_commit(
    js_repo: Repo, run_cli: RunCli
) -> None:
    write_rule(js_repo)
    snapshot = "rules/__tests__/__snapshots__/no-raw-fetch-snapshot.yml"
    kept = ["rules/no-console.yml", "rules/__tests__/no-console-test.yml", "rules/.ignore"]
    js_repo.write(snapshot, "id: no-raw-fetch\n")
    js_repo.write(kept[0], RULE.replace("no-raw-fetch", "no-console"))
    js_repo.write(kept[1], TEST.replace("no-raw-fetch", "no-console"))

    result = run_cli("rule", "retire", "no-raw-fetch", cwd=js_repo.root / "src")

    assert result.code == 0
    assert result.out.splitlines() == [
        "removed rules/no-raw-fetch.yml",
        "removed rules/__tests__/no-raw-fetch-test.yml",
        f"removed {snapshot}",
    ]
    assert result.next_lines == [
        "next: commit the removal of rules/no-raw-fetch.yml and "
        f"rules/__tests__/no-raw-fetch-test.yml and {snapshot}, the rule change must be committed"
    ]
    assert not any((js_repo.root / name).exists() for name in (RULE_FILE, TEST_FILE, snapshot))
    assert all((js_repo.root / name).exists() for name in kept)


def test_retire_of_a_rule_without_a_test_file_deletes_the_rule(
    js_repo: Repo, run_cli: RunCli
) -> None:
    write_rule(js_repo, test=None)

    result = run_cli("rule", "retire", "no-raw-fetch", cwd=js_repo.root)

    assert (result.code, result.out) == (0, "removed rules/no-raw-fetch.yml\n")
    assert result.next_lines == [
        "next: commit the removal of rules/no-raw-fetch.yml, the rule change must be committed"
    ]
    assert not (js_repo.root / RULE_FILE).exists()


def test_retire_of_a_rule_that_does_not_exist_exits_2_and_deletes_nothing(
    js_repo: Repo, run_cli: RunCli
) -> None:
    write_rule(js_repo, rule=None)

    result = run_cli("rule", "retire", "no-raw-fetch", cwd=js_repo.root)

    assert result.code == 2
    assert result.out == ""
    assert result.err.splitlines() == [
        "gauntlet-next: there is no rule 'no-raw-fetch': rules/no-raw-fetch.yml does not exist",
        "next: pass the id of a rule in rules: its file name without .yml",
    ]
    assert (js_repo.root / TEST_FILE).exists()


def test_retire_says_which_file_it_could_not_delete(
    js_repo: Repo, run_cli: RunCli, monkeypatch: pytest.MonkeyPatch
) -> None:
    write_rule(js_repo)

    def fail(_self: Path, missing_ok: bool = False) -> None:
        raise PermissionError("read-only folder")

    monkeypatch.setattr(Path, "unlink", fail)

    result = run_cli("rule", "retire", "no-raw-fetch", cwd=js_repo.root)

    assert result.code == 2
    assert "gauntlet-next: rules/no-raw-fetch.yml could not be removed: " in result.err
    assert (js_repo.root / RULE_FILE).exists()


def test_an_ast_grep_that_cannot_start_exits_2(
    js_repo: Repo, run_cli: RunCli, bin_dir: Path
) -> None:
    (bin_dir / "ast-grep").write_text("#!/no/such/interpreter\n", encoding="utf-8")
    (bin_dir / "ast-grep").chmod(0o755)
    write_rule(js_repo)

    result = run_cli("rule", "verify", "no-raw-fetch", cwd=js_repo.root)

    assert result.code == 2
    assert f"gauntlet-next: ast-grep could not start in {js_repo.root}: " in result.err
    assert result.out == ""


def test_the_rule_command_needs_an_action_and_an_id(js_repo: Repo, run_cli: RunCli) -> None:
    assert run_cli("rule", cwd=js_repo.root).code == 2
    assert run_cli("rule", "verify", cwd=js_repo.root).code == 2
    assert run_cli("rule", "retire", cwd=js_repo.root).code == 2
    assert run_cli("rule", "rename", "no-raw-fetch", cwd=js_repo.root).code == 2
    assert run_cli("rule", "--help", cwd=js_repo.root).code == 0


def test_a_rule_command_outside_a_git_checkout_exits_2(tmp_path: Path, run_cli: RunCli) -> None:
    result = run_cli("rule", "verify", "no-raw-fetch", cwd=tmp_path)

    assert result.code == 2
    assert "is not inside a git checkout" in result.err


@pytest.mark.parametrize("action", ["verify", "retire"])
@pytest.mark.usefixtures("runs")
def test_sgconfig_rule_dirs_outside_the_repository_are_refused(
    js_repo: Repo, run_cli: RunCli, action: str
) -> None:
    outside = js_repo.root.parent / "outside-rules"
    outside.mkdir(exist_ok=True)
    victim = outside / "no-raw-fetch.yml"
    victim.write_text(RULE, encoding="utf-8")
    js_repo.write("sgconfig.yml", "ruleDirs:\n  - ../outside-rules\n")

    result = run_cli("rule", action, "no-raw-fetch", cwd=js_repo.root)

    assert result.code == 2
    assert "lies outside the repository root" in result.err
    assert victim.exists()


def test_rule_verify_scrubs_inherited_git_env_vars(
    js_repo: Repo, run_cli: RunCli, bin_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen = js_repo.root.parent / "git-env.txt"
    add_script(
        bin_dir,
        "ast-grep",
        f'printf "%s:%s" "$GIT_DIR" "$GIT_INDEX_FILE" > {shlex.quote(str(seen))}\n'
        'if [ "$1" = scan ]; then echo "[]"; fi\nexit 0',
    )
    write_rule(js_repo)
    monkeypatch.setenv("GIT_DIR", "/tmp/bogus-git-dir")
    monkeypatch.setenv("GIT_INDEX_FILE", "/tmp/bogus-index")

    result = run_cli("rule", "verify", "no-raw-fetch", cwd=js_repo.root)

    assert result.code == 0
    assert seen.read_text(encoding="utf-8") == ":"


def test_real_ast_grep_verifies_a_rule_and_counts_its_hits(js_repo: Repo, run_cli: RunCli) -> None:
    js_repo.write("sgconfig.yml", CONFIG)
    write_rule(js_repo)
    js_repo.write("src/api.ts", 'fetch("/a");\nrequest("/b");\nfetch("/c");\n')
    js_repo.write("src/http.ts", "export const request = (url: string) => fetch(url);\n")
    js_repo.write("node_modules/left-pad/index.ts", 'fetch("/pad");\n')

    result = run_cli("rule", "verify", "no-raw-fetch", cwd=js_repo.root)

    assert result.code == 0
    assert result.out.splitlines() == [
        PASS,
        "3 existing hits in 2 files, the gate fails only on a new one:",
        "     2 src/api.ts",
        "     1 src/http.ts",
    ]


def test_real_ast_grep_fails_a_rule_whose_cases_do_not_hold(js_repo: Repo, run_cli: RunCli) -> None:
    js_repo.write("sgconfig.yml", CONFIG)
    write_rule(js_repo, test=TEST.replace('fetch("/cart")', 'post("/cart")'))

    result = run_cli("rule", "verify", "no-raw-fetch", cwd=js_repo.root)

    assert result.code == 1
    assert result.out.splitlines()[0].startswith(
        "FAIL no-raw-fetch: ast-grep test fails for the rule (exit code "
    )
    assert 'post("/cart")' in result.out


def test_real_ast_grep_fails_a_rule_it_cannot_read(js_repo: Repo, run_cli: RunCli) -> None:
    js_repo.write("sgconfig.yml", CONFIG)
    write_rule(js_repo, without(RULE, "language:"))

    result = run_cli("rule", "verify", "no-raw-fetch", cwd=js_repo.root)

    assert result.code == 1
    assert result.out.startswith("FAIL no-raw-fetch: ast-grep test fails for the rule (exit code ")


def test_real_ast_grep_reads_the_test_files_as_rules_without_the_ignore_file(
    js_repo: Repo, run_cli: RunCli
) -> None:
    js_repo.write("sgconfig.yml", CONFIG)
    write_rule(js_repo, ignore=None)

    flagged = run_cli("rule", "verify", "no-raw-fetch", cwd=js_repo.root)
    js_repo.write("rules/.ignore", "\n")
    js_repo.write(".gauntlet.json", json.dumps({"linters": {"ast-grep": True}}))
    js_repo.story_branch()
    js_repo.write("src/api.ts", 'fetch("/a");\n')
    broken = run_cli("gate", "--only", "rules", cwd=js_repo.root)
    js_repo.write("rules/.ignore", "__tests__/\n")
    sound = run_cli("gate", "--only", "rules", cwd=js_repo.root)

    assert problems(flagged.out) == [NO_IGNORE]
    assert broken.out.startswith("FAIL rules: ast-grep printed no JSON diagnostics on HEAD (exit ")
    assert "no-raw-fetch-test.yml" in broken.out
    assert sound.out.splitlines()[0] == (
        "FAIL rules: 1 files, 0 existing hits kept, 1 new: "
        "src/api.ts: 1 hit of no-raw-fetch (ast-grep), 0 on the base commit"
    )
