"""The tracked files of a checkout as the repository scan reads them, and readers for the JSON,
TOML and YAML files among them."""

import json
import tomllib
from collections.abc import Callable, Iterator, Mapping
from dataclasses import dataclass, field
from fnmatch import fnmatchcase
from pathlib import Path, PurePosixPath
from typing import cast

import yaml

from gauntlet import git_ops

DEPENDENCY_DIRS = frozenset({"node_modules", ".venv"})

type Table = Mapping[str, object]


def table(value: object) -> Table:
    return cast(Table, value) if isinstance(value, dict) else {}


def items(value: object) -> list[object]:
    return cast(list[object], value) if isinstance(value, list) else []


def strings(value: object) -> list[str]:
    return [item for item in items(value) if isinstance(item, str)]


def tables(
    value: object, trail: str = "", seen: set[int] | None = None
) -> Iterator[tuple[str, Table]]:
    """(where it is, the table) of every table a parsed file holds, at any depth. A list or a
    table that the file holds more than once, as a YAML alias makes it, is read where it stands
    first and not again: aliases of aliases would else multiply without end."""
    seen = set() if seen is None else seen
    if id(value) in seen:
        return
    found = table(value)
    below = [(f"{trail}[{index}]", item) for index, item in enumerate(items(value))]
    below += [(f"{trail}.{key}" if trail else str(key), inner) for key, inner in found.items()]
    if below:
        seen.add(id(value))
    if found:
        yield trail, found
    for where, inner in below:
        yield from tables(inner, where, seen)


def folder_of(path: str) -> str:
    """The folder of a file as a path from the repository root, "" for the root itself."""
    parent = str(PurePosixPath(path).parent)
    return "" if parent == "." else parent


@dataclass(frozen=True)
class Checkout:
    """The files git tracks in a checkout, without the ones inside a dependency folder.
    `unread` collects the reason for each file a reader could not use, by path."""

    root: Path
    tracked: tuple[str, ...]
    unread: dict[str, str] = field(default_factory=dict[str, str])
    _texts: dict[str, str | None] = field(default_factory=dict[str, str | None])

    def named(self, *globs: str) -> list[str]:
        """The tracked files whose name matches one of the globs, in any folder."""
        return [
            path
            for path in self.tracked
            if any(fnmatchcase(PurePosixPath(path).name, glob) for glob in globs)
        ]

    def text(self, path: str) -> str | None:
        """The content of a file, or None after noting why it cannot be read. A link that
        leads out of the checkout is not followed."""
        if path not in self._texts:
            self._texts[path] = self._read(path)
        return self._texts[path]

    def _read(self, path: str) -> str | None:
        target = self.root / path
        try:
            if not target.resolve().is_relative_to(self.root.resolve()):
                raise OSError("it is a link that leads out of the checkout")
            return target.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError) as error:
            self.unread[path] = " ".join(str(error).split())
            return None

    def loaded(self, path: str, load: Callable[[str], object]) -> Table:
        """The object a JSON, TOML or YAML file holds, or an empty one after noting why it
        cannot be read."""
        text = self.text(path)
        if text is None:
            return {}
        try:
            found = load(text)
        except (ValueError, yaml.YAMLError, RecursionError) as error:
            self.unread[path] = f"it does not parse: {' '.join(str(error).split())}"
            return {}
        return table(found)

    def json(self, path: str) -> Table:
        return self.loaded(path, json.loads)

    def toml(self, path: str) -> Table:
        return self.loaded(path, tomllib.loads)

    def yaml(self, path: str) -> Table:
        return self.loaded(path, yaml.safe_load)


def _in_dependencies(path: str) -> bool:
    return not DEPENDENCY_DIRS.isdisjoint(PurePosixPath(path).parts)


def checkout(root: Path) -> Checkout:
    out = git_ops.git("ls-files", "-z", cwd=root)
    names = (name for name in out.split("\0") if name and not _in_dependencies(name))
    return Checkout(root, tuple(sorted(names)))


def command_lines(text: str) -> Iterator[tuple[int, str]]:
    """(line number, line) of each line of a shell script that is not empty and no comment."""
    for number, line in enumerate(text.splitlines(), start=1):
        if line.strip() and not line.lstrip().startswith("#"):
            yield number, line.strip()
