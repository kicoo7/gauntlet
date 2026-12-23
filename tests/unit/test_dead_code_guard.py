import json
import subprocess
import sys
from pathlib import Path
from typing import Any, cast

import pytest
import yaml

from gauntlet.core import approvals, config
from gauntlet.core.errors import UsageError
from gauntlet.gate import check_files


def test_s30_repo_passes_vulture_and_deptry_and_treats_test_used_symbols_as_used(
    tmp_path: Path,
) -> None:
    assert not hasattr(approvals, "plan_hashes")

    repo_root = Path(__file__).parents[2]
    vulture_run = subprocess.run(
        [sys.executable, "-m", "vulture"],
        cwd=repo_root,
        capture_output=True,
        text=True,
        check=False,
    )
    assert vulture_run.returncode == 0, vulture_run.stdout + vulture_run.stderr

    deptry_run = subprocess.run(
        [sys.executable, "-m", "deptry", "."],
        cwd=repo_root,
        capture_output=True,
        text=True,
        check=False,
    )
    assert deptry_run.returncode == 0, deptry_run.stdout + deptry_run.stderr

    (tmp_path / "src").mkdir()
    (tmp_path / "tests").mkdir()
    (tmp_path / "src" / "sample.py").write_text(
        "def used_only_by_tests() -> int:\n"
        "    return 1\n"
        "\n"
        "\n"
        "def truly_unused() -> int:\n"
        "    return 2\n",
        encoding="utf-8",
    )
    (tmp_path / "tests" / "test_sample.py").write_text(
        "from sample import used_only_by_tests\n"
        "\n"
        "\n"
        "def test_calls_helper() -> None:\n"
        "    assert used_only_by_tests() == 1\n",
        encoding="utf-8",
    )
    sample = subprocess.run(
        [sys.executable, "-m", "vulture", "src", "tests", "--min-confidence", "60"],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        check=False,
    )
    lines = [line for line in sample.stdout.splitlines() if line.strip()]
    assert sample.returncode != 0, sample.stdout + sample.stderr
    assert len(lines) == 1, sample.stdout
    assert "truly_unused" in lines[0]
    assert "used_only_by_tests" not in sample.stdout


def test_s31_config_loads_dead_code_command_and_check_files_protects_vulture_and_deptry(
    tmp_path: Path,
) -> None:
    assert config.load(tmp_path).commands.dead_code is None

    cfg_path = tmp_path / ".gauntlet.json"
    cfg_path.write_text(json.dumps({"commands": {"lint": "ruff check ."}}), encoding="utf-8")
    assert config.load(tmp_path).commands.dead_code is None

    dead_cmd = "uv run --no-sync vulture && uv run --no-sync deptry ."
    cfg_path.write_text(json.dumps({"commands": {"deadCode": dead_cmd}}), encoding="utf-8")
    assert config.load(tmp_path).commands.dead_code == dead_cmd

    for bad in ("", "   ", 123, True, None, ["vulture"]):
        cfg_path.write_text(json.dumps({"commands": {"deadCode": bad}}), encoding="utf-8")
        with pytest.raises(UsageError, match="'commands.deadCode' must be"):
            config.load(tmp_path)

    base_toml = (
        "[project]\n"
        'name = "demo"\n'
        "\n"
        "[tool.vulture]\n"
        "min_confidence = 60\n"
        "\n"
        "[tool.deptry]\n"
        'known_first_party = ["demo"]\n'
    )
    vulture_changed = base_toml.replace("min_confidence = 60", "min_confidence = 80")
    deptry_changed = base_toml.replace(
        'known_first_party = ["demo"]', 'known_first_party = ["other"]'
    )
    harmless_changed = base_toml.replace('name = "demo"', 'name = "demo2"')

    assert (
        check_files.parts_changed("pyproject.toml", base_toml, vulture_changed)
        == "[tool.vulture] changed"
    )
    assert (
        check_files.parts_changed("pyproject.toml", base_toml, deptry_changed)
        == "[tool.deptry] changed"
    )
    assert check_files.parts_changed("pyproject.toml", base_toml, harmless_changed) is None

    own = config.load(Path(__file__).parents[2]).commands.dead_code
    assert own is not None
    assert "vulture" in own
    assert "deptry" in own


def test_s34_ci_workflow_runs_vulture_and_deptry_without_continue_on_error() -> None:
    workflow_path = Path(__file__).parents[2] / ".github" / "workflows" / "ci.yml"
    loaded = cast(dict[Any, Any], yaml.safe_load(workflow_path.read_text(encoding="utf-8")))
    ci_steps = cast(list[dict[str, Any]], loaded["jobs"]["ci"]["steps"])
    run_steps = [step for step in ci_steps if "run" in step]
    commands = [cast(str, step["run"]) for step in run_steps]
    sync_idx = commands.index("uv sync --frozen")
    after_steps = run_steps[sync_idx + 1 :]
    after_commands = commands[sync_idx + 1 :]

    expected = {
        "uv run --no-sync ruff check src tests",
        "uv run --no-sync ruff format --check src tests",
        "uv run --no-sync pyright",
        "uv run --no-sync vulture",
        "uv run --no-sync deptry .",
        "uv run --no-sync pytest -q -n auto",
    }
    assert expected.issubset(after_commands)
    assert all("continue-on-error" not in step for step in after_steps)
