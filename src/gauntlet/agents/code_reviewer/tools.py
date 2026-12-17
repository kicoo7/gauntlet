from gauntlet.agents.shared.role_spec import GIT_READ, RECORD_CMDS, REVIEW_FILE, Role

ROLE = Role(
    key="code-reviewer",
    agent_name="gauntlet-code-reviewer",
    model_role="review",
    tools=("Read", "Grep", "Glob", "Bash", "Edit", "Write"),
    disallowed=("Agent", "NotebookEdit"),
    writes=(REVIEW_FILE,),
    denied_writes=(),
    bash="allowlist",
    allowed=(*GIT_READ, *RECORD_CMDS, ("gauntlet-next", "gate", "--only", "review-quotes")),
)
