from gauntlet.agents.code_reviewer.tools import ROLE as CODE_REVIEWER
from gauntlet.agents.coder.tools import ROLE as CODER
from gauntlet.agents.plan_reviewer.tools import ROLE as PLAN_REVIEWER
from gauntlet.agents.planner.tools import ROLE as PLANNER
from gauntlet.agents.shared.role_spec import (
    PLAN_FILE,
    PR_FILE,
    PROTECTED,
    RECORDS,
    REVIEW_FILE,
    Role,
)

__all__ = [
    "PLAN_FILE",
    "PROTECTED",
    "PR_FILE",
    "RECORDS",
    "REVIEW_FILE",
    "ROLES",
    "Role",
    "by_agent_type",
]

ROLES: tuple[Role, ...] = (PLANNER, PLAN_REVIEWER, CODER, CODE_REVIEWER)


def by_agent_type(agent_type: str | None) -> Role | None:
    """The role whose subagent has this type; None for the main agent and other subagents."""
    return next((role for role in ROLES if role.agent_name == agent_type), None)
