import json
import os
import re
import secrets
import shlex
import shutil
import subprocess
from collections import Counter
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import NamedTuple, cast

from gauntlet import git_ops
from gauntlet.gate_checks import Context, Result, child_env, run_shell, run_shell_apart, tail

NAME = "rules"
SHOWN_HITS = 10
BASE_SIDE = "the base content of the files"
AST_GREP_INSTALL = "npm install --global @ast-grep/cli, or brew install ast-grep"

_JS = (".js", ".jsx", ".ts", ".tsx", ".mjs", ".cjs", ".mts", ".cts")
_JSON_START = re.compile(r"^[\[{]", re.MULTILINE)
_ASSIGNMENT = re.compile(r"[A-Za-z_][A-Za-z0-9_]*=.*", re.DOTALL)
_PROGRAM = re.compile(r"[\w./+-]+")
_OWN_CONFIG_OF: Mapping[str, re.Pattern[str]] = {
    "eslint": re.compile(r"(?:eslint\.config|\.eslintrc)\.[^.]+"),
    "oxlint": re.compile(r"oxlint\.config\.[^.]+"),
}

type _Record = Mapping[str, object]


class Hit(NamedTuple):
    """One diagnostic of a lint tool. `file` is a path from the folder the tool ran in."""

    file: str
    rule: str
    line: int
    message: str


@dataclass(frozen=True)
class Tool:
    """A lint tool the gate knows. `extensions` is None for a tool that reads every source
    file."""

    name: str
    command: str
    install: str
    extensions: tuple[str, ...] | None


TOOLS = (
    Tool("eslint", "npx eslint --format json", "npm install --save-dev eslint", _JS),
    Tool("oxlint", "npx oxlint --format json", "npm install --save-dev oxlint", _JS),
    Tool(
        "ruff",
        "ruff check --no-fix --no-fix-only --force-exclude --output-format json --exit-zero",
        "uv tool install ruff, or pip install ruff",
        (".py",),
    ),
    Tool("ast-grep", "ast-grep scan --json", AST_GREP_INSTALL, None),
)


def _records(value: object) -> list[_Record]:
    items = cast(list[object], value) if isinstance(value, list) else None
    if items is None or not all(isinstance(item, dict) for item in items):
        raise ValueError("expected a list of objects")
    return cast(list[_Record], items)


def _record(value: object) -> _Record:
    return cast(_Record, value) if isinstance(value, dict) else {}


def _need(value: object, key: str) -> object:
    record = _record(value)
    if key not in record:
        raise ValueError(f"expected an object with '{key}'")
    return record[key]


def _first(value: object) -> object:
    return cast(list[object], value)[0] if isinstance(value, list) and value else None


def _text(value: object) -> str:
    return value if isinstance(value, str) else ""


def _number(value: object) -> int:
    return value if isinstance(value, int) and not isinstance(value, bool) else 0


def _relative(name: str, cwd: Path) -> str:
    if not os.path.isabs(name):
        return os.path.normpath(name)
    for path, folder in ((name, str(cwd)), (os.path.realpath(name), os.path.realpath(cwd))):
        if Path(path).is_relative_to(folder):
            return Path(path).relative_to(folder).as_posix()
    return name


def _eslint(data: object, cwd: Path) -> list[Hit]:
    hits: list[Hit] = []
    for entry in _records(data):
        file = _relative(_text(_need(entry, "filePath")), cwd)
        for found in _records(_need(entry, "messages")):
            # A message without a rule is a note of ESLint itself, such as "File ignored",
            # unless it is fatal: then the file did not parse.
            rule = _text(found.get("ruleId")) or ("parse-error" if found.get("fatal") else "")
            if rule:
                line = _number(found.get("line"))
                hits.append(Hit(file, rule, line, _text(found.get("message"))))
    return hits


def _oxlint(data: object, cwd: Path) -> list[Hit]:
    hits: list[Hit] = []
    for found in _records(_need(data, "diagnostics")):
        span = _record(_record(_first(found.get("labels"))).get("span"))
        hits.append(
            Hit(
                _relative(_text(_need(found, "filename")), cwd),
                _text(found.get("code")) or "parse-error",
                _number(span.get("line")),
                _text(found.get("message")),
            )
        )
    return hits


def _ruff(data: object, cwd: Path) -> list[Hit]:
    return [
        Hit(
            _relative(_text(_need(found, "filename")), cwd),
            _text(found.get("code")) or "invalid-syntax",
            _number(_record(found.get("location")).get("row")),
            _text(found.get("message")),
        )
        for found in _records(data)
    ]


def _ast_grep(data: object, cwd: Path) -> list[Hit]:
    hits: list[Hit] = []
    for found in _records(data):
        start = _record(_record(found.get("range")).get("start"))
        hits.append(
            Hit(
                _relative(_text(_need(found, "file")), cwd),
                _text(found.get("ruleId")) or "ast-grep",
                # ast-grep counts lines from 0.
                _number(start.get("line")) + 1,
                _text(found.get("message")) or _text(found.get("text")),
            )
        )
    return hits


_PARSERS: dict[str, Callable[[object, Path], list[Hit]]] = {
    "eslint": _eslint,
    "oxlint": _oxlint,
    "ruff": _ruff,
    "ast-grep": _ast_grep,
}


def json_in(text: str) -> object:
    """The first JSON object or list that starts a line of `text`. Raises ValueError when there
    is none."""
    # A tool may print a notice before its JSON, as oxlint does when it finds no file.
    decoder = json.JSONDecoder()
    for start in _JSON_START.finditer(text):
        try:
            return cast(object, decoder.raw_decode(text, start.start())[0])
        except ValueError:
            continue
    raise ValueError("no JSON value")


def parse(tool: str, text: str, cwd: Path) -> list[Hit]:
    """The diagnostics in the JSON `tool` printed when it ran in the folder `cwd`. Raises
    ValueError when `text` does not hold JSON of that tool's shape."""
    return _PARSERS[tool](json_in(text), cwd)


def _is_ast_grep(program: str) -> bool:
    try:
        done = subprocess.run(
            [program, "--version"],
            env=child_env(()),
            stdin=subprocess.DEVNULL,
            capture_output=True,
            timeout=10,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return False
    lines = done.stdout.decode("utf-8", errors="replace").splitlines()
    return done.returncode == 0 and any(line.startswith("ast-grep ") for line in lines)


def _local_binary(program: str, root: Path) -> str | None:
    """Path to a project-local executable in `.venv/bin` or `node_modules/.bin`, or None."""
    venv = root / ".venv" / "bin" / program
    if venv.is_file() and os.access(venv, os.X_OK):
        return str(venv)
    for folder in (root, *root.parents):
        candidate = folder / "node_modules" / ".bin" / program
        if candidate.is_file() and os.access(candidate, os.X_OK):
            return str(candidate)
    return None


def ast_grep_binary(root: Path | None = None) -> str | None:
    """The name or path ast-grep is installed under, or None when it is not installed. `sg`
    counts only when it says it is ast-grep: Linux has an unrelated command of that name."""
    if shutil.which("ast-grep"):
        return "ast-grep"
    if root is not None and (local := _local_binary("ast-grep", root)):
        return local
    return "sg" if _is_ast_grep("sg") else None


class _Crashed(Exception):
    def __init__(self, detail: str, output: str) -> None:
        super().__init__(detail)
        self.detail = detail
        self.output = output


@dataclass(frozen=True)
class _Job:
    """One configured tool with the changed files it handles. `missing` names the program its
    command line needs and this machine lacks, and `keep` is the `envKeep` setting."""

    tool: Tool
    line: str
    files: tuple[str, ...]
    missing: str | None
    keep: tuple[str, ...]
    root: Path
    dep_dirs: tuple[str, ...]


class _New(NamedTuple):
    tool: str
    file: str
    rule: str
    head: int
    base: int
    base_file: str


def _default_line(tool: Tool, root: Path) -> str:
    if tool.name == "ast-grep":
        binary = ast_grep_binary(root)
        if binary and binary != "ast-grep":
            return f"{shlex.quote(binary)}{tool.command.removeprefix('ast-grep')}"
    if (
        tool.name == "ruff"
        and not _resolves("ruff", root)
        and (local := _local_binary("ruff", root))
    ):
        return f"{shlex.quote(local)}{tool.command.removeprefix('ruff')}"
    return tool.command


def _program(line: str) -> list[str]:
    try:
        words = shlex.split(line)
    except ValueError:
        return []
    while words and _ASSIGNMENT.fullmatch(words[0]):
        words.pop(0)
    return words


def _resolves(program: str, root: Path) -> bool:
    return run_shell(f"command -v {shlex.quote(program)}", root, ()).code == 0


def _in_node_modules(program: str, root: Path) -> bool:
    folders = (root, *root.parents)
    return any((folder / "node_modules" / ".bin" / program).exists() for folder in folders)


def _missing(tool: Tool, line: str, root: Path) -> str | None:
    words = _program(line)
    if not words or not _PROGRAM.fullmatch(words[0]):
        # A line that starts with shell syntax, or that cannot be split into words, is left
        # to the shell: it runs, or the shell says what is wrong with it.
        return None
    if not _resolves(words[0], root):
        return words[0]
    if words[:2] != ["npx", tool.name]:
        return None
    # Without this, npx would download a tool the project has not installed.
    found = _in_node_modules(tool.name, root) or _resolves(tool.name, root)
    return None if found else tool.name


def _is_config_name(name: str) -> bool:
    base = PurePosixPath(name).name
    return any(pattern.fullmatch(base) for pattern in _OWN_CONFIG_OF.values())


def _is_root_config(tool_name: str, name: str) -> bool:
    pattern = _OWN_CONFIG_OF.get(tool_name)
    path = PurePosixPath(name)
    return pattern is not None and len(path.parts) == 1 and bool(pattern.fullmatch(path.name))


def _measured(tool_name: str, name: str, extensions: Sequence[str]) -> bool:
    # A tool's own configuration file at the repository root is left out of that tool's files:
    # the base side could not hold both its old content and its present configuration.
    return PurePosixPath(name).suffix in extensions and not _is_root_config(tool_name, name)


def _job(tool: Tool, context: Context) -> _Job:
    extensions = context.settings.source_exts if tool.extensions is None else tool.extensions
    files = tuple(name for name in context.changed if _measured(tool.name, name, extensions))
    line = context.settings.linters[tool.name] or _default_line(tool, context.root)
    missing = _missing(tool, line, context.root) if files else None
    return _Job(
        tool,
        line,
        files,
        missing,
        context.settings.env_keep,
        context.root,
        context.settings.dep_dirs,
    )


def _argument(name: str) -> str:
    return f"./{name}" if name.startswith("-") else name


def _measure(job: _Job, files: Sequence[str], cwd: Path, side: str) -> list[Hit]:
    line = f"{job.line} {shlex.join(_argument(name) for name in files)}"
    env = git_ops.tree_env(job.root, cwd, job.dep_dirs) if side == BASE_SIDE else None
    ran = run_shell_apart(line, cwd, job.keep, env)
    try:
        hits = parse(job.tool.name, ran.stdout, cwd)
    except ValueError as error:
        shown = " ".join(job.line.split())
        detail = (
            f"{job.tool.name} printed no JSON diagnostics on {side} (exit code {ran.code}): {shown}"
        )
        raise _Crashed(detail, tail(ran.stdout + ran.stderr)) from error
    return [hit for hit in hits if hit.file in files]


def _measure_subset(
    tree: Path,
    base: str,
    jobs: Sequence[_Job],
    head: Mapping[str, Sequence[Hit]],
    old: Mapping[str, str],
    subset: Sequence[str],
) -> dict[str, list[Hit]]:
    if not subset:
        return {job.tool.name: [] for job in jobs}
    subset_set = set(subset)
    before = sorted({old.get(file, file) for file in subset})
    there = git_ops.rewind_files(tree, base, subset, before)
    hits: dict[str, list[Hit]] = {}
    for job in jobs:
        mine = {
            old.get(hit.file, hit.file) for hit in head[job.tool.name] if hit.file in subset_set
        }
        files = [path for path in there if path in mine]
        hits[job.tool.name] = _measure(job, files, tree, BASE_SIDE) if files else []
    return hits


def _on_base(
    context: Context,
    jobs: Sequence[_Job],
    head: Mapping[str, Sequence[Hit]],
    old: Mapping[str, str],
) -> dict[str, list[Hit]]:
    name = f"gate-rules-{context.base[:12]}-{secrets.token_hex(3)}"
    commit = git_ops.resolve_commit(context.root, "HEAD")
    settings = context.settings
    tree = git_ops.create_tree(context.root, commit, name, settings.dep_dirs, settings.link_paths)
    try:
        now = sorted({hit.file for hits in head.values() for hit in hits})
        ordinary = [file for file in now if not _is_config_name(file)]
        configs = [file for file in now if _is_config_name(file)]
        first = _measure_subset(tree, context.base, jobs, head, old, ordinary)
        second = _measure_subset(tree, context.base, jobs, head, old, configs)
        return {job.tool.name: [*first[job.tool.name], *second[job.tool.name]] for job in jobs}
    finally:
        git_ops.remove_tree(context.root, name, settings.dep_dirs)


def _base_hits(
    context: Context,
    jobs: Sequence[_Job],
    head: Mapping[str, Sequence[Hit]],
    old: Mapping[str, str],
) -> dict[str, list[Hit]]:
    """What each tool finds, with the rules of today, in the base commit's content of the files
    that have a hit now. A throwaway tree of HEAD gets that content back, each file at the path
    it had on the base commit, so every configuration file in it stays the present one. A file
    without a hit now cannot have a new one and is left as it is."""
    if not any(head.values()):
        return {name: [] for name in head}
    return _on_base(context, jobs, head, old)


def _new(tool: str, head: Sequence[Hit], base: Sequence[Hit], old: Mapping[str, str]) -> list[_New]:
    before = Counter((hit.file, hit.rule) for hit in base)
    now = Counter((hit.file, hit.rule) for hit in head)
    found: list[_New] = []
    for (file, rule), count in sorted(now.items()):
        base_file = old.get(file, file)
        if count > before[(base_file, rule)]:
            found.append(_New(tool, file, rule, count, before[(base_file, rule)], base_file))
    return found


def _hits(count: int) -> str:
    return f"{count} hit" if count == 1 else f"{count} hits"


def _named(new: _New) -> str:
    moved = "" if new.base_file == new.file else f" as {new.base_file}"
    return (
        f"{new.file}: {_hits(new.head)} of {new.rule} ({new.tool}), {new.base} on the base "
        f"commit{moved}"
    )


def _shown(found: Sequence[_New], head: Mapping[str, Sequence[Hit]]) -> str:
    lines: dict[str, list[str]] = {}
    for new in found:
        hits = [hit for hit in head[new.tool] if (hit.file, hit.rule) == (new.file, new.rule)]
        for hit in sorted(hits, key=lambda hit: hit.line):
            message = (hit.message.strip().splitlines() or [""])[0]
            lines.setdefault(new.file, []).append(
                f"{hit.file}:{hit.line}: {hit.rule} ({new.tool}): {message}"
            )
    shown: list[str] = []
    for file, mine in lines.items():
        shown += mine[:SHOWN_HITS]
        if len(mine) > SHOWN_HITS:
            shown.append(f"{file}: and {len(mine) - SHOWN_HITS} more")
    return "\n".join(shown)


def _verdict(context: Context, jobs: Sequence[_Job], without: str) -> Result:
    head = {job.tool.name: _measure(job, job.files, context.root, "HEAD") for job in jobs}
    old = {new: before for before, new in git_ops.renamed(context.root, context.base).items()}
    base = _base_hits(context, jobs, head, old)
    found = [new for name in head for new in _new(name, head[name], base[name], old)]
    files = len({name for job in jobs for name in job.files})
    added = sum(new.head - new.base for new in found)
    kept = sum(len(hits) for hits in head.values()) - added
    counts = f"{files} files, {kept} existing hits kept, {added} new"
    if not found:
        return Result(NAME, "pass", counts + without)
    named = "; ".join(_named(new) for new in found)
    return Result(NAME, "fail", f"{counts}: {named}{without}", _shown(found, head))


def _without(jobs: Sequence[_Job]) -> list[str]:
    return [
        f"without {job.tool.name}, which is not installed ('{job.missing}' was not found, "
        f"install it with {job.tool.install})"
        for job in jobs
        if job.missing
    ]


def _idle(jobs: Sequence[_Job], without: Sequence[str]) -> str:
    unused = [job.tool.name for job in jobs if not job.files]
    reasons = [f"no changed file for {', '.join(unused)}"] if unused else []
    return "; ".join(reasons + ([f"ran {' and '.join(without)}"] if without else []))


def check(context: Context) -> Result:
    """No changed file has more hits of a lint rule than its content on the base commit has
    under the rules of today. Hits that were there before are kept, and a renamed file is
    compared with itself under its old name."""
    configured = context.settings.linters
    jobs = [_job(tool, context) for tool in TOOLS if tool.name in configured]
    if not jobs:
        return Result(NAME, "skip", "no linter configured")
    without = _without(jobs)
    ready = [job for job in jobs if job.files and not job.missing]
    if not ready:
        return Result(NAME, "skip", _idle(jobs, without))
    try:
        return _verdict(context, ready, f"; ran {' and '.join(without)}" if without else "")
    except _Crashed as stop:
        return Result(NAME, "fail", stop.detail, stop.output)
