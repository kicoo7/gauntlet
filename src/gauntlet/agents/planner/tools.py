from gauntlet.agents.shared.role_spec import (
    GIT_READ,
    PLAN_FILE,
    PLAN_GATE,
    RECORD_CMDS,
    SCAN_CMDS,
    Role,
)

ROLE = Role(
    key="planner",
    agent_name="gauntlet-planner",
    model_role="plan",
    tools=("Read", "Grep", "Glob", "Bash", "Edit", "Write"),
    disallowed=("Agent", "NotebookEdit"),
    writes=(PLAN_FILE,),
    denied_writes=(),
    bash="allowlist",
    allowed=(*GIT_READ, *RECORD_CMDS, PLAN_GATE, *SCAN_CMDS),
)
