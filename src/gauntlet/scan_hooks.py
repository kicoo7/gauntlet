"""What the repository's own pre-commit hook runs, read from the hook configs git tracks: Husky's
`.husky/pre-commit`, the pre-commit framework's `.pre-commit-config.yaml` and Lefthook's
`lefthook.yml`. Nothing here runs a hook."""

import re
from collections.abc import Callable, Collection, Iterator
from pathlib import Path
from typing import NamedTuple, cast

import yaml

from gauntlet.scan_commands import Table, loaded, table

# A backslash at the end of a shell line continues the command on the next line.
_CONTINUED = re.compile(r"[ \t]*\\\n[ \t]*")
# The stage names of the pre-commit framework that run on `git commit`; `commit` is the old name.
_COMMIT_STAGES = ("pre-commit", "commit")


class Hook(NamedTuple):
    """One thing the pre-commit hook runs, and the file that says so."""

    run: str
    source: str


def _tables(value: object) -> Iterator[Table]:
    items = cast(list[object], value) if isinstance(value, list) else []
    return (table(item) for item in items)


def _text(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8-sig")
    except (OSError, ValueError):
        return ""


def _uncommented(script: str) -> str:
    """A shell script with each comment line blank and each line ended by a newline. A backslash
    at the end of a comment is part of the comment, and a comment ends the command it follows,
    as a blank line does."""
    lines = ("" if line.strip().startswith("#") else line for line in script.splitlines())
    return "".join(f"{line}\n" for line in lines)


def _lines(script: str) -> Iterator[str]:
    """The commands of a shell script, one per line, without surrounding spaces, blank lines and
    comment lines dropped, a line continued with a trailing backslash joined with the next by one
    space."""
    lines = (line.strip() for line in _CONTINUED.sub(" ", _uncommented(script)).splitlines())
    yield from (line for line in lines if line)


def _husky(path: Path) -> Iterator[str]:
    """The commands of a Husky hook: every command but the line that sources husky.sh, which
    Husky before version 9 wrote."""
    yield from (command for command in _lines(_text(path)) if "husky.sh" not in command)


def _hook_run(hook: Table, local: bool) -> object:
    """The entry of a hook of `repo: local`, which runs that entry, else the id of the hook."""
    entry = hook.get("entry") if local else None
    return entry if isinstance(entry, str) else hook.get("id")


def _stages(value: object) -> list[object] | None:
    """The stages a list names, or None for a value that is not a list or is empty."""
    return cast(list[object], value) if isinstance(value, list) and value else None


def _at_commit(hook: Table, default: list[object] | None) -> bool:
    """Whether a hook runs on `git commit`: its own stages, else the default stages of the file,
    name the pre-commit stage, or neither names any stage."""
    stages = _stages(hook.get("stages")) or default
    return stages is None or any(stage in _COMMIT_STAGES for stage in stages)


def _repo_runs(repo: Table, default: list[object] | None) -> Iterator[str]:
    """What the hooks of one repo of the pre-commit stage run."""
    local = repo.get("repo") == "local"
    hooks = (hook for hook in _tables(repo.get("hooks")) if _at_commit(hook, default))
    runs = (_hook_run(hook, local) for hook in hooks)
    yield from (run for run in runs if isinstance(run, str))


def _pre_commit(path: Path) -> Iterator[str]:
    """The hooks of the pre-commit stage."""
    config = loaded(path, yaml.safe_load)
    default = _stages(config.get("default_stages"))
    for repo in _tables(config.get("repos")):
        yield from _repo_runs(repo, default)


def _lefthook_runs(hook: Table) -> Iterator[object]:
    """The `run` of each command of a Lefthook hook, but of a command whose `skip` is `true`,
    which Lefthook never runs. A `skip` that lists conditions, such as `[merge, rebase]`, still
    runs on a plain commit."""
    commands = (table(command) for command in table(hook.get("commands")).values())
    yield from (command.get("run") for command in commands if command.get("skip") is not True)


def _lefthook(path: Path) -> Iterator[str]:
    """Each command of the `run` of each command of the `pre-commit` hook that Lefthook runs."""
    runs = _lefthook_runs(table(loaded(path, yaml.safe_load).get("pre-commit")))
    yield from (line for run in runs if isinstance(run, str) for line in _lines(run))


_READERS: tuple[tuple[str, Callable[[Path], Iterator[str]]], ...] = (
    (".husky/pre-commit", _husky),
    (".pre-commit-config.yaml", _pre_commit),
    ("lefthook.yml", _lefthook),
    ("lefthook.yaml", _lefthook),
)


def pre_commit(root: Path, tracked: Collection[str]) -> tuple[Hook, ...]:
    """What the tracked hook configs run before a commit: Husky's first, then the pre-commit
    framework's, then Lefthook's. A config that does not parse gives nothing."""
    return tuple(
        Hook(run, name) for name, read in _READERS if name in tracked for run in read(root / name)
    )
