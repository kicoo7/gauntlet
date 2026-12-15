"""The commands a repository already has for its tests, lint, types, coverage and benchmarks:
the scripts of every `package.json`, the script and tool tables of every `pyproject.toml`, the
targets of a `Makefile` or `justfile`, and the steps of the CI files. Each is a candidate: the
scan names all of them and chooses none."""

import re
from collections.abc import Iterator, Mapping
from pathlib import PurePosixPath
from typing import NamedTuple

from gauntlet import check_files
from gauntlet.gate_checks import matches_any
from gauntlet.scan_files import Checkout, Table, command_lines, items, strings, table

KINDS = ("test", "lint", "types", "coverage", "bench")
CI_STEP = "CI step"

_WORDS: Mapping[str, frozenset[str]] = {
    "test": frozenset(
        {
            "test",
            "tests",
            "vitest",
            "jest",
            "pytest",
            "mocha",
            "ava",
            "playwright",
            "cypress",
            "tox",
            "nox",
            "unittest",
        }
    ),
    "lint": frozenset(
        {"lint", "eslint", "oxlint", "ruff", "biome", "flake8", "pylint", "stylelint"}
    ),
    "types": frozenset(
        {
            "typecheck",
            "type-check",
            "check-types",
            "types",
            "tsc",
            "vue-tsc",
            "tsgo",
            "pyright",
            "basedpyright",
            "mypy",
        }
    ),
    "coverage": frozenset({"coverage", "cov", "c8", "nyc"}),
    "bench": frozenset(
        {"bench", "benchmark", "benchmarks", "benchmark-only", "hyperfine", "codspeed"}
    ),
}
_COMMAND_END = re.compile(r"&&|\|\||[;|\n]")
_NAME_PARTS = re.compile(r"[:._-]")
_QUIET = frozenset({"echo", "printf", "cd", "export", "exit", "true", ":"})
_PACKAGE_TOOLS = frozenset(
    {"npm", "pnpm", "yarn", "bun", "pip", "pip3", "uv", "poetry", "pdm", "pipenv", "corepack"}
)
_INSTALLS = frozenset({"install", "add", "ci", "i", "sync"})
_RECIPE = re.compile(
    r"^(?P<head>(?P<name>[A-Za-z0-9][\w.-]*)(?:[ \t]+[^:=#\n]*)?:(?!=)[^\n]*)\n?"
    r"(?P<body>(?:[ \t][^\n]*(?:\n|$)|\n)*)",
    re.MULTILINE,
)
_RECIPE_FILES: Mapping[str, str] = {
    "Makefile": "Makefile target",
    "makefile": "Makefile target",
    "GNUmakefile": "Makefile target",
    "justfile": "justfile recipe",
    "Justfile": "justfile recipe",
    ".justfile": "justfile recipe",
}
_TOOL_TABLES: Mapping[str, tuple[str, str]] = {
    "pytest": ("test", "pytest"),
    "ruff": ("lint", "ruff check"),
    "mypy": ("types", "mypy"),
    "pyright": ("types", "pyright"),
    "coverage": ("coverage", "coverage run"),
}
_STEP_KEYS = ("run", "script", "command")
_CI_SUFFIXES = (".yml", ".yaml")
_in_ci = matches_any(check_files.CI)


class Script(NamedTuple):
    """One command the repository has. `source` says what kind of place `path` holds it in,
    and `kinds` which checks it may be."""

    name: str
    command: str
    path: str
    source: str
    kinds: tuple[str, ...]

    def as_json(self) -> dict[str, str]:
        return {
            "name": self.name,
            "command": self.command,
            "path": self.path,
            "source": self.source,
        }


def _base(word: str) -> str:
    return word.rsplit("/", 1)[-1].lstrip("-").partition("=")[0].lower()


def _words(command: str) -> list[str]:
    return [word.strip("\"'`") for word in command.split()]


def _installs(words: list[str]) -> bool:
    """Whether the command is a package manager that installs: `npm ci`, `uv pip install`."""
    return words[0] in _PACKAGE_TOOLS and not _INSTALLS.isdisjoint(words[1:3])


def _works(command: str) -> bool:
    """Whether the command does more than print, change folder or set a variable."""
    words = _words(command)
    return bool(words) and words[0] not in _QUIET


def _tokens(command: str) -> set[str]:
    words = _words(command)
    if not _works(command) or _installs(words):
        return set()
    # "ruff format" and "biome format" rewrite files: the tool before "format" does not lint.
    kept = [word for word, after in zip(words, [*words[1:], ""], strict=True) if after != "format"]
    return {piece for word in kept for piece in (_base(word), *_base(word).split(":"))}


def _kinds(tokens: set[str]) -> tuple[str, ...]:
    return tuple(kind for kind in KINDS if not tokens.isdisjoint(_WORDS[kind]))


def kinds_of(line: str) -> tuple[str, ...]:
    """The kinds of check a shell command line runs, judged by the programs and the script
    names it holds. A command that only prints, or that installs packages, runs none."""
    tokens: set[str] = set()
    for command in _COMMAND_END.split(line):
        tokens |= _tokens(command)
    return _kinds(tokens)


def _name_kinds(name: str) -> tuple[str, ...]:
    low = name.lower()
    return _kinds({low, *_NAME_PARTS.split(low)})


def _named(name: str, command: str, path: str, source: str) -> Script:
    """The script with the kinds its name and its command line give. A script that only prints
    is none, whatever its name: `npm init` writes such a `test` script."""
    if not any(_works(part) for part in _COMMAND_END.split(command)):
        return Script(name, command, path, source, ())
    kinds = dict.fromkeys((*_name_kinds(name), *kinds_of(command)))
    return Script(name, command, path, source, tuple(kinds))


def _package_scripts(tree: Checkout, path: str) -> Iterator[Script]:
    for name, line in table(tree.json(path).get("scripts")).items():
        if isinstance(line, str):
            yield _named(name, line, path, "package.json scripts")


def _line(value: object) -> str | None:
    """The command line of one entry of a Python script table: a text, a list of texts, or a
    table that holds either under `cmd`, `shell` or `script`."""
    if isinstance(value, str):
        return value
    if strings(value):
        return " && ".join(strings(value))
    about = table(value)
    return next((_line(about[key]) for key in ("cmd", "shell", "script") if key in about), None)


def _script_tables(tool: Table) -> Iterator[tuple[str, Table]]:
    yield "tool.poe.tasks", table(table(tool.get("poe")).get("tasks"))
    yield "tool.pdm.scripts", table(table(tool.get("pdm")).get("scripts"))
    yield "tool.taskipy.tasks", table(table(tool.get("taskipy")).get("tasks"))
    for env, about in table(table(tool.get("hatch")).get("envs")).items():
        yield f"tool.hatch.envs.{env}.scripts", table(table(about).get("scripts"))


def _pyproject_scripts(tree: Checkout, path: str) -> Iterator[Script]:
    tool = table(tree.toml(path).get("tool"))
    for name, (kind, command) in _TOOL_TABLES.items():
        if name in tool:
            yield Script(name, command, path, f"pyproject.toml [tool.{name}]", (kind,))
    for where, scripts in _script_tables(tool):
        for name, value in scripts.items():
            line = _line(value)
            if line:
                yield _named(name, line, path, f"pyproject.toml [{where}]")


def _recipe_scripts(tree: Checkout, path: str) -> Iterator[Script]:
    source = _RECIPE_FILES[PurePosixPath(path).name]
    for found in _RECIPE.finditer(tree.text(path) or ""):
        lines = [line.lstrip("@-") for _, line in command_lines(found["body"])]
        yield _named(found["name"], "\n".join(lines) or found["head"].strip(), path, source)


def _step_text(value: object) -> str:
    return value if isinstance(value, str) else "\n".join(strings(value))


def _steps(value: object, trail: str) -> Iterator[tuple[str, str]]:
    """(where it is, what it runs) of each step a CI file holds, at any depth."""
    for index, item in enumerate(items(value)):
        yield from _steps(item, f"{trail}[{index}]")
    for key, inner in table(value).items():
        if key in _STEP_KEYS and _step_text(inner):
            name = table(value).get("name")
            yield (f"{trail}: {name}" if isinstance(name, str) else trail), _step_text(inner)
        else:
            yield from _steps(inner, f"{trail}.{key}" if trail else str(key))


def _ci_scripts(tree: Checkout, path: str) -> Iterator[Script]:
    for where, text in _steps(tree.yaml(path), ""):
        for _, line in command_lines(text):
            yield Script(where, line, path, CI_STEP, kinds_of(line))


def _is_ci(path: str) -> bool:
    return _in_ci(path) and PurePosixPath(path).suffix in _CI_SUFFIXES


def _all(tree: Checkout) -> Iterator[Script]:
    for path in tree.named("package.json"):
        yield from _package_scripts(tree, path)
    for path in tree.named("pyproject.toml"):
        yield from _pyproject_scripts(tree, path)
    for path in tree.named(*_RECIPE_FILES):
        yield from _recipe_scripts(tree, path)
    for path in filter(_is_ci, tree.tracked):
        yield from _ci_scripts(tree, path)


def _order(script: Script) -> tuple[bool, int, str]:
    return script.source == CI_STEP, script.path.count("/"), script.path


def candidates(tree: Checkout) -> dict[str, list[dict[str, str]]]:
    """{kind: the commands that may be the repository's check of that kind}, for each of
    `KINDS`. The commands of the files nearest the root come first and the steps of the CI
    files last, and a command that fits two kinds is listed under both."""
    found = sorted(_all(tree), key=_order)
    return {kind: [script.as_json() for script in found if kind in script.kinds] for kind in KINDS}
