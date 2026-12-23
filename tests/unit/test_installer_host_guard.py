from pathlib import Path

import pytest

from gauntlet.agents.shared import installer
from gauntlet.core import models
from gauntlet.core.errors import UsageError
from tests.conftest import Repo, RunCli, add_program
from tests.hook_calls import own_home

ROOT = Path(__file__).parents[2]
SETUP_SKILL = ROOT / "skills" / "gauntlet-setup" / "SKILL.md"


@pytest.fixture(autouse=True)
def home(monkeypatch: pytest.MonkeyPatch, tmp_path_factory: pytest.TempPathFactory) -> Path:
    return own_home(monkeypatch, tmp_path_factory)


@pytest.mark.parametrize(
    ("flag", "value"),
    [
        ("--family", "gemini"),
        ("--family", "gpt"),
        ("--model", "gemini-2.5-pro"),
        ("--model", "gpt-5"),
    ],
)
@pytest.mark.parametrize("on_path", [True, False], ids=["on-path", "off-path"])
def test_s33_install_agents_refuses_non_claude_families_and_models(
    js_repo: Repo,
    run_cli: RunCli,
    bin_dir: Path,
    home: Path,
    flag: str,
    value: str,
    on_path: bool,
) -> None:
    assert models.load().words("hosts", installer.HOST, "families") == ("claude",)
    if on_path:
        add_program(bin_dir, "gauntlet-next", "true")

    result = run_cli("install-agents", flag, value, cwd=js_repo.root)

    assert result.code == 2
    assert "--host claude-code" in result.err
    assert "claude code" in result.err.lower()
    assert "agent-mode receipts" in result.err.lower()
    assert "gauntlet-next receipt record" in result.err
    assert "not on path" not in result.err.lower()
    assert not (js_repo.root / ".claude").exists()
    assert not (home / ".gauntlet" / "records").exists()

    with pytest.raises(UsageError):
        models.ensure_host_runs(
            value if flag == "--model" else None,
            value if flag == "--family" else None,
            installer.HOST,
        )


def test_s34_install_agents_succeeds_for_claude_and_unknown_prefix_with_inherit_defaults(
    js_repo: Repo,
    run_cli: RunCli,
    bin_dir: Path,
    home: Path,
) -> None:
    add_program(bin_dir, "gauntlet-next", "true")
    expected_efforts = {
        "gauntlet-planner": "medium",
        "gauntlet-plan-reviewer": "medium",
        "gauntlet-coder": "high",
        "gauntlet-code-reviewer": "high",
    }

    for flag, value, check_efforts in (
        ("--family", "claude", True),
        ("--model", "claude-opus-4-6", True),
        ("--model", "local-7b", False),
    ):
        result = run_cli("install-agents", flag, value, "--dry-run", cwd=js_repo.root)
        assert result.code == 0, result.err
        agent_models = [line for line in result.out.splitlines() if line.startswith("model: ")]
        assert agent_models == ["model: inherit"] * 4
        assert not (js_repo.root / ".claude").exists()
        assert not (home / ".gauntlet" / "records").exists()
        if check_efforts:
            for name, effort in expected_efforts.items():
                path = js_repo.root / ".claude" / "agents" / f"{name}.md"
                section = result.out.split(f"# {path}\n")[1].split("\n# ")[0].splitlines()
                assert f"effort: {effort}" in section


def test_s35_gauntlet_setup_skill_states_install_agents_is_claude_code_only() -> None:
    text = SETUP_SKILL.read_text(encoding="utf-8")
    lines = text.splitlines()
    assert 0 < len(lines) <= 60

    step4 = next(line for line in lines if line.startswith("4. "))
    lower_step4 = step4.lower()
    assert "claude code" in lower_step4
    assert "only" in lower_step4
    assert "install-agents" in step4
    assert "gemini cli" in lower_step4
    assert "antigravity" in lower_step4
    assert "codex" in lower_step4
    assert "skip" in lower_step4
    assert "agent-mode receipts" in lower_step4
    assert "gauntlet-next receipt record" in step4

    lower_all = text.lower()
    prefixes = {
        value.lower()
        for key, value in models.load().values.items()
        if key[0] == "families" and key[-1] == "prefix" and isinstance(value, str)
    }
    assert sorted(prefix for prefix in prefixes if prefix in lower_all) == []
