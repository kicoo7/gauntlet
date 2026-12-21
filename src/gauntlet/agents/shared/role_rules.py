from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Protocol

from gauntlet.agents.shared import commands, roles
from gauntlet.agents.shared.roles import Role
from gauntlet.core import approvals, git_ops
from gauntlet.core.errors import UsageError
from gauntlet.memory import story


class Call(Protocol):
    """The fields of the guard's hook call that the role rules read."""

    @property
    def root(self) -> Path: ...
    @property
    def tool(self) -> str | None: ...
    @property
    def input(self) -> Mapping[str, object]: ...
    @property
    def agent_type(self) -> str | None: ...
    @property
    def cwd(self) -> Path: ...
    @property
    def who(self) -> str: ...
    @property
    def command(self) -> str: ...


_EDITS = ("Edit", "Write", "NotebookEdit")
MAIN_WRITES = (roles.PR_FILE, roles.REVIEW_FILE)
_RECORD = ("receipt", "record")
_TO_CODER = "send the change to a gauntlet-coder subagent"


def _expand(given: str) -> Path:
    return Path(given).expanduser() if given == "~" or given.startswith("~/") else Path(given)


def _target(call: Call) -> str | None:
    """The edited file from the root of the checkout, or its absolute path outside it."""
    given = call.input.get("file_path") or call.input.get("notebook_path")
    if not isinstance(given, str):
        return None
    try:
        path, root = (call.cwd / _expand(given)).resolve(), call.root.resolve()
    except (OSError, RuntimeError, ValueError):
        return given
    return path.relative_to(root).as_posix() if path.is_relative_to(root) else str(path)


def _story_active(call: Call) -> bool:
    """HEAD is on a story branch whose plan the user approved, as the guard's `story_active`
    reads it (an unreadable approvals file counts as approved)."""
    branch = git_ops.current_branch(call.root)
    if branch is None or branch == (git_ops.origin_default_branch(call.root) or "main"):
        return False
    try:
        if approvals.load(call.root, branch).plan_hash is not None:
            return True
        return approvals.load(call.root, story.key(call.root, None)[0]).plan_hash is not None
    except UsageError:
        return True


def _in_paths(target: str, paths: Sequence[str]) -> bool:
    low = target.lower()
    return any(low == path.lower() for path in paths)


def _main_edit(call: Call, target: str) -> str | None:
    if _in_paths(target, MAIN_WRITES) or not _story_active(call):
        return None
    return f"edit {target} while a story is active: {_TO_CODER}"


def _role_edit(role: Role, target: str) -> str | None:
    if role.writes is None:
        if not _in_paths(target, role.denied_writes):
            return None
        return f"edit {target}: leave it to its role, or record a plan-blocker receipt"
    if _in_paths(target, role.writes):
        return None
    allowed = f"edit {' or '.join(role.writes)} only" if role.writes else "edit no file"
    return f"edit {target}: {allowed}, and report the rest to the orchestrator"


def _edit_rule(call: Call, role: Role | None) -> str | None:
    target = _target(call)
    if target is None:
        return None
    return _main_edit(call, target) if role is None else _role_edit(role, target)


def _is_record(cmd: commands.Command) -> bool:
    return cmd.program == "gauntlet-next" and cmd.args[:2] == _RECORD


def _flag_values(args: Sequence[str], name: str) -> list[str]:
    found: list[str] = []
    for i, tok in enumerate(args):
        if tok == name:
            found.append(args[i + 1] if i + 1 < len(args) else "")
        elif tok.startswith(f"{name}="):
            found.append(tok[len(name) + 1 :])
    return found


def _records_other(cmd: commands.Command, key: str) -> bool:
    return _is_record(cmd) and _flag_values(cmd.args, "--role") != [key]


def _words(cmd: commands.Command) -> tuple[str, ...]:
    return ("git", cmd.git_sub or "") if cmd.program == "git" else (cmd.program, *cmd.args)


def _matches_prefix(cmd: commands.Command, prefix: tuple[str, ...]) -> bool:
    if prefix[:3] == ("gauntlet-next", "gate", "--only"):
        return (
            cmd.program == "gauntlet-next"
            and cmd.args[:1] == ("gate",)
            and "--hook" not in cmd.args
            and _flag_values(cmd.args, "--only") == [prefix[3]]
        )
    return _words(cmd)[: len(prefix)] == prefix


def _listed(cmd: commands.Command, allowed: Sequence[tuple[str, ...]]) -> bool:
    return any(_matches_prefix(cmd, prefix) for prefix in allowed)


def _allowlist(call: Call, role: Role) -> str | None:
    cmd = commands.one_command(call.command)
    if cmd is None or cmd.unknown or commands.gadget(cmd) or not _listed(cmd, role.allowed):
        return "run this command: run one command the role allows per call, with no shell operator"
    if _records_other(cmd, role.key):
        return f"record a receipt for another role: pass --role {role.key}"
    return None


def _denylist(call: Call, role: Role) -> str | None:
    for cmd in commands.split(call.command):
        if commands.is_push(cmd, call.root) or cmd.program == "gh":
            return "push or run gh: report to the orchestrator, which pushes after the review"
        if _records_other(cmd, role.key):
            return f"record a receipt for another role: pass --role {role.key}"
    return None


def _main_bash(call: Call) -> str | None:
    records = any(_is_record(cmd) for cmd in commands.split(call.command))
    if not records or not _story_active(call):
        return None
    return "record a receipt while a story is active: the role subagent records its own"


def _tool_denied(role: Role | None, tool: str | None) -> str | None:
    if role is None or tool in role.tools:
        return None
    name = tool or "an unnamed tool"
    return f"use {name}: this role may use {', '.join(role.tools)} only"


def _unreadable(call: Call) -> bool:
    return any(cmd.unreadable for cmd in commands.split(call.command))


def _bash_rule(call: Call, role: Role | None) -> str | None:
    if role is not None and role.bash == "allowlist":
        return _allowlist(call, role)
    if _unreadable(call):
        return commands.UNREADABLE
    return _main_bash(call) if role is None else _denylist(call, role)


def _rule_denial(call: Call, role: Role | None) -> str | None:
    if call.tool in _EDITS:
        return _edit_rule(call, role) or _tool_denied(role, call.tool)
    if call.tool == "Bash":
        return _bash_rule(call, role)
    return _tool_denied(role, call.tool)


def role_rule(call: Call) -> str | None:
    """What a role may edit and run: the Planner and the reviewers their own files and listed
    read-only commands, the Coder anything but the push, gh and others' files and receipts, and
    the main agent on an active story only the PR text and the review file."""
    denial = _rule_denial(call, roles.by_agent_type(call.agent_type))
    return f"{call.who} may not {denial}" if denial else None
