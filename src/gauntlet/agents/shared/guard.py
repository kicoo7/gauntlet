import argparse
import fnmatch
import json
import re
import shlex
import sys
from collections.abc import Callable, Mapping, Sequence
from contextlib import suppress
from pathlib import Path
from typing import NamedTuple, cast

from gauntlet.agents.shared import commands, contracts, records, roles
from gauntlet.agents.shared.role_rules import role_rule
from gauntlet.core import approvals, config, git_ops, state
from gauntlet.core.errors import EXIT_OK, UsageError
from gauntlet.gate.protocol import plan as plan_file
from gauntlet.memory import episodes, recall, story

PREFIX = "gauntlet-next guard: "
BLOCK, MAX_PAYLOAD, GO_ON = 2, 1 << 20, "go on"
_HOME_VAR = re.compile(r"\$\{HOME\}|\$HOME(?![A-Za-z0-9_])")
_SETTINGS = ("user_settings", "project_settings", "local_settings")
_VERBS: dict[str | None, str] = {"Bash": "run a command that names"}
_REVIEWERS = ("gauntlet-plan-reviewer", "gauntlet-code-reviewer")
_OFF = " turns Gauntlet's hooks off"
_LEAVE = "only gauntlet-next commands change Gauntlet's records, approvals and hook settings"
_COMMIT_VALUED = frozenset("mFCctSu")
_HOOKS_PATH_SET = re.compile(r"(-c=?|--config-env=)?core\.hookspath=.*", re.IGNORECASE | re.DOTALL)


class Call(NamedTuple):
    """One hook payload. `input` is the tool's input for a tool event, else the payload."""

    root: Path
    event: str
    tool: str | None
    input: Mapping[str, object]
    agent_type: str | None
    agent_id: str | None
    session: str
    cwd: Path

    @property
    def who(self) -> str:
        return self.agent_type or "the main agent"

    @property
    def command(self) -> str:
        command = self.input.get("command")
        return command if isinstance(command, str) else ""


def _expand_path(text: str) -> Path:
    return Path(text).expanduser() if text == "~" or text.startswith("~/") else Path(text)


def _at(folder: Path, text: str) -> str:
    try:
        return str((folder / _expand_path(text)).resolve())
    except (OSError, RuntimeError, ValueError):
        return text


def _raw_patterns(root: Path, only: Sequence[str]) -> list[str]:
    common, main = git_ops.common_dir(root), records.main_checkout(root)
    places = {"~": Path.home(), "<git-common-dir>": common, "<main-checkout>": main}
    found: list[str] = []
    for pattern in only:
        head, _, rest = pattern.partition("/")
        found.append(_at(places[head], rest) if head in places else _at(root, pattern))
    return found


def _patterns(root: Path, only: Sequence[str]) -> list[str]:
    return [pattern.lower() for pattern in _raw_patterns(root, only)]


def _bash_needles(root: Path) -> list[str]:
    base = str(root.resolve()) + "/"
    found: list[str] = []
    for raw in _raw_patterns(root, roles.PROTECTED):
        prefix = raw.removesuffix("/**").split("*", 1)[0]
        found.append(prefix)
        if prefix.startswith(base):
            found.append(prefix.removeprefix(base))
    return found


def _words(line: str) -> list[str]:
    lexer = shlex.shlex(line.replace("\n", ";"), posix=True, punctuation_chars=True)
    lexer.whitespace_split, lexer.commenters = True, ""
    try:
        return list(lexer)
    except ValueError:
        return line.split()


def _bash_tokens(line: str) -> list[str]:
    tokens = list(_words(line))
    for cmd in commands.split(line):
        tokens.extend((cmd.program, *cmd.args))
    return tokens


def _named(line: str) -> list[str]:
    home = str(Path.home())
    texts = [text for word in _bash_tokens(line) for text in (word, word.partition("=")[2]) if text]
    return [_HOME_VAR.sub(lambda _: home, text) for text in texts]


def _targets(call: Call) -> list[str]:
    texts: list[object] = []
    if call.tool == "Bash":
        texts = list(_named(call.command))
    elif call.tool in ("Edit", "Write", "NotebookEdit", "Read"):
        texts = [call.input.get("file_path"), call.input.get("notebook_path")]
    return [_at(call.cwd, text) for text in texts if isinstance(text, str)]


def _matches(path: str, patterns: Sequence[str]) -> bool:
    low = path.lower()
    return any(fnmatch.fnmatchcase(low, p) or low == p.removesuffix("/**") for p in patterns)


def _find_hit(call: Call, targets: Sequence[str]) -> str | None:
    patterns = _patterns(call.root, (roles.RECORDS,) if call.tool == "Read" else roles.PROTECTED)
    if hit := next((path for path in targets if _matches(path, patterns)), None):
        return hit
    if call.tool == "Bash":
        return commands.names_path(call.command, _bash_needles(call.root))
    return None


def protected_paths(call: Call) -> str | None:
    """Edits of Gauntlet's records, approvals and hook settings, Reads of the hook records and
    Bash commands that name any of them, after `..` and links are resolved."""
    targets = _targets(call)
    if not targets or (hit := _find_hit(call, targets)) is None:
        return None
    verb = _VERBS.get(call.tool, f"use {call.tool} on")
    return f"{call.who} may not {verb} {hit}: {_LEAVE}; ask the user if one must"


def _short_n(tok: str) -> bool:
    """A single-dash token of `git commit` whose `-n` comes before any option taking a value."""
    if not tok.startswith("-") or tok.startswith("--"):
        return False
    flags = tok[1:]
    return "n" in flags and not any(ch in _COMMIT_VALUED for ch in flags[: flags.index("n")])


def _no_verify(cmd: commands.Command) -> bool:
    if any(len(tok) >= 6 and "--no-verify".startswith(tok) for tok in cmd.args):
        return True
    return cmd.git_sub == "commit" and any(_short_n(tok) for tok in cmd.args)


def _hooks_path(cmd: commands.Command) -> bool:
    if any(_HOOKS_PATH_SET.fullmatch(tok) for tok in commands.git_options(cmd.args)):
        return True
    return cmd.git_sub == "config" and any(tok.lower() == "core.hookspath" for tok in cmd.args)


def _skips_hooks(cmd: commands.Command) -> str | None:
    if cmd.program != "git":
        return None
    if _no_verify(cmd):
        return "skip git hooks with --no-verify: run it without and fix what the hook reports"
    if _hooks_path(cmd):
        return "skip git hooks with core.hooksPath: leave it alone and fix what the hook reports"
    return None


def _forbidden_git_or_gh(cmd: commands.Command) -> str | None:
    if cmd.program == "gh" and cmd.args[:2] == ("pr", "merge"):
        return "merge a pull request: leave the merge to the user"
    return _skips_hooks(cmd)


def _forbidden(cmd: commands.Command) -> str | None:
    if cmd.unreadable:
        return commands.UNREADABLE
    if cmd.program == "gauntlet-next":
        if cmd.args[:1] == ("approve",):
            typed = shlex.join(["gauntlet-next", *cmd.args])
            return f"run {typed}: show the finding and ask the user to type {typed} themselves"
        if cmd.args[:1] == ("guard",):
            return "run gauntlet-next guard: leave the hook to Claude Code"
    return _forbidden_git_or_gh(cmd)


def never_by_agent(call: Call) -> str | None:
    """What only the user or the host does: `gauntlet-next approve`, running the guard by hand,
    merging a pull request and skipping git hooks. A line the guard cannot read is refused too,
    with or without an active story."""
    found = (_forbidden(cmd) for cmd in commands.split(call.command)) if call.tool == "Bash" else ()
    denial = next((what for what in found if what), None)
    return f"{call.who} may not {denial}" if denial else None


def _is_push_or_pr(cmd: commands.Command, root: Path) -> bool:
    if cmd.unreadable or commands.is_push(cmd, root):
        return True
    return cmd.program == "gh" and cmd.args[:2] in (("pr", "create"), ("pr", "ready"))


def push_rule(call: Call) -> str | None:
    if call.tool != "Bash" or not story_active(call.root):
        return None
    if not any(_is_push_or_pr(cmd, call.root) for cmd in commands.split(call.command)):
        return None
    reason = contracts.before_push(call.root)
    return f"{call.who} may not push or open a pull request: {reason}" if reason else None


def _is_reviewer_target(root: Path, target: str) -> bool:
    if target.startswith(_REVIEWERS):
        return True
    return any(e.agent_type in _REVIEWERS and e.agent_id == target for e in records.events(root))


def resume_rule(call: Call) -> str | None:
    if call.tool != "SendMessage":
        return None
    target = call.input.get("to")
    if isinstance(target, str) and target and _is_reviewer_target(call.root, target):
        return f"{call.who} may not resume reviewer {target}: start a fresh reviewer subagent"
    return None


PRE_TOOL_RULES: tuple[Callable[[Call], str | None], ...] = (
    protected_paths,
    role_rule,
    never_by_agent,
    push_rule,
    resume_rule,
)


def _head(root: Path) -> str | None:
    out = git_ops.try_git("rev-parse", "--verify", "--quiet", "HEAD", cwd=root)
    return out.strip() if out else None


def _event(
    call: Call,
    kind: str,
    plan_hash: str | None = None,
    commits: object = (),
    role: str | None = None,
    verdict: str | None = None,
    tool: str | None = None,
) -> None:
    branch, head = git_ops.current_branch(call.root), _head(call.root)
    who = (call.session, call.agent_id, call.agent_type)
    found = cast(tuple[tuple[str, str], ...], commits)
    records.append(
        call.root,
        records.Event(state.now(), kind, *who, branch, head, plan_hash, found, role, verdict, tool),
    )


def _receipt_verdict(role: roles.Role, line: str) -> str | None:
    cmd = commands.one_command(line)
    if (
        cmd is None
        or cmd.unknown
        or (cmd.program, *cmd.args[:2]) != ("gauntlet-next", "receipt", "record")
    ):
        return None
    verdict = commands.flag(cmd.args, "verdict")
    allowed = episodes.VERDICTS.get(role.key, ())
    return verdict if commands.flag(cmd.args, "role") == role.key and verdict in allowed else None


def record_receipt(call: Call) -> None:
    if (role := roles.by_agent_type(call.agent_type)) is None:
        return
    if verdict := _receipt_verdict(role, call.command):
        _event(call, "receipt", _plan_hash(call.root), role=role.key, verdict=verdict)


def _plan_hash(root: Path) -> str | None:
    cur = git_ops.current_branch(root)
    found = plan_file.read(root, cur)
    if not isinstance(found, plan_file.Plan) and cur:
        try:
            found = plan_file.read(root, story.key(root, None)[0])
        except UsageError:
            return None
    return found.content_hash if isinstance(found, plan_file.Plan) else None


def record_subagent(call: Call, kind: str) -> None:
    """The `start` or `stop` of a role subagent; a `stop` holds the plan's content hash."""
    if roles.by_agent_type(call.agent_type) is None:
        return
    _event(call, kind, _plan_hash(call.root) if kind == "stop" else None)


def _since(root: Path, branch: str) -> str | None:
    last = records.last_head(root, branch)
    if last and git_ops.try_git("merge-base", "--is-ancestor", last, "HEAD", cwd=root) is not None:
        return last
    default = git_ops.origin_default_branch(root) or "main"
    for ref in (f"refs/remotes/origin/{default}", f"refs/heads/{default}"):
        found = git_ops.try_git("merge-base", "HEAD", ref, cwd=root)
        if found:
            return found.strip()
    return None


def _new_commits(root: Path, start: str, head: str) -> tuple[tuple[str, str], ...]:
    options = ("--no-merges", "--reverse", "-p", "--no-color", "--no-ext-diff", "--no-textconv")
    log = git_ops.git("log", *options, "--format=commit %H", f"{start}..{head}", cwd=root)
    shas = [line.removeprefix("commit ") for line in log.splitlines() if line.startswith("commit ")]
    lines = git_ops.git("patch-id", "--stable", cwd=root, stdin=log).splitlines()
    patch_ids = {commit: patch for patch, commit in (line.split() for line in lines)}
    return tuple((sha, patch_ids.get(sha, "")) for sha in shas)


def record_commits(call: Call) -> None:
    """Every commit the branch gained since the guard last looked, under the caller's agent
    type (None: the main agent). After a rewrite the branch's commits are listed again."""
    branch, head = git_ops.current_branch(call.root), _head(call.root)
    if branch is None or head is None:
        return
    start = _since(call.root, branch)
    if start is None:
        return
    found = () if start == head else _new_commits(call.root, start, head)
    if found:
        _event(call, "commits", commits=found)
    records.set_head(call.root, branch, head)


def config_change(call: Call) -> str | None:
    """Refuses to reload a settings file that turns every hook off, or the installed settings
    file once Gauntlet's hook entries in it changed."""
    source, given = call.input.get("source"), call.input.get("file_path")
    if source not in _SETTINGS:
        return None
    files = records.settings_files(call.root)
    path = (
        call.cwd / _expand_path(given)
        if isinstance(given, str) and given
        else files[_SETTINGS.index(cast(str, source))]
    )
    changed = _entries_changed(path, records.read_install(call.root))
    return f"{path}{_OFF}" if records.hooks_disabled([path]) or changed else None


def _entries_changed(path: Path, install: records.Install | None) -> bool:
    return (
        install is not None
        and _at(path, "") == _at(Path(install.settings_file), "")
        and records.hooks_digest(path, install.command) != install.hooks
    )


def story_active(root: Path) -> bool:
    """HEAD is on a branch other than the default branch and the user approved its plan. An
    approvals file that cannot be read counts as approved."""
    branch = git_ops.current_branch(root)
    if branch is None or branch == (git_ops.origin_default_branch(root) or "main"):
        return False
    try:
        if approvals.load(root, branch).plan_hash is not None:
            return True
        return approvals.load(root, story.key(root, None)[0]).plan_hash is not None
    except UsageError:
        return True


def _texts(payload: Mapping[str, object]) -> dict[str, str]:
    return {key: value for key, value in payload.items() if isinstance(value, str) and value}


def _call(payload: Mapping[str, object]) -> Call:
    text = _texts(payload)
    if "hook_event_name" not in text or "cwd" not in text:
        raise UsageError("the hook payload names no event or no folder")
    tool_input = payload.get("tool_input")
    found = cast(Mapping[str, object], tool_input) if isinstance(tool_input, dict) else payload
    root, cwd = config.repo_root(Path(text["cwd"])), Path(text["cwd"])
    who = (text.get("agent_type"), text.get("agent_id"), text.get("session_id", ""))
    return Call(root, text["hook_event_name"], text.get("tool_name"), found, *who, cwd)


def _log_tool_event(call: Call, kind: str) -> None:
    role = roles.by_agent_type(call.agent_type)
    with suppress(OSError, UsageError):
        _event(call, kind, role=role.key if role else None, tool=call.tool)


def _pre_tool(call: Call) -> tuple[int, str, str]:
    denial = next((found for rule in PRE_TOOL_RULES if (found := rule(call))), None)
    if not denial:
        return EXIT_OK, "", GO_ON
    _log_tool_event(call, "denial")
    return BLOCK, denial, denial.rpartition(": ")[2]


def _config(call: Call) -> tuple[int, str, str]:
    refused = config_change(call)
    if refused is None:
        return EXIT_OK, "", GO_ON
    return BLOCK, refused, f"undo the change in {refused.removesuffix(_OFF)}, or ask the user"


def _post_bash(call: Call) -> None:
    record_commits(call)
    record_receipt(call)


def _post_tool_failure(call: Call) -> tuple[int, str, str]:
    if call.tool == "Bash":
        record_commits(call)
    _log_tool_event(call, "failure")
    return EXIT_OK, "", GO_ON


def _context_for(call: Call, role_key: str) -> str:
    with suppress(UsageError, OSError, UnicodeDecodeError):
        return recall.for_role(call.root, role_key)
    return ""


def _subagent_start(call: Call) -> tuple[int, str, str]:
    if (role := roles.by_agent_type(call.agent_type)) is not None:
        if text := _context_for(call, role.key):
            answer = {
                "hookSpecificOutput": {
                    "hookEventName": "SubagentStart",
                    "additionalContext": text,
                }
            }
            print(json.dumps(answer))
        record_subagent(call, "start")
    return EXIT_OK, "", GO_ON


def _record(call: Call) -> tuple[int, str, str]:
    if call.event == "PostToolUse" and call.tool == "Bash":
        _post_bash(call)
    elif call.event == "SubagentStop" and roles.by_agent_type(call.agent_type):
        record_commits(call)
        record_subagent(call, "stop")
    return EXIT_OK, "", GO_ON


_ANSWERS: dict[str, Callable[[Call], tuple[int, str, str]]] = {
    "PreToolUse": _pre_tool,
    "ConfigChange": _config,
    "PostToolUseFailure": _post_tool_failure,
    "SubagentStart": _subagent_start,
}


def handle(payload: Mapping[str, object]) -> tuple[int, str, str]:
    """(exit code, stderr line, next step) for one hook payload."""
    call = _call(payload)
    return _ANSWERS.get(call.event, _record)(call)


def add_arguments(parser: argparse.ArgumentParser) -> None:
    parser.description = "Record or refuse the one Claude Code hook call read from stdin."


def run(args: argparse.Namespace) -> tuple[int, str]:
    data = sys.stdin.buffer.read(MAX_PAYLOAD + 1)
    try:
        payload = cast(object, json.loads(data)) if len(data) <= MAX_PAYLOAD else None
        if not isinstance(payload, dict):
            raise UsageError("the hook payload is not a JSON object of at most 1 MiB")
        code, line, next_step = handle(cast(dict[str, object], payload))
    except Exception as error:
        code, line = EXIT_OK, f"warning: {error}; nothing recorded"
        next_step = "go on; role-receipts will fail without the record"
    if line:
        print(PREFIX + line, file=sys.stderr)
    return code, next_step
