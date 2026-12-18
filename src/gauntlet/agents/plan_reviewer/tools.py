from gauntlet.agents.shared.role_spec import GIT_READ, PLAN_GATE, RECORD_CMDS, Role

ROLE = Role(
    key="plan-reviewer",
    agent_name="gauntlet-plan-reviewer",
    model_role="plan_review",
    tools=("Read", "Grep", "Glob", "Bash"),
    disallowed=("Agent", "Edit", "NotebookEdit", "Write"),
    writes=(),
    denied_writes=(),
    bash="allowlist",
    allowed=(*GIT_READ, *RECORD_CMDS, PLAN_GATE),
)
