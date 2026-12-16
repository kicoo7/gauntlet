"""The commands a repository likely runs its checks with, found in the scripts of its
`package.json` files and the tool tables of its root `pyproject.toml`. Nothing here runs them."""

import json
import shlex
import tomllib
from collections.abc import Callable, Collection, Iterator, Mapping
from pathlib import Path, PurePosixPath
from typing import NamedTuple, cast

import yaml

type Table = Mapping[str, object]

# A script whose name holds one of these changes files or never ends: not a check.
_SKIPPED = ("fix", "format", "watch")
# In this order, the first word a script name holds decides its kind: test:coverage is coverage.
_SCRIPT_KINDS = (
    ("cov", "coverage"),
    ("bench", "bench"),
    ("type", "types"),
    ("tsc", "types"),
    ("lint", "lint"),
    ("test", "test"),
)
_RUNNERS = (("pnpm-lock.yaml", "pnpm"), ("yarn.lock", "yarn"), ("bun.lock", "bun"))
_PACKAGE = "package.json"
_PYPROJECT = "pyproject.toml"
# [tool.<name>] of pyproject.toml: (kind, command).
_TOOL_COMMANDS = {
    "pytest": ("test", "pytest"),
    "ruff": ("lint", "ruff check"),
    "coverage": ("coverage", "coverage run -m pytest"),
    "mypy": ("types", "mypy"),
    "pyright": ("types", "pyright"),
}
_PYTHON_RUNNERS = (("uv.lock", "uv run "), ("poetry.lock", "poetry run "))


class Candidate(NamedTuple):
    """A command that may run one kind of check (test, lint, types, coverage or bench) and
    where it was found."""

    kind: str
    command: str
    source: str


def table(value: object) -> Table:
    return cast(Table, value) if isinstance(value, dict) else {}


def loaded(path: Path, load: Callable[[str], object]) -> Table:
    """The object a file holds, or an empty one when it cannot be read or does not parse. A
    UTF-8 byte order mark at the start is skipped."""
    try:
        return table(load(path.read_text(encoding="utf-8-sig")))
    except (OSError, ValueError, yaml.YAMLError, RecursionError):
        return {}


def script_kind(name: str) -> str | None:
    """The kind of check a package.json script of this name runs, or None for another script."""
    lowered = name.lower()
    if any(word in lowered for word in _SKIPPED):
        return None
    return next((kind for word, kind in _SCRIPT_KINDS if word in lowered), None)


def _runner(tracked: Collection[str]) -> str:
    """The package manager the root lock file names, npm without one."""
    return next((runner for lock, runner in _RUNNERS if lock in tracked), "npm")


def _package_paths(tracked: Collection[str]) -> list[str]:
    """The tracked package.json files, the root one first, then by path."""
    found = (path for path in tracked if PurePosixPath(path).name == _PACKAGE)
    return sorted(found, key=lambda path: (path != _PACKAGE, path))


def _lifecycle(name: str, names: Collection[str]) -> bool:
    """Whether npm runs this script by itself before or after another script: pretest, posttest."""
    return any(name.startswith(word) and name[len(word) :] in names for word in ("pre", "post"))


def _script_names(scripts: Table) -> list[str]:
    """The names of the scripts, without one that is not a string or that npm runs by itself
    around another script."""
    names = [name for name, script in scripts.items() if isinstance(script, str)]
    return [name for name in names if not _lifecycle(name, names)]


def _scripts(root: Path, path: str, runner: str) -> Iterator[Candidate]:
    folder = PurePosixPath(path).parent.as_posix()
    at = "" if folder == "." else f"cd {shlex.quote(folder)} && "
    for name in _script_names(table(loaded(root / path, json.loads).get("scripts"))):
        kind = script_kind(name)
        if kind:
            yield Candidate(kind, f"{at}{runner} run {shlex.quote(name)}", f"{path} script {name}")


def package_commands(root: Path, tracked: Collection[str]) -> tuple[Candidate, ...]:
    """The scripts of every tracked package.json that run a check, run with the package manager
    of the root lock file, from the folder of the package.json."""
    runner = _runner(tracked)
    return tuple(
        found for path in _package_paths(tracked) for found in _scripts(root, path, runner)
    )


def _python_runner(tracked: Collection[str]) -> str:
    """The prefix that runs a tool in the environment the root lock file names, none without."""
    return next((prefix for lock, prefix in _PYTHON_RUNNERS if lock in tracked), "")


def _tool_command(name: str, prefix: str) -> Candidate:
    kind, command = _TOOL_COMMANDS[name]
    return Candidate(kind, f"{prefix}{command}", f"{_PYPROJECT} [tool.{name}]")


def pyproject_commands(root: Path, tracked: Collection[str]) -> tuple[Candidate, ...]:
    """A command for each [tool.<name>] table of the tracked root pyproject.toml that configures
    pytest, ruff, coverage, mypy or pyright, in the order of the tables."""
    if _PYPROJECT not in tracked:
        return ()
    prefix = _python_runner(tracked)
    tools = table(loaded(root / _PYPROJECT, tomllib.loads).get("tool"))
    return tuple(_tool_command(name, prefix) for name in tools if name in _TOOL_COMMANDS)
