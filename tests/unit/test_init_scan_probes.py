import json
import shlex
import sys
from collections.abc import Mapping
from pathlib import Path
from typing import cast

import pytest

from tests.conftest import RunCli, add_script, run_git
from tests.stories import SAMPLES

# A stand-in for ruff and oxlint: `stand_in.py <tool> <arguments>`. It reads the .py files for
# ruff and the .js files for oxlint under the folder it runs in, and prints a JSON hit in the
# shape of that tool for each line that holds HIT(<rule>), when the arguments switch the rule
# on: `--select` for ruff, `-W` for oxlint. Ruff writes .ruff_cache unless it gets --no-cache.
STAND_IN = """
import json
import sys
from pathlib import Path

tool, arguments = sys.argv[1], sys.argv[2:]
if tool == "ruff":
    rules = set(arguments[arguments.index("--select") + 1].split(","))
    suffix = ".py"
    if "--no-cache" not in arguments:
        Path(".ruff_cache").mkdir(exist_ok=True)
        Path(".ruff_cache", "content").write_text("cached", encoding="utf-8")
else:
    rules = {arguments[at + 1] for at, word in enumerate(arguments) if word == "-W"}
    suffix = ".js"
hits = []
for path in sorted(Path(".").rglob("*" + suffix)):
    if {".git", ".venv", "node_modules"} & set(path.parts):
        continue
    for row, line in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1):
        for rule in rules:
            if f"HIT({rule})" in line:
                hits.append((str(path), row, rule))
if tool == "ruff":
    print(json.dumps([
        {"code": rule, "filename": name, "location": {"row": row, "column": 1}, "message": "hit"}
        for name, row, rule in hits
    ]))
else:
    print(json.dumps({"diagnostics": [
        {"code": f"eslint({rule})", "filename": name, "message": "hit",
         "labels": [{"span": {"line": row, "column": 1}}]}
        for name, row, rule in hits
    ]}))
"""

RUFF_RULES = 12
OXLINT_RULES = 12

CODE = {
    "src/shop/cart.py": "import os  # HIT(F401)\nimport re  # HIT(F401)\n",
    "src/shop/tax.py": "RATE = 0.2\n",
    "web/app.js": "debugger; // HIT(no-debugger)\nconsole.log('x'); // a log line\n",
}


def _repository(folder: Path, files: Mapping[str, str]) -> Path:
    """A checkout made with git init that tracks exactly `files`, committed on main."""
    root = folder.resolve() / "checkout"
    run_git(folder, "init", str(root))
    run_git(root, "config", "user.name", "Test Author")
    run_git(root, "config", "user.email", "author@example.com")
    for name, text in files.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    run_git(root, "add", "--all")
    run_git(root, "commit", "--message", "Start the shop")
    return root


def _install(folder: Path, tool: str, stand_in: Path) -> None:
    """Put the stand-in for `tool` into `folder` as a program named `tool`."""
    folder.mkdir(parents=True, exist_ok=True)
    python, script = shlex.quote(sys.executable), shlex.quote(str(stand_in))
    add_script(folder, tool, f'exec {python} {script} {tool} "$@"')


def _stand_in(folder: Path) -> Path:
    path = folder.resolve() / "stand_in.py"
    path.write_text(STAND_IN, encoding="utf-8")
    return path


def _json(text: str) -> dict[str, object]:
    found: object = json.loads(text)
    assert isinstance(found, dict)
    return cast(dict[str, object], found)


def _probes(text: str) -> dict[str, dict[str, object]]:
    """{tool: its probe} of the JSON init-scan printed."""
    printed = _json(text)
    assert "probes" in printed
    found = cast(list[dict[str, object]], printed["probes"])
    return {cast(str, probe["tool"]): probe for probe in found}


def _every_file(root: Path) -> dict[str, tuple[int, int]]:
    """{path: (size, modification time)} of every file in the checkout, .git included."""
    return {
        str(path.relative_to(root)): (path.stat().st_size, path.stat().st_mtime_ns)
        for path in sorted(root.rglob("*"))
        if path.is_file()
    }


def test_s13_init_scan_lists_the_lint_tools_present_with_where_it_saw_them(
    tmp_path: Path, run_cli: RunCli, bin_dir: Path
) -> None:
    root = _repository(
        tmp_path,
        {
            "eslint.config.js": "export default [];\n",
            "pyproject.toml": '[project]\nname = "shop"\n\n[tool.ruff]\nline-length = 100\n',
            "package.json": '{"name": "shop", "devDependencies": {"oxlint": "^1.0.0"}}\n',
            "web/app.js": "export const name = 'shop';\n",
        },
    )

    result = run_cli("init-scan", cwd=root)

    assert result.code == 0
    expected = "lint tools: eslint (eslint.config.js), oxlint (package.json), ruff (pyproject.toml)"
    assert expected in result.out.splitlines()


def test_s14_an_installed_probe_counts_the_hits_of_each_of_its_twelve_rules(
    tmp_path: Path, run_cli: RunCli, bin_dir: Path
) -> None:
    root = _repository(tmp_path, CODE)
    stand_in = _stand_in(tmp_path)
    _install(root / ".venv" / "bin", "ruff", stand_in)
    _install(root / "node_modules" / ".bin", "oxlint", stand_in)

    result = run_cli("init-scan", "--json", cwd=root)

    assert result.code == 0
    probes = _probes(result.out)
    ruff, oxlint = probes["ruff"], probes["oxlint"]
    ruff_hits = cast(dict[str, int], ruff["hits"])
    oxlint_hits = cast(dict[str, int], oxlint["hits"])
    assert ruff["status"] == "ok"
    assert len(ruff_hits) == RUFF_RULES
    assert ruff_hits["F401"] == 2
    assert sum(ruff_hits.values()) == 2
    assert oxlint["status"] == "ok"
    assert len(oxlint_hits) == OXLINT_RULES
    assert oxlint_hits["no-debugger"] == 1
    assert sum(oxlint_hits.values()) == 1


def test_s15_a_missing_tool_is_unavailable_and_nothing_is_downloaded(
    tmp_path: Path, run_cli: RunCli, bin_dir: Path
) -> None:
    root = _repository(tmp_path, CODE)
    log = tmp_path.resolve() / "downloads.log"
    for name in ("npx", "uvx"):
        add_script(bin_dir, name, f"echo {name} >> {shlex.quote(str(log))}")

    text = run_cli("init-scan", cwd=root)
    as_json = run_cli("init-scan", "--json", cwd=root)

    assert (text.code, as_json.code) == (0, 0)
    lines = text.out.splitlines()
    assert "probe ruff: unavailable (ruff is not installed in .venv/bin or on PATH)" in lines
    assert (
        "probe oxlint: unavailable (oxlint is not installed in node_modules/.bin or on PATH)"
        in lines
    )
    probes = _probes(as_json.out)
    assert sorted(probes) == ["oxlint", "ruff"]
    for probe in probes.values():
        assert probe["status"] == "unavailable"
        assert "hits" not in probe
    assert not log.exists()


def test_s16_a_probe_that_errors_or_runs_too_long_is_unavailable_with_the_reason(
    tmp_path: Path, run_cli: RunCli, bin_dir: Path
) -> None:
    root = _repository(tmp_path, CODE)
    token = SAMPLES["github-token"]
    add_script(bin_dir, "ruff", f'echo "error: the token {token} is not valid" >&2\nexit 2')
    sleeper = shlex.quote(sys.executable)
    oxlint_folder = root / "node_modules" / ".bin"
    oxlint_folder.mkdir(parents=True)
    add_script(oxlint_folder, "oxlint", f"exec {sleeper} -c 'import time; time.sleep(30)'")

    result = run_cli("init-scan", "--probe-timeout", "1", cwd=root)

    assert result.code == 0
    lines = result.out.splitlines()
    assert (
        "probe ruff: unavailable "
        "(ruff printed no JSON (exit code 2): error: the token [redacted] is not valid)"
    ) in lines
    assert "probe oxlint: unavailable (oxlint timed out after 1 second)" in lines
    assert token not in result.out


def test_s17_the_probes_write_no_file(tmp_path: Path, run_cli: RunCli, bin_dir: Path) -> None:
    root = _repository(tmp_path, CODE)
    _install(root / ".venv" / "bin", "ruff", _stand_in(tmp_path))
    before = _every_file(root)

    result = run_cli("init-scan", cwd=root)

    assert result.code == 0
    assert "probe ruff: F401 2" in result.out
    assert _every_file(root) == before


@pytest.mark.parametrize("value", ["0", "1.5"])
def test_s18_a_probe_timeout_that_is_not_a_whole_number_of_seconds_is_refused(
    tmp_path: Path, run_cli: RunCli, bin_dir: Path, value: str
) -> None:
    root = _repository(tmp_path, CODE)

    result = run_cli("init-scan", "--probe-timeout", value, cwd=root)

    assert result.code == 2
    assert result.out == ""
    assert f"'{value}'" in result.err
    assert "--probe-timeout" in result.err
