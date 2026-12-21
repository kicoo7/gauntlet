import hashlib
import json
import math
import os
from collections.abc import Mapping, Sequence
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, cast

from gauntlet import git_ops
from gauntlet.core import atomic
from gauntlet.core.errors import UsageError

HOOKS_KEY = "hooks"
KINDS = ("start", "stop", "commits", "receipt", "denial", "failure")
_FIX = "stop and ask the user: Gauntlet's hook records cannot be read"


def _wrong(
    fields: Mapping[str, Any], required: Sequence[str], optional: Sequence[str]
) -> list[str]:
    bad = [name for name in required if not isinstance(fields.get(name), str)]
    return bad + [name for name in optional if not isinstance(fields.get(name), str | None)]


def _number(value: Any) -> bool:
    return isinstance(value, int | float) and not isinstance(value, bool) and math.isfinite(value)


def _checked(
    raw: Any, where: str, required: Sequence[str], optional: Sequence[str] = ()
) -> dict[str, Any]:
    fields = _dict(raw)
    bad = _wrong(fields, required, optional)
    if bad or not _number(fields.get("at")):
        raise UsageError(f"{where}: {', '.join(bad) or 'at'} missing or of the wrong type", _FIX)
    return {name: fields.get(name) for name in ("at", *required, *optional)}


def _pair(pair: Any) -> bool:
    return len(_list(pair)) == 2 and all(isinstance(part, str) for part in pair)


@dataclass(frozen=True)
class Event:
    """A role subagent's `start` or `stop`, the `commits` (sha, patch-id) a caller made, or a
    `receipt` it recorded. `branch` is HEAD's branch when the guard saw it."""

    at: float
    kind: str
    session: str
    agent_id: str | None
    agent_type: str | None
    branch: str | None
    head: str | None
    plan_hash: str | None = None
    commits: tuple[tuple[str, str], ...] = ()
    role: str | None = None
    verdict: str | None = None
    tool: str | None = None

    def to_dict(self) -> dict[str, object]:
        return {**asdict(self), "commits": [list(pair) for pair in self.commits]}

    @classmethod
    def from_dict(cls, raw: Any, where: str) -> "Event":
        optional = (
            "agent_id",
            "agent_type",
            "branch",
            "head",
            "plan_hash",
            "role",
            "verdict",
            "tool",
        )
        known = _checked(raw, where, ("kind", "session"), optional)
        commits = _dict(raw).get("commits", [])
        pairs: list[Any] = _list(commits) if isinstance(commits, list) else [None]
        if known["kind"] not in KINDS or not all(_pair(pair) for pair in pairs):
            raise UsageError(f"{where}: not a valid {'/'.join(KINDS)} event", _FIX)
        return cls(**known, commits=tuple((str(sha), str(patch)) for sha, patch in pairs))


@dataclass(frozen=True)
class Install:
    """What `install-agents` set up: the guard command the hooks run, the settings file that
    holds them, the SHA-256 of each agent file and `hooks_digest` of the settings file."""

    at: float
    command: str
    settings_file: str
    files: Mapping[str, str] = field(default_factory=dict[str, str])
    hooks: str = ""

    def to_dict(self) -> dict[str, object]:
        return {**asdict(self), "files": dict(self.files)}

    @classmethod
    def from_dict(cls, raw: Any, where: str) -> "Install":
        files = _dict(raw).get("files")
        if not isinstance(files, dict) or not all(
            isinstance(v, str) for v in _dict(files).values()
        ):
            raise UsageError(f"{where}: files must map agent files to SHA-256 digests", _FIX)
        return cls(
            **_checked(raw, where, ("command", "settings_file", HOOKS_KEY)), files=_dict(files)
        )


def records_dir(root: Path, create: bool = True) -> Path:
    """`~/.gauntlet/records/<repo-key>/`, outside the checkout and its git folder, keyed like
    the throwaway trees."""
    key = hashlib.sha256(os.fsencode(git_ops.common_dir(root))).hexdigest()[:12]
    path = (Path.home() / ".gauntlet" / "records" / key).resolve()
    if create:
        path.mkdir(parents=True, exist_ok=True)
    return path


def _json(path: Path, strict: bool = True) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None
    except (OSError, ValueError) as error:
        if strict:
            raise UsageError(f"{path} cannot be read as JSON: {error}", _FIX) from error
        return None


def append(root: Path, event: Event) -> None:
    folder = records_dir(root)
    path = folder / "events.jsonl"
    with atomic.exclusive(folder / "events.lock"), path.open("a", encoding="utf-8") as out:
        out.write(json.dumps(event.to_dict()) + "\n")


def events(root: Path) -> list[Event]:
    path = records_dir(root, create=False) / "events.jsonl"
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except FileNotFoundError:
        return []
    except OSError as error:
        raise UsageError(f"{path} cannot be read: {error}", _FIX) from error
    found: list[Event] = []
    for number, line in enumerate(lines, 1):
        try:
            found.append(Event.from_dict(json.loads(line), f"{path} line {number}"))
        except ValueError as error:
            raise UsageError(f"{path} line {number} is not JSON: {error}", _FIX) from error
    return found


def _heads(root: Path) -> dict[str, Any]:
    return _dict(_json(records_dir(root, create=False) / "heads.json"))


def last_head(root: Path, branch: str) -> str | None:
    head = _heads(root).get(branch)
    return head if isinstance(head, str) else None


def set_head(root: Path, branch: str, head: str) -> None:
    folder = records_dir(root)
    with atomic.exclusive(folder / "heads.lock"):
        atomic.write(folder / "heads.json", json.dumps({**_heads(root), branch: head}) + "\n")


def read_install(root: Path) -> Install | None:
    path = records_dir(root, create=False) / "installed.json"
    raw = _json(path)
    return None if raw is None else Install.from_dict(raw, str(path))


def write_install(root: Path, install: Install) -> None:
    atomic.write(records_dir(root) / "installed.json", json.dumps(install.to_dict()) + "\n")


def _list(value: Any) -> list[Any]:
    return cast(list[Any], value) if isinstance(value, list) else []


def _dict(value: Any) -> dict[str, Any]:
    return cast(dict[str, Any], value) if isinstance(value, dict) else {}


def hooks_digest(settings_file: Path, command: str) -> str | None:
    """SHA-256 of Gauntlet's hook entries (each handler whose command is `command`, with its
    event and matcher) in canonical JSON; None when the file holds none or is no JSON."""
    hooks = _dict(_dict(_json(settings_file, strict=False)).get("hooks"))
    entries = sorted(
        json.dumps([event, _dict(group).get("matcher"), handler], sort_keys=True)
        for event, groups in hooks.items()
        for group in _list(groups)
        for handler in _list(_dict(group).get("hooks"))
        if _dict(handler).get("command") == command
    )
    return hashlib.sha256(json.dumps(entries).encode()).hexdigest() if entries else None


def hooks_disabled(paths: Sequence[Path]) -> Path | None:
    """The first settings file that turns every hook off."""
    found = (path for path in paths if _dict(_json(path, False)).get("disableAllHooks") is True)
    return next(found, None)


def main_checkout(root: Path) -> Path:
    common = git_ops.common_dir(root)
    return common.parent if common.name == ".git" else root


def settings_files(root: Path) -> list[Path]:
    """The user, project and local settings files Claude Code reads for the checkout; in a
    linked worktree the local one is the main checkout's."""
    home, main = Path.home(), main_checkout(root)
    return [
        home / ".claude/settings.json",
        root / ".claude/settings.json",
        main / ".claude/settings.local.json",
    ]
