"""The commands a repository already has for its tests, lint, types, coverage and benchmarks,
and the ones that start its app: the scripts of every `package.json`, the script and tool
tables of every `pyproject.toml`, the targets of a `Makefile` or `justfile`, and the steps of
the CI files. Each is a candidate: the scan names them and chooses none."""

import re
from collections.abc import Iterator, Mapping, Sequence
from pathlib import PurePosixPath
from typing import NamedTuple

from gauntlet.gate import check_files
from gauntlet.gate.gate_checks import matches_any
from gauntlet.setup.scan_files import Checkout, Table, command_lines, strings, table, tables

KINDS = ("test", "lint", "types", "coverage", "bench", "start")
CI_STEP = "CI step"
CANDIDATES = 20
VITEST_NOTE = "vitest watches for changes when a terminal is attached: add --run to run it once"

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
    "start": frozenset(
        {"start", "dev", "serve", "preview", "runserver", "uvicorn", "gunicorn", "nodemon"}
    ),
}
_WATCH_OPTIONS = frozenset({"--watch", "--watchall"})
_W_WATCHES = frozenset({"tsc", "vue-tsc", "vitest", "mocha", "ava", "webpack", "rollup"})
_WATCH_COMMANDS: Mapping[str, frozenset[str]] = {
    "vitest": frozenset({"watch", "dev"}),
    "tsx": frozenset({"watch"}),
    "turbo": frozenset({"watch"}),
    "nx": frozenset({"watch"}),
}
_WATCHERS = frozenset({"nodemon", "chokidar", "onchange", "watchexec", "tsc-watch", "npm-watch"})
_ONCE = frozenset({"run", "--run", "--no-watch", "--watch=false"})
_IN_CI = re.compile(r"ci=(?!false$).+")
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
    `kinds` which checks it may be, and `note` what to know before it is used."""

    name: str
    command: str
    path: str
    source: str
    kinds: tuple[str, ...]
    note: str = ""

    def as_json(self) -> dict[str, str]:
        shown = {
            "name": self.name,
            "command": self.command,
            "path": self.path,
            "source": self.source,
        }
        return {**shown, "note": self.note} if self.note else shown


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
    """The kinds of command a shell command line runs, judged by the programs and the script
    names it holds. A command that only prints, or that installs packages, runs none."""
    tokens: set[str] = set()
    for command in _COMMAND_END.split(line):
        tokens |= _tokens(command)
    return _kinds(tokens)


def _name_parts(name: str) -> set[str]:
    low = name.lower()
    return {low, *_NAME_PARTS.split(low)}


def _program(word: str) -> str:
    """The program a word of a command starts, in lower case: the word itself, or the last part
    of a path into a `.bin` folder. Any other path is an argument and names no program."""
    folder, _, name = word.rpartition("/")
    return name.lower() if not folder or folder.endswith(".bin") else ""


def _watch_option(word: str) -> bool:
    name, _, value = word.lower().partition("=")
    return name in _WATCH_OPTIONS and value != "false"


def _command_watches(words: Sequence[str]) -> bool:
    """Whether one command waits for changes, by what its command line says: `--watch` or
    `--watchAll` not set to false, `-w` after a program that reads it as watch (jest reads it
    as its number of workers, npm and pnpm as a workspace), a subcommand such as `vitest watch`,
    or a program that only watches, such as nodemon."""
    before = runner = ""
    for word in words:
        short = word == "-w" and runner in _W_WATCHES
        if short or _watch_option(word) or word.lower() in _WATCH_COMMANDS.get(before, ()):
            return True
        before = _program(word)
        runner = before if before in _W_WATCHES else runner
    return not _WATCHERS.isdisjoint(map(_program, words))


def _watches(name: str, command: str) -> bool:
    """Whether the script keeps running and waits for changes: one of its commands does, or its
    name has the part `watch` between colons, as `test:watch` has and `test:watch-service` has
    not."""
    named = "watch" in name.lower().split(":")
    return named or any(_command_watches(_words(part)) for part in _COMMAND_END.split(command))


def _runs_once(words: Sequence[str], runner: int) -> bool:
    """Whether vitest, the word at `runner`, is told not to watch: by `run`, `--run` or
    `--no-watch` after it, or by a `CI` variable set in its command."""
    return not _ONCE.isdisjoint(words[runner + 1 :]) or any(map(_IN_CI.fullmatch, words))


def _note(command: str) -> str:
    for part in _COMMAND_END.split(command):
        words = [word.lower() for word in _words(part)]
        programs = [_program(word) for word in words]
        if "vitest" in programs and not _runs_once(words, programs.index("vitest")):
            return VITEST_NOTE
    return ""


def _named(name: str, command: str, path: str, source: str) -> Script:
    """The script with the kinds its name and its command line give. A script that only prints
    is none, whatever its name: `npm init` writes such a `test` script. One that watches for
    changes never ends, so it is no check: it can only be what starts the app."""
    if not any(_works(part) for part in _COMMAND_END.split(command)):
        return Script(name, command, path, source, ())
    kinds = tuple(dict.fromkeys((*_kinds(_name_parts(name)), *kinds_of(command))))
    if _watches(name, command):
        return Script(name, command, path, source, tuple(set(kinds) & {"start"}))
    return Script(name, command, path, source, kinds, _note(command))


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


def _uv_locked(tree: Checkout, path: str) -> bool:
    """Whether a `uv.lock` lies beside the manifest or in a folder above it."""
    return any(
        PurePosixPath(path).is_relative_to(PurePosixPath(lock).parent)
        for lock in tree.named("uv.lock")
    )


def _pyproject_scripts(tree: Checkout, path: str) -> Iterator[Script]:
    tool = table(tree.toml(path).get("tool"))
    runner = "uv run " if _uv_locked(tree, path) else ""
    for name, (kind, command) in _TOOL_TABLES.items():
        if name in tool:
            source = f"pyproject.toml [tool.{name}]"
            yield Script(name, runner + command, path, source, (kind,))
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


def _steps(data: Table) -> Iterator[tuple[str, str]]:
    """(where it is, what it runs) of each step a CI file holds, at any depth."""
    for trail, step in tables(data):
        name = step.get("name")
        where = f"{trail}: {name}" if isinstance(name, str) else trail
        for key in _STEP_KEYS:
            if key in step:
                yield where, _step_text(step[key])


def _ci_scripts(tree: Checkout, path: str) -> Iterator[Script]:
    for where, text in _steps(tree.yaml(path)):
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


def candidates(tree: Checkout) -> dict[str, object]:
    """{kind: the commands that may be the repository's command of that kind}, for each of
    `KINDS`. The commands of the files nearest the root come first and the steps of the CI
    files last, and a command that fits two kinds is listed under both. A kind lists its first
    `CANDIDATES` commands, and `leftOut` counts the others by kind."""
    found = sorted(_all(tree), key=_order)
    listed = {
        kind: [script.as_json() for script in found if kind in script.kinds] for kind in KINDS
    }
    left_out = {
        kind: len(scripts) - CANDIDATES
        for kind, scripts in listed.items()
        if len(scripts) > CANDIDATES
    }
    return {**{kind: scripts[:CANDIDATES] for kind, scripts in listed.items()}, "leftOut": left_out}
