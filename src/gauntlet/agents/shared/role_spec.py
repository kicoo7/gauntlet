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


PLAN_FILE = ".gauntlet/plan.md"
REVIEW_FILE = ".gauntlet/review.json"
PR_FILE = ".gauntlet/pr.md"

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

GIT_READ = tuple(
    ("git", sub) for sub in ("diff", "log", "show", "status", "rev-parse", "merge-base")
)
RECORD_CMDS = (
    *(("gauntlet-next", "episode", act) for act in ("add", "list")),
    ("gauntlet-next", "receipt", "record"),
    ("gauntlet-next", "receipt", "plan-status"),
    ("gauntlet-next", "memory", "recall"),
)
PLAN_GATE = ("gauntlet-next", "gate", "--only", "plan")
SCAN_CMDS = tuple(
    ("gauntlet-next", name) for name in ("exclude-local", "init-scan", "check-freshness")
)
