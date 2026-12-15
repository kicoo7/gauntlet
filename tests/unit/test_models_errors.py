import json
import os
import shlex
import shutil
import subprocess
import time
from pathlib import Path

import pytest

from gauntlet import models
from tests.conftest import RunCli, add_script


@pytest.fixture(autouse=True)
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    folder = tmp_path / "home"
    (folder / ".gauntlet").mkdir(parents=True)
    monkeypatch.setenv("HOME", str(folder))
    return folder


def write_overrides(home: Path, text: str) -> None:
    (home / ".gauntlet" / "models.toml").write_text(text, encoding="utf-8")


def test_a_developer_file_that_is_not_toml_is_a_usage_error(
    run_cli: RunCli, tmp_path: Path, home: Path
) -> None:
    write_overrides(home, "this is = = not toml")

    result = run_cli("models", "--family", "claude", cwd=tmp_path)

    assert result.code == 2
    assert "not valid TOML" in result.err


def test_a_developer_file_that_cannot_be_read_is_a_usage_error(
    run_cli: RunCli, tmp_path: Path, home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    write_overrides(home, "")
    real = Path.read_text

    def unreadable(path: Path, *args: str, **kwargs: str) -> str:
        if path.parent == home / ".gauntlet":
            raise PermissionError("denied")
        return real(path, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", unreadable)

    result = run_cli("models", "--family", "claude", cwd=tmp_path)

    assert result.code == 2
    assert "cannot read" in result.err


def test_a_value_that_is_not_text_is_a_usage_error(
    run_cli: RunCli, tmp_path: Path, home: Path
) -> None:
    write_overrides(home, "[families.claude.plan]\neffort = 5\n")

    result = run_cli("models", "--family", "claude", cwd=tmp_path)

    assert result.code == 2
    assert "families.claude.plan.effort must be a text value" in result.err


def test_an_unknown_family_name_is_a_usage_error(run_cli: RunCli, tmp_path: Path) -> None:
    result = run_cli("models", "--family", "llama", cwd=tmp_path)

    assert result.code == 2
    assert "unknown model family 'llama'" in result.err


def test_family_none_keeps_the_session_model_and_a_user_effort(
    run_cli: RunCli, tmp_path: Path, home: Path
) -> None:
    write_overrides(home, '[inherit]\ncode = "low"\n')

    result = run_cli("models", "--family", "none", "--host", "codex", cwd=tmp_path)

    assert result.code == 0
    assert "code: inherit, effort low (user)" in result.out.splitlines()


def test_an_unknown_host_is_a_usage_error(run_cli: RunCli, tmp_path: Path) -> None:
    result = run_cli("models", "--family", "claude", "--host", "vim", cwd=tmp_path)

    assert result.code == 2
    assert "unknown host 'vim'" in result.err


def test_a_host_that_does_not_run_the_family_is_a_usage_error(
    run_cli: RunCli, tmp_path: Path
) -> None:
    result = run_cli("models", "--family", "claude", "--host", "codex", cwd=tmp_path)

    assert result.code == 2
    assert "host 'codex' does not run the family 'claude'" in result.err


def test_check_fails_when_the_list_command_does_not_finish(
    run_cli: RunCli, tmp_path: Path, bin_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    add_script(bin_dir, "agy", "exit 0")

    def hang(*args: object, **kwargs: object) -> None:
        raise subprocess.TimeoutExpired("agy", 60)

    monkeypatch.setattr(subprocess, "run", hang)

    result = run_cli("models", "--check", cwd=tmp_path)

    assert result.code == 1
    assert "FAIL antigravity: 'agy models' did not finish in 60 seconds" in result.out


def test_check_fails_when_the_list_command_cannot_run(
    run_cli: RunCli, tmp_path: Path, bin_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    add_script(bin_dir, "agy", "exit 0")

    def broken(*args: object, **kwargs: object) -> None:
        raise PermissionError("denied")

    monkeypatch.setattr(subprocess, "run", broken)

    result = run_cli("models", "--check", cwd=tmp_path)

    assert result.code == 1
    assert "FAIL antigravity: 'agy models' could not run" in result.out


def test_host_form_leaves_out_a_role_that_keeps_the_session_model() -> None:
    role = models.Role("plan", models.INHERIT, "high", False)

    assert models.host_form({"model": "model"}, role) == ""


def test_a_developer_file_that_is_not_utf8_is_a_usage_error(
    run_cli: RunCli, tmp_path: Path, home: Path
) -> None:
    (home / ".gauntlet" / "models.toml").write_bytes(b'# caf\xe9\n[inherit]\ncode = "low"\n')

    result = run_cli("models", "--family", "claude", cwd=tmp_path)

    assert result.code == 2
    assert "not valid TOML" in result.err
    assert "internal error" not in result.err


def test_check_fails_when_the_list_is_not_utf8(
    run_cli: RunCli, tmp_path: Path, bin_dir: Path
) -> None:
    add_script(bin_dir, "agy", r"printf '\377\n'")

    result = run_cli("models", "--check", cwd=tmp_path)

    assert result.code == 1
    assert "FAIL antigravity: 'agy models' printed output that is not UTF-8" in result.out


def test_json_with_a_host_carries_the_host_setting_names(run_cli: RunCli, tmp_path: Path) -> None:
    antigravity = run_cli(
        "models", "--family", "claude", "--host", "antigravity", "--json", cwd=tmp_path
    )
    codex = run_cli("models", "--family", "gpt", "--host", "codex", "--json", cwd=tmp_path)

    assert antigravity.code == 0
    assert json.loads(antigravity.out)["roles"]["plan"] == {
        "model": "claude-opus-5-5",
        "effort": "high",
        "source": "default",
        "host": {"model": "claude-opus-5-5-high"},
    }
    assert codex.code == 0
    assert json.loads(codex.out)["roles"]["code"]["host"] == {
        "model": "gpt-6.2-sol",
        "model_reasoning_effort": "medium",
    }


def test_json_with_a_host_gives_a_role_that_keeps_the_session_model_no_settings(
    run_cli: RunCli, tmp_path: Path
) -> None:
    result = run_cli("models", "--family", "none", "--host", "codex", "--json", cwd=tmp_path)

    assert result.code == 0
    assert json.loads(result.out)["roles"]["plan"]["host"] == {}


def test_json_without_a_host_has_no_host_settings(run_cli: RunCli, tmp_path: Path) -> None:
    result = run_cli("models", "--family", "claude", "--json", cwd=tmp_path)

    assert result.code == 0
    assert all("host" not in role for role in json.loads(result.out)["roles"].values())


def fake_agy(bin_dir: Path, *extra: str) -> None:
    """Put an `agy` program on the PATH that lists every default id, then runs `extra`."""
    ids = ["claude-opus-5-5-high", "claude-sonnet-5-5-medium"]
    ids += ["gemini-3-pro-high", "gemini-3-flash-medium"]
    add_script(
        bin_dir, "agy", "\n".join([*(f"printf '{name}\\tlabel\\n'" for name in ids), *extra])
    )


def sleep_line(seconds: int) -> str:
    sleep = shutil.which("sleep", path=os.defpath)
    assert sleep
    return f"{shlex.quote(sleep)} {seconds}"


def test_check_ignores_stderr_that_is_not_utf8(
    run_cli: RunCli, tmp_path: Path, bin_dir: Path
) -> None:
    fake_agy(bin_dir, r"printf '\377\n' >&2")

    result = run_cli("models", "--check", cwd=tmp_path)

    assert result.code == 0
    assert "PASS antigravity: 4 models confirmed" in result.out.splitlines()


def test_check_reports_the_exit_code_before_output_that_is_not_utf8(
    run_cli: RunCli, tmp_path: Path, bin_dir: Path
) -> None:
    add_script(bin_dir, "agy", "printf '\\377\\n'\nexit 3")

    result = run_cli("models", "--check", cwd=tmp_path)

    assert result.code == 1
    assert "FAIL antigravity: 'agy models' failed with exit code 3" in result.out.splitlines()


def test_check_does_not_wait_for_a_child_the_list_command_leaves_running(
    run_cli: RunCli, tmp_path: Path, bin_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(models, "LIST_TIMEOUT", 2)
    fake_agy(bin_dir, f"({sleep_line(5)}) &", "exit 0")
    started = time.monotonic()

    result = run_cli("models", "--check", cwd=tmp_path)

    assert result.code == 0
    assert "PASS antigravity: 4 models confirmed" in result.out.splitlines()
    assert time.monotonic() - started < 2


def test_check_stops_a_list_command_that_runs_past_the_timeout(
    run_cli: RunCli, tmp_path: Path, bin_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(models, "LIST_TIMEOUT", 1)
    fake_agy(bin_dir, f"exec {sleep_line(5)}")

    result = run_cli("models", "--check", cwd=tmp_path)

    assert result.code == 1
    assert "FAIL antigravity: 'agy models' did not finish in 1 seconds" in result.out.splitlines()
