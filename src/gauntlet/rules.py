import json
import os
import posixpath
import re
import subprocess
from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import NamedTuple, cast

import yaml

from gauntlet import git_ops, linters
from gauntlet.errors import UsageError
from gauntlet.gate_checks import tail

CONFIG_FILE = "sgconfig.yml"
SHOWN_FILES = 20

_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*")
_VERIFY = "gauntlet-next rule verify"

type _Record = Mapping[str, object]


class Verdict(NamedTuple):
    ok: bool
    next_step: str


@dataclass(frozen=True)
class _Files:
    """Where a rule lives, as paths from the repository root. `rule_dirs` are the folders
    ast-grep reads rules from."""

    rule: str
    test: str
    snapshot: str
    rule_dirs: tuple[str, ...]


class _Unreadable(Exception):
    pass


class _Ran(NamedTuple):
    code: int
    output: str
    stdout: str


def _one_line(error: Exception) -> str:
    return " ".join(str(error).split())


def _checked(rule_id: str) -> str:
    if not _ID.fullmatch(rule_id):
        raise UsageError(
            f"'{rule_id}' is not a usable rule id",
            "use letters, digits, '.', '_' and '-', starting with a letter or digit",
        )
    return rule_id


def _project(root: Path) -> _Record:
    try:
        text = (root / CONFIG_FILE).read_text(encoding="utf-8")
        loaded = cast(object, yaml.safe_load(text))
    except FileNotFoundError:
        return {}
    except (OSError, ValueError, yaml.YAMLError) as error:
        raise UsageError(
            f"{CONFIG_FILE} cannot be read as YAML: {_one_line(error)}",
            f"correct {CONFIG_FILE} in the repository root, then run the same command again",
        ) from error
    return cast(_Record, loaded) if isinstance(loaded, dict) else {}


def _items(value: object) -> list[object]:
    return cast(list[object], value) if isinstance(value, list) else []


def _folders(value: object) -> list[str]:
    return [item for item in _items(value) if isinstance(item, str) and item.strip()]


def _test_folders(value: object) -> list[tuple[str, str]]:
    """(test folder, name of its snapshot folder) of each entry of `testConfigs`."""
    configs = [cast(_Record, item) for item in _items(value) if isinstance(item, dict)]
    return [
        (folder, snapshots if isinstance(snapshots, str) else "__snapshots__")
        for config in configs
        for folder, snapshots in [(config.get("testDir"), config.get("snapshotDir"))]
        if isinstance(folder, str) and folder.strip()
    ]


def _join(*parts: str) -> str:
    return posixpath.normpath(posixpath.join(*parts))


def _inside_root(root: Path, name: str) -> str:
    inside = root.resolve()
    target = root / name
    if not target.resolve().is_relative_to(inside):
        raise UsageError(
            f"{name} lies outside the repository root {root}",
            f"keep ruleDirs and testConfigs inside the repository in {CONFIG_FILE}",
        )
    return name


def _in_repository(folder: str) -> bool:
    return folder not in (".", "..") and not folder.startswith(("../", "/"))


def folders(root: Path) -> tuple[str, ...]:
    """The folders `sgconfig.yml` names for the rules, their utilities and their tests, as paths
    from the repository root. Without the file they are `rules` alone, whose tests lie inside
    it. A folder outside the repository, or the root itself, is left out."""
    project = _project(root)
    rule_dirs = [_join(folder) for folder in _folders(project.get("ruleDirs"))] or ["rules"]
    utils = [_join(folder) for folder in _folders(project.get("utilDirs"))]
    tests = [_join(folder) for folder, _ in _test_folders(project.get("testConfigs"))]
    return tuple(dict.fromkeys(filter(_in_repository, (*rule_dirs, *utils, *tests))))


def _files(root: Path, rule_id: str) -> _Files:
    project = _project(root)
    rule_dirs = [_join(folder) for folder in _folders(project.get("ruleDirs"))] or ["rules"]
    rules = [_inside_root(root, _join(folder, f"{rule_id}.yml")) for folder in rule_dirs]
    rule = next((name for name in rules if (root / name).is_file()), rules[0])
    beside = [(_join(posixpath.dirname(rule), "__tests__"), "__snapshots__")]
    tests = [
        (
            _inside_root(root, _join(folder, f"{rule_id}-test.yml")),
            _inside_root(root, _join(folder, snapshots, f"{rule_id}-snapshot.yml")),
        )
        for folder, snapshots in _test_folders(project.get("testConfigs")) or beside
    ]
    test, snapshot = next((pair for pair in tests if (root / pair[0]).is_file()), tests[0])
    return _Files(rule, test, snapshot, tuple(rule_dirs))


def _read(root: Path, name: str) -> _Record:
    try:
        loaded = cast(object, yaml.safe_load((root / name).read_text(encoding="utf-8")))
    except FileNotFoundError:
        raise _Unreadable(f"{name} does not exist") from None
    except (OSError, ValueError, yaml.YAMLError) as error:
        raise _Unreadable(f"{name} is not valid YAML: {_one_line(error)}") from error
    if not isinstance(loaded, dict):
        raise _Unreadable(f"{name} is not valid YAML of one mapping with an 'id'")
    return cast(_Record, loaded)


def _has_text(value: object) -> bool:
    return isinstance(value, str) and bool(value.strip())


def _names_fix(message: object) -> bool:
    lines = [line.strip() for line in message.splitlines()] if isinstance(message, str) else []
    return any(line.startswith("Fix:") and line != "Fix:" for line in lines)


def _has_fix(fix: object) -> bool:
    if isinstance(fix, dict):
        return _has_text(cast(_Record, fix).get("template"))
    if isinstance(fix, list):
        items = cast(list[object], fix)
        return bool(items) and all(_has_fix(item) for item in items)
    return _has_text(fix)


def _wrong_id(name: str, found: object, rule_id: str) -> str:
    return f"{name}: 'id' is {json.dumps(found, default=str)}, it must be \"{rule_id}\""


def _rule_problems(root: Path, files: _Files, rule_id: str) -> list[str]:
    name = files.rule
    try:
        rule = _read(root, name)
    except _Unreadable as stop:
        return [str(stop)]
    metadata = rule.get("metadata")
    why = cast(_Record, metadata).get("why") if isinstance(metadata, dict) else None
    message = rule.get("message")
    replaced = _has_text(rule.get("note")) or _has_fix(rule.get("fix")) or _names_fix(message)
    checks = [
        (rule.get("id") == rule_id, _wrong_id(name, rule.get("id"), rule_id)),
        (_has_text(message), f"{name} has no 'message'"),
        (_has_text(why), f"{name} has no 'metadata.why': say why the pattern is banned"),
        (
            replaced,
            f"{name} gives no replacement: name the helper or pattern to use instead in a "
            "'note', in a 'fix', or in a line of 'message' that starts with \"Fix:\"",
        ),
    ]
    return [problem for fine, problem in checks if not fine]


def _test_problems(root: Path, files: _Files, rule_id: str) -> list[str]:
    name = files.test
    try:
        test = _read(root, name)
    except _Unreadable as stop:
        return [str(stop)]
    checks = [
        (test.get("id") == rule_id, _wrong_id(name, test.get("id"), rule_id)),
        (bool(_items(test.get("valid"))), f"{name} has no 'valid' case"),
        (bool(_items(test.get("invalid"))), f"{name} has no 'invalid' case"),
    ]
    return [problem for fine, problem in checks if not fine]


def _ignored(ignore: Path, inner: PurePosixPath) -> bool:
    try:
        lines = ignore.read_text(encoding="utf-8").splitlines()
    except (OSError, ValueError):
        return False
    named = {line.strip().strip("/") for line in lines}
    paths = {parent.as_posix() for parent in (inner, *inner.parents)}
    return bool(named & (paths | set(inner.parts)) - {".", ""})


def _ignore_problems(root: Path, files: _Files) -> list[str]:
    """ast-grep reads every YAML file below a rule folder as a rule and stops at a test file it
    finds there, unless an `.ignore` file in the rule folder names the test folder."""
    tests = PurePosixPath(files.test).parent
    return [
        f"{folder}/.ignore must hold the line {tests.relative_to(folder)}/ so that ast-grep "
        f"does not read the test files in {tests} as rules"
        for folder in files.rule_dirs
        if PurePosixPath(folder) in tests.parents
        and not _ignored(root / folder / ".ignore", tests.relative_to(folder))
    ]


def _run(binary: str, root: Path, *args: str) -> _Ran:
    clean = {
        name: value for name, value in os.environ.items() if name not in git_ops.SCRUBBED_GIT_ENV
    }
    try:
        done = subprocess.run(
            [binary, *args],
            cwd=root,
            env=clean,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            check=False,
        )
    except OSError as error:
        raise UsageError(f"{binary} could not start in {root}: {error}") from error
    stdout = done.stdout.decode("utf-8", errors="replace")
    return _Ran(done.returncode, stdout + done.stderr.decode("utf-8", errors="replace"), stdout)


def _failing_cases(binary: str, root: Path, files: _Files, rule_id: str) -> list[str]:
    # Snapshots are left out: the valid and invalid cases alone say whether the rule matches
    # what it should.
    ran = _run(
        binary,
        root,
        "test",
        "--skip-snapshot-tests",
        "--test-dir",
        posixpath.dirname(files.test),
        "--filter",
        f"^{re.escape(rule_id)}$",
    )
    if ran.code == 0:
        return []
    return [f"ast-grep test fails for the rule (exit code {ran.code})\n{tail(ran.output)}"]


def _existing_hits(binary: str, root: Path, files: _Files) -> list[linters.Hit]:
    ran = _run(binary, root, "scan", "--rule", files.rule, "--json")
    try:
        return linters.parse("ast-grep", ran.stdout, root)
    except ValueError as error:
        raise UsageError(
            f"ast-grep scan --rule {files.rule} --json printed no JSON (exit code {ran.code})\n"
            f"{tail(ran.output)}"
        ) from error


def _count(count: int, noun: str) -> str:
    return f"{count} {noun}" if count == 1 else f"{count} {noun}s"


def _show_hits(hits: Sequence[linters.Hit]) -> None:
    counts = Counter(hit.file for hit in hits)
    if not counts:
        print("no existing hit in the repository")
        return
    ranked = sorted(counts.items(), key=lambda item: (-item[1], item[0]))
    print(
        f"{_count(len(hits), 'existing hit')} in {_count(len(ranked), 'file')}, the gate fails "
        "only on a new one:"
    )
    for file, count in ranked[:SHOWN_FILES]:
        print(f"{count:>6} {file}")
    if len(ranked) > SHOWN_FILES:
        print(f"and {len(ranked) - SHOWN_FILES} more files")


def _problems(binary: str | None, root: Path, files: _Files, rule_id: str) -> list[str]:
    problems = [
        *_rule_problems(root, files, rule_id),
        *_test_problems(root, files, rule_id),
        *_ignore_problems(root, files),
    ]
    if problems or not binary:
        return problems
    return _failing_cases(binary, root, files, rule_id)


def verify(root: Path, rule_id: str) -> Verdict:
    """Check that the rule says why it exists and what to use instead, and that its test cases
    pass, printing one line per problem. A rule that holds gets its existing hits counted per
    file: they are shown and never fail the rule."""
    files = _files(root, _checked(rule_id))
    again = f"{_VERIFY} {rule_id}"
    binary = linters.ast_grep_binary(root)
    problems = _problems(binary, root, files, rule_id)
    for problem in problems:
        print(f"FAIL {rule_id}: {problem}")
    if not binary:
        raise UsageError(
            "ast-grep is not installed, so the test cases of the rule did not run and its "
            "existing hits were not counted",
            f"install ast-grep ({linters.AST_GREP_INSTALL}), then run {again} again",
        )
    if problems:
        step = f"fix {files.rule} and {files.test} as the lines above say, then run {again} again"
        return Verdict(False, step)
    hits = _existing_hits(binary, root, files)
    print(f"PASS {rule_id}: {files.rule} gives a reason and a replacement, its test cases pass")
    _show_hits(hits)
    return Verdict(True, f"commit {files.rule} and {files.test}")


def _remove(root: Path, name: str) -> None:
    try:
        (root / name).unlink()
    except OSError as error:
        raise UsageError(f"{name} could not be removed: {error}") from error
    print(f"removed {name}")


def retire(root: Path, rule_id: str) -> Verdict:
    """Delete the rule's file, its test file and the snapshot of its test."""
    files = _files(root, _checked(rule_id))
    if not (root / files.rule).is_file():
        raise UsageError(
            f"there is no rule '{rule_id}': {files.rule} does not exist",
            f"pass the id of a rule in {', '.join(files.rule_dirs)}: its file name without .yml",
        )
    removed = [name for name in (files.rule, files.test, files.snapshot) if (root / name).is_file()]
    for name in removed:
        _remove(root, name)
    step = f"commit the removal of {' and '.join(removed)}, the rule change must be committed"
    return Verdict(True, step)
