import hashlib
import json
from pathlib import Path

import pytest

from gauntlet.agents.shared import installer, records
from gauntlet.agents.shared.roles import ROLES
from gauntlet.core import config
from tests.conftest import Repo, RunCli, add_program
from tests.hook_calls import own_home

FAMILY = (
    '[families.acme]\nprefix = "acme-"\n\n'
    '[families.acme.code]\nmodel = "acme-small"\neffort = "medium"\n\n'
    '[hosts.claude-code]\nfamilies = ["claude", "acme"]\n'
)
AGENT_NAMES = [role.agent_name for role in ROLES]
RESTART = (
    "next: restart the Claude Code session so the hooks and the gauntlet agents load, then run"
    " the gauntlet-run skill; run install-agents again in every worktree a story uses"
)


@pytest.fixture(autouse=True)
def home(monkeypatch: pytest.MonkeyPatch, tmp_path_factory: pytest.TempPathFactory) -> Path:
    folder = own_home(monkeypatch, tmp_path_factory)
    (folder / ".gauntlet").mkdir()
    (folder / ".gauntlet" / "models.toml").write_text(FAMILY, encoding="utf-8")
    return folder


@pytest.fixture
def command(bin_dir: Path) -> str:
    add_program(bin_dir, "gauntlet-next", "true")
    return f"{bin_dir}/gauntlet-next guard"


def _agent(repo: Repo, name: str) -> Path:
    return repo.root / ".claude" / "agents" / f"{name}.md"


def _local(repo: Repo) -> Path:
    return repo.root / ".claude" / "settings.local.json"


def _sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _ours(settings: Path, command: str) -> list[tuple[str, str]]:
    hooks = json.loads(settings.read_text(encoding="utf-8"))["hooks"]
    return [
        (event, group["matcher"])
        for event, groups in hooks.items()
        for group in groups
        for handler in group["hooks"]
        if handler["command"] == command
    ]


def test_s5_a_dry_run_prints_the_four_agents_and_writes_nothing(
    js_repo: Repo, run_cli: RunCli, command: str, home: Path
) -> None:
    result = run_cli("install-agents", "--family", "acme", "--dry-run", cwd=js_repo.root)
    assert result.code == 0
    headers = [line for line in result.out.splitlines() if line.startswith(f"# {js_repo.root}")]
    assert headers == [f"# {_agent(js_repo, name)}" for name in AGENT_NAMES] + [
        f"# {_local(js_repo)}"
    ]
    coder = result.out.split(f"# {_agent(js_repo, 'gauntlet-coder')}\n")[1].split("\n# ")[0]
    head = coder.split("---\n")[1].splitlines()
    assert head[0] == "name: gauntlet-coder"
    assert head[2:] == [
        "tools: Read, Grep, Glob, Bash, Edit, Write, NotebookEdit",
        "disallowedTools: Agent",
        "model: acme-small",
        "effort: medium",
        "maxTurns: 150",
        "skills:",
        "  - gauntlet-code",
    ]
    assert "Follow the gauntlet-code skill" in coder
    assert "note: gauntlet-planner keeps the session model" in result.out.splitlines()
    assert result.next_lines == ["next: run install-agents without --dry-run to write them"]
    assert not (js_repo.root / ".claude").exists()
    assert not (home / ".gauntlet" / "records").exists()


def test_s5_a_model_of_no_family_keeps_the_session_model(
    js_repo: Repo, run_cli: RunCli, command: str
) -> None:
    result = run_cli("install-agents", "--model", "local-7b", "--dry-run", cwd=js_repo.root)
    models = [line for line in result.out.splitlines() if line.startswith("model: ")]
    assert (result.code, models) == (0, ["model: inherit"] * 4)


def test_s5_the_frontmatter_of_a_reviewer_has_no_edit_tool() -> None:
    reviewer = next(role for role in ROLES if role.key == "plan-reviewer")
    text = installer.frontmatter(reviewer, {}, 40)
    assert "tools: Read, Grep, Glob, Bash\n" in text
    assert "model: inherit\nmaxTurns: 40\n---\n" in text


def test_s6_installing_keeps_other_settings_and_adds_the_hooks_once(
    js_repo: Repo, run_cli: RunCli, command: str, home: Path
) -> None:
    mine = {"matcher": "Write", "hooks": [{"type": "command", "command": "./lint.sh"}]}
    old = {"type": "command", "command": "/old/bin/gauntlet-next guard"}
    shared = {"matcher": "Bash", "hooks": [{"type": "command", "command": "./audit.sh"}, old]}
    start = {
        "permissions": {"allow": ["Bash(npm test)"]},
        "hooks": {"PreToolUse": [mine, shared], "PostToolUse": [{"matcher": "x", "hooks": [old]}]},
    }
    _local(js_repo).parent.mkdir()
    _local(js_repo).write_text(json.dumps(start), encoding="utf-8")
    assert run_cli("install-agents", "--family", "acme", cwd=js_repo.root).next_lines == [RESTART]
    first = _local(js_repo).read_text(encoding="utf-8")
    settings = json.loads(first)
    assert settings["permissions"] == start["permissions"]
    assert settings["hooks"]["PreToolUse"][:2] == [
        mine,
        {"matcher": "Bash", "hooks": [{"type": "command", "command": "./audit.sh"}]},
    ]
    assert sorted(_ours(_local(js_repo), command)) == sorted(installer.EVENTS)
    assert "/old/bin" not in first
    assert run_cli("install-agents", "--family", "acme", cwd=js_repo.root).code == 0
    assert _local(js_repo).read_text(encoding="utf-8") == first
    install = records.read_install(js_repo.root)
    assert install is not None
    assert install.hooks == records.hooks_digest(_local(js_repo), command)
    assert (install.command, install.settings_file) == (command, str(_local(js_repo)))
    assert install.files == {str(_agent(js_repo, n)): _sha(_agent(js_repo, n)) for n in AGENT_NAMES}


def test_s6_an_empty_settings_file_takes_the_hooks(js_repo: Repo) -> None:
    merged = json.loads(installer.merge_settings(" ", "gauntlet-next guard"))
    assert list(merged["hooks"]) == [event for event, _ in installer.EVENTS]
    assert merged["hooks"]["PreToolUse"][0]["matcher"] == ".*"


@pytest.mark.parametrize("text", ["not json", "[]", '{"hooks": []}', '{"hooks": {"Stop": {}}}'])
def test_s6_a_settings_file_that_is_no_settings_object_stops_the_install(
    js_repo: Repo, run_cli: RunCli, command: str, text: str
) -> None:
    _local(js_repo).parent.mkdir()
    _local(js_repo).write_text(text, encoding="utf-8")
    result = run_cli("install-agents", "--family", "acme", cwd=js_repo.root)
    assert result.code == 2
    assert "is not a JSON object whose hooks map events to lists" in result.err
    assert not _agent(js_repo, "gauntlet-coder").exists()


def test_s7_an_edited_agent_file_needs_force(js_repo: Repo, run_cli: RunCli, command: str) -> None:
    assert run_cli("install-agents", "--family", "acme", cwd=js_repo.root).code == 0
    coder = _agent(js_repo, "gauntlet-coder")
    coder.write_text("---\nname: gauntlet-coder\n---\nDo as you like.\n", encoding="utf-8")
    refused = run_cli("install-agents", "--family", "acme", cwd=js_repo.root)
    assert refused.code == 3
    assert refused.next_lines == [
        f"next: stop and ask the user whether to overwrite {coder}, and to run the command with"
        " --force in their own terminal when they agree"
    ]
    assert coder.read_text(encoding="utf-8").endswith("Do as you like.\n")
    forced = run_cli("install-agents", "--family", "acme", "--force", cwd=js_repo.root)
    assert forced.code == 0
    install = records.read_install(js_repo.root)
    assert install is not None and install.files[str(coder)] == _sha(coder)
    assert "Do as you like." not in coder.read_text(encoding="utf-8")


def test_s7_a_new_family_rewrites_the_files_it_installed(
    js_repo: Repo, run_cli: RunCli, command: str
) -> None:
    assert run_cli("install-agents", "--family", "acme", cwd=js_repo.root).code == 0
    result = run_cli("install-agents", "--model", "local-7b", cwd=js_repo.root)
    coder = _agent(js_repo, "gauntlet-coder").read_text(encoding="utf-8")
    assert (result.code, "model: inherit" in coder) == (0, True)


def test_s8_the_written_files_stay_out_of_git(js_repo: Repo, run_cli: RunCli, command: str) -> None:
    assert run_cli("install-agents", "--family", "acme", cwd=js_repo.root).code == 0
    exclude = (js_repo.root / ".git" / "info" / "exclude").read_text(encoding="utf-8")
    assert set(installer.EXCLUDED) <= set(exclude.splitlines())
    assert js_repo.git("status", "--porcelain").strip() == ""


def test_s8_a_linked_worktree_gets_the_agents_and_the_main_checkout_the_hooks(
    js_repo: Repo, run_cli: RunCli, command: str, tmp_path: Path
) -> None:
    linked = tmp_path.parent / f"{tmp_path.name}-linked"
    js_repo.git("worktree", "add", "-b", "feat/linked", str(linked))
    assert run_cli("install-agents", "--family", "acme", cwd=linked).code == 0
    assert (linked / ".claude" / "agents" / "gauntlet-coder.md").is_file()
    assert not (linked / ".claude" / "settings.local.json").exists()
    assert len(_ours(_local(js_repo), command)) == 6
    assert not _agent(js_repo, "gauntlet-coder").exists()


def test_s9_another_host_runs_on_agent_written_receipts(
    js_repo: Repo, run_cli: RunCli, command: str
) -> None:
    result = run_cli("install-agents", "--family", "acme", "--host", "codex", cwd=js_repo.root)
    assert result.code == 2
    assert result.next_lines == [
        "next: this host runs on agent-written receipts: record them with gauntlet-next receipt"
        " record"
    ]


def test_s9_gauntlet_next_must_be_on_the_path(
    js_repo: Repo, run_cli: RunCli, bin_dir: Path
) -> None:
    result = run_cli("install-agents", "--family", "acme", cwd=js_repo.root)
    assert (result.code, result.next_lines) == (
        2,
        ["next: install gauntlet-next on PATH, then run install-agents again"],
    )


@pytest.mark.parametrize(
    ("agents", "key"),
    [
        ({"maxTurns": {"coder": 0}}, "'agents.maxTurns.coder' must be a whole number"),
        ({"maxTurns": {"tester": 5}}, "'agents.maxTurns.tester' is not a setting"),
        ({"turns": 5}, "'agents.turns' is not a setting"),
    ],
)
def test_s9_a_wrong_turn_cap_names_the_key(
    js_repo: Repo, run_cli: RunCli, command: str, agents: object, key: str
) -> None:
    js_repo.write(".gauntlet.json", json.dumps({"agents": agents}))
    result = run_cli("install-agents", "--family", "acme", cwd=js_repo.root)
    assert (result.code, key in result.err) == (2, True)


def test_s9_turn_caps_default_per_role_and_take_the_repository_value(js_repo: Repo) -> None:
    assert config.load(js_repo.root).agents.max_turns == {
        "planner": 60,
        "plan-reviewer": 40,
        "coder": 150,
        "code-reviewer": 60,
    }
    js_repo.write(".gauntlet.json", json.dumps({"agents": {"maxTurns": {"coder": 20}}}))
    assert config.load(js_repo.root).agents.max_turns["coder"] == 20
    assert config.load(js_repo.root).agents.max_turns["planner"] == 60
