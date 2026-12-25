import importlib.resources
import json
import re
from pathlib import Path

import pytest

from gauntlet.agents.shared import role_rules, role_spec, roles
from gauntlet.agents.shared.guard import Call
from gauntlet.core import git_ops, models
from gauntlet.memory import repo_memory
from tests.conftest import Repo, RunCli
from tests.hook_calls import own_home

AGENTS = importlib.resources.files("gauntlet.agents")
ALLOWLIST_AGENTS = ("gauntlet-planner", "gauntlet-plan-reviewer", "gauntlet-code-reviewer")
ROLE_FOLDERS = (
    ("planner", "planner"),
    ("plan_reviewer", "plan-reviewer"),
    ("coder", "coder"),
    ("code_reviewer", "code-reviewer"),
)
CHECKLIST = "External Boundary & Polarity Checklist"
_STEP = re.compile(r"^\d+\. ")


def _prompt_lines(folder: str) -> list[str]:
    return AGENTS.joinpath(folder, "prompt.md").read_text(encoding="utf-8").splitlines()


def _section(lines: list[str], heading: str) -> list[str]:
    header = f"## {heading}"
    assert header in lines, heading
    rest = lines[lines.index(header) + 1 :]
    ends = [i for i, line in enumerate(rest) if line.startswith("## ")]
    return rest[: ends[0]] if ends else rest


def _model_names() -> set[str]:
    values = models.load().values
    return {
        value.lower()
        for key, value in values.items()
        if key[0] == "families" and key[-1] in ("model", "prefix") and isinstance(value, str)
    }


def _bash_rule(repo: Repo, agent: str, command: str) -> str | None:
    call = Call(
        repo.root, "PreToolUse", "Bash", {"command": command}, agent, "agent-1", "s", repo.root
    )
    return role_rules.role_rule(call)


def test_s6_allowlisted_roles_permit_memory_recall_and_deny_memory_compact(
    js_repo: Repo, monkeypatch: pytest.MonkeyPatch, tmp_path_factory: pytest.TempPathFactory
) -> None:
    own_home(monkeypatch, tmp_path_factory)

    assert ("gauntlet-next", "memory", "recall") in role_spec.RECORD_CMDS
    for agent in ALLOWLIST_AGENTS:
        role = roles.by_agent_type(agent)
        assert role is not None, agent
        assert ("gauntlet-next", "memory", "recall") in role.allowed, agent
        assert (
            _bash_rule(
                js_repo, agent, "gauntlet-next memory recall --role planner src/gauntlet/cli.py"
            )
            is None
        ), agent
        assert (
            _bash_rule(
                js_repo,
                agent,
                "gauntlet-next memory recall --role code-reviewer src/gauntlet/cli.py",
            )
            is None
        ), agent
        assert _bash_rule(js_repo, agent, "gauntlet-next memory compact") is not None, agent
        assert _bash_rule(js_repo, agent, "gauntlet-next memory compact --json") is not None, agent
        assert _bash_rule(js_repo, agent, "gauntlet-next memory check") is not None, agent
        assert _bash_rule(js_repo, agent, "gauntlet-next memory recall; rm -rf src") is not None, (
            agent
        )


def test_s7_role_prompts_fold_memory_recall_and_review_rules_within_caps() -> None:
    all_lines = {folder: _prompt_lines(folder) for folder, _ in ROLE_FOLDERS}
    assert all(len(lines) <= 80 for lines in all_lines.values())
    assert sum(len(lines) for lines in all_lines.values()) <= 240

    model_names = _model_names()
    for folder, role_key in ROLE_FOLDERS:
        lines = all_lines[folder]
        lower = "\n".join(lines).lower()
        assert [name for name in model_names if name in lower] == [], folder

        bullets = [line for line in _section(lines, "Inputs") if line.startswith("- ")]
        assert bullets, folder
        assert all("**Extract:**" in b.partition("**Why:**")[2] for b in bullets), folder
        expected_cmd = f"gauntlet-next memory recall --role {role_key} <files>"
        assert any(expected_cmd in bullet for bullet in bullets), (folder, expected_cmd)

        workflow = _section(lines, "Workflow")
        steps = [line for line in workflow if _STEP.match(line)]
        assert 3 <= len(steps) <= 9, (folder, len(steps))

    for folder in ("plan_reviewer", "code_reviewer"):
        workflow = _section(all_lines[folder], "Workflow")
        named = [i for i, line in enumerate(workflow) if CHECKLIST in line]
        assert len(named) == 1, folder
        checklist = workflow[named[0] : named[0] + 3]
        assert len(checklist) == 3 and all(_STEP.match(step) for step in checklist), folder

    for folder in ("planner", "plan_reviewer", "code_reviewer"):
        workflow = _section(all_lines[folder], "Workflow")
        named = [i for i, line in enumerate(workflow) if CHECKLIST in line]
        excluded: set[int] = set(range(named[0], named[0] + 3)) if named else set()
        non_checklist = "\n".join(
            line for i, line in enumerate(workflow) if i not in excluded and _STEP.match(line)
        )
        for token in ("honest-path", "hostile same-UID", "P3", "[CHURN-ALERT]", "real usage"):
            assert token in non_checklist, (folder, token)
        assert "delet" in non_checklist.lower() and "simplif" in non_checklist.lower(), folder

    cr_lines = all_lines["code_reviewer"]
    ratchet_lines = [line for line in cr_lines if "ratchet" in line]
    assert len(ratchet_lines) == 2
    assert "No style remarks" in ratchet_lines[0]
    assert "common, rare or contrived" in ratchet_lines[1]


def test_s8_seeded_repo_memory_passes_check_recalls_locks_and_stays_git_tracked(
    python_repo: Repo, run_cli: RunCli
) -> None:
    repo_root = Path(__file__).parents[2]

    checked = run_cli("memory", "check", "--json", cwd=repo_root)
    assert checked.code == 0, (checked.out, checked.err)
    payload = json.loads(checked.out)
    assert payload["ok"] is True
    assert payload["episodesCount"] == 23
    assert 0 < payload["chars"] <= 6000
    assert payload["problems"] == []

    seeded = repo_memory.read_compacted(repo_root)
    assert len(seeded) == 23
    assert any(ep.prs == (123,) for ep in seeded)
    assert any(ep.prs == (124,) for ep in seeded)

    recalled = run_cli(
        "memory",
        "recall",
        "--role",
        "planner",
        "src/gauntlet/gate/protocol/locks.py",
        cwd=repo_root,
    )
    assert recalled.code == 0, (recalled.out, recalled.err)
    assert "[CHURN-ALERT]" in recalled.out
    assert "src/gauntlet/locks.py" in recalled.out

    assert not git_ops.is_local_path(".gauntlet/memory/episodes.jsonl")
    assert not git_ops.is_local_path(".gauntlet/memory/lessons.md")
    assert not git_ops.is_local_path(".gauntlet/plan.md")
    assert git_ops.is_local_path(".gauntlet/approvals.json")

    git_ops.exclude_local_paths(python_repo.root)
    python_repo.write(".gauntlet/memory/episodes.jsonl", "{}\n")
    python_repo.write(".gauntlet/memory/lessons.md", "# Lessons\n")
    python_repo.write(".gauntlet/plan.md", "# Plan\n")
    python_repo.write(".gauntlet/approvals.json", "{}\n")
    assert git_ops.try_git("check-ignore", ".gauntlet/plan.md", cwd=python_repo.root) is None
    assert (
        git_ops.try_git("check-ignore", ".gauntlet/approvals.json", cwd=python_repo.root)
        is not None
    )
    assert (
        git_ops.try_git("check-ignore", ".gauntlet/memory/episodes.jsonl", cwd=python_repo.root)
        is None
    )
    assert (
        git_ops.try_git("check-ignore", ".gauntlet/memory/lessons.md", cwd=python_repo.root) is None
    )
