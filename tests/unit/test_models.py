import json
from pathlib import Path

import pytest

from tests.conftest import RunCli, add_script

ANTIGRAVITY_IDS = (
    "claude-opus-5-5-high",
    "claude-sonnet-5-5-medium",
    "gemini-3-pro-high",
    "gemini-3-flash-medium",
)


@pytest.fixture(autouse=True)
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    folder = tmp_path / "home"
    folder.mkdir()
    monkeypatch.setenv("HOME", str(folder))
    return folder


def write_overrides(home: Path, text: str) -> None:
    (home / ".gauntlet").mkdir()
    (home / ".gauntlet" / "models.toml").write_text(text, encoding="utf-8")


def fake_agy(bin_dir: Path, skip: str | None = None, code: int = 0) -> None:
    """Put an `agy` program on the PATH whose `models` lists the ids, less `skip`."""
    lines = [f"{name}\\t{name} label" for name in ANTIGRAVITY_IDS if name != skip]
    add_script(
        bin_dir, "agy", "\n".join([*(f"printf '{line}\\n'" for line in lines), f"exit {code}"])
    )


def test_s1_a_claude_session_gets_the_packaged_defaults(run_cli: RunCli, tmp_path: Path) -> None:
    result = run_cli("models", "--model", "claude-opus-5-5", cwd=tmp_path)

    assert result.code == 0
    assert result.out.splitlines() == [
        "family claude (from --model claude-opus-5-5)",
        "plan: claude-opus-5-5, effort high",
        "code: claude-sonnet-5-5, effort medium",
        "review: claude-opus-5-5, effort high",
    ]


def test_s2_no_family_and_no_model_id_is_a_usage_error(run_cli: RunCli, tmp_path: Path) -> None:
    result = run_cli("models", cwd=tmp_path)

    assert result.code == 2
    assert "--model" in result.next_lines[0]
    assert "model id" in result.next_lines[0]
    assert result.out == ""


def test_s3_an_unknown_family_keeps_the_session_model(run_cli: RunCli, tmp_path: Path) -> None:
    result = run_cli("models", "--model", "llama-9-70b", cwd=tmp_path)

    assert result.code == 0
    assert result.out.splitlines() == [
        "family none (from --model llama-9-70b)",
        "plan: inherit, effort high",
        "code: inherit, effort medium",
        "review: inherit, effort high",
    ]


def test_s4_a_developer_file_overrides_one_value_and_keeps_the_rest(
    run_cli: RunCli, tmp_path: Path, home: Path
) -> None:
    write_overrides(home, '[families.claude.code]\neffort = "high"\n')

    result = run_cli("models", "--family", "claude", cwd=tmp_path)

    assert result.code == 0
    assert result.out.splitlines() == [
        "family claude (from --family claude)",
        "plan: claude-opus-5-5, effort high",
        "code: claude-sonnet-5-5, effort high (user)",
        "review: claude-opus-5-5, effort high",
    ]


def test_s5_a_host_gets_the_values_in_its_own_setting_names(
    run_cli: RunCli, tmp_path: Path
) -> None:
    antigravity = run_cli("models", "--family", "claude", "--host", "antigravity", cwd=tmp_path)
    codex = run_cli("models", "--family", "gpt", "--host", "codex", cwd=tmp_path)

    assert antigravity.code == 0
    assert (
        "plan: claude-opus-5-5, effort high; antigravity: model=claude-opus-5-5-high"
        in antigravity.out.splitlines()
    )
    assert codex.code == 0
    assert (
        "code: gpt-6.2-sol, effort medium; codex: model=gpt-6.2-sol model_reasoning_effort=medium"
        in codex.out.splitlines()
    )


def test_s6_check_passes_when_the_host_lists_every_default(
    run_cli: RunCli, tmp_path: Path, bin_dir: Path
) -> None:
    fake_agy(bin_dir)

    result = run_cli("models", "--check", cwd=tmp_path)

    lines = result.out.splitlines()
    assert result.code == 0
    assert any(line.startswith("PASS antigravity") and "4 models" in line for line in lines), lines
    assert any(line.startswith("SKIP claude-code") for line in lines), lines
    assert not any(line.startswith("FAIL") for line in lines)


def test_s7_check_fails_when_a_default_is_missing_or_the_list_cannot_be_read(
    run_cli: RunCli, tmp_path: Path, bin_dir: Path
) -> None:
    fake_agy(bin_dir, skip="claude-sonnet-5-5-medium")
    missing = run_cli("models", "--check", cwd=tmp_path)
    fake_agy(bin_dir, code=1)
    broken = run_cli("models", "--check", cwd=tmp_path)

    assert missing.code == 1
    assert any(
        line.startswith("FAIL antigravity") and "claude-sonnet-5-5-medium" in line
        for line in missing.out.splitlines()
    )
    assert broken.code == 1
    assert any(
        line.startswith("FAIL antigravity") and "exit code 1" in line
        for line in broken.out.splitlines()
    )


def test_s8_check_skips_a_host_whose_list_program_is_not_installed(
    run_cli: RunCli, tmp_path: Path, bin_dir: Path
) -> None:
    result = run_cli("models", "--check", cwd=tmp_path)

    assert result.code == 0
    assert "SKIP antigravity: agy is not installed" in result.out.splitlines()


def test_s9_json_output_for_the_skills(run_cli: RunCli, tmp_path: Path) -> None:
    result = run_cli("models", "--family", "claude", "--json", cwd=tmp_path)

    found = json.loads(result.out)
    assert result.code == 0
    assert found["family"] == "claude"
    assert found["roles"]["plan"] == {
        "model": "claude-opus-5-5",
        "effort": "high",
        "source": "default",
    }
