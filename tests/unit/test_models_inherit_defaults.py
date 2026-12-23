import json
import shlex
from pathlib import Path
from typing import Any

import pytest

from gauntlet.core import models
from tests.conftest import RunCli, add_program
from tests.tools import tool

AGY_LIST = Path(__file__).parents[1] / "samples" / "hosts" / "agy-models.txt"
EXPECTED_INHERIT = {
    "plan": {"model": "inherit", "effort": "medium", "source": "inherit"},
    "plan_review": {"model": "inherit", "effort": "medium", "source": "inherit"},
    "code": {"model": "inherit", "effort": "high", "source": "inherit"},
    "review": {"model": "inherit", "effort": "high", "source": "inherit"},
}


@pytest.fixture(autouse=True)
def home(monkeypatch: pytest.MonkeyPatch, tmp_path_factory: pytest.TempPathFactory) -> Path:
    folder = tmp_path_factory.mktemp("home").resolve()
    monkeypatch.setenv("HOME", str(folder))
    return folder


@pytest.fixture(autouse=True)
def no_real_host(bin_dir: Path) -> None:
    """Keep host CLIs off PATH unless a test installs one."""


def _write_user_models(home: Path, text: str) -> None:
    path = home / ".gauntlet" / "models.toml"
    path.parent.mkdir(exist_ok=True)
    path.write_text(text, encoding="utf-8")


@pytest.mark.parametrize(
    ("family", "sample_model"),
    [
        ("claude", "claude-opus-4-6"),
        ("gpt", "gpt-5"),
        ("gemini", "gemini-2.5-pro"),
    ],
)
def test_s32_builtin_families_default_to_inherit_with_per_role_efforts_and_hint(
    run_cli: RunCli, tmp_path: Path, family: str, sample_model: str
) -> None:
    table = models.load()
    assert table.text("families", family, "prefix") == f"{family}-"

    for args in (("--family", family), ("--model", sample_model)):
        result = run_cli("models", *args, "--json", cwd=tmp_path)
        assert result.code == 0, result.err
        payload: dict[str, Any] = json.loads(result.out)
        assert payload["family"] == family
        assert payload["roles"] == EXPECTED_INHERIT
        assert len(result.next_lines) == 1
        assert models.USER_FILE in result.next_lines[0]
        assert "(the families with defaults are )" not in result.next_lines[0]

    bad = run_cli("models", "--family", "", "--json", cwd=tmp_path)
    assert bad.code == 2
    assert "claude, gpt, gemini" in bad.err


def test_s32_user_overrides_apply_per_role_and_verify_with_check(
    run_cli: RunCli, home: Path, bin_dir: Path, tmp_path: Path
) -> None:
    listed = tmp_path / "agy-list.txt"
    listed.write_text(AGY_LIST.read_text(encoding="utf-8"), encoding="utf-8")
    add_program(bin_dir, "agy", f"{tool('fake_agy.py')} {shlex.quote(str(listed))}")

    _write_user_models(
        home,
        '[families.claude.code]\nmodel = "claude-opus-5-5"\neffort = "high"\n'
        '[families.gemini.plan]\nmodel = "gemini-4-carbon"\neffort = "medium"\n',
    )

    claude = run_cli("models", "--family", "claude", "--json", cwd=tmp_path)
    assert claude.code == 0, claude.err
    claude_roles: dict[str, Any] = json.loads(claude.out)["roles"]
    assert claude_roles["plan"] == EXPECTED_INHERIT["plan"]
    assert claude_roles["plan_review"] == EXPECTED_INHERIT["plan_review"]
    assert claude_roles["code"] == {
        "model": "claude-opus-5-5",
        "effort": "high",
        "source": "user",
    }
    assert claude_roles["review"] == EXPECTED_INHERIT["review"]

    passed = run_cli("models", "--check", "--host", "antigravity", cwd=tmp_path)
    assert passed.code == 0, passed.out + passed.err
    assert passed.out.splitlines() == [
        "PASS antigravity: 'agy models' lists the model of each of the 2 roles of claude, gemini"
    ]

    _write_user_models(
        home,
        '[families.claude.plan]\nmodel = "claude-missing-9"\neffort = "medium"\n',
    )
    failed = run_cli("models", "--check", "--host", "antigravity", cwd=tmp_path)
    assert failed.code == 1
    assert "claude-missing-9-medium" in failed.out
    assert "source user" in failed.out
