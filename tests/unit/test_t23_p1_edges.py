from pathlib import Path

import pytest

from gauntlet.agents.shared import installer
from gauntlet.core import models
from gauntlet.core.errors import UsageError
from tests.conftest import Repo, RunCli, add_program
from tests.hook_calls import own_home


@pytest.fixture(autouse=True)
def home(monkeypatch: pytest.MonkeyPatch, tmp_path_factory: pytest.TempPathFactory) -> Path:
    return own_home(monkeypatch, tmp_path_factory)


def _write_user_models(home: Path, text: str) -> None:
    path = home / ".gauntlet" / "models.toml"
    path.parent.mkdir(exist_ok=True)
    path.write_text(text, encoding="utf-8")


def test_defaults_hint_lists_families_with_user_defined_models(
    run_cli: RunCli, home: Path, tmp_path: Path
) -> None:
    _write_user_models(
        home,
        '[families.acme]\nprefix = "acme-"\n[families.acme.code]\nmodel = "acme-1"\n',
    )

    result = run_cli("models", "--family", "mistral", "--json", cwd=tmp_path)

    assert result.code == 0, result.err
    assert result.next_lines == [
        'next: keep the session model for every subagent and say so: the family "mistral" has '
        "no default model (the families with defaults are acme)"
    ]


def test_ensure_host_runs_handles_unrestricted_known_unknown_and_multi_family_hosts() -> None:
    models.ensure_host_runs(None, "gpt", "codex")
    models.ensure_host_runs(None, "claude", installer.HOST)
    models.ensure_host_runs("local-7b", None, installer.HOST)
    models.ensure_host_runs(None, "gemini", "antigravity")

    with pytest.raises(UsageError) as unknown:
        models.ensure_host_runs(None, "claude", "cursor")
    assert "is not a host this version knows" in str(unknown.value)

    with pytest.raises(UsageError) as multi:
        models.ensure_host_runs(None, "gpt", "antigravity")
    assert str(multi.value) == (
        "--host antigravity only installs Claude Code hooks and runs claude, gemini, not gpt"
    )
    assert multi.value.next_step == (
        "non-Claude hosts use agent-mode receipts via gauntlet-next receipt record"
    )


def test_install_agents_checks_host_before_family_and_family_before_repo_root(
    js_repo: Repo, run_cli: RunCli, bin_dir: Path, tmp_path: Path
) -> None:
    add_program(bin_dir, "gauntlet-next", "true")

    wrong_host = run_cli(
        "install-agents", "--host", "codex", "--family", "gemini", cwd=js_repo.root
    )
    assert wrong_host.code == 2
    assert "--host codex gets no hooks" in wrong_host.err

    outside = tmp_path / "outside"
    outside.mkdir()
    foreign_outside = run_cli("install-agents", "--family", "gemini", cwd=outside)
    assert foreign_outside.code == 2
    assert (
        "--host claude-code only installs Claude Code hooks and runs claude, not gemini"
        in foreign_outside.err
    )
    assert "not inside a git checkout" not in foreign_outside.err
