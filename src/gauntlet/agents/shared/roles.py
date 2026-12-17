from dataclasses import dataclass


@dataclass(frozen=True)
class Role:
    """A role subagent. `writes` lists the only files it may edit; None lets it edit any file
    outside `PROTECTED` and `denied_writes`. With `bash` "allowlist" it may run only the
    command prefixes in `allowed`."""

    key: str
    agent_name: str
    model_role: str
    tools: tuple[str, ...]
    disallowed: tuple[str, ...]
    writes: tuple[str, ...] | None
    denied_writes: tuple[str, ...]
    bash: str
    allowed: tuple[tuple[str, ...], ...]


PLAN_FILE, REVIEW_FILE, PR_FILE = ".gauntlet/plan.md", ".gauntlet/review.json", ".gauntlet/pr.md"
_EDITS = ("Edit", "Write", "NotebookEdit")
_GIT = tuple(("git", sub) for sub in ("diff", "log", "show", "status", "rev-parse", "merge-base"))
_RECORD = (
    *(("gauntlet-next", "episode", act) for act in ("add", "list")),
    ("gauntlet-next", "receipt", "record"),
)
_PLAN_GATE = ("gauntlet-next", "gate", "--only", "plan")
_SCANS = tuple(
    ("gauntlet-next", name) for name in ("exclude-local", "init-scan", "check-freshness")
)


def _role(
    key: str, model_role: str, writes: tuple[str, ...] | None, allowed: tuple[tuple[str, ...], ...]
) -> Role:
    """The Coder (`writes` None) runs Bash on a deny list; the other roles on `allowed`."""
    edits = _EDITS if writes is None else _EDITS[:2] if writes else ()
    disallowed = ("Agent", *sorted(set(_EDITS) - set(edits)))
    denied = (PLAN_FILE, REVIEW_FILE, PR_FILE) if writes is None else ()
    bash = "denylist" if writes is None else "allowlist"
    tools = ("Read", "Grep", "Glob", "Bash", *edits)
    return Role(
        key, f"gauntlet-{key}", model_role, tools, disallowed, writes, denied, bash, allowed
    )


ROLES = (
    _role("planner", "plan", (PLAN_FILE,), (*_GIT, *_RECORD, _PLAN_GATE, *_SCANS)),
    _role("plan-reviewer", "review", (), (*_GIT, *_RECORD, _PLAN_GATE)),
    _role("coder", "code", None, ()),
    _role(
        "code-reviewer",
        "review",
        (REVIEW_FILE,),
        (*_GIT, *_RECORD, ("gauntlet-next", "gate", "--only", "review-quotes")),
    ),
)

# "~" is the home folder, "<git-common-dir>" the clone's git folder and "<main-checkout>" the
# checkout that holds it; any other path lies in the checkout of the tool call.
RECORDS = "~/.gauntlet/records/**"
PROTECTED = (
    ".gauntlet/approvals.json",
    "<git-common-dir>/gauntlet/**",
    RECORDS,
    ".claude/settings.json",
    ".claude/settings.local.json",
    "<main-checkout>/.claude/settings.local.json",
    "~/.claude/settings.json",
    ".claude/agents/gauntlet-*.md",
)


def by_agent_type(agent_type: str | None) -> Role | None:
    """The role whose subagent has this type; None for the main agent and other subagents."""
    return next((role for role in ROLES if role.agent_name == agent_type), None)
