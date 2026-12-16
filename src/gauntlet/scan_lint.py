"""The lint tools a repository has: the tracked configuration files of eslint, oxlint, ruff and
ast-grep, and the manifests that declare one of them."""

import tomllib
from collections.abc import Sequence
from pathlib import Path, PurePosixPath
from typing import NamedTuple

from gauntlet import linters, manifests, scan_commands

# (ecosystem, name) of a declared dependency: the lint tool it installs.
_DECLARED = {
    (manifests.NPM, "eslint"): "eslint",
    (manifests.NPM, "oxlint"): "oxlint",
    (manifests.PYTHON, "ruff"): "ruff",
    (manifests.NPM, "@ast-grep/cli"): "ast-grep",
    (manifests.PYTHON, "ast-grep-cli"): "ast-grep",
}


class LintTool(NamedTuple):
    """A lint tool and the tracked files that show the repository has it."""

    name: str
    evidence: tuple[str, ...]


def _configures(root: Path, tool: str, path: str) -> bool:
    """Whether the tracked file `path` configures `tool`. A `pyproject.toml` configures ruff
    only when it has a `[tool.ruff]` table."""
    name = PurePosixPath(path).name
    if tool == "ast-grep":
        return name == "sgconfig.yml"
    if not linters.is_own_config(tool, path):
        return False
    if name != "pyproject.toml":
        return True
    data = scan_commands.loaded(root / path, tomllib.loads)
    return "ruff" in scan_commands.table(data.get("tool"))


def _declared_tools(root: Path, path: str) -> set[str]:
    """The lint tools the manifest `path` declares, none for a file that does not parse."""
    if not manifests.is_manifest(path):
        return set()
    try:
        found = manifests.declared(path, (root / path).read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return set()
    return {tool for key, tool in _DECLARED.items() if key in found}


def lint_tools(root: Path, paths: Sequence[str]) -> tuple[LintTool, ...]:
    """Each lint tool of `linters.TOOLS` that a tracked file configures or declares, in that
    order, with those files sorted."""
    evidence: dict[str, set[str]] = {tool.name: set() for tool in linters.TOOLS}
    for path in paths:
        for tool, found in evidence.items():
            if _configures(root, tool, path):
                found.add(path)
        for tool in _declared_tools(root, path):
            evidence[tool].add(path)
    return tuple(LintTool(name, tuple(sorted(found))) for name, found in evidence.items() if found)
