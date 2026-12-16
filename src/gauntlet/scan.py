"""The facts of a repository the setup skill writes `.gauntlet/setup.md` from: the languages of
the files git tracks, the manifests, the workspaces, the agent prompt files, the candidate
commands of the checks, what the pre-commit hook runs, the branch prefixes, the commit subject
styles, the pull request templates, the lint tools and the hits of the probed lint rules.
Nothing here writes a file, the git index included."""

import json
import tomllib
import unicodedata
from collections import Counter
from collections.abc import Callable, Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import NamedTuple, cast

import yaml

from gauntlet import freshness, git_ops, manifests, scan_commands, scan_git, scan_hooks, scan_lint
from gauntlet.anticheat import many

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

AGENT_FILES = ("CLAUDE.md", "AGENTS.md", "GEMINI.md")

type _Table = Mapping[str, object]


class Language(NamedTuple):
    name: str
    files: int


class Workspace(NamedTuple):
    """A pattern of workspace folders and where it is written, like "package.json workspaces"."""

    pattern: str
    source: str


class AgentFile(NamedTuple):
    path: str
    lines: int


_SPARSE_FOLDER = "040000"


def _entry_paths(root: Path, entry: str) -> list[str]:
    """The paths of one entry `ls-files --stage` prints: the entry's own path, or for a folder a
    sparse index keeps outside the sparse cone, the paths of the tree the entry names."""
    info, path = entry.split("\t", 1)
    mode, object_id, _stage = info.split(" ")
    if mode != _SPARSE_FOLDER:
        return [path]
    out = git_ops.git("ls-tree", "-r", "-z", "--name-only", object_id, cwd=root)
    return [path + inner for inner in out.split("\0") if inner]


def tracked_paths(root: Path) -> list[str]:
    """The paths git tracks, read from the index without writing it, each once: during a merge
    that stopped on a conflict the index holds a conflicted path once per stage. A sparse index
    is read as it is, with `--sparse`, because expanding it makes git freshen the modification
    time of tree objects in .git; its folder entries are listed from their trees instead."""
    out = git_ops.git("--literal-pathspecs", "ls-files", "--sparse", "--stage", "-z", cwd=root)
    paths = (path for entry in out.split("\0") if entry for path in _entry_paths(root, entry))
    return list(dict.fromkeys(paths))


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
    """The object a file holds, or an empty one when it cannot be read or does not parse. A
    UTF-8 byte order mark at the start is skipped, as npm and Node skip it."""
    try:
        return _table(load(path.read_text(encoding="utf-8-sig")))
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


def _line_count(path: Path) -> int | None:
    try:
        return len(path.read_text(encoding="utf-8", errors="replace").splitlines())
    except OSError:
        return None


def agent_files(root: Path, tracked: Collection[str]) -> tuple[AgentFile, ...]:
    """The agent prompt files at the root that git tracks and the checkout has, with their
    line counts, in the order of `AGENT_FILES`."""
    found = ((name, _line_count(root / name)) for name in AGENT_FILES if name in tracked)
    return tuple(AgentFile(name, count) for name, count in found if count is not None)


@dataclass(frozen=True)
class Scan:
    """The facts `scan` found in a checkout."""

    languages: tuple[Language, ...]
    manifests: tuple[str, ...]
    workspaces: tuple[Workspace, ...]
    agent_files: tuple[AgentFile, ...]
    commands: tuple[scan_commands.Candidate, ...]
    pre_commit: tuple[scan_hooks.Hook, ...]
    conventions: scan_git.Conventions
    pr_templates: tuple[str, ...]
    lint_tools: tuple[scan_lint.LintTool, ...]
    probes: tuple[scan_lint.Probe, ...]


def scan(root: Path, probe_timeout: int = scan_lint.PROBE_TIMEOUT) -> Scan:
    """Read the facts of the checkout at `root`, with each lint probe stopped after
    `probe_timeout` seconds."""
    paths = tracked_paths(root)
    tracked = set(paths)
    return Scan(
        languages(paths),
        manifest_paths(paths),
        workspaces(root, tracked),
        agent_files(root, tracked),
        scan_commands.package_commands(root, tracked)
        + scan_commands.pyproject_commands(root, tracked),
        scan_hooks.pre_commit(root, tracked),
        scan_git.read(root),
        scan_git.pr_templates(root),
        scan_lint.lint_tools(root, paths),
        scan_lint.probes(root, probe_timeout),
    )


# Control characters, line and paragraph separators, and the surrogates a path git gives that
# is not UTF-8 holds.
_UNPRINTABLE = frozenset(("Cc", "Zl", "Zp", "Cs"))


def _printable(text: str) -> str:
    """`text` with each character that would break or garble a line escaped, as `\\n`."""
    return "".join(
        char.encode("unicode_escape").decode("ascii")
        if unicodedata.category(char) in _UNPRINTABLE
        else char
        for char in text
    )


def _listed(label: str, items: Iterable[str]) -> str:
    return _printable(f"{label}: {', '.join(items) or 'none'}")


def _commands(found: Scan) -> list[str]:
    """A line per candidate command, or one line saying there is none."""
    commands = [
        _printable(f"command {kind}: {command} ({source})")
        for kind, command, source in found.commands
    ]
    return commands or ["commands: none"]


def _pre_commit(found: Scan) -> list[str]:
    """A line per command the pre-commit hook runs, or one line saying there is none."""
    hooks = [_printable(f"pre-commit: {run} ({source})") for run, source in found.pre_commit]
    return hooks or ["pre-commit: none"]


def _branch_prefixes(git: scan_git.Conventions) -> str:
    """The branch prefixes, the most used first, and how many branch names have none."""
    shown = ", ".join(f"{prefix} ({branches})" for prefix, branches in git.prefixes) or "none"
    without = f"; {git.without_prefix} without a prefix" if git.without_prefix else ""
    return _printable(f"branch prefixes: {shown}{without}")


def _commit_styles(git: scan_git.Conventions) -> str:
    if not git.commits:
        return "commit styles: none"
    shown = ", ".join(f"{name} {commits}" for name, commits in git.styles)
    return _printable(f"commit styles: {shown} (last {many(git.commits, 'commit')} of {git.base})")


def _probe(probe: scan_lint.Probe) -> str:
    """The hits of each probed rule, or why the probe is unavailable."""
    if probe.hits is None:
        return _printable(f"probe {probe.tool}: unavailable ({probe.reason})")
    shown = ", ".join(f"{rule} {hits}" for rule, hits in probe.hits)
    return _printable(f"probe {probe.tool}: {shown}")


def lines(found: Scan) -> list[str]:
    """The text report: one line per fact, "none" for a fact with nothing in it, and one line
    per candidate command, per command of the pre-commit hook and per lint probe. A path,
    pattern, command or reason that holds a control character has it escaped, so each line
    stays one line."""
    return [
        _listed(
            "languages", (f"{name} ({many(files, 'file')})" for name, files in found.languages)
        ),
        _listed("manifests", found.manifests),
        _listed("workspaces", (f"{pattern} ({source})" for pattern, source in found.workspaces)),
        _listed(
            "agent files", (f"{path} ({many(count, 'line')})" for path, count in found.agent_files)
        ),
        *_commands(found),
        *_pre_commit(found),
        _branch_prefixes(found.conventions),
        _commit_styles(found.conventions),
        _listed("pr templates", found.pr_templates),
        _listed("lint tools", (f"{name} ({', '.join(paths)})" for name, paths in found.lint_tools)),
        *(_probe(probe) for probe in found.probes),
    ]


def _conventions_json(git: scan_git.Conventions) -> dict[str, object]:
    return {
        "branchPrefixes": [prefix._asdict() for prefix in git.prefixes],
        "withoutPrefix": git.without_prefix,
        "commitStyles": {"base": git.base, "commits": git.commits, "counts": dict(git.styles)},
    }


def _probe_json(probe: scan_lint.Probe) -> dict[str, object]:
    if probe.hits is None:
        return {"tool": probe.tool, "status": "unavailable", "reason": probe.reason}
    return {"tool": probe.tool, "status": "ok", "hits": dict(probe.hits)}


def _lint_json(found: Scan) -> dict[str, object]:
    return {
        "lintTools": [{"name": name, "evidence": list(paths)} for name, paths in found.lint_tools],
        "probes": [_probe_json(probe) for probe in found.probes],
    }


def as_json(found: Scan) -> dict[str, object]:
    """The facts as the object `--json` prints."""
    return {
        "languages": [language._asdict() for language in found.languages],
        "manifests": list(found.manifests),
        "workspaces": [workspace._asdict() for workspace in found.workspaces],
        "agentFiles": [agent._asdict() for agent in found.agent_files],
        "commands": [candidate._asdict() for candidate in found.commands],
        "preCommit": [hook._asdict() for hook in found.pre_commit],
        **_conventions_json(found.conventions),
        "prTemplates": list(found.pr_templates),
        **_lint_json(found),
    }


def next_step() -> str:
    return (
        f"write {freshness.SETUP_FILE} from these facts, with line 1 "
        "'<!-- scanned: <the commit sha of HEAD> -->'"
    )
