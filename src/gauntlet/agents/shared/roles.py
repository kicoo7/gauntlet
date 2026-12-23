import importlib.resources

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
from gauntlet.core.errors import UsageError

__all__ = [
    "PLAN_FILE",
    "PROTECTED",
    "PR_FILE",
    "RECORDS",
    "REVIEW_FILE",
    "ROLES",
    "ROLE_KEYS",
    "Role",
    "by_agent_type",
    "read_prompt",
]

ROLES: tuple[Role, ...] = (PLANNER, PLAN_REVIEWER, CODER, CODE_REVIEWER)
ROLE_KEYS: tuple[str, ...] = tuple(role.key for role in ROLES)


def by_agent_type(agent_type: str | None) -> Role | None:
    """The role whose subagent has this type; None for the main agent and other subagents."""
    return next((role for role in ROLES if role.agent_name == agent_type), None)


def read_prompt(role_key: str) -> str:
    """Return the packaged prompt.md text for a known role key; fail closed on any other key."""
    if role_key not in ROLE_KEYS:
        valid = ", ".join(ROLE_KEYS)
        raise UsageError(
            f"unknown role '{role_key}' (valid roles: {valid})",
            f"pass one of {valid} to prompt",
        )
    folder = importlib.resources.files("gauntlet.agents").joinpath(role_key.replace("-", "_"))
    return folder.joinpath("prompt.md").read_text(encoding="utf-8")
