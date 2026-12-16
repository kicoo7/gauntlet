import json
import os
from pathlib import Path

import pytest

from tests.conftest import Repo, RunCli


def test_init_scan_does_not_read_the_config_file(python_repo: Repo, run_cli: RunCli) -> None:
    python_repo.write(".gauntlet.json", '{"crapMax": "six"}')

    text = run_cli("init-scan", cwd=python_repo.root)
    as_json = run_cli("init-scan", "--json", cwd=python_repo.root)

    assert (text.code, as_json.code) == (0, 0)
    assert "manifests: pyproject.toml" in text.out.splitlines()
    assert json.loads(as_json.out)["manifests"] == ["pyproject.toml"]
    assert ".gauntlet/setup.md" in text.next_lines[0]


def test_init_scan_outside_a_git_checkout_exits_2(tmp_path: Path, run_cli: RunCli) -> None:
    result = run_cli("init-scan", cwd=tmp_path)

    assert result.code == 2
    assert "is not inside a git checkout" in result.err


def test_init_scan_takes_no_other_argument(python_repo: Repo, run_cli: RunCli) -> None:
    result = run_cli("init-scan", "--loud", cwd=python_repo.root)

    assert result.code == 2
    assert result.out == ""


def test_init_scan_prints_a_path_that_is_not_utf8_escaped(
    python_repo: Repo, run_cli: RunCli
) -> None:
    folder = python_repo.root / os.fsdecode(b"\xff")
    folder.mkdir()
    (folder / "package.json").write_text("{}", encoding="utf-8")
    python_repo.git("add", "--all")

    result = run_cli("init-scan", cwd=python_repo.root)

    assert result.code == 0
    assert "manifests: pyproject.toml, \\udcff/package.json" in result.out.splitlines()


def test_init_scan_prints_a_path_with_a_newline_on_one_line(
    python_repo: Repo, run_cli: RunCli
) -> None:
    folder = python_repo.root / "a\nb"
    folder.mkdir()
    (folder / "package.json").write_text("{}", encoding="utf-8")
    python_repo.git("add", "--all")

    text = run_cli("init-scan", cwd=python_repo.root)
    as_json = run_cli("init-scan", "--json", cwd=python_repo.root)

    assert "manifests: a\\nb/package.json, pyproject.toml" in text.out.splitlines()
    assert len(text.out.splitlines()) == 12
    assert json.loads(as_json.out)["manifests"] == ["a\nb/package.json", "pyproject.toml"]


@pytest.mark.parametrize("value", ["9" * 400, "86401", "\u0663", "\uff11", "-5", " 5"])
def test_init_scan_refuses_a_probe_timeout_beyond_a_day_or_not_in_ascii_digits(
    python_repo: Repo, run_cli: RunCli, value: str
) -> None:
    result = run_cli("init-scan", "--probe-timeout", value, cwd=python_repo.root)

    assert result.code == 2
    assert result.out == ""
    assert f"'{value}' is not a whole number of seconds from 1 to 86400" in result.err
