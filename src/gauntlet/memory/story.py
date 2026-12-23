from pathlib import Path

from gauntlet.core import caps, git_ops
from gauntlet.core.errors import UsageError


def key(root: Path, part: int | None = None) -> tuple[str, int]:
    if not (branch := git_ops.current_branch(root)):
        raise UsageError("HEAD is on no branch", "switch to the story branch and run again")
    return caps.kept_for(root, caps.committed(root).base, branch, part, refuse_copy=False)
