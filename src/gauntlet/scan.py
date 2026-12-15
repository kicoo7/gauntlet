"""The facts of a repository the setup skill writes `.gauntlet/setup.md` from: the languages of
the files git tracks, the manifests and the workspaces. Nothing here writes a file, the git
index included."""

import json
import tomllib
from collections import Counter
from collections.abc import Callable, Collection, Mapping, Sequence
from pathlib import Path, PurePosixPath
from typing import NamedTuple, cast

import yaml

from gauntlet import git_ops, manifests

LANGUAGES = {
    ".py": "Python",
    ".pyi": "Python",
    ".ts": "TypeScript",
    ".tsx": "TypeScript",
    ".mts": "TypeScript",
    ".cts": "TypeScript",
    ".js": "JavaScript",
    ".jsx": "JavaScript",
    ".mjs": "JavaScript",
    ".cjs": "JavaScript",
    ".go": "Go",
    ".rs": "Rust",
    ".rb": "Ruby",
    ".java": "Java",
    ".kt": "Kotlin",
    ".kts": "Kotlin",
    ".swift": "Swift",
    ".cs": "C#",
    ".php": "PHP",
    ".c": "C",
    ".h": "C",
    ".cc": "C++",
    ".cpp": "C++",
    ".cxx": "C++",
    ".hh": "C++",
    ".hpp": "C++",
}

type _Table = Mapping[str, object]


class Language(NamedTuple):
    name: str
    files: int


class Workspace(NamedTuple):
    """A pattern of workspace folders and where it is written, like "package.json workspaces"."""

    pattern: str
    source: str


def tracked_paths(root: Path) -> list[str]:
    """The paths git tracks, read from the index without writing it."""
    out = git_ops.git("--literal-pathspecs", "ls-files", "-z", cwd=root)
    return [path for path in out.split("\0") if path]


def languages(paths: Sequence[str]) -> tuple[Language, ...]:
    """The number of files of each language, the most used first, then by name."""
    counts = Counter(LANGUAGES.get(PurePosixPath(path).suffix.lower()) for path in paths)
    found = [Language(name, files) for name, files in counts.items() if name]
    return tuple(sorted(found, key=lambda language: (-language.files, language.name)))


def manifest_paths(paths: Sequence[str]) -> tuple[str, ...]:
    """The tracked files that declare dependencies, sorted."""
    return tuple(sorted(path for path in paths if manifests.is_manifest(path)))


def _table(value: object) -> _Table:
    return cast(_Table, value) if isinstance(value, dict) else {}


def _strings(value: object) -> list[str]:
    items = cast(list[object], value) if isinstance(value, list) else []
    return [item for item in items if isinstance(item, str)]


def _package_workspaces(data: _Table) -> list[str]:
    """`workspaces` of a package.json: a list, or an object with a `packages` list."""
    written = data.get("workspaces")
    return _strings(_table(written).get("packages", written))


def _pnpm_workspaces(data: _Table) -> list[str]:
    return _strings(data.get("packages"))


def _uv_workspaces(data: _Table) -> list[str]:
    uv = _table(_table(data.get("tool")).get("uv"))
    return _strings(_table(uv.get("workspace")).get("members"))


_WORKSPACE_FILES: tuple[
    tuple[str, Callable[[str], object], Callable[[_Table], list[str]], str], ...
] = (
    ("package.json", json.loads, _package_workspaces, "package.json workspaces"),
    ("pnpm-workspace.yaml", yaml.safe_load, _pnpm_workspaces, "pnpm-workspace.yaml packages"),
    ("pyproject.toml", tomllib.loads, _uv_workspaces, "pyproject.toml [tool.uv.workspace]"),
)


def _loaded(path: Path, load: Callable[[str], object]) -> _Table:
    """The object a file holds, or an empty one when it cannot be read or does not parse."""
    try:
        return _table(load(path.read_text(encoding="utf-8")))
    except (OSError, ValueError, yaml.YAMLError, RecursionError):
        return {}


def workspaces(root: Path, tracked: Collection[str]) -> tuple[Workspace, ...]:
    """The workspace patterns of the tracked root package.json, pnpm-workspace.yaml and
    pyproject.toml, in that order."""
    found: list[Workspace] = []
    for name, load, read, source in _WORKSPACE_FILES:
        if name in tracked:
            found.extend(Workspace(pattern, source) for pattern in read(_loaded(root / name, load)))
    return tuple(found)
