from gauntlet.agents.shared.role_spec import PLAN_FILE, PR_FILE, REVIEW_FILE, Role

ROLE = Role(
    key="coder",
    agent_name="gauntlet-coder",
    model_role="code",
    tools=("Read", "Grep", "Glob", "Bash", "Edit", "Write", "NotebookEdit"),
    disallowed=("Agent",),
    writes=None,
    denied_writes=(PLAN_FILE, REVIEW_FILE, PR_FILE),
    bash="denylist",
    allowed=(),
)
