import json
import shlex
import sys
import time
from collections.abc import Mapping
from pathlib import Path

import pytest

from gauntlet import linters, scan, scan_lint, secret_scan
from gauntlet.scan import Scan
from gauntlet.scan_git import Conventions
from gauntlet.scan_lint import OXLINT_RULES, RUFF_RULES, LintTool, Probe
from tests.conftest import Repo, RunCli, add_script


def _files(root: Path, files: Mapping[str, str]) -> list[str]:
    """Write `files` under `root` and return their paths, as git would list them."""
    for name, text in files.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    return list(files)


@pytest.mark.parametrize(
    ("tool", "name", "own"),
    [
        ("eslint", "eslint.config.mjs", True),
        ("eslint", "web/.eslintrc.json", True),
        ("oxlint", ".oxlintrc.json", True),
        ("ruff", "sub/ruff.toml", True),
        ("ruff", "pyproject.toml", True),
        ("eslint", "ruff.toml", False),
        ("ruff", "ruff.toml.bak", False),
        ("ast-grep", "sgconfig.yml", False),
    ],
)
def test_is_own_config_matches_the_file_name_in_any_folder(tool: str, name: str, own: bool) -> None:
    assert linters.is_own_config(tool, name) is own


def test_lint_tools_note_the_configuration_files_in_the_order_of_the_tools(
    tmp_path: Path,
) -> None:
    paths = _files(
        tmp_path,
        {
            "sgconfig.yml": "ruleDirs: [rules]\n",
            "ruff.toml": "line-length = 100\n",
            "web/.eslintrc.json": "{}\n",
            "eslint.config.js": "export default [];\n",
            ".oxlintrc.json": "{}\n",
            "README.md": "# Shop\n",
        },
    )

    assert scan_lint.lint_tools(tmp_path, paths) == (
        LintTool("eslint", ("eslint.config.js", "web/.eslintrc.json")),
        LintTool("oxlint", (".oxlintrc.json",)),
        LintTool("ruff", ("ruff.toml",)),
        LintTool("ast-grep", ("sgconfig.yml",)),
    )


@pytest.mark.parametrize(
    ("text", "tools"),
    [
        ('[project]\nname = "shop"\n\n[tool.ruff]\nline-length = 100\n', ("ruff",)),
        ('[project]\nname = "shop"\n\n[tool.ruff.lint]\nselect = ["F"]\n', ("ruff",)),
        ('[project]\nname = "shop"\n\n[tool.mypy]\nstrict = true\n', ()),
        ("[tool.ruff\n", ()),
    ],
)
def test_lint_tools_count_a_pyproject_for_ruff_only_with_a_ruff_table(
    tmp_path: Path, text: str, tools: tuple[str, ...]
) -> None:
    paths = _files(tmp_path, {"pyproject.toml": text})

    found = scan_lint.lint_tools(tmp_path, paths)

    assert tuple(tool.name for tool in found) == tools


def test_lint_tools_note_the_manifests_that_declare_a_tool(tmp_path: Path) -> None:
    paths = _files(
        tmp_path,
        {
            "package.json": (
                '{"devDependencies": {"eslint": "^9", "@ast-grep/cli": "^0.30", "ruff": "^1"}}'
            ),
            "web/package.json": '{"dependencies": {"oxlint": "^1"}}',
            "pyproject.toml": (
                '[project]\nname = "shop"\n\n[dependency-groups]\ndev = ["Ast_Grep.CLI>=0.30"]\n'
            ),
            "requirements-dev.txt": "ruff==0.8.0\n",
            "notes.txt": "eslint\n",
        },
    )

    assert scan_lint.lint_tools(tmp_path, paths) == (
        LintTool("eslint", ("package.json",)),
        LintTool("oxlint", ("web/package.json",)),
        LintTool("ruff", ("requirements-dev.txt",)),
        LintTool("ast-grep", ("package.json", "pyproject.toml")),
    )


def test_lint_tools_note_a_file_that_configures_and_declares_a_tool_once(tmp_path: Path) -> None:
    text = '[project]\nname = "shop"\ndependencies = ["ruff"]\n\n[tool.ruff]\nfix = false\n'
    paths = _files(tmp_path, {"pyproject.toml": text})

    assert scan_lint.lint_tools(tmp_path, paths) == (LintTool("ruff", ("pyproject.toml",)),)


def test_lint_tools_skip_a_manifest_that_does_not_parse_or_is_missing(tmp_path: Path) -> None:
    paths = _files(tmp_path, {"package.json": '{"devDependencies": {"eslint": '})

    found = scan_lint.lint_tools(tmp_path, [*paths, "web/package.json", "web/pyproject.toml"])

    assert found == ()


def _oxlint_output(*codes: str) -> str:
    """What oxlint prints for one hit of each of `codes`."""
    diagnostics = [{"code": code, "filename": "a.js", "message": "hit"} for code in codes]
    return json.dumps({"diagnostics": diagnostics})


def _counts(
    rules: tuple[str, ...], hits: Mapping[str, int] | None = None
) -> tuple[tuple[str, int], ...]:
    return tuple((rule, (hits or {}).get(rule, 0)) for rule in rules)


def test_probes_count_the_hits_of_each_rule_in_the_order_of_the_rules(
    tmp_path: Path, bin_dir: Path
) -> None:
    ruff = [{"code": code, "filename": "a.py"} for code in ("T201", "F401", "T201", "F4011")]
    add_script(bin_dir, "ruff", f"echo '{json.dumps(ruff)}'")
    oxlint = _oxlint_output(
        "eslint(no-debugger)",
        "typescript-eslint(no-explicit-any)",
        "eslint(no-debugger-x)",
        "eslint(no-debugger)x",
        "no-explicit-any",
        "no-console",
    )
    add_script(bin_dir, "oxlint", f"echo '{oxlint}'")

    assert scan_lint.probes(tmp_path, 5) == (
        Probe("ruff", _counts(RUFF_RULES, {"F401": 1, "T201": 2}), ""),
        Probe(
            "oxlint",
            _counts(
                OXLINT_RULES,
                {"no-debugger": 1, "no-console": 1, "typescript/no-explicit-any": 1},
            ),
            "",
        ),
    )


def test_probes_run_the_tools_in_the_checkout_with_the_probed_rules(
    tmp_path: Path, bin_dir: Path
) -> None:
    log = tmp_path / "arguments.log"
    add_script(bin_dir, "ruff", f"pwd > {log}.ruff\nprintf '%s\\n' \"$@\" >> {log}.ruff\necho '[]'")
    add_script(
        bin_dir,
        "oxlint",
        f"pwd > {log}.oxlint\nprintf '%s\\n' \"$@\" >> {log}.oxlint\necho '{_oxlint_output()}'",
    )
    root = tmp_path / "checkout"
    root.mkdir()

    scan_lint.probes(root, 5)

    ruff = Path(f"{log}.ruff").read_text(encoding="utf-8").splitlines()
    oxlint = Path(f"{log}.oxlint").read_text(encoding="utf-8").splitlines()
    assert ruff == [
        str(root),
        "check",
        "--no-cache",
        "--no-fix",
        "--exit-zero",
        "--output-format",
        "json",
        "--select",
        ",".join(RUFF_RULES),
        ".",
    ]
    assert oxlint == [
        str(root),
        "--format",
        "json",
        "-A",
        "all",
        *(word for rule in OXLINT_RULES for word in ("-W", rule)),
        ".",
    ]


def test_probes_take_the_tool_of_the_checkout_before_the_one_on_path(
    tmp_path: Path, bin_dir: Path
) -> None:
    add_script(bin_dir, "ruff", "exit 9")
    (tmp_path / ".venv" / "bin").mkdir(parents=True)
    add_script(tmp_path / ".venv" / "bin", "ruff", "echo '[]'")

    ruff, _ = scan_lint.probes(tmp_path, 5)

    assert ruff == Probe("ruff", _counts(RUFF_RULES), "")


def test_probes_find_a_tool_on_a_relative_path_from_the_folder_they_start_in(
    tmp_path: Path, bin_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    folder = tmp_path / "packages" / "ui"
    (folder / "node_modules" / ".bin").mkdir(parents=True)
    add_script(folder / "node_modules" / ".bin", "oxlint", f"echo '{_oxlint_output()}'")
    monkeypatch.chdir(folder)
    monkeypatch.setenv("PATH", f"./node_modules/.bin:{bin_dir}")

    _, oxlint = scan_lint.probes(tmp_path, 5)

    assert oxlint == Probe("oxlint", _counts(OXLINT_RULES), "")


def test_a_probe_that_runs_too_long_is_stopped_and_unavailable(
    tmp_path: Path, bin_dir: Path
) -> None:
    add_script(
        bin_dir, "ruff", f"exec {shlex.quote(sys.executable)} -c 'import time; time.sleep(30)'"
    )

    ruff, _ = scan_lint.probes(tmp_path, 1)

    assert ruff == Probe("ruff", None, "ruff timed out after 1 second")


@pytest.mark.parametrize(
    ("body", "reason"),
    [
        ("exit 3", "ruff printed no JSON (exit code 3)"),
        ("echo first\necho '  last  '\necho\nexit 1", "ruff printed no JSON (exit code 1): last"),
        ("echo '{\"diagnostics\": []}'", 'ruff printed no JSON (exit code 0): {"diagnostics": []}'),
    ],
)
def test_a_probe_without_json_of_its_tool_is_unavailable_with_the_last_line(
    tmp_path: Path, bin_dir: Path, body: str, reason: str
) -> None:
    add_script(bin_dir, "ruff", body)

    ruff, oxlint = scan_lint.probes(tmp_path, 5)

    assert ruff == Probe("ruff", None, reason)
    assert oxlint == Probe(
        "oxlint", None, "oxlint is not installed in node_modules/.bin or on PATH"
    )


def _prints(bin_dir: Path, program: str, code: int = 1) -> None:
    """Install a stand-in ruff on PATH that runs the Python `program` and exits with `code`."""
    run = f"{shlex.quote(sys.executable)} -c {shlex.quote(program)}"
    add_script(bin_dir, "ruff", f"{run}\nexit {code}")


@pytest.mark.parametrize(
    ("line", "kept"),
    [
        ("'b' * 5000 + ' ' + 'a' * 200", "\u2026" + "a" * 200),
        ("'a' * 200", "a" * 200),
        ("'a' * 201", "\u2026"),
        ("' '.join(['ww'] * 100)", "\u2026" + " ".join(["ww"] * 67)),
        ("'x' * 10000 + ' ghp_' + 'a1' * 18 + ' ' + 'y' * 157", "\u2026[redacted] " + "y" * 157),
        (
            "'x' * 10000 + ' TOKEN=supersecretvalue12345 ' + 'y' * 175",
            "\u2026TOKEN=[redacted] " + "y" * 175,
        ),
        ("'x' * 999 + ' ghp_' + 'a1' * 18", "\u2026[redacted]"),
        ("'ab TOKEN=' + 's' * 991", "ab TOKEN=[redacted]"),
    ],
)
def test_a_probe_without_json_keeps_the_redacted_end_of_a_long_last_line_from_a_word(
    tmp_path: Path, bin_dir: Path, line: str, kept: str
) -> None:
    _prints(bin_dir, f"print({line})")

    ruff, _ = scan_lint.probes(tmp_path, 5)

    assert ruff == Probe("ruff", None, f"ruff printed no JSON (exit code 1): {kept}")


def test_a_probe_redacts_only_the_end_of_a_long_last_line(
    tmp_path: Path, bin_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    redacted: list[int] = []
    redact = secret_scan.redact

    def spy(text: str) -> str:
        redacted.append(len(text))
        return redact(text)

    monkeypatch.setattr(secret_scan, "redact", spy)
    _prints(bin_dir, "print('x' * 100000)")

    ruff, _ = scan_lint.probes(tmp_path, 5)

    assert ruff == Probe("ruff", None, "ruff printed no JSON (exit code 1): \u2026")
    assert max(redacted) == 1000


@pytest.mark.parametrize(
    "program",
    [
        "import time\nfor _ in range(1024): print('a' * 65536)\ntime.sleep(60)",
        "print('a' * 9 * 2**20)",
    ],
)
def test_a_probe_that_prints_more_than_8_mb_is_stopped_and_unavailable(
    tmp_path: Path, bin_dir: Path, program: str
) -> None:
    _prints(bin_dir, program, 0)
    started = time.monotonic()

    ruff, _ = scan_lint.probes(tmp_path, 10)

    assert ruff == Probe("ruff", None, "ruff printed more than 8 MB")
    assert time.monotonic() - started < 5


def test_a_probe_that_prints_exactly_8_mb_runs_to_its_end(tmp_path: Path, bin_dir: Path) -> None:
    _prints(
        bin_dir,
        "import sys, time\nsys.stdout.write('a' * 8 * 2**20)\nsys.stdout.flush()\ntime.sleep(1)",
    )

    ruff, _ = scan_lint.probes(tmp_path, 10)

    assert ruff == Probe("ruff", None, "ruff printed no JSON (exit code 1): \u2026")


def test_a_probe_that_prints_json_nested_too_deep_is_unavailable(
    tmp_path: Path, bin_dir: Path
) -> None:
    _prints(bin_dir, "print('[1,\\n' * 10000, end='')")

    ruff, _ = scan_lint.probes(tmp_path, 5)

    assert ruff == Probe("ruff", None, "ruff printed no JSON (exit code 1): [1,")


def _found(tools: tuple[LintTool, ...], probes: tuple[Probe, ...]) -> Scan:
    """A scan that found only these lint tools and probes."""
    return Scan((), (), (), (), (), (), Conventions((), 0, "HEAD", ()), (), tools, probes)


_TOOLS = (
    LintTool("eslint", ("eslint.config.js",)),
    LintTool("ruff", ("pyproject.toml", "ruff.toml")),
)
_PROBES = (
    Probe("ruff", (("F401", 2), ("F841", 0)), ""),
    Probe("oxlint", None, "oxlint timed out after 2 seconds"),
)


def test_lines_print_the_lint_tools_and_a_line_per_probe() -> None:
    assert scan.lines(_found(_TOOLS, _PROBES))[-3:] == [
        "lint tools: eslint (eslint.config.js), ruff (pyproject.toml, ruff.toml)",
        "probe ruff: F401 2, F841 0",
        "probe oxlint: unavailable (oxlint timed out after 2 seconds)",
    ]


def test_lines_escape_a_character_that_would_break_a_lint_line() -> None:
    found = _found(
        (LintTool("ruff", ("a\nb/ruff.toml",)),),
        (Probe("ruff", None, "ruff printed no JSON (exit code 1): a\x1bb"),),
    )

    assert scan.lines(found)[-2:] == [
        "lint tools: ruff (a\\nb/ruff.toml)",
        "probe ruff: unavailable (ruff printed no JSON (exit code 1): a\\x1bb)",
    ]


def test_as_json_holds_the_lint_tools_and_the_probes() -> None:
    found = scan.as_json(_found(_TOOLS, _PROBES))

    assert (found["lintTools"], found["probes"]) == (
        [
            {"name": "eslint", "evidence": ["eslint.config.js"]},
            {"name": "ruff", "evidence": ["pyproject.toml", "ruff.toml"]},
        ],
        [
            {"tool": "ruff", "status": "ok", "hits": {"F401": 2, "F841": 0}},
            {
                "tool": "oxlint",
                "status": "unavailable",
                "reason": "oxlint timed out after 2 seconds",
            },
        ],
    )


@pytest.mark.parametrize(
    ("options", "seconds"),
    [((), 60), (("--probe-timeout", "7"), 7), (("--probe-timeout", "86400"), 86400)],
)
def test_init_scan_stops_each_probe_after_60_seconds_or_the_given_ones(
    python_repo: Repo,
    run_cli: RunCli,
    monkeypatch: pytest.MonkeyPatch,
    options: tuple[str, ...],
    seconds: int,
) -> None:
    timeouts: list[int] = []

    def probes(root: Path, timeout: int) -> tuple[Probe, ...]:
        timeouts.append(timeout)
        return ()

    monkeypatch.setattr(scan_lint, "probes", probes)

    result = run_cli("init-scan", *options, cwd=python_repo.root)

    assert result.code == 0
    assert timeouts == [seconds]
