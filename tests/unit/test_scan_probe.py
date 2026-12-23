import json
import os
import shlex
import subprocess
from pathlib import Path
from typing import Any

import pytest

from gauntlet.setup import scan_files, scan_probe
from gauntlet.setup.scan_probe import OXLINT_RULES, RUFF_RULES
from tests import tools
from tests.conftest import Repo, RunCli, add_program, add_script

FAKE = tools.tool("fake_lint_probe.py")
NO_RUFF = "ruff is not installed (install it with uv tool install ruff, or pip install ruff)"
NO_OXLINT = "oxlint is not installed (install it with npm install --save-dev oxlint)"
NO_PYTHON = {
    "status": "skipped",
    "reason": "no tracked file ends in .py",
    "recommended": list(RUFF_RULES),
}
NO_JAVASCRIPT = {
    "status": "skipped",
    "reason": "no tracked file ends in .js, .jsx, .ts, .tsx, .mjs, .cjs, .mts, .cts",
    "recommended": list(OXLINT_RULES),
}
DEFECTS_PY = (
    'def add(item, items=[]):\n    return item is "a"\n\n\ndef more(seen=[]):\n    return seen\n'
)
DEFECTS_TS = "export function f(a: number) {\n  debugger;\n  return a === NaN;\n}\n"


@pytest.fixture(autouse=True)
def only_git_on_path(bin_dir: Path) -> Path:
    """No lint tool of this machine is found, so a test decides which ones the probe has."""
    return bin_dir


@pytest.fixture
def log(tmp_path_factory: pytest.TempPathFactory, monkeypatch: pytest.MonkeyPatch) -> Path:
    path = tmp_path_factory.mktemp("log") / "runs.jsonl"
    monkeypatch.setenv("FAKE_PROBE_LOG", str(path))
    return path


def runs(log: Path) -> list[dict[str, Any]]:
    return [json.loads(line) for line in tools.lines(log)]


def install(bin_dir: Path, *names: str) -> None:
    for name in names:
        add_program(bin_dir, name, f"{FAKE} {name}")


def publish(repo: Repo, files: dict[str, str]) -> None:
    for name, text in files.items():
        repo.write(name, text)
    repo.commit("Add files to probe")


def probes(run_cli: RunCli, repo: Repo, *options: str) -> dict[str, Any]:
    result = run_cli("init-scan", "--json", *options, cwd=repo.root)
    assert result.code == 0, result.err
    return json.loads(result.out)["probes"]


def counts(entry: dict[str, Any]) -> dict[str, tuple[int, int]]:
    """{rule: (hits, files)} of the rules that have a hit."""
    return {rule["rule"]: (rule["hits"], rule["files"]) for rule in entry["rules"] if rule["hits"]}


def test_each_recommended_rule_set_is_a_dozen_rules_named_once() -> None:
    assert len(RUFF_RULES) == len(set(RUFF_RULES)) == 12
    assert len(OXLINT_RULES) == len(set(OXLINT_RULES)) == 12
    assert all(rule.startswith("eslint/") for rule in OXLINT_RULES)


def test_ruff_counts_the_hits_of_each_recommended_rule_in_the_tracked_python_files(
    python_repo: Repo, run_cli: RunCli, bin_dir: Path
) -> None:
    install(bin_dir, "ruff")
    publish(
        python_repo,
        {"src/shop/orders.py": DEFECTS_PY, "src/shop/refunds.py": "def void(lines=[]): ...\n"},
    )

    found = probes(run_cli, python_repo)

    assert found["ruff"] == {
        "status": "ok",
        "program": str(bin_dir / "ruff"),
        "files": 5,
        "rules": [
            {"rule": rule, "hits": hits, "files": files}
            for rule, hits, files in [
                ("B006", 3, 2),
                ("B012", 0, 0),
                ("B015", 0, 0),
                ("B017", 0, 0),
                ("B018", 0, 0),
                ("B023", 0, 0),
                ("B904", 0, 0),
                ("E722", 0, 0),
                ("F601", 0, 0),
                ("F632", 1, 1),
                ("F821", 0, 0),
                ("RUF006", 0, 0),
            ]
        ],
        "notParsed": {"files": 0, "first": []},
        "recommended": list(RUFF_RULES),
    }
    assert found["oxlint"] == NO_JAVASCRIPT


def test_ruff_runs_with_exactly_the_recommended_rules_and_without_the_repository_settings(
    python_repo: Repo, run_cli: RunCli, bin_dir: Path, log: Path
) -> None:
    install(bin_dir, "ruff")
    publish(
        python_repo, {"ruff.toml": '[lint]\nignore = ["B006"]\n', "src/shop/orders.py": DEFECTS_PY}
    )

    found = probes(run_cli, python_repo)

    assert runs(log) == [
        {
            "cwd": str(python_repo.root),
            "arguments": [
                "ruff",
                "check",
                "--isolated",
                "--no-cache",
                "--no-fix",
                "--exit-zero",
                "--output-format",
                "json",
                "--select",
                "B006,B012,B015,B017,B018,B023,B904,E722,F601,F632,F821,RUF006",
                "--",
                "src/shop/__init__.py",
                "src/shop/cart.py",
                "src/shop/orders.py",
                "tests/test_cart.py",
            ],
        }
    ]
    assert counts(found["ruff"]) == {"B006": (2, 1), "F632": (1, 1)}


def test_oxlint_counts_the_hits_of_each_recommended_rule_in_the_tracked_script_files(
    js_repo: Repo, run_cli: RunCli, bin_dir: Path
) -> None:
    install(bin_dir, "oxlint")
    publish(
        js_repo,
        {
            "src/orders.ts": DEFECTS_TS,
            "src/App.tsx": "debugger;\ndebugger;\n",
            "scripts/build.mjs": "export const fine = 1;\n",
            "docs/example.md": "debugger;\n",
        },
    )

    found = probes(run_cli, js_repo)

    assert found["oxlint"]["status"] == "ok"
    assert found["oxlint"]["program"] == str(bin_dir / "oxlint")
    assert found["oxlint"]["files"] == 5
    assert [rule["rule"] for rule in found["oxlint"]["rules"]] == list(OXLINT_RULES)
    assert counts(found["oxlint"]) == {"eslint/no-debugger": (3, 2), "eslint/use-isnan": (1, 1)}
    assert found["oxlint"]["notParsed"] == {"files": 0, "first": []}
    assert found["oxlint"]["recommended"] == list(OXLINT_RULES)
    assert found["ruff"] == NO_PYTHON


def test_oxlint_runs_with_exactly_the_recommended_rules_and_a_configuration_of_the_probe(
    js_repo: Repo, run_cli: RunCli, bin_dir: Path, log: Path
) -> None:
    install(bin_dir, "oxlint")
    publish(js_repo, {".oxlintrc.json": '{"rules": {"eslint/no-debugger": "off"}}\n'})

    probes(run_cli, js_repo)

    (run,) = runs(log)
    arguments = run["arguments"]
    config = Path(arguments[2])
    switched_on = [word for rule in OXLINT_RULES for word in ("-W", rule)]
    assert run["cwd"] == str(js_repo.root)
    assert arguments[:2] == ["oxlint", "-c"]
    assert not config.is_relative_to(js_repo.root)
    assert not config.parent.exists()
    assert arguments[3:] == [
        "--disable-nested-config",
        "--no-ignore",
        "-A",
        "all",
        *switched_on,
        "-f",
        "json",
        "--",
        "src/cart.test.ts",
        "src/cart.ts",
    ]


def test_only_tracked_files_outside_the_dependency_folders_are_probed(
    js_repo: Repo, run_cli: RunCli, bin_dir: Path, log: Path
) -> None:
    install(bin_dir, "oxlint", "ruff")
    publish(
        js_repo, {"tools/seed.py": "x = 1\n", "vendor/node_modules/pad/index.js": "debugger;\n"}
    )
    js_repo.write("src/draft.ts", "debugger;\n")
    js_repo.write("tools/draft.py", "def f(a=[]): ...\n")
    js_repo.git("rm", "--cached", "--quiet", "src/cart.test.ts")
    (js_repo.root / "src" / "cart.ts").unlink()
    js_repo.write("src/cart.ts/index.ts", "debugger;\n")

    found = probes(run_cli, js_repo)

    files = {
        run["arguments"][0]: run["arguments"][run["arguments"].index("--") + 1 :]
        for run in runs(log)
    }
    assert files == {"ruff": ["tools/seed.py"]}
    assert found["oxlint"] == NO_JAVASCRIPT
    assert found["ruff"]["files"] == 1


def test_a_file_that_does_not_parse_is_counted_apart_from_the_rules(
    repo: Repo, run_cli: RunCli, bin_dir: Path
) -> None:
    install(bin_dir, "oxlint", "ruff")
    publish(
        repo,
        {
            "src/broken.ts": "SYNTAX (((\ndebugger;\n",
            "src/broken.py": "def SYNTAX(:\n",
            "src/fine.ts": "debugger;\n",
            "src/fine.py": "def f(a=[]): ...\n",
        },
    )

    found = probes(run_cli, repo)

    assert found["oxlint"]["status"] == found["ruff"]["status"] == "ok"
    assert found["oxlint"]["notParsed"] == {"files": 1, "first": ["src/broken.ts"]}
    assert found["ruff"]["notParsed"] == {"files": 1, "first": ["src/broken.py"]}
    assert counts(found["oxlint"]) == {"eslint/no-debugger": (1, 1)}
    assert counts(found["ruff"]) == {"B006": (1, 1)}


def test_a_file_that_is_not_utf_8_is_counted_as_not_parsed_and_the_other_files_are_probed(
    repo: Repo, run_cli: RunCli, bin_dir: Path
) -> None:
    install(bin_dir, "oxlint", "ruff")
    publish(repo, {"src/fine.ts": "debugger;\n", "src/fine.py": "def f(a=[]): ...\n"})
    (repo.root / "src/latin.ts").write_bytes(b"const caf\xe9 = 1;\ndebugger;\n")
    (repo.root / "src/latin: 1.py").write_bytes(b"caf\xe9 = []\n")
    (repo.root / "src/naive.py").write_bytes(b"# na\xefve\n")
    repo.commit("Add files in Latin-1")

    found = probes(run_cli, repo)

    assert found["oxlint"]["status"] == found["ruff"]["status"] == "ok"
    assert found["oxlint"]["notParsed"] == {"files": 1, "first": ["src/latin.ts"]}
    assert found["ruff"]["notParsed"] == {
        "files": 2,
        "first": ["src/latin: 1.py", "src/naive.py"],
    }
    assert counts(found["oxlint"]) == {"eslint/no-debugger": (1, 1)}
    assert counts(found["ruff"]) == {"B006": (1, 1)}


def test_a_diagnostic_of_oxlint_that_names_no_file_at_all_is_counted_under_its_message(
    js_repo: Repo, bin_dir: Path
) -> None:
    report: dict[str, object] = {
        "diagnostics": [{"message": "Out of memory", "severity": "error", "labels": []}],
        "number_of_files": 1,
        "number_of_rules": len(OXLINT_RULES),
    }
    add_script(bin_dir, "oxlint", f"echo '{json.dumps(report)}'\nexit 1")

    found = scan_probe.probe(scan_files.checkout(js_repo.root))["oxlint"]

    assert (found["status"], found["notParsed"]) == (
        "ok",
        {"files": 1, "first": ["Out of memory"]},
    )


def test_oxlint_diagnostics_that_are_no_tables_make_the_probe_unavailable(
    js_repo: Repo, bin_dir: Path
) -> None:
    report = {"diagnostics": ["out of memory"], "number_of_rules": len(OXLINT_RULES)}
    add_script(bin_dir, "oxlint", f"echo '{json.dumps(report)}'")

    found = scan_probe.probe(scan_files.checkout(js_repo.root))["oxlint"]

    assert found["status"] == "unavailable"
    assert found["reason"] == "oxlint printed no JSON diagnostics (exit code 0)"


def test_at_most_ten_files_that_do_not_parse_are_named(
    python_repo: Repo, run_cli: RunCli, bin_dir: Path
) -> None:
    install(bin_dir, "ruff")
    publish(python_repo, {f"src/broken{number:02}.py": "SYNTAX\n" for number in range(12)})

    found = probes(run_cli, python_repo)["ruff"]["notParsed"]

    assert found == {"files": 12, "first": [f"src/broken{number:02}.py" for number in range(10)]}


def test_a_tool_that_is_not_installed_is_unavailable_and_never_a_list_without_hits(
    repo: Repo, run_cli: RunCli
) -> None:
    publish(repo, {"src/orders.ts": DEFECTS_TS, "src/orders.py": DEFECTS_PY})

    result = run_cli("init-scan", "--json", cwd=repo.root)

    found = json.loads(result.out)["probes"]
    assert result.code == 0
    assert found == {
        "oxlint": {"status": "unavailable", "reason": NO_OXLINT, "recommended": list(OXLINT_RULES)},
        "ruff": {"status": "unavailable", "reason": NO_RUFF, "recommended": list(RUFF_RULES)},
    }
    assert result.next_lines[0].startswith(
        "next: use these facts in the gauntlet-setup skill, and prove each script candidate "
        "before it goes into .gauntlet.json; "
    )
    assert result.next_lines[0].endswith(
        "; oxlint and ruff gave no hit counts (probes.<tool>.reason says why): fix that and run "
        "init-scan again, or tell the user the counts are missing"
    )


def test_a_javascript_repository_skips_ruff_with_the_reason(js_repo: Repo, run_cli: RunCli) -> None:
    result = run_cli("init-scan", "--json", cwd=js_repo.root)

    assert json.loads(result.out)["probes"]["ruff"] == NO_PYTHON
    assert "; oxlint gave no hit counts" in result.next_lines[0]


def test_a_python_repository_skips_oxlint_with_the_reason(
    python_repo: Repo, run_cli: RunCli
) -> None:
    result = run_cli("init-scan", "--json", cwd=python_repo.root)

    assert json.loads(result.out)["probes"]["oxlint"] == NO_JAVASCRIPT
    assert "; ruff gave no hit counts" in result.next_lines[0]


def test_a_clean_repository_has_a_zero_for_every_rule(
    repo: Repo, run_cli: RunCli, bin_dir: Path
) -> None:
    install(bin_dir, "oxlint", "ruff")
    publish(repo, {"src/fine.ts": "export const fine = 1;\n", "src/fine.py": "FINE = 1\n"})

    result = run_cli("init-scan", "--json", cwd=repo.root)

    found = json.loads(result.out)["probes"]
    assert [found[tool]["status"] for tool in ("oxlint", "ruff")] == ["ok", "ok"]
    assert [rule["hits"] for tool in ("oxlint", "ruff") for rule in found[tool]["rules"]] == [
        0
    ] * 24
    assert "gave no hit counts" not in result.next_lines[0]


def test_ruff_is_found_in_the_virtual_environment_of_the_checkout(
    python_repo: Repo, run_cli: RunCli
) -> None:
    local = python_repo.root / ".venv" / "bin"
    local.mkdir()
    add_program(local, "ruff", f"{FAKE} ruff")
    publish(python_repo, {"src/shop/orders.py": DEFECTS_PY})

    found = probes(run_cli, python_repo)["ruff"]

    assert (found["status"], found["program"]) == ("ok", str(local / "ruff"))
    assert counts(found) == {"B006": (2, 1), "F632": (1, 1)}


def test_the_oxlint_of_the_checkout_is_used_before_the_one_on_path(
    js_repo: Repo, run_cli: RunCli, bin_dir: Path
) -> None:
    local = js_repo.root / "node_modules" / ".bin"
    local.mkdir()
    add_program(local, "oxlint", f"{FAKE} oxlint")
    add_script(bin_dir, "oxlint", "exit 9")

    found = probes(run_cli, js_repo)["oxlint"]

    assert (found["status"], found["program"]) == ("ok", str(local / "oxlint"))


def test_a_tool_that_crashes_is_unavailable_with_the_start_and_the_end_of_what_it_printed(
    js_repo: Repo, run_cli: RunCli, bin_dir: Path
) -> None:
    install(bin_dir, "oxlint")
    token = "ghp_" + "a1B2" * 9
    line = f'const CRASH = "token={token}"; // STAGE=live redis://:pw@cache\n'
    publish(js_repo, {"src/orders.ts": line})

    result = run_cli("init-scan", "--json", cwd=js_repo.root)

    found = json.loads(result.out)["probes"]["oxlint"]
    shown = found["output"].splitlines()
    assert result.code == 0
    assert found["status"] == "unavailable"
    assert found["reason"] == "oxlint printed no JSON diagnostics (exit code 1)"
    assert "rules" not in found
    assert len(shown) == 13
    assert shown[0] == "file:///usr/local/lib/node_modules/oxlint/dist/bindings.js:469"
    assert shown[3].startswith("Error: Cannot find native binding.")
    assert shown[6] == "..."
    assert shown[-2:] == [
        "Node.js v20.18.0",
        'const CRASH = "token=[redacted]"; // STAGE=[redacted] redis://:[redacted]@cache',
    ]
    assert token not in result.out
    assert "oxlint gave no hit counts" in result.next_lines[0]


def test_json_of_another_shape_makes_a_tool_unavailable(
    repo: Repo, run_cli: RunCli, bin_dir: Path
) -> None:
    install(bin_dir, "oxlint", "ruff")
    publish(repo, {"src/odd.ts": "// WRONG_SHAPE\n", "src/odd.py": "# WRONG_SHAPE\n"})

    found = probes(run_cli, repo)

    assert found["oxlint"]["status"] == found["ruff"]["status"] == "unavailable"
    assert found["oxlint"]["reason"] == "oxlint printed no JSON diagnostics (exit code 0)"
    assert found["ruff"]["reason"] == "ruff printed no JSON diagnostics (exit code 0)"
    assert found["ruff"]["output"] == '{"version": 1, "results": "none"}'


def test_a_ruff_that_lacks_a_recommended_rule_is_unavailable_with_what_it_said(
    python_repo: Repo, run_cli: RunCli, bin_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    install(bin_dir, "ruff")
    monkeypatch.setenv("FAKE_PROBE_LACKS", "RUF006")

    found = probes(run_cli, python_repo)["ruff"]

    assert found == {
        "status": "unavailable",
        "reason": "ruff printed no JSON diagnostics (exit code 2)",
        "output": "ruff failed\n  Cause: Unknown rule selector `RUF006` in `select` from the CLI",
        "recommended": list(RUFF_RULES),
    }


def test_an_oxlint_that_lacks_a_recommended_rule_is_unavailable_though_it_reports_no_error(
    js_repo: Repo, run_cli: RunCli, bin_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    install(bin_dir, "oxlint")
    monkeypatch.setenv("FAKE_PROBE_LACKS", "eslint/no-unsafe-optional-chaining")
    publish(js_repo, {"src/orders.ts": DEFECTS_TS})

    found = probes(run_cli, js_repo)["oxlint"]

    assert found["status"] == "unavailable"
    assert found["reason"] == ("this oxlint switched on 11 of the 12 rules: it lacks the others")
    assert "rules" not in found
    assert '"number_of_rules": 11' in found["output"]


def test_a_tool_that_does_not_finish_in_time_is_stopped_and_unavailable(
    python_repo: Repo,
    run_cli: RunCli,
    bin_dir: Path,
    tmp_path_factory: pytest.TempPathFactory,
) -> None:
    pid_file = tmp_path_factory.mktemp("pid") / "pid"
    add_script(
        bin_dir,
        "ruff",
        f'if [ "$1" = --warm ]; then exit 0; fi\n'
        f"echo $$ > {shlex.quote(str(pid_file))}\n"
        "exec /bin/sleep 60",
    )
    subprocess.run([str(bin_dir / "ruff"), "--warm"], check=True)

    result = run_cli("init-scan", "--json", "--probe-timeout", "1", cwd=python_repo.root)

    found = json.loads(result.out)
    assert result.code == 0
    assert found["probes"]["ruff"] == {
        "status": "unavailable",
        "reason": "ruff did not finish within 1 second",
        "recommended": list(RUFF_RULES),
    }
    assert found["languages"][0]["language"] == "Python"
    with pytest.raises(ProcessLookupError):
        os.kill(int(pid_file.read_text(encoding="utf-8")), 0)


def test_a_program_that_cannot_start_makes_the_tool_unavailable(
    python_repo: Repo, run_cli: RunCli, bin_dir: Path
) -> None:
    program = bin_dir / "ruff"
    program.write_text("#!/no/such/interpreter\n", encoding="utf-8")
    program.chmod(0o755)

    found = probes(run_cli, python_repo)["ruff"]

    assert found["status"] == "unavailable"
    assert found["reason"].startswith(f"{program} could not start: ")


def test_many_files_are_given_to_the_tool_in_several_runs_and_their_hits_are_added(
    python_repo: Repo, bin_dir: Path, log: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    install(bin_dir, "ruff")
    monkeypatch.setattr(scan_probe, "ARGUMENT_CHARS", 40)
    publish(python_repo, {f"src/shop/part{number}.py": DEFECTS_PY for number in range(4)})

    found = scan_probe.probe(scan_files.checkout(python_repo.root))["ruff"]

    given = [run["arguments"][run["arguments"].index("--") + 1 :] for run in runs(log)]
    assert [len(batch) for batch in given] == [2, 2, 2, 1]
    assert sorted(name for batch in given for name in batch) == sorted(
        [
            "src/shop/__init__.py",
            "src/shop/cart.py",
            *(f"src/shop/part{number}.py" for number in range(4)),
            "tests/test_cart.py",
        ]
    )
    assert (found["status"], found["files"]) == ("ok", 7)
    assert counts(found) == {"B006": (8, 4), "F632": (4, 4)}


def test_one_failing_run_among_several_makes_the_tool_unavailable(
    python_repo: Repo, bin_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    install(bin_dir, "ruff")
    monkeypatch.setattr(scan_probe, "ARGUMENT_CHARS", 40)
    publish(python_repo, {"src/shop/orders.py": DEFECTS_PY, "tests/test_zz.py": "# CRASH\n"})

    found = scan_probe.probe(scan_files.checkout(python_repo.root))["ruff"]

    assert found["status"] == "unavailable"
    assert "rules" not in found


def test_the_time_limit_covers_all_runs_of_a_tool_together(
    python_repo: Repo, bin_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    started = bin_dir / "started"
    add_script(bin_dir, "ruff", f"echo run >> {started}\n/bin/sleep 0.2\necho '[]'")
    monkeypatch.setattr(scan_probe, "ARGUMENT_CHARS", 1)
    publish(python_repo, {f"src/shop/part{number}.py": "" for number in range(30)})

    found = scan_probe.probe(scan_files.checkout(python_repo.root), 2.0)["ruff"]

    assert found["status"] == "unavailable"
    assert found["reason"] == "ruff did not finish within 2 seconds"
    assert len(tools.lines(started)) < 30


def test_the_probe_changes_no_file_of_the_checkout(
    repo: Repo, run_cli: RunCli, bin_dir: Path
) -> None:
    install(bin_dir, "oxlint", "ruff")
    publish(repo, {"src/orders.ts": DEFECTS_TS, "src/orders.py": DEFECTS_PY})
    status = repo.git("status", "--porcelain", "--ignored")
    before = {str(path): path.lstat().st_mtime_ns for path in repo.root.rglob("*")}

    found = probes(run_cli, repo)

    assert found["oxlint"]["status"] == found["ruff"]["status"] == "ok"
    assert {str(path): path.lstat().st_mtime_ns for path in repo.root.rglob("*")} == before
    assert repo.git("status", "--porcelain", "--ignored") == status


def test_a_credential_of_the_environment_does_not_reach_the_tool(
    python_repo: Repo, run_cli: RunCli, bin_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen = bin_dir / "seen"
    add_script(bin_dir, "ruff", f'echo "${{NPM_TOKEN:-none}}" > {seen}\nexec {FAKE} ruff "$@"')
    monkeypatch.setenv("NPM_TOKEN", "npm_" + "a1B2" * 9)

    found = probes(run_cli, python_repo)["ruff"]

    assert found["status"] == "ok"
    assert seen.read_text(encoding="utf-8") == "none\n"


@pytest.mark.parametrize("value", ["0", "-1", "1.5", "soon", ""])
def test_a_probe_timeout_that_is_no_whole_number_of_seconds_exits_2(
    js_repo: Repo, run_cli: RunCli, value: str
) -> None:
    result = run_cli("init-scan", "--probe-timeout", value, cwd=js_repo.root)

    assert result.code == 2
    assert result.out == ""
    assert result.next_lines == [
        "next: correct the command line (gauntlet-next --help lists the commands)"
    ]


def test_without_json_a_text_of_several_lines_stays_on_one_line(
    python_repo: Repo, run_cli: RunCli, bin_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    install(bin_dir, "ruff")
    monkeypatch.setenv("FAKE_PROBE_LACKS", "RUF006")

    result = run_cli("init-scan", cwd=python_repo.root)

    assert (
        'probes.ruff.output: "ruff failed\\n  Cause: Unknown rule selector `RUF006` in `select` '
        'from the CLI"'
    ) in result.out.splitlines()


def test_without_json_each_rule_count_is_one_line(
    python_repo: Repo, run_cli: RunCli, bin_dir: Path
) -> None:
    install(bin_dir, "ruff")
    publish(python_repo, {"src/shop/orders.py": DEFECTS_PY})

    result = run_cli("init-scan", cwd=python_repo.root)

    lines = result.out.splitlines()
    assert "probes.ruff.status: ok" in lines
    assert 'probes.ruff.rules: {"rule": "B006", "hits": 2, "files": 1}' in lines
    assert "probes.oxlint.status: skipped" in lines
