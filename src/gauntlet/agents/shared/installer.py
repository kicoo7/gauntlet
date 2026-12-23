import argparse
import hashlib
import importlib.resources
import json
import os
import shlex
import shutil
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any, cast

from gauntlet.agents.shared import records
from gauntlet.agents.shared.roles import ROLES, Role
from gauntlet.core import atomic, config, git_ops, models, state
from gauntlet.core.config import Config
from gauntlet.core.errors import EXIT_ASK_USER, EXIT_OK, UsageError

HOST = "claude-code"
EVENTS = (
    ("SubagentStart", "^gauntlet-"),
    ("SubagentStop", "^gauntlet-"),
    ("PostToolUse", "Bash"),
    ("PostToolUseFailure", ".*"),
    ("PreToolUse", ".*"),
    ("ConfigChange", "user_settings|project_settings|local_settings"),
)
EXCLUDED = ("/.claude/agents/gauntlet-*.md", "/.claude/settings.local.json")
_JOBS = {
    "planner": "writes .gauntlet/plan.md for one story",
    "plan-reviewer": "reviews .gauntlet/plan.md in a fresh context",
    "coder": "implements one part of the approved plan, tests first",
    "code-reviewer": "reviews or verifies one part's diff in a fresh context",
}
_SKILLS = {"planner": "gauntlet-plan", "coder": "gauntlet-code", "code-reviewer": "gauntlet-retro"}
_RESTART = (
    "restart the Claude Code session so the hooks and the gauntlet agents load, then run the "
    "gauntlet-run skill; run install-agents again in every worktree a story uses"
)


@dataclass(frozen=True)
class AgentFile:
    path: Path
    text: str
    sha256: str


@dataclass(frozen=True)
class InstallPlan:
    """The agent files and the settings file `install-agents` writes, and what to tell."""

    agents: tuple[AgentFile, ...]
    settings_file: Path
    settings_text: str
    command: str
    notes: tuple[str, ...]


def _sha(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()


def _prompt(role: Role) -> str:
    folder = importlib.resources.files("gauntlet.agents").joinpath(role.key.replace("-", "_"))
    try:
        return folder.joinpath("prompt.md").read_text(encoding="utf-8")
    except FileNotFoundError:
        return f"Follow the protocol the orchestrator gives you as Gauntlet's {role.key}.\n"


def frontmatter(role: Role, form: Mapping[str, str], max_turns: int) -> str:
    lines = [
        f"name: {role.agent_name}",
        f"description: Gauntlet's {role.key}: {_JOBS[role.key]}. Started by gauntlet-run.",
        f"tools: {', '.join(role.tools)}",
        f"disallowedTools: {', '.join(role.disallowed)}",
        f"model: {form.get('model', models.INHERIT)}",
    ]
    if "effort" in form:
        lines.append(f"effort: {form['effort']}")
    lines.append(f"maxTurns: {max_turns}")
    if role.key in _SKILLS:
        lines.append(f"skills:\n  - {_SKILLS[role.key]}")
    return "---\n" + "\n".join(lines) + "\n---\n"


def _dict(value: object) -> dict[str, Any]:
    return cast(dict[str, Any], value) if isinstance(value, dict) else {}


def _is_guard(handler: object) -> bool:
    command = _dict(handler).get("command")
    program, _, rest = command.rpartition(" ") if isinstance(command, str) else ("", "", "")
    return rest == "guard" and Path(program.strip("'")).name == "gauntlet-next"


def _others(handlers: list[Any]) -> list[Any]:
    return [handler for handler in handlers if not _is_guard(handler)]


def _without_guard(groups: list[Any]) -> list[Any]:
    kept: list[Any] = []
    for group in groups:
        handlers = cast(list[Any], _dict(group).get("hooks", []))
        rest = _others(handlers)
        if handlers and not rest:
            continue
        kept.append(group if len(rest) == len(handlers) else {**group, "hooks": rest})
    return kept


def _hooks_ok(data: object) -> bool:
    hooks = _dict(data).get("hooks", {})
    lists = all(isinstance(groups, list) for groups in _dict(hooks).values())
    return isinstance(data, dict) and isinstance(hooks, dict) and lists


def _loaded(existing: str | None) -> dict[str, Any]:
    try:
        data: object = json.loads(existing) if existing and existing.strip() else {}
    except ValueError:
        data = None
    if _hooks_ok(data):
        return _dict(data)
    raise UsageError(
        "the local Claude Code settings file is not a JSON object whose hooks map events to lists",
        "show the user the settings file and ask them to fix it, then run install-agents again",
    )


def merge_settings(existing: str | None, command: str) -> str:
    """The settings with the guard's hook entries of each event in place of any earlier ones,
    every other key and hook kept."""
    data = _loaded(existing)
    hooks = cast(dict[str, list[Any]], data.setdefault("hooks", {}))
    for event, matcher in EVENTS:
        handler = {"type": "command", "command": command}
        hooks[event] = [
            *_without_guard(hooks.get(event, [])),
            {"matcher": matcher, "hooks": [handler]},
        ]
    return json.dumps(data, indent=2) + "\n"


def plan_install(
    root: Path, settings: Config, forms: Mapping[str, Mapping[str, str]], command: str
) -> InstallPlan:
    agents: list[AgentFile] = []
    for role in ROLES:
        head = frontmatter(
            role, forms.get(role.model_role, {}), settings.agents.max_turns[role.key]
        )
        text = f"{head}\n{_prompt(role)}"
        agents.append(
            AgentFile(root / ".claude/agents" / f"{role.agent_name}.md", text, _sha(text))
        )
    settings_file = records.settings_files(root)[2]
    existing = settings_file.read_text(encoding="utf-8") if settings_file.exists() else None
    kept = [role.agent_name for role in ROLES if "model" not in forms.get(role.model_role, {})]
    notes = tuple(f"{name} keeps the session model" for name in kept)
    return InstallPlan(
        tuple(agents), settings_file, merge_settings(existing, command), command, notes
    )


def _changed(root: Path, plan: InstallPlan) -> list[str]:
    """The agent files edited since the last install that this one would overwrite."""
    found = records.read_install(root)
    known: Mapping[str, str] = found.files if found else {}
    return [
        str(agent.path)
        for agent in plan.agents
        if agent.path.exists()
        and _sha(agent.path.read_text(encoding="utf-8"))
        not in (agent.sha256, known.get(str(agent.path)))
    ]


def install(root: Path, plan: InstallPlan, force: bool) -> list[str]:
    """Writes the plan and the install record; returns the edited agent files it refused to
    overwrite without `force` instead."""
    changed = [] if force else _changed(root, plan)
    if changed:
        return changed
    git_ops.exclude_local_paths(root, EXCLUDED)
    for agent in plan.agents:
        atomic.write(agent.path, agent.text)
    atomic.write(plan.settings_file, plan.settings_text)
    files = {str(agent.path): agent.sha256 for agent in plan.agents}
    digest = records.hooks_digest(plan.settings_file, plan.command) or ""
    install_record = records.Install(
        state.now(), plan.command, str(plan.settings_file), files, digest
    )
    records.write_install(root, install_record)
    return []


def add_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--model", metavar="ID", help="the model ID of the session")
    parser.add_argument("--family", metavar="NAME", help="the model family of the session")
    parser.add_argument("--host", default=HOST, help="the host: only claude-code has hooks")
    parser.add_argument("--dry-run", action="store_true", help="print the files, write nothing")
    parser.add_argument("--force", action="store_true", help="overwrite edited agent files")


def _check_host(host: str) -> None:
    if host != HOST:
        raise UsageError(
            f"--host {host} gets no hooks: only claude-code reports which subagent acted",
            "this host runs on agent-written receipts: record them with "
            "gauntlet-next receipt record",
        )


def _command() -> str:
    found = shutil.which("gauntlet-next")
    if found is None:
        raise UsageError(
            "gauntlet-next is not on PATH, so Claude Code could not run its hook",
            "install gauntlet-next on PATH, then run install-agents again",
        )
    return f"{shlex.quote(os.path.abspath(found))} guard"


def _show(plan: InstallPlan) -> None:
    for agent in plan.agents:
        print(f"# {agent.path}\n{agent.text}")
    print(f"# {plan.settings_file}\n{plan.settings_text}")


def run(args: argparse.Namespace) -> tuple[int, str]:
    _check_host(args.host)
    models.ensure_host_runs(args.model, args.family, HOST)
    command, root = _command(), config.repo_root()
    forms = models.resolve(args.model, args.family, HOST)
    plan = plan_install(root, config.load(root), forms, command)
    if args.dry_run:
        _show(plan)
    elif changed := install(root, plan, args.force):
        return EXIT_ASK_USER, (
            f"stop and ask the user whether to overwrite {', '.join(changed)}, and to run the "
            "command with --force in their own terminal when they agree"
        )
    for note in plan.notes:
        print(f"note: {note}")
    return (
        EXIT_OK,
        "run install-agents without --dry-run to write them" if args.dry_run else _RESTART,
    )
