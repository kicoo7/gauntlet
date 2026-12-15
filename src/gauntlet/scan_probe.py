"""How many hits a short, recommended rule set of oxlint and of ruff has in the tracked files
today. Each tool runs with exactly those rules and with none of the repository's own
configuration, changes no file and has a time limit. A tool that is not installed, fails or
runs out of time is reported as unavailable with the reason, never as a tool without hits."""

import contextlib
import json
import os
import re
import shutil
import signal
import subprocess
import tempfile
import time
from collections import Counter
from collections.abc import Callable, Iterator, Sequence
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import cast

from gauntlet import linters, secret_scan
from gauntlet.gate_checks import child_env
from gauntlet.linters import Hit
from gauntlet.scan_files import Checkout, items, table

OXLINT_RULES = (
    "eslint/no-async-promise-executor",
    "eslint/no-cond-assign",
    "eslint/no-constant-binary-expression",
    "eslint/no-constant-condition",
    "eslint/no-debugger",
    "eslint/no-dupe-else-if",
    "eslint/no-dupe-keys",
    "eslint/no-fallthrough",
    "eslint/no-self-compare",
    "eslint/no-unsafe-optional-chaining",
    "eslint/use-isnan",
    "eslint/valid-typeof",
)
RUFF_RULES = (
    "B006",
    "B012",
    "B015",
    "B017",
    "B018",
    "B023",
    "B904",
    "E722",
    "F601",
    "F632",
    "F821",
    "RUF006",
)
TIMEOUT = 60.0
ARGUMENT_CHARS = 100_000
NAMED_FILES = 10
SHOWN_LINES = 6

_NOT_PARSED = frozenset({"parse-error", "invalid-syntax"})
_OXLINT_CODE = re.compile(r"([\w-]+)\((.+)\)")
_OXLINT_UNOPENED = re.compile(r"Failed to open file (.+) with error ")
_RUFF_SKIPPED = re.compile(r"^warning: Failed to lint (.+): [^:\n]+$", re.MULTILINE)


class _Unavailable(Exception):
    def __init__(self, reason: str, output: str = "") -> None:
        super().__init__(reason)
        self.reason = reason
        self.output = output


@dataclass(frozen=True)
class _Tool:
    """A lint tool to probe. `command` gives the arguments that select the rules and shut the
    repository's configuration out, for a scratch folder the tool may read a file from. `read`
    gives the hits in what a run printed to stdout and to stderr in the folder it ran in."""

    name: str
    rules: tuple[str, ...]
    extensions: tuple[str, ...]
    install: str
    find: Callable[[Path], str | None]
    command: Callable[[Path], list[str]]
    read: Callable[[str, str, Path], list[Hit]]


def _find_ruff(root: Path) -> str | None:
    return shutil.which("ruff") or linters.local_binary("ruff", root)


def _find_oxlint(root: Path) -> str | None:
    return linters.local_binary("oxlint", root) or shutil.which("oxlint")


def _ruff_command(_scratch: Path) -> list[str]:
    return [
        "check",
        "--isolated",
        "--no-cache",
        "--no-fix",
        "--exit-zero",
        "--output-format",
        "json",
        "--select",
        ",".join(RUFF_RULES),
    ]


def _oxlint_command(scratch: Path) -> list[str]:
    config = scratch / "oxlintrc.json"
    config.write_text("{}\n", encoding="utf-8")
    switched_on = [word for rule in OXLINT_RULES for word in ("-W", rule)]
    options = ["--disable-nested-config", "--no-ignore", "-A", "all", *switched_on]
    return ["-c", str(config), *options, "-f", "json"]


def _read_ruff(stdout: str, stderr: str, root: Path) -> list[Hit]:
    """What ruff found. A file it could not read, such as one that is not UTF-8, is named in a
    warning only: it counts as a file that was not parsed."""
    skipped = _RUFF_SKIPPED.findall(stderr)
    unread = [Hit(os.path.normpath(name), "invalid-syntax", 0, "") for name in skipped]
    return [*linters.parse("ruff", stdout, root), *unread]


def _read_oxlint(stdout: str, _stderr: str, root: Path) -> list[Hit]:
    """What oxlint found. A diagnostic without a file name is about a file oxlint could not
    open, such as one that is not UTF-8, which only its message names: it counts as a file that
    was not parsed."""
    data = linters.json_in(stdout)
    for found in items(table(data).get("diagnostics")):
        entry = cast(dict[str, object], found) if isinstance(found, dict) else {"filename": ""}
        if "filename" not in entry:
            message = str(entry.get("message"))
            named = _OXLINT_UNOPENED.search(message)
            entry["filename"] = named[1] if named else message
    return linters.parse("oxlint", json.dumps(data), root)


_INSTALL = {tool.name: tool.install for tool in linters.TOOLS}
TOOLS = (
    _Tool(
        "oxlint",
        OXLINT_RULES,
        (".js", ".jsx", ".ts", ".tsx", ".mjs", ".cjs", ".mts", ".cts"),
        _INSTALL["oxlint"],
        _find_oxlint,
        _oxlint_command,
        _read_oxlint,
    ),
    _Tool("ruff", RUFF_RULES, (".py",), _INSTALL["ruff"], _find_ruff, _ruff_command, _read_ruff),
)


def _batches(files: Sequence[str]) -> Iterator[list[str]]:
    """The files in groups whose names fit on one command line."""
    batch: list[str] = []
    for name in files:
        if batch and sum(map(len, batch)) + len(name) > ARGUMENT_CHARS:
            yield batch
            batch = []
        batch.append(name)
    if batch:
        yield batch


def _shown(output: str) -> str:
    """The start and the end of what a tool printed, with what `redact` hides in a log hidden."""
    lines = [line for line in secret_scan.redact(output).splitlines() if line.strip()]
    if len(lines) > 2 * SHOWN_LINES:
        lines = [*lines[:SHOWN_LINES], "...", *lines[-SHOWN_LINES:]]
    return "\n".join(lines)


def _stop(process: subprocess.Popen[bytes]) -> None:
    with contextlib.suppress(ProcessLookupError):
        os.killpg(process.pid, signal.SIGKILL)
    process.kill()
    process.communicate()


def _run(arguments: Sequence[str], cwd: Path, seconds: float) -> tuple[int, str, str]:
    """(exit code, stdout, stderr) of the program, which runs in a process group of its own so
    that everything it started stops with it: past `seconds`, which raises
    subprocess.TimeoutExpired, and when this command itself is interrupted."""
    process = subprocess.Popen(
        arguments,
        cwd=cwd,
        env=child_env(()),
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        start_new_session=True,
    )
    try:
        out, err = process.communicate(timeout=max(seconds, 0.001))
    except BaseException:
        _stop(process)
        raise
    return process.returncode, out.decode("utf-8", "replace"), err.decode("utf-8", "replace")


def _rule(tool: _Tool, hit: Hit) -> str:
    return _OXLINT_CODE.sub(r"\1/\2", hit.rule) if tool.name == "oxlint" else hit.rule


def _refused(tool: _Tool, code: int, stdout: str) -> str | None:
    """Why the output of a run cannot be counted, or None when it can."""
    if tool.name == "ruff":
        return None if code == 0 else f"ruff stopped with exit code {code}"
    known = table(linters.json_in(stdout)).get("number_of_rules")
    if known == len(tool.rules):
        return None
    return f"this oxlint switched on {known} of the {len(tool.rules)} rules: it lacks the others"


def _measure(
    tool: _Tool, line: Sequence[str], files: Sequence[str], root: Path, left: float
) -> list[Hit]:
    code, stdout, stderr = _run([*line, "--", *files], root, left)
    try:
        hits = tool.read(stdout, stderr, root)
        refused = _refused(tool, code, stdout)
    except ValueError:
        refused = f"{tool.name} printed no JSON diagnostics (exit code {code})"
        hits = []
    if refused:
        raise _Unavailable(refused, _shown(stdout + stderr))
    return [Hit(hit.file, _rule(tool, hit), hit.line, hit.message) for hit in hits]


def _all_hits(
    tool: _Tool, program: str, files: Sequence[str], root: Path, seconds: float
) -> list[Hit]:
    deadline = time.monotonic() + seconds
    hits: list[Hit] = []
    with tempfile.TemporaryDirectory(prefix="gauntlet-probe-") as scratch:
        line = [program, *tool.command(Path(scratch))]
        for batch in _batches(files):
            try:
                hits += _measure(tool, line, batch, root, deadline - time.monotonic())
            except subprocess.TimeoutExpired:
                limit = f"{seconds:g} second" if seconds == 1 else f"{seconds:g} seconds"
                raise _Unavailable(f"{tool.name} did not finish within {limit}") from None
            except OSError as error:
                raise _Unavailable(f"{program} could not start: {error}") from error
    return hits


def _counted(
    tool: _Tool, program: str, files: Sequence[str], hits: Sequence[Hit]
) -> dict[str, object]:
    by_rule = Counter(hit.rule for hit in hits)
    in_files = Counter(rule for rule, _ in {(hit.rule, hit.file) for hit in hits})
    broken = sorted({hit.file for hit in hits if hit.rule in _NOT_PARSED})
    return {
        "status": "ok",
        "program": program,
        "files": len(files),
        "rules": [
            {"rule": rule, "hits": by_rule[rule], "files": in_files[rule]} for rule in tool.rules
        ],
        "notParsed": {"files": len(broken), "first": broken[:NAMED_FILES]},
    }


def _probed(tool: _Tool, tree: Checkout, seconds: float) -> dict[str, object]:
    files = [
        name
        for name in tree.tracked
        if PurePosixPath(name).suffix in tool.extensions and (tree.root / name).is_file()
    ]
    if not files:
        endings = ", ".join(tool.extensions)
        return {"status": "skipped", "reason": f"no tracked file ends in {endings}"}
    program = tool.find(tree.root)
    if program is None:
        raise _Unavailable(f"{tool.name} is not installed (install it with {tool.install})")
    return _counted(tool, program, files, _all_hits(tool, program, files, tree.root, seconds))


def _entry(tool: _Tool, tree: Checkout, seconds: float) -> dict[str, object]:
    try:
        found = _probed(tool, tree, seconds)
    except _Unavailable as stop:
        found = {"status": "unavailable", "reason": stop.reason}
        if stop.output:
            found["output"] = stop.output
    return {**found, "recommended": list(tool.rules)}


def probe(tree: Checkout, seconds: float = TIMEOUT) -> dict[str, dict[str, object]]:
    """{tool: what its recommended rules find} for oxlint and ruff. Every entry names the
    `recommended` rules. One with the status `ok` counts the hits of each, one with `skipped`
    says there is no file for the tool, and one with `unavailable` says why the tool could not
    answer."""
    return {tool.name: _entry(tool, tree, seconds) for tool in TOOLS}
