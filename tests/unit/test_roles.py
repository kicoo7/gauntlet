import pytest

from gauntlet.agents.shared import roles
from gauntlet.core import models


def test_there_are_four_roles_named_for_their_subagents() -> None:
    found = [(role.key, role.agent_name, role.model_role) for role in roles.ROLES]
    assert found == [
        ("planner", "gauntlet-planner", "plan"),
        ("plan-reviewer", "gauntlet-plan-reviewer", "plan_review"),
        ("coder", "gauntlet-coder", "code"),
        ("code-reviewer", "gauntlet-code-reviewer", "review"),
    ]


@pytest.mark.parametrize("role", roles.ROLES, ids=lambda role: role.key)
def test_each_role_runs_on_a_model_role_of_the_models_file(role: roles.Role) -> None:
    assert role.model_role in models.ROLES


@pytest.mark.parametrize("role", roles.ROLES, ids=lambda role: role.key)
def test_no_role_can_start_subagents_of_its_own(role: roles.Role) -> None:
    assert "Agent" not in role.tools
    assert "Agent" in role.disallowed
    assert not set(role.tools) & set(role.disallowed)


@pytest.mark.parametrize(
    ("key", "tools", "writes"),
    [
        ("planner", ("Read", "Grep", "Glob", "Bash", "Edit", "Write"), (".gauntlet/plan.md",)),
        ("plan-reviewer", ("Read", "Grep", "Glob", "Bash"), ()),
        ("coder", ("Read", "Grep", "Glob", "Bash", "Edit", "Write", "NotebookEdit"), None),
        (
            "code-reviewer",
            ("Read", "Grep", "Glob", "Bash", "Edit", "Write"),
            (".gauntlet/review.json",),
        ),
    ],
)
def test_each_role_writes_only_its_own_files(
    key: str, tools: tuple[str, ...], writes: tuple[str, ...] | None
) -> None:
    role = roles.by_agent_type(f"gauntlet-{key}")
    assert role is not None
    assert (role.tools, role.writes) == (tools, writes)


def test_the_coder_runs_any_command_but_may_not_edit_the_plan_the_review_or_the_pr() -> None:
    coder = roles.by_agent_type("gauntlet-coder")
    assert coder is not None
    assert (coder.bash, coder.allowed) == ("denylist", ())
    assert coder.denied_writes == (".gauntlet/plan.md", ".gauntlet/review.json", ".gauntlet/pr.md")


def test_the_other_roles_run_only_listed_commands() -> None:
    allowed = {role.key: role.allowed for role in roles.ROLES if role.bash == "allowlist"}
    assert set(allowed) == {"planner", "plan-reviewer", "code-reviewer"}
    for listed in allowed.values():
        assert ("git", "diff") in listed
        assert ("gauntlet-next", "receipt", "record") in listed
        assert not any(
            prefix[:2] in (("git", "push"), ("gauntlet-next", "approve")) for prefix in listed
        )
    plan_gate = ("gauntlet-next", "gate", "--only", "plan")
    assert plan_gate in allowed["planner"] and plan_gate in allowed["plan-reviewer"]
    assert plan_gate not in allowed["code-reviewer"]
    assert ("gauntlet-next", "gate", "--only", "review-quotes") in allowed["code-reviewer"]
    assert ("gauntlet-next", "init-scan") in allowed["planner"]
    assert ("gauntlet-next", "init-scan") not in allowed["plan-reviewer"]


@pytest.mark.parametrize("agent_type", [None, "", "Explore", "gauntlet-qa", "Gauntlet-coder"])
def test_other_agent_types_have_no_role(agent_type: str | None) -> None:
    assert roles.by_agent_type(agent_type) is None


def test_gauntlets_state_and_hook_settings_are_protected() -> None:
    assert roles.RECORDS in roles.PROTECTED
    assert set(roles.PROTECTED) >= {
        ".gauntlet/approvals.json",
        "<git-common-dir>/gauntlet/**",
        "~/.claude/settings.json",
        "<main-checkout>/.claude/settings.local.json",
        ".claude/agents/gauntlet-*.md",
    }


def test_roles_assembles_the_four_colocated_tool_definitions() -> None:
    from gauntlet.agents.code_reviewer.tools import ROLE as code_reviewer
    from gauntlet.agents.coder.tools import ROLE as coder
    from gauntlet.agents.plan_reviewer.tools import ROLE as plan_reviewer
    from gauntlet.agents.planner.tools import ROLE as planner

    assert (planner, plan_reviewer, coder, code_reviewer) == roles.ROLES
    for role in roles.ROLES:
        assert roles.by_agent_type(role.agent_name) is role
