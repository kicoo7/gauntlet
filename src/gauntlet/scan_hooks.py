"""What the repository's own pre-commit hook runs, read from the hook configs git tracks: Husky's
`.husky/pre-commit`, the pre-commit framework's `.pre-commit-config.yaml` and Lefthook's
`lefthook.yml`. Nothing here runs a hook."""

from collections.abc import Callable, Collection, Iterator
from pathlib import Path
from typing import NamedTuple, cast

import yaml

from gauntlet.scan_commands import Table, loaded, table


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


def _husky(path: Path) -> Iterator[str]:
    """The commands of a Husky hook: every line but blanks, comments and the line that sources
    husky.sh, which Husky before version 9 wrote."""
    for line in _text(path).splitlines():
        command = line.strip()
        if command and not command.startswith("#") and "husky.sh" not in command:
            yield command


def _hook_run(hook: Table, local: bool) -> object:
    """The entry of a hook of `repo: local`, which runs that entry, else the id of the hook."""
    entry = hook.get("entry") if local else None
    return entry if isinstance(entry, str) else hook.get("id")


def _pre_commit(path: Path) -> Iterator[str]:
    for repo in _tables(loaded(path, yaml.safe_load).get("repos")):
        local = repo.get("repo") == "local"
        runs = (_hook_run(hook, local) for hook in _tables(repo.get("hooks")))
        yield from (run for run in runs if isinstance(run, str))


def _lefthook(path: Path) -> Iterator[str]:
    """The `run` of each command of the `pre-commit` hook."""
    hook = table(loaded(path, yaml.safe_load).get("pre-commit"))
    runs = (table(command).get("run") for command in table(hook.get("commands")).values())
    yield from (run for run in runs if isinstance(run, str))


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
