"""Whether the repository's own pre-commit hook runs tests or type checks: the hook of husky,
in `.husky/` or in the `husky` key of `package.json`, of the pre-commit framework, of lefthook,
and the one in the folder `core.hooksPath` names. A hook line that starts a `package.json`
script or lint-staged is judged by what that runs."""

import re
from collections.abc import Callable, Iterator, Mapping
from pathlib import Path
from typing import NamedTuple

from gauntlet.core import git_ops
from gauntlet.setup.scan_files import Checkout, Table, command_lines, items, strings, table, tables
from gauntlet.setup.scan_scripts import kinds_of

HUSKY = ".husky/pre-commit"
PRE_COMMIT = ".pre-commit-config.yaml"
LEFTHOOK = ("lefthook.yml", "lefthook.yaml", ".lefthook.yml", ".lefthook.yaml", "lefthook.toml")
LINT_STAGED = (".lintstagedrc", ".lintstagedrc.json", ".lintstagedrc.yaml", ".lintstagedrc.yml")

_RUNS: Mapping[str, str] = {"test": "tests", "types": "types"}
_COMMIT_STAGES = frozenset({"pre-commit", "commit"})
_PACKAGE_SCRIPT = re.compile(r"\b(?:npm|pnpm|yarn|bun)\s+(?:run(?:-script)?\s+)?([\w:.-]+)")
_SCRIPTED = re.compile(r"lint-staged\.config\.\w+|\.lintstagedrc\.(?:[cm]?js|[cm]?ts)")


class _Line(NamedTuple):
    """One thing a hook runs: `text` is the line of the hook file that shows it, `number`
    where that line is (0 when it was not found) and `command` the command line to judge."""

    number: int
    text: str
    command: str


class _Hook(NamedTuple):
    kind: str
    path: str
    lines: tuple[_Line, ...]
    unknown: str | None = None


def _script_lines(text: str | None) -> tuple[_Line, ...]:
    return tuple(_Line(number, line, line) for number, line in command_lines(text or ""))


def _unread(tree: Checkout, path: str) -> str | None:
    reason = tree.unread.get(path)
    return f"{path} was not read: {reason}" if reason else None


def _husky(tree: Checkout) -> Iterator[_Hook]:
    if HUSKY in tree.tracked:
        lines = _script_lines(tree.text(HUSKY))
        yield _Hook("husky", HUSKY, lines, _unread(tree, HUSKY))
    command = table(table(_root_package(tree).get("husky")).get("hooks")).get("pre-commit")
    if isinstance(command, str):
        number, _ = _found(tree.text("package.json") or "", '"pre-commit"')
        yield _Hook("husky", "package.json", (_Line(number, command, command),))


def _found(text: str, needle: str) -> tuple[int, str]:
    """(line number, line) of the first line of `text` that ends with `needle`, else of the
    first that holds it, else (0, needle)."""
    lines = [(number, line.strip()) for number, line in enumerate(text.splitlines(), start=1)]
    ends = [found for found in lines if found[1].endswith(needle)]
    holds = [found for found in lines if needle in found[1]]
    return next(iter([*ends, *holds]), (0, needle))


def _at_commit(data: Table) -> Iterator[Table]:
    """The hooks of a pre-commit configuration that run when a commit is made."""
    default = strings(data.get("default_stages"))
    for repo in items(data.get("repos")):
        for hook in items(table(repo).get("hooks")):
            stages = strings(table(hook).get("stages")) or default
            if not stages or not _COMMIT_STAGES.isdisjoint(stages):
                yield table(hook)


def _framework_line(text: str, hook: Table) -> _Line:
    name, entry = hook.get("id"), hook.get("entry")
    words = [name, entry, *strings(hook.get("args"))]
    command = " ".join(word for word in words if isinstance(word, str))
    return _Line(*_found(text, f"id: {name}"), command)


def _pre_commit(tree: Checkout) -> Iterator[_Hook]:
    if PRE_COMMIT in tree.tracked:
        data, text = tree.yaml(PRE_COMMIT), tree.text(PRE_COMMIT) or ""
        lines = tuple(_framework_line(text, hook) for hook in _at_commit(data))
        yield _Hook("pre-commit", PRE_COMMIT, lines, _unread(tree, PRE_COMMIT))


def _runs(value: object) -> Iterator[str]:
    """Every `run` text below `value`, at any depth."""
    for _, found in tables(value):
        if isinstance(found.get("run"), str):
            yield str(found["run"])


def _lefthook_file(tree: Checkout, path: str) -> _Hook:
    load: Callable[[str], Table] = tree.toml if path.endswith(".toml") else tree.yaml
    data, text = load(path), tree.text(path) or ""
    lines = [
        _Line(*_found(text, line), line)
        for run in _runs(data.get("pre-commit"))
        for _, line in command_lines(run)
    ]
    return _Hook("lefthook", path, tuple(lines), _unread(tree, path))


def _lefthook(tree: Checkout) -> Iterator[_Hook]:
    for path in LEFTHOOK:
        if path in tree.tracked:
            yield _lefthook_file(tree, path)


def hooks_path(tree: Checkout) -> str | None:
    """The folder `core.hooksPath` names, with a leading `~` written out, or None when it is
    not set."""
    out = git_ops.try_git("config", "--type=path", "--get", "core.hooksPath", cwd=tree.root)
    return (out or "").strip() or None


def _inside(tree: Checkout, folder: str) -> Path | None:
    """The folder as a path from the root of the checkout, or None when it lies outside."""
    root = tree.root.resolve()
    target = (root / folder).resolve()
    return target.relative_to(root) if target.is_relative_to(root) else None


def _hooks_path(tree: Checkout) -> Iterator[_Hook]:
    value = hooks_path(tree)
    if not value:
        return
    folder = _inside(tree, value)
    if folder is None:
        why = f"core.hooksPath is {value}, outside the checkout: its hook was not read"
        yield _Hook("core.hooksPath", value, (), why)
        return
    path = (folder / "pre-commit").as_posix()
    if folder.parts[:1] != (".husky",) and (tree.root / path).is_file():
        lines = _script_lines(tree.text(path))
        yield _Hook("core.hooksPath", path, lines, _unread(tree, path))


def _root_package(tree: Checkout) -> Table:
    return tree.json("package.json") if "package.json" in tree.tracked else {}


def _package_scripts(tree: Checkout, command: str) -> Iterator[tuple[str, str]]:
    scripts = table(_root_package(tree).get("scripts"))
    for name in _PACKAGE_SCRIPT.findall(command):
        line = scripts.get(name)
        if isinstance(line, str):
            yield f"package.json script {name}", line


def _lint_staged_tables(tree: Checkout) -> Iterator[Table]:
    yield table(_root_package(tree).get("lint-staged"))
    for path in LINT_STAGED:
        if path in tree.tracked:
            yield tree.yaml(path)


def _lint_staged(tree: Checkout) -> Iterator[tuple[str, str]]:
    for config in _lint_staged_tables(tree):
        for glob, value in config.items():
            for line in [value] if isinstance(value, str) else strings(value):
                yield f"lint-staged {glob}", line


def _handed_on(tree: Checkout, command: str) -> Iterator[tuple[str, str]]:
    """(what runs it, command line) of the work a hook line hands on to a `package.json` script
    or to lint-staged."""
    yield from _package_scripts(tree, command)
    if "lint-staged" in command:
        yield from _lint_staged(tree)


def _shown(line: _Line, kind: str, via: str | None) -> dict[str, object]:
    shown: dict[str, object] = {"runs": _RUNS[kind], "line": line.text, "lineNumber": line.number}
    if via:
        shown["via"] = via
    return shown


def _evidence(tree: Checkout, hook: _Hook) -> Iterator[dict[str, object]]:
    """What shows that the hook runs tests or type checks: for each of its lines one entry for
    each of the two, from the line itself or else from the first command it hands on to."""
    for line in hook.lines:
        found: dict[str, str | None] = dict.fromkeys(kinds_of(line.command))
        for via, command in _handed_on(tree, line.command):
            for kind in kinds_of(command):
                found.setdefault(kind, f"{via}: {command}")
        for kind, via in found.items():
            if kind in _RUNS:
                yield _shown(line, kind, via)


def _scripted_lint_staged(tree: Checkout, hook: _Hook) -> str | None:
    """Why the hook cannot be judged when it runs lint-staged from a configuration that is a
    script."""
    if not any("lint-staged" in line.command for line in hook.lines):
        return None
    scripted = [path for path in tree.tracked if _SCRIPTED.fullmatch(path)]
    if not scripted:
        return None
    return f"the hook runs lint-staged, and its configuration {scripted[0]} is a script: not read"


def _answer(what: str, evidence: list[dict[str, object]], unknown: str | None) -> bool | None:
    if any(shown["runs"] == what for shown in evidence):
        return True
    return None if unknown else False


def _entry(tree: Checkout, hook: _Hook) -> dict[str, object]:
    evidence = list(_evidence(tree, hook))
    unknown = hook.unknown or _scripted_lint_staged(tree, hook)
    entry: dict[str, object] = {
        "kind": hook.kind,
        "path": hook.path,
        "runsTests": _answer("tests", evidence, unknown),
        "runsTypes": _answer("types", evidence, unknown),
        "evidence": evidence,
    }
    if unknown:
        entry["unknown"] = unknown
    return entry


def hooks(tree: Checkout) -> list[dict[str, object]]:
    """One entry for each pre-commit hook the repository has. `runsTests` and `runsTypes` are
    true with the lines that show it in `evidence`, false, or null when `unknown` says why the
    hook could not be judged."""
    found = [*_husky(tree), *_pre_commit(tree), *_lefthook(tree), *_hooks_path(tree)]
    return [_entry(tree, hook) for hook in found]
