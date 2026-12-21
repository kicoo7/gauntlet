import importlib
import importlib.resources
import json
from pathlib import Path

import pytest

from gauntlet.agents.shared import installer, records, role_rules, roles
from gauntlet.agents.shared.guard import Call
from gauntlet.gate import ast_engine
from tests.conftest import Repo, RunCli
from tests.hook_calls import guard, own_home, pre_tool
from tests.stories import BRANCH

ROLE_FOLDERS = ("planner", "plan_reviewer", "coder", "code_reviewer")


@pytest.fixture(autouse=True)
def home(monkeypatch: pytest.MonkeyPatch, tmp_path_factory: pytest.TempPathFactory) -> Path:
    return own_home(monkeypatch, tmp_path_factory)


def _has_cycle(edges: list[tuple[str, str]]) -> bool:
    adj: dict[str, set[str]] = {}
    for src, dst in edges:
        adj.setdefault(src, set()).add(dst)
    state: dict[str, int] = {}

    def dfs(node: str) -> bool:
        state[node] = 1
        for nxt in adj.get(node, ()):
            if state.get(nxt) == 1 or (state.get(nxt, 0) == 0 and dfs(nxt)):
                return True
        state[node] = 2
        return False

    return any(state.get(node, 0) == 0 and dfs(node) for node in adj)


def test_s1_each_role_folder_colocates_tools_beside_prompt_without_cycles() -> None:
    loaded: list[roles.Role] = []
    agents_res = importlib.resources.files("gauntlet.agents")
    for folder in ROLE_FOLDERS:
        try:
            mod = importlib.import_module(f"gauntlet.agents.{folder}.tools")
        except ModuleNotFoundError as error:
            pytest.fail(f"missing colocated tools module for {folder}: {error}")
        role = getattr(mod, "ROLE", None)
        assert isinstance(role, roles.Role), folder
        mod_file = getattr(mod, "__file__", None)
        assert isinstance(mod_file, str) and (Path(mod_file).parent / "prompt.md").is_file()
        assert agents_res.joinpath(folder, "prompt.md").is_file()
        assert roles.by_agent_type(role.agent_name) is role
        loaded.append(role)

    assert tuple(loaded) == roles.ROLES
    expected_exports = {
        "Role",
        "ROLES",
        "RECORDS",
        "PROTECTED",
        "PLAN_FILE",
        "REVIEW_FILE",
        "PR_FILE",
        "by_agent_type",
    }
    assert expected_exports <= set(getattr(roles, "__all__", ()))

    repo_root = Path(roles.__file__).parents[4]
    agent_files = [
        "src/gauntlet/agents/shared/role_spec.py",
        "src/gauntlet/agents/shared/roles.py",
        *(f"src/gauntlet/agents/{folder}/tools.py" for folder in ROLE_FOLDERS),
    ]
    edges = [
        (edge.source, edge.target) for edge in ast_engine.resolve_imports(repo_root, agent_files)
    ]
    assert edges
    assert not _has_cycle(edges)


def test_s2_role_subagents_are_mechanically_denied_disallowed_tools(
    js_repo: Repo, run_cli: RunCli, monkeypatch: pytest.MonkeyPatch
) -> None:
    for role in roles.ROLES:
        allowed = ", ".join(role.tools)
        for tool in ("Agent", "WebFetch", "WebSearch", "SendMessage", "mcp__github__merge_pr"):
            call = Call(
                js_repo.root, "PreToolUse", tool, {}, role.agent_name, "a1", "s", js_repo.root
            )
            assert role_rules.role_rule(call) == (
                f"{role.agent_name} may not use {tool}: this role may use {allowed} only"
            )
        for empty in ("", None):
            call = Call(
                js_repo.root, "PreToolUse", empty, {}, role.agent_name, "a1", "s", js_repo.root
            )
            assert role_rules.role_rule(call) == (
                f"{role.agent_name} may not use an unnamed tool: this role may use {allowed} only"
            )

    planner = roles.by_agent_type("gauntlet-planner")
    reviewer = roles.by_agent_type("gauntlet-code-reviewer")
    plan_rev = roles.by_agent_type("gauntlet-plan-reviewer")
    assert planner is not None and reviewer is not None and plan_rev is not None

    nb_plan = Call(
        js_repo.root,
        "PreToolUse",
        "NotebookEdit",
        {"notebook_path": ".gauntlet/plan.md"},
        planner.agent_name,
        "a1",
        "s",
        js_repo.root,
    )
    assert role_rules.role_rule(nb_plan) == (
        f"{planner.agent_name} may not use NotebookEdit:"
        f" this role may use {', '.join(planner.tools)} only"
    )

    nb_rev = Call(
        js_repo.root,
        "PreToolUse",
        "NotebookEdit",
        {"notebook_path": ".gauntlet/review.json"},
        reviewer.agent_name,
        "a1",
        "s",
        js_repo.root,
    )
    assert role_rules.role_rule(nb_rev) == (
        f"{reviewer.agent_name} may not use NotebookEdit:"
        f" this role may use {', '.join(reviewer.tools)} only"
    )

    edit_missing = Call(
        js_repo.root, "PreToolUse", "Edit", {}, plan_rev.agent_name, "a1", "s", js_repo.root
    )
    assert role_rules.role_rule(edit_missing) == (
        f"{plan_rev.agent_name} may not use Edit:"
        f" this role may use {', '.join(plan_rev.tools)} only"
    )

    coder = roles.by_agent_type("gauntlet-coder")
    assert coder is not None
    for tool in ("WebFetch", "Agent"):
        sent = pre_tool(js_repo.root, tool, coder.agent_name, url="https://example.com")
        res = guard(run_cli, monkeypatch, sent, js_repo.root)
        assert res.code == 2
        assert f"may not use {tool}:" in res.err
        assert res.next_lines == [f"next: this role may use {', '.join(coder.tools)} only"]


def test_s3_installer_pre_tool_use_matcher_covers_all_tools() -> None:
    events = dict(installer.EVENTS)
    assert events["PreToolUse"] == ".*"
    merged = json.loads(installer.merge_settings(None, "/bin/gauntlet-next guard"))
    assert merged["hooks"]["PreToolUse"] == [
        {"matcher": ".*", "hooks": [{"type": "command", "command": "/bin/gauntlet-next guard"}]}
    ]


def test_s4_main_agent_resume_rule_and_existing_edit_messages_stay_unchanged(
    js_repo: Repo, run_cli: RunCli, monkeypatch: pytest.MonkeyPatch
) -> None:
    js_repo.story_branch(BRANCH)
    head = js_repo.head()
    records.append(
        js_repo.root,
        records.Event(10.0, "start", "s", "r1", "gauntlet-code-reviewer", BRANCH, head),
    )
    records.append(
        js_repo.root, records.Event(11.0, "start", "s", "c1", "gauntlet-coder", BRANCH, head)
    )

    for agent in (None, "Explore"):
        for tool in ("WebFetch", "Agent"):
            call = Call(js_repo.root, "PreToolUse", tool, {}, agent, "id", "s", js_repo.root)
            assert role_rules.role_rule(call) is None
            res = guard(run_cli, monkeypatch, pre_tool(js_repo.root, tool, agent), js_repo.root)
            assert res.code == 0

    for target in ("r1", "gauntlet-code-reviewer", "gauntlet-plan-reviewer"):
        blocked = guard(
            run_cli, monkeypatch, pre_tool(js_repo.root, "SendMessage", to=target), js_repo.root
        )
        assert blocked.code == 2
        assert "may not resume reviewer" in blocked.err

    allowed = guard(
        run_cli, monkeypatch, pre_tool(js_repo.root, "SendMessage", to="c1"), js_repo.root
    )
    assert allowed.code == 0

    nb = Call(
        js_repo.root,
        "PreToolUse",
        "NotebookEdit",
        {"notebook_path": "a.ipynb"},
        "gauntlet-plan-reviewer",
        "r2",
        "s",
        js_repo.root,
    )
    assert role_rules.role_rule(nb) == (
        "gauntlet-plan-reviewer may not edit a.ipynb: edit no file,"
        " and report the rest to the orchestrator"
    )
