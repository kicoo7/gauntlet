import json
import os
import re
import secrets
import shlex
import shutil
import subprocess
import tempfile
from collections import Counter
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, replace
from pathlib import Path, PurePosixPath
from typing import NamedTuple, cast

from gauntlet import git_ops
from gauntlet.config import Config
from gauntlet.gate_checks import Context, Result, child_env, run_shell, run_shell_apart, tail

NAME = "rules"
SHOWN_HITS = 10
BASE_SIDE = "the base content of the files"
MISSING_NOTE = "configured linter not installed: "
SKIPPED_ESLINT_NOTE = (
    "; eslint not checked by the hook: the eslint line does not read stdin; the gate checks it"
)
AST_GREP_INSTALL = "npm install --global @ast-grep/cli, or brew install ast-grep"

_JS = (".js", ".jsx", ".ts", ".tsx", ".mjs", ".cjs", ".mts", ".cts")
_JSON_START = re.compile(r"^[\[{]", re.MULTILINE)
_ASSIGNMENT = re.compile(r"[A-Za-z_][A-Za-z0-9_]*=.*", re.DOTALL)
_LEADING = re.compile(
    r"^((?:\s*[A-Za-z_][A-Za-z0-9_]*=(?:'[^']*'|\"[^\"]*\"|\S+))*\s*)(\S+)(.*)$",
    re.DOTALL,
)
_PROGRAM = re.compile(r"[\w./+-]+")
_BARE_PROGRAM = re.compile(r"[\w.+-]+")
_OWN_CONFIG_OF: Mapping[str, re.Pattern[str]] = {
    "eslint": re.compile(r"(?:eslint\.config|\.eslintrc)\.[^.]+"),
    "oxlint": re.compile(r"(?:oxlint\.config\.[^.]+|\.oxlintrc\.jsonc?)"),
    "ruff": re.compile(r"(?:\.?ruff\.toml|pyproject\.toml)"),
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


def local_binary(program: str, root: Path) -> str | None:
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
    if root is not None and (local := local_binary("ast-grep", root)):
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
        and (local := local_binary("ruff", root))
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


def _bare_program(line: str) -> tuple[str, str, str] | None:
    match = _LEADING.match(line)
    prefix, program, rest = match.groups() if match else ("", "", "")
    return (prefix, program, rest) if _BARE_PROGRAM.fullmatch(program) else None


def _resolve_custom(line: str, root: Path) -> str:
    parts = _bare_program(line)
    if parts is None:
        return line
    prefix, program, rest = parts
    if _resolves(program, root) or not (local := local_binary(program, root)):
        return line
    return f"{prefix}{shlex.quote(local)}{rest}"


def _command_line(tool: Tool, root: Path, settings: Config) -> str:
    custom = settings.linters[tool.name]
    return _resolve_custom(custom, root) if custom else _default_line(tool, root)


def _job_for(tool: Tool, root: Path, settings: Config, changed: Sequence[str]) -> _Job:
    extensions = settings.source_exts if tool.extensions is None else tool.extensions
    files = tuple(name for name in changed if _measured(tool.name, name, extensions))
    line = _command_line(tool, root, settings)
    missing = _missing(tool, line, root) if files else None
    return _Job(tool, line, files, missing, settings.env_keep, root, settings.dep_dirs)


def _job(tool: Tool, context: Context) -> _Job:
    return _job_for(tool, context.root, context.settings, context.changed)


def installed_tools(root: Path, settings: Config) -> dict[str, str | None]:
    """{tool_name: missing_program_or_None} for every linter configured in `settings`."""
    found: dict[str, str | None] = {}
    for tool in TOOLS:
        if tool.name in settings.linters:
            line = _command_line(tool, root, settings)
            found[tool.name] = _missing(tool, line, root)
    return found


def _matching_configs(root: Path, pattern: re.Pattern[str], skip_dirs: set[str]) -> list[Path]:
    found: list[Path] = []
    if not root.is_dir():
        return found
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = sorted(d for d in dirnames if d not in skip_dirs and d != ".git")
        folder = Path(dirpath)
        for filename in sorted(filenames):
            if pattern.fullmatch(filename):
                found.append(folder / filename)
    return found


def _tool_config_files(root: Path, name: str, skip_dirs: set[str]) -> list[Path]:
    if pattern := _OWN_CONFIG_OF.get(name):
        files = _matching_configs(root, pattern, skip_dirs)
        if name == "eslint" and (root / "package.json").is_file():
            files.append(root / "package.json")
        return files
    sg = root / "sgconfig.yml"
    return [sg] if sg.is_file() else []


def config_files(root: Path, settings: Config) -> list[Path]:
    """Configuration files owned by the linters enabled in `settings`."""
    skip_dirs = set(settings.dep_dirs) | {".git", "__pycache__", ".pytest_cache"}
    found = [
        path for name in settings.linters for path in _tool_config_files(root, name, skip_dirs)
    ]
    return sorted(dict.fromkeys(found))


def probe_hits(root: Path, settings: Config, tool_name: str, rel_path: str) -> list[Hit] | None:
    """Run configured `tool_name` directly on `rel_path` in `root`, bypassing `sourceExts`
    filtering. Returns None if the tool is not configured, missing, or fails to produce JSON."""
    tool = next((item for item in TOOLS if item.name == tool_name), None)
    if tool is None or tool_name not in settings.linters:
        return None
    line = _command_line(tool, root, settings)
    if _missing(tool, line, root) is not None:
        return None
    job = _Job(tool, line, (rel_path,), None, settings.env_keep, root, settings.dep_dirs)
    try:
        return _measure(job, (rel_path,), root, "sabotage")
    except _Crashed:
        return None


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


def _named(new: _New, side_label: str = "on the base commit") -> str:
    moved = "" if new.base_file == new.file else f" as {new.base_file}"
    return (
        f"{new.file}: {_hits(new.head)} of {new.rule} ({new.tool}), {new.base} {side_label}{moved}"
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


def _finish_verdict(
    counts: str,
    found: Sequence[_New],
    hits: Mapping[str, Sequence[Hit]],
    suffix: str,
    side: str = "on the base commit",
) -> Result:
    if not found:
        return Result(NAME, "fail" if suffix else "pass", counts + suffix)
    named = "; ".join(_named(new, side) for new in found)
    return Result(NAME, "fail", f"{counts}: {named}{suffix}", _shown(found, hits))


def _verdict(context: Context, jobs: Sequence[_Job], without: str) -> Result:
    head = {job.tool.name: _measure(job, job.files, context.root, "HEAD") for job in jobs}
    old = {new: before for before, new in git_ops.renamed(context.root, context.base).items()}
    base = _base_hits(context, jobs, head, old)
    found = [new for name in head for new in _new(name, head[name], base[name], old)]
    files = len({name for job in jobs for name in job.files})
    added = sum(new.head - new.base for new in found)
    kept = sum(len(hits) for hits in head.values()) - added
    counts = f"{files} files, {kept} existing hits kept, {added} new"
    return _finish_verdict(counts, found, head, without)


def _missing_detail(jobs: Sequence[_Job]) -> str:
    missing = [
        f"{job.tool.name} ('{job.missing}' was not found, install it with {job.tool.install})"
        for job in jobs
        if job.missing
    ]
    return f"{MISSING_NOTE}{'; '.join(missing)}" if missing else ""


def _idle_result(jobs: Sequence[_Job], missing: str) -> Result:
    unused = [job.tool.name for job in jobs if not job.files]
    reasons = [f"no changed file for {', '.join(unused)}"] if unused else []
    detail = "; ".join([*reasons, *([missing] if missing else [])])
    return Result(NAME, "fail" if missing else "skip", detail)


def _link_temp_configs(root: Path, tmp: Path, settings: Config) -> None:
    for item in (
        "sgconfig.yml",
        "rules",
        ".gauntlet",
        "tsconfig.json",
        "jsconfig.json",
        *settings.dep_dirs,
    ):
        src = root / item
        dst = tmp / item
        if src.exists() and not dst.exists():
            dst.parent.mkdir(parents=True, exist_ok=True)
            dst.symlink_to(src)
    for cfg in config_files(root, settings):
        rel = cfg.relative_to(root)
        dst = tmp / rel
        if not dst.exists():
            dst.parent.mkdir(parents=True, exist_ok=True)
            dst.symlink_to(cfg)


def _working_tree_matches(root: Path, blobs: Mapping[str, bytes]) -> bool:
    for path, expected in blobs.items():
        full = root / path
        try:
            if not full.is_file() or full.read_bytes() != expected:
                return False
        except OSError:
            return False
    return True


def _measure_blobs(
    job: _Job,
    blobs: Mapping[str, bytes],
    root: Path,
    settings: Config,
    side: str,
    *,
    allow_working_tree: bool = False,
) -> list[Hit]:
    if not blobs:
        return []
    if allow_working_tree and _working_tree_matches(root, blobs):
        return _measure(job, sorted(blobs), root, side)
    with tempfile.TemporaryDirectory(prefix="gauntlet-hook-") as raw_tmp:
        tmp = Path(raw_tmp).resolve()
        _link_temp_configs(root, tmp, settings)
        for path, content in blobs.items():
            dest = tmp / path
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(content)
        return _measure(job, sorted(blobs), tmp, side)


_ESLINT_LINT_TEXT_SCRIPT = (
    'const fs=require("node:fs"),path=require("node:path"),'
    '{createRequire}=require("node:module");'
    'const req=createRequire(path.join(process.cwd(),"package.json"));'
    'const mod=req("eslint");'
    "(async()=>{"
    'const cfg=JSON.parse(fs.readFileSync(0,"utf8"));'
    'const ESLint=typeof mod.loadESLint==="function"'
    "?await mod.loadESLint({cwd:process.cwd()}):mod.ESLint;"
    "const eslint=new ESLint({cwd:process.cwd()});"
    "const out=[];"
    "for(const it of cfg.items){"
    "const r=await eslint.lintText(it.text,{filePath:path.resolve(process.cwd(),it.filePath)});"
    "for(const entry of r){"
    "if(cfg.quiet&&Array.isArray(entry.messages)){"
    "entry.messages=entry.messages.filter(m=>m.severity===2||m.fatal);}"
    "out.push(entry);}}"
    "process.stdout.write(JSON.stringify(out));"
    "})().catch(e=>{process.stderr.write(String(e&&e.stack||e)+'\\n');process.exit(2);});"
)
_JS_RUNNERS = frozenset({"npx", "pnpm", "yarn", "bunx", "bun"})


class _UnverifiedStdin(Exception):
    """Raised when a custom ESLint wrapper does not verifiably lint the stdin parent blob."""


def _eslint_tokens(line: str) -> list[str]:
    try:
        tokens = shlex.split(line)
    except ValueError:
        return []
    idx = 0
    while idx < len(tokens) and _ASSIGNMENT.fullmatch(tokens[idx]):
        idx += 1
    return tokens[idx:]


def _resolves_to_eslint(line: str) -> bool:
    tokens = _eslint_tokens(line)
    if not tokens:
        return False
    idx = 0
    first = Path(tokens[0]).name
    if first in _JS_RUNNERS:
        idx = 1
        if idx < len(tokens) and tokens[idx] in ("exec", "x"):
            idx += 1
        while idx < len(tokens) and tokens[idx].startswith("-"):
            idx += 1
    return idx < len(tokens) and Path(tokens[idx]).name == "eslint"


def _measure_stdin_each(
    job: _Job, blobs: Mapping[str, bytes], root: Path, side: str, line_for: Callable[[str], str]
) -> list[Hit]:
    found: list[Hit] = []
    for path in sorted(blobs):
        line = line_for(path)
        ran = run_shell_apart(line, root, job.keep, None, stdin_bytes=blobs[path])
        try:
            hits = parse(job.tool.name, ran.stdout, root)
        except ValueError as error:
            shown = " ".join(job.line.split())
            detail = (
                f"{job.tool.name} printed no JSON diagnostics on {side} "
                f"(exit code {ran.code}): {shown}"
            )
            raise _Crashed(detail, tail(ran.stdout + ran.stderr)) from error
        found.extend(Hit(path, hit.rule, hit.line, hit.message) for hit in hits)
    return found


def _measure_ruff_stdin(job: _Job, blobs: Mapping[str, bytes], root: Path, side: str) -> list[Hit]:
    return _measure_stdin_each(
        job, blobs, root, side, lambda path: f"{job.line} --stdin-filename {shlex.quote(path)} -"
    )


def _verified_source(entry: _Record, parent_text: str) -> bool:
    for key in ("source", "output"):
        value = entry.get(key)
        if isinstance(value, str):
            return value == parent_text
    return False


def _verified_eslint_stdin_entry(
    raw_stdout: str, path: str, parent_text: str, root: Path
) -> list[Hit]:
    try:
        entries = _records(json_in(raw_stdout))
    except ValueError as error:
        raise _UnverifiedStdin from error
    if len(entries) != 1 or _relative(_text(entries[0].get("filePath")), root) != path:
        raise _UnverifiedStdin
    if not _verified_source(entries[0], parent_text):
        raise _UnverifiedStdin
    return _eslint(entries, root)


def _measure_eslint_stdin(job: _Job, blobs: Mapping[str, bytes], root: Path) -> list[Hit]:
    found: list[Hit] = []
    for path in sorted(blobs):
        parent_text = blobs[path].decode("utf-8", errors="replace")
        line = f"{job.line} --stdin --stdin-filename {shlex.quote(path)}"
        ran = run_shell_apart(line, root, job.keep, None, stdin_bytes=blobs[path])
        hits = _verified_eslint_stdin_entry(ran.stdout, path, parent_text, root)
        found.extend(Hit(path, hit.rule, hit.line, hit.message) for hit in hits)
    return found


def _measure_eslint_lint_text(
    job: _Job, blobs: Mapping[str, bytes], root: Path, side: str
) -> list[Hit] | None:
    if not shutil.which("node"):
        return None
    quiet = "--quiet" in _eslint_tokens(job.line)
    payload = json.dumps(
        {
            "quiet": quiet,
            "items": [
                {"filePath": path, "text": blobs[path].decode("utf-8", errors="replace")}
                for path in sorted(blobs)
            ],
        }
    ).encode("utf-8")
    line = f"node -e {shlex.quote(_ESLINT_LINT_TEXT_SCRIPT)}"
    ran = run_shell_apart(line, root, job.keep, None, stdin_bytes=payload)
    if ran.code != 0 and "Cannot find module 'eslint'" in ran.stderr:
        return None
    try:
        return parse("eslint", ran.stdout, root)
    except ValueError as error:
        if ran.code != 0 and "MODULE_NOT_FOUND" in ran.stderr:
            return None
        shown = " ".join(job.line.split())
        detail = (
            f"{job.tool.name} printed no JSON diagnostics on {side} (exit code {ran.code}): {shown}"
        )
        raise _Crashed(detail, tail(ran.stdout + ran.stderr)) from error


def _measure_parent_blobs(
    job: _Job, blobs: Mapping[str, bytes], root: Path, settings: Config, side: str
) -> list[Hit]:
    if not blobs:
        return []
    if job.tool.name == "ruff":
        return _measure_ruff_stdin(job, blobs, root, side)
    if job.tool.name == "eslint":
        if _resolves_to_eslint(job.line):
            found = _measure_eslint_lint_text(job, blobs, root, side)
            if found is not None:
                return found
        return _measure_eslint_stdin(job, blobs, root)
    return _measure_blobs(job, blobs, root, settings, side, allow_working_tree=False)


def _measure_one_parent(
    root: Path,
    settings: Config,
    job: _Job,
    staged_hits: Sequence[Hit],
    parent_blobs: Mapping[str, bytes],
    old_of: Mapping[str, str],
    old_display: dict[str, str],
) -> Counter[tuple[str, str]]:
    wanted: dict[str, bytes] = {}
    for hit in staged_hits:
        old_path = old_of.get(hit.file, hit.file)
        if old_path in parent_blobs:
            wanted[hit.file] = parent_blobs[old_path]
            old_display.setdefault(hit.file, old_path)
    if not wanted:
        return Counter()
    p_hits = _measure_parent_blobs(job, wanted, root, settings, "HEAD")
    return Counter((hit.file, hit.rule) for hit in p_hits)


def _combine_parent_counts(
    staged_hits: Sequence[Hit],
    parent_counts: Sequence[Counter[tuple[str, str]]],
    base_counts: Counter[tuple[str, str]] | None,
) -> Counter[tuple[str, str]]:
    budget: Counter[tuple[str, str]] = Counter()
    keys = {(hit.file, hit.rule) for hit in staged_hits}
    for key in keys:
        hi = max((pc[key] for pc in parent_counts), default=0)
        if base_counts is not None and len(parent_counts) > 1:
            c_base = base_counts[key]
            additive = c_base + sum(max(0, pc[key] - c_base) for pc in parent_counts)
            budget[key] = max(hi, additive)
        else:
            budget[key] = hi
    return budget


def _parent_budget_counts(
    root: Path,
    settings: Config,
    job: _Job,
    staged_hits: Sequence[Hit],
    parents: Sequence[tuple[Mapping[str, bytes], Mapping[str, str]]],
    merge_base: tuple[Mapping[str, bytes], Mapping[str, str]] | None,
) -> tuple[Counter[tuple[str, str]], dict[str, str]]:
    if not staged_hits or not parents:
        return Counter(), {}
    old_display: dict[str, str] = {}
    parent_counts = [
        _measure_one_parent(root, settings, job, staged_hits, blobs, old_of, old_display)
        for blobs, old_of in parents
    ]
    base_counts: Counter[tuple[str, str]] | None = None
    if len(parents) > 1 and merge_base is not None:
        base_counts = _measure_one_parent(
            root, settings, job, staged_hits, merge_base[0], merge_base[1], {}
        )
    return _combine_parent_counts(staged_hits, parent_counts, base_counts), old_display


def _new_from_counts(
    tool: str,
    staged: Sequence[Hit],
    before: Counter[tuple[str, str]],
    old_display: Mapping[str, str],
) -> list[_New]:
    now = Counter((hit.file, hit.rule) for hit in staged)
    found: list[_New] = []
    for (file, rule), count in sorted(now.items()):
        base_count = before[(file, rule)]
        if count > base_count:
            found.append(_New(tool, file, rule, count, base_count, old_display.get(file, file)))
    return found


def _staged_job(
    root: Path,
    settings: Config,
    job: _Job,
    staged_blobs: Mapping[str, bytes],
    parents: Sequence[tuple[Mapping[str, bytes], Mapping[str, str]]],
    merge_base: tuple[Mapping[str, bytes], Mapping[str, str]] | None,
) -> tuple[list[Hit], list[_New]] | None:
    mine = {path: staged_blobs[path] for path in job.files if path in staged_blobs}
    hits = _measure_blobs(job, mine, root, settings, "staged", allow_working_tree=True)
    try:
        before, old_display = _parent_budget_counts(root, settings, job, hits, parents, merge_base)
    except _UnverifiedStdin:
        return None
    return hits, _new_from_counts(job.tool.name, hits, before, old_display)


def _measure_staged_jobs(
    root: Path,
    settings: Config,
    ready: Sequence[_Job],
    staged_blobs: Mapping[str, bytes],
    parents: Sequence[tuple[Mapping[str, bytes], Mapping[str, str]]],
    merge_base: tuple[Mapping[str, bytes], Mapping[str, str]] | None,
) -> tuple[dict[str, list[Hit]], list[_New], list[_Job]]:
    staged: dict[str, list[Hit]] = {}
    found: list[_New] = []
    measured: list[_Job] = []
    for job in ready:
        outcome = _staged_job(root, settings, job, staged_blobs, parents, merge_base)
        if outcome is not None:
            staged[job.tool.name] = outcome[0]
            found.extend(outcome[1])
            measured.append(job)
    return staged, found, measured


def _staged_counts(
    measured: Sequence[_Job], found: Sequence[_New], staged: Mapping[str, Sequence[Hit]]
) -> str:
    file_count = len({name for job in measured for name in job.files})
    added = sum(new.head - new.base for new in found)
    kept = sum(len(hits) for hits in staged.values()) - added
    return f"{file_count} files, {kept} existing hits kept, {added} new"


def _staged_verdict(
    root: Path,
    settings: Config,
    ready: Sequence[_Job],
    staged_blobs: Mapping[str, bytes],
    parents: Sequence[tuple[Mapping[str, bytes], Mapping[str, str]]],
    merge_base: tuple[Mapping[str, bytes], Mapping[str, str]] | None,
    missing: str,
) -> Result:
    staged, found, measured = _measure_staged_jobs(
        root, settings, ready, staged_blobs, parents, merge_base
    )
    if not measured:
        return _unverified_stdin(missing)
    side_label = "at the merge parents" if len(parents) > 1 else "at HEAD"
    counts = _staged_counts(measured, found, staged)
    result = _finish_verdict(counts, found, staged, f"; {missing}" if missing else "", side_label)
    if len(measured) < len(ready):
        return replace(result, detail=result.detail + SKIPPED_ESLINT_NOTE)
    return result


def _unverified_stdin(missing: str) -> Result:
    detail = (
        missing
        or "rules not checked by the hook: the eslint line does not read stdin; "
        "the gate checks them"
    )
    return Result(NAME, "fail" if missing else "pass", detail)


def check_staged(
    root: Path,
    settings: Config,
    files: Sequence[str],
    staged_blobs: Mapping[str, bytes],
    parents: Sequence[tuple[Mapping[str, bytes], Mapping[str, str]]],
    merge_base: tuple[Mapping[str, bytes], Mapping[str, str]] | None = None,
) -> Result:
    """Compare rule counts of staged `files` in `root` against parent commits across renames,
    linting blobs directly without checking out a full worktree."""
    jobs = [
        _job_for(tool, root, settings, files) for tool in TOOLS if tool.name in settings.linters
    ]
    if not jobs:
        return Result(NAME, "skip", "no linter configured")
    missing = _missing_detail(jobs)
    ready = [job for job in jobs if job.files and not job.missing]
    if not ready:
        return _idle_result(jobs, missing)
    try:
        return _staged_verdict(root, settings, ready, staged_blobs, parents, merge_base, missing)
    except _Crashed as stop:
        return Result(NAME, "fail", stop.detail, stop.output)


def check(context: Context) -> Result:
    """No changed file has more hits of a lint rule than its content on the base commit has
    under the rules of today. Hits that were there before are kept, and a renamed file is
    compared with itself under its old name."""
    configured = context.settings.linters
    jobs = [_job(tool, context) for tool in TOOLS if tool.name in configured]
    if not jobs:
        return Result(NAME, "skip", "no linter configured")
    missing = _missing_detail(jobs)
    ready = [job for job in jobs if job.files and not job.missing]
    if not ready:
        return _idle_result(jobs, missing)
    try:
        return _verdict(context, ready, f"; {missing}" if missing else "")
    except _Crashed as stop:
        return Result(NAME, "fail", stop.detail, stop.output)
