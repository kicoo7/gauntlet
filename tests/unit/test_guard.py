import json
import os
from pathlib import Path

import pytest

from gauntlet.agents.shared import guard as guard_module
from gauntlet.agents.shared import records
from gauntlet.agents.shared.records import Install
from tests.conftest import Repo, Result, RunCli
from tests.hook_calls import guard, own_home, payload, pre_tool
from tests.stories import approve, plan_text, write_plan


@pytest.fixture(autouse=True)
def home(monkeypatch: pytest.MonkeyPatch, tmp_path_factory: pytest.TempPathFactory) -> Path:
    return own_home(monkeypatch, tmp_path_factory)


PREFIX = "gauntlet-next guard: "
COMMAND = "/opt/bin/gauntlet-next guard"


def _denied(result: Result) -> tuple[int, str]:
    return result.code, result.err.splitlines()[0] if result.err else ""


def _run(
    run_cli: RunCli,
    monkeypatch: pytest.MonkeyPatch,
    repo: Repo,
    tool: str,
    agent: str | None = None,
    **tool_input: object,
):
    return guard(run_cli, monkeypatch, pre_tool(repo.root, tool, agent, **tool_input), repo.root)


@pytest.mark.parametrize("agent", [None, "gauntlet-coder", "gauntlet-planner"])
@pytest.mark.parametrize(
    ("tool", "field", "target"),
    [
        ("Edit", "file_path", "src/../.gauntlet/approvals.json"),
        ("Write", "file_path", "~/.claude/settings.json"),
        ("Write", "file_path", ".claude/settings.json"),
        ("Edit", "file_path", ".claude/settings.local.json"),
        ("Write", "file_path", ".claude/agents/gauntlet-coder.md"),
        ("Write", "file_path", ".git/gauntlet/caps.json"),
        ("Write", "file_path", ".git/gauntlet"),
        ("NotebookEdit", "notebook_path", ".GAUNTLET/Approvals.json"),
        ("Read", "file_path", "~/.gauntlet/records/abc/events.jsonl"),
    ],
)
def test_edits_of_gauntlets_state_and_reads_of_its_records_are_refused(
    js_repo: Repo,
    run_cli: RunCli,
    monkeypatch: pytest.MonkeyPatch,
    agent: str | None,
    tool: str,
    field: str,
    target: str,
) -> None:
    result = _run(run_cli, monkeypatch, js_repo, tool, agent, **{field: target})
    code, line = _denied(result)
    assert code == 2
    assert line.startswith(f"{PREFIX}{agent or 'the main agent'} may not use {tool} on ")
    assert result.next_lines == [
        "next: only gauntlet-next commands change Gauntlet's records, approvals and hook settings;"
        " ask the user if one must"
    ]


def test_a_link_to_the_approvals_file_is_refused(
    js_repo: Repo, run_cli: RunCli, monkeypatch: pytest.MonkeyPatch
) -> None:
    js_repo.write(".gauntlet/approvals.json", "{}")
    os.symlink(js_repo.root / ".gauntlet" / "approvals.json", js_repo.root / "notes.json")
    result = _run(run_cli, monkeypatch, js_repo, "Edit", file_path=str(js_repo.root / "notes.json"))
    assert _denied(result) == (
        2,
        f"{PREFIX}the main agent may not use Edit on {js_repo.root}/.gauntlet/approvals.json:"
        " only gauntlet-next commands change Gauntlet's records, approvals and hook settings;"
        " ask the user if one must",
    )


@pytest.mark.parametrize(
    ("tool", "target"),
    [
        ("Read", ".gauntlet/approvals.json"),
        ("Read", ".claude/settings.json"),
        ("Edit", "src/cart.ts"),
        ("Write", ".claude/agents/reviewer.md"),
        ("Write", ".gauntlet/plan.md"),
        ("Write", "~/.gauntlet/models.toml"),
        ("Grep", ".gauntlet/approvals.json"),
    ],
)
def test_other_files_are_left_to_the_role_rules(
    js_repo: Repo, run_cli: RunCli, monkeypatch: pytest.MonkeyPatch, tool: str, target: str
) -> None:
    result = _run(run_cli, monkeypatch, js_repo, tool, file_path=target)
    assert (result.code, result.err) == (0, "next: go on\n")


@pytest.mark.parametrize(
    "command",
    [
        "echo x >> ~/.gauntlet/records/abc/events.jsonl",
        "echo x >>$HOME/.gauntlet/records/abc/events.jsonl",
        "cat ${HOME}/.gauntlet/records/abc/heads.json",
        "rm -f .git/gauntlet/caps.json",
        "git status; cp x .gauntlet/approvals.json",
        "jq . --arg f=.claude/settings.local.json",
        "sed -i s/a/b/ ./src/../.claude/settings.json",
        "rm ~/.gauntlet/records",
        "bash -c 'rm -rf ~/.gauntlet/records'",
        "sh -c 'cp x .gauntlet/approvals.json'",
        "echo ~x > .gauntlet/approvals.json",
        "echo 'bad\x00tok' > .gauntlet/approvals.json",
        "bash -c 'echo x >> .gauntlet/approvals.json'",
        "bash -c 'echo x >> ~/.gauntlet/records/a'",
        "bash -c 'echo x >> $HOME/.gauntlet/records/a'",
        "bash -c 'echo {} > .claude/settings.local.json'",
        "bash -c 'echo {} > ~/.claude/settings.json'",
        'python3 -c \'open(".gauntlet/approvals.json", "w").write("{}")\'',
        (
            "python3 -c 'import shutil, os;"
            ' shutil.rmtree(os.path.expanduser("~/.gauntlet/records"))\''
        ),
        'node -e \'require("fs").writeFileSync(".claude/settings.local.json", "{}")\'',
        "cat 'unbalanced .gauntlet/approvals.json",
    ],
)
def test_a_command_that_names_gauntlets_state_is_refused(
    js_repo: Repo, run_cli: RunCli, monkeypatch: pytest.MonkeyPatch, command: str
) -> None:
    code, line = _denied(
        _run(run_cli, monkeypatch, js_repo, "Bash", "gauntlet-coder", command=command)
    )
    assert (code, line.startswith(f"{PREFIX}gauntlet-coder may not run a command that names ")) == (
        2,
        True,
    )


def test_a_linked_worktree_protects_the_main_checkouts_settings_and_the_clones_state(
    js_repo: Repo, run_cli: RunCli, monkeypatch: pytest.MonkeyPatch
) -> None:
    linked = js_repo.linked_worktree()
    local = js_repo.root / ".claude" / "settings.local.json"
    state = js_repo.root / ".git" / "gauntlet" / "caps.json"
    for target in (local, state):
        sent = pre_tool(linked, "Write", file_path=str(target))
        assert guard(run_cli, monkeypatch, sent, linked).code == 2
    sent = pre_tool(linked, "Write", file_path=str(js_repo.root / ".claude" / "settings.json"))
    assert guard(run_cli, monkeypatch, sent, linked).code == 0


@pytest.mark.parametrize(
    ("command", "typed"),
    [
        ("gauntlet-next approve plan", "gauntlet-next approve plan"),
        ("/opt/bin/gauntlet-next approve part-size", "gauntlet-next approve part-size"),
        (
            "git status && FOO=1 gauntlet-next approve 'secret:src/a.ts:3'",
            "gauntlet-next approve secret:src/a.ts:3",
        ),
        ("bash -lc 'cd src && gauntlet-next approve plan'", "gauntlet-next approve plan"),
        ("env -i gauntlet-next approve plan", "gauntlet-next approve plan"),
        ("echo ~x && gauntlet-next approve plan", "gauntlet-next approve plan"),
        ("sh -c \"sh -c 'gauntlet-next approve plan'\"", "gauntlet-next approve plan"),
        ("git log\ngauntlet-next approve plan", "gauntlet-next approve plan"),
    ],
)
@pytest.mark.parametrize("agent", [None, "gauntlet-coder"])
def test_only_the_user_runs_approve(
    js_repo: Repo,
    run_cli: RunCli,
    monkeypatch: pytest.MonkeyPatch,
    command: str,
    typed: str,
    agent: str | None,
) -> None:
    result = _run(run_cli, monkeypatch, js_repo, "Bash", agent, command=command)
    instead = f"show the finding and ask the user to type {typed} themselves"
    assert _denied(result) == (
        2,
        f"{PREFIX}{agent or 'the main agent'} may not run {typed}: {instead}",
    )
    assert result.next_lines == [f"next: {instead}"]


@pytest.mark.parametrize(
    ("command", "what"),
    [
        ("git commit --no-verify -m x", "skip git hooks with --no-verify"),
        ("git commit -n -m x", "skip git hooks with --no-verify"),
        ("git commit -m ~1.0 --no-verify", "skip git hooks with --no-verify"),
        ("sh -c -- 'git commit --no-verify -m x'", "skip git hooks with --no-verify"),
        ("/usr/bin/git push --no-verify origin feat/cart", "skip git hooks with --no-verify"),
        ("gh pr merge 3", "merge a pull request"),
        ("echo '{}' | gauntlet-next guard", "run gauntlet-next guard"),
        ("cd . && gh pr merge --squash 3", "merge a pull request"),
    ],
)
def test_merging_and_skipping_git_hooks_are_refused(
    js_repo: Repo, run_cli: RunCli, monkeypatch: pytest.MonkeyPatch, command: str, what: str
) -> None:
    code, line = _denied(_run(run_cli, monkeypatch, js_repo, "Bash", command=command))
    assert (code, line.startswith(f"{PREFIX}the main agent may not {what}: ")) == (2, True)


@pytest.mark.parametrize(
    "command",
    [
        "gauntlet-next gate --part 1",
        "git commit -m 'Refuse gauntlet-next approve from agents and --no-verify'",
        "gauntlet-next approvals",
        "gh pr view 3 --json mergeable",
        "echo approve; gauntlet-next gate",
        "grep -rn approve src",
        "git status",
        "git log -n 5",
        "python -c 'print(1)' -c",
        "git status\ngrep -rn -- --no-verify docs",
        "git status && grep -rn -- --no-verify docs",
        "git log | grep -- --no-verify",
        "git status & grep -- --no-verify docs",
        "bash run.sh -v 'gauntlet-next approve plan'",
        "bash run.sh notes.c 'gh pr merge 3'",
    ],
)
def test_other_commands_pass(
    js_repo: Repo, run_cli: RunCli, monkeypatch: pytest.MonkeyPatch, command: str
) -> None:
    result = _run(run_cli, monkeypatch, js_repo, "Bash", command=command)
    assert (result.code, result.err) == (0, "next: go on\n")


@pytest.mark.parametrize("tool", ["SendMessage", "Glob", "WebFetch"])
def test_tools_without_a_path_pass(
    js_repo: Repo, run_cli: RunCli, monkeypatch: pytest.MonkeyPatch, tool: str
) -> None:
    result = _run(run_cli, monkeypatch, js_repo, tool, to="agent-1", command="gh pr merge 3")
    assert (result.code, result.err) == (0, "next: go on\n")


def test_the_documented_bash_sample_passes_and_records_nothing(
    js_repo: Repo, home: Path, run_cli: RunCli, monkeypatch: pytest.MonkeyPatch
) -> None:
    result = guard(run_cli, monkeypatch, payload("pre-tool-use", js_repo.root), js_repo.root)
    assert (result.code, result.out, result.err) == (0, "", "next: go on\n")
    assert not (home / ".gauntlet").exists()


def _install(repo: Repo, settings: Path, hooks: object) -> None:
    settings.parent.mkdir(parents=True, exist_ok=True)
    settings.write_text(json.dumps({"hooks": hooks}), encoding="utf-8")
    digest = records.hooks_digest(settings, COMMAND)
    assert digest
    records.write_install(repo.root, Install(1.0, COMMAND, str(settings), {}, digest))


HOOKS = {"PreToolUse": [{"matcher": "Bash", "hooks": [{"type": "command", "command": COMMAND}]}]}


def _change(
    run_cli: RunCli, monkeypatch: pytest.MonkeyPatch, repo: Repo, source: str, path: Path | None
):
    sent = payload("config-change", repo.root, source=source)
    sent = (
        {**sent, "file_path": str(path)}
        if path
        else {k: v for k, v in sent.items() if k != "file_path"}
    )
    return guard(run_cli, monkeypatch, sent, repo.root)


@pytest.mark.parametrize("source", ["user_settings", "project_settings", "local_settings"])
def test_a_settings_change_that_turns_every_hook_off_is_not_loaded(
    js_repo: Repo, home: Path, run_cli: RunCli, monkeypatch: pytest.MonkeyPatch, source: str
) -> None:
    path = records.settings_files(js_repo.root)[
        ("user_settings", "project_settings", "local_settings").index(source)
    ]
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text('{"disableAllHooks": true}', encoding="utf-8")
    for given in (path, None):
        result = _change(run_cli, monkeypatch, js_repo, source, given)
        assert (result.code, result.err.splitlines()) == (
            2,
            [
                f"{PREFIX}{path} turns Gauntlet's hooks off",
                f"next: undo the change in {path}, or ask the user",
            ],
        )


def test_an_ordinary_settings_change_is_loaded(
    js_repo: Repo, run_cli: RunCli, monkeypatch: pytest.MonkeyPatch
) -> None:
    _install(js_repo, js_repo.root / ".claude" / "settings.local.json", HOOKS)
    path = js_repo.write(".claude/settings.json", '{"permissions": {"allow": ["Bash(npm test)"]}}')
    assert _change(run_cli, monkeypatch, js_repo, "project_settings", path).code == 0
    assert _change(run_cli, monkeypatch, js_repo, "skills", path).code == 0
    assert _change(run_cli, monkeypatch, js_repo, "policy_settings", path).code == 0


def test_the_installed_settings_file_must_keep_gauntlets_entries(
    js_repo: Repo, run_cli: RunCli, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = js_repo.root / ".claude" / "settings.local.json"
    _install(js_repo, path, HOOKS)
    path.write_text(
        json.dumps({"hooks": HOOKS, "permissions": {"allow": ["Read"]}}), encoding="utf-8"
    )
    assert _change(run_cli, monkeypatch, js_repo, "local_settings", path).code == 0
    moved = [{"matcher": "Nothing", "hooks": [{"type": "command", "command": COMMAND}]}]
    changes: list[object] = [{"hooks": {}}, {"hooks": {"PreToolUse": moved}}]
    for changed in changes:
        path.write_text(json.dumps(changed), encoding="utf-8")
        assert _change(run_cli, monkeypatch, js_repo, "local_settings", path).code == 2
        assert _change(run_cli, monkeypatch, js_repo, "local_settings", None).code == 2
    other = js_repo.write(".claude/settings.json", "{}")
    assert _change(run_cli, monkeypatch, js_repo, "project_settings", other).code == 0


@pytest.mark.parametrize(
    "data",
    [
        b"not json",
        b"[1]",
        b'{"cwd": "/"}',
        b'{"hook_event_name": "PreToolUse"}',
        b'{"hook_event_name": 5, "cwd": "/"}',
        b" " * (1 << 20) + b"{}",
    ],
)
def test_an_unreadable_payload_passes_with_a_warning(
    js_repo: Repo, home: Path, run_cli: RunCli, monkeypatch: pytest.MonkeyPatch, data: bytes
) -> None:
    result = guard(run_cli, monkeypatch, data, js_repo.root)
    assert result.code == 0
    assert result.err.startswith(f"{PREFIX}warning: ")
    assert data.startswith(b"{") is ("names no event or no folder" in result.err)
    assert "; nothing recorded\n" in result.err
    assert result.next_lines == ["next: go on; role-receipts will fail without the record"]
    assert not (home / ".gauntlet").exists()


def test_a_payload_over_one_mebibyte_is_not_read(
    js_repo: Repo, run_cli: RunCli, monkeypatch: pytest.MonkeyPatch
) -> None:
    sent = pre_tool(js_repo.root, "Bash", command="gauntlet-next approve plan")
    result = guard(run_cli, monkeypatch, json.dumps(sent).encode() + b" " * (1 << 20), js_repo.root)
    assert result.code == 0
    assert "not a JSON object of at most 1 MiB; nothing recorded" in result.err


def test_a_payload_from_outside_a_checkout_passes_with_a_warning(
    tmp_path: Path, run_cli: RunCli, monkeypatch: pytest.MonkeyPatch
) -> None:
    sent = pre_tool(tmp_path, "Write", file_path=".gauntlet/approvals.json")
    result = guard(run_cli, monkeypatch, sent, tmp_path)
    assert result.code == 0
    assert "is not inside a git checkout; nothing recorded" in result.err


def test_an_unwritable_home_records_nothing_and_still_refuses(
    js_repo: Repo, home: Path, run_cli: RunCli, monkeypatch: pytest.MonkeyPatch
) -> None:
    js_repo.story_branch()
    home.chmod(0o500)
    try:
        start = guard(run_cli, monkeypatch, payload("subagent-start", js_repo.root), js_repo.root)
        denied = _run(run_cli, monkeypatch, js_repo, "Write", file_path=".gauntlet/approvals.json")
    finally:
        home.chmod(0o700)
    assert (start.code, start.next_lines) == (
        0,
        ["next: go on; role-receipts will fail without the record"],
    )
    assert "warning: " in start.err
    assert denied.code == 2
    assert not (home / ".gauntlet").exists()


def test_without_origin_head_the_default_branch_is_main(js_repo: Repo) -> None:
    js_repo.git("remote", "set-head", "origin", "--delete")
    approve(js_repo, "main", planHash="a" * 64)
    assert guard_module.story_active(js_repo.root) is False


def test_a_story_is_active_once_its_plan_is_approved_off_the_default_branch(js_repo: Repo) -> None:
    assert guard_module.story_active(js_repo.root) is False
    approve(js_repo, "main", planHash="a" * 64)
    assert guard_module.story_active(js_repo.root) is False
    js_repo.story_branch()
    assert guard_module.story_active(js_repo.root) is False
    approve(js_repo, planHash="a" * 64)
    assert guard_module.story_active(js_repo.root) is True
    scenario = "  Scenario: S1 — adds discount\n    Given a cart\n    When total runs\n    Then 2\n"
    write_plan(js_repo, plan_text(scenario, ["src/cart.test.ts"], ["src/cart.ts"]))
    js_repo.write("src/cart.ts", "export const renamed = 1;\n")
    commit = js_repo.commit("Start")
    approve(js_repo, planHash="a" * 64, commit=commit)
    js_repo.git("branch", "-m", "feat/cart-v2")
    assert guard_module.story_active(js_repo.root) is True
    js_repo.write(".gauntlet/approvals.json", "{")
    assert guard_module.story_active(js_repo.root) is True
    js_repo.git("switch", "--detach")
    assert guard_module.story_active(js_repo.root) is False


def test_guard_is_listed_as_a_built_command(js_repo: Repo, run_cli: RunCli) -> None:
    result = run_cli("--help", cwd=js_repo.root)
    assert "record or refuse one Claude Code hook call" in result.out


def test_denials_and_tool_failures_are_logged_without_affecting_passing_calls(
    js_repo: Repo, home: Path, run_cli: RunCli, monkeypatch: pytest.MonkeyPatch
) -> None:
    js_repo.story_branch()
    ok = _run(run_cli, monkeypatch, js_repo, "Read", "gauntlet-coder", file_path="README.md")
    assert ok.code == 0
    assert records.events(js_repo.root) == []

    denied_role = _run(
        run_cli,
        monkeypatch,
        js_repo,
        "Write",
        "gauntlet-coder",
        file_path=".gauntlet/approvals.json",
    )
    denied_main = _run(
        run_cli, monkeypatch, js_repo, "Bash", None, command="gauntlet-next approve plan"
    )
    assert (denied_role.code, denied_main.code) == (2, 2)

    edit_fail = payload(
        "post-tool-use-failure",
        js_repo.root,
        tool_name="Edit",
        tool_input={"file_path": "src/cart.ts"},
    )
    assert guard(run_cli, monkeypatch, edit_fail, js_repo.root).code == 0

    bash_fail = payload(
        "post-tool-use-failure",
        js_repo.root,
        tool_name="Bash",
        tool_input={"command": "gauntlet-next receipt record --role coder --verdict done"},
    )
    assert guard(run_cli, monkeypatch, bash_fail, js_repo.root).code == 0

    logged = [(e.kind, e.role, e.tool) for e in records.events(js_repo.root)]
    assert logged == [
        ("denial", "coder", "Write"),
        ("denial", None, "Bash"),
        ("failure", "coder", "Edit"),
        ("failure", "coder", "Bash"),
    ]

    unwritable = home / "ro"
    unwritable.mkdir()
    monkeypatch.setenv("HOME", str(unwritable))
    unwritable.chmod(0o500)
    try:
        blocked = _run(
            run_cli,
            monkeypatch,
            js_repo,
            "Write",
            "gauntlet-coder",
            file_path=".gauntlet/approvals.json",
        )
        assert blocked.code == 2
        assert guard(run_cli, monkeypatch, edit_fail, js_repo.root).code == 0
    finally:
        unwritable.chmod(0o700)
