"""`gauntlet-next init-scan`: the facts of a repository that setup starts from. It reads the
tracked files and git, runs the lint probes, and writes nothing in the checkout."""

import json
import os
from collections import Counter
from collections.abc import Iterator, Mapping
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import NamedTuple, cast

from gauntlet import (
    git_ops,
    manifests,
    scan_files,
    scan_git,
    scan_hooks,
    scan_probe,
    scan_scripts,
    secret_scan,
)
from gauntlet.gate_checks import matches_any
from gauntlet.scan_files import Checkout, folder_of, items, strings, table

LANGUAGES: Mapping[str, str] = {
    ".ts": "TypeScript",
    ".tsx": "TypeScript",
    ".mts": "TypeScript",
    ".cts": "TypeScript",
    ".js": "JavaScript",
    ".jsx": "JavaScript",
    ".mjs": "JavaScript",
    ".cjs": "JavaScript",
    ".py": "Python",
    ".go": "Go",
    ".rs": "Rust",
    ".rb": "Ruby",
    ".java": "Java",
    ".kt": "Kotlin",
    ".swift": "Swift",
    ".php": "PHP",
    ".cs": "C#",
    ".c": "C",
    ".h": "C",
    ".cc": "C++",
    ".cpp": "C++",
    ".hpp": "C++",
    ".sh": "Shell",
    ".sql": "SQL",
    ".vue": "Vue",
    ".svelte": "Svelte",
}
PACKAGE_MANAGERS: Mapping[str, str] = {
    "package-lock.json": "npm",
    "npm-shrinkwrap.json": "npm",
    "pnpm-lock.yaml": "pnpm",
    "yarn.lock": "yarn",
    "bun.lock": "bun",
    "bun.lockb": "bun",
    "uv.lock": "uv",
    "poetry.lock": "poetry",
    "Pipfile.lock": "pipenv",
    "pdm.lock": "pdm",
}
PROMPT_FILES = ("CLAUDE.md", "AGENTS.md", "GEMINI.md")
USE = (
    "use these facts in the gauntlet-setup skill, and prove each script candidate before it "
    "goes into .gauntlet.json"
)
NO_TESTS = (
    "no test command was found in a script, a tool table or a CI step: look for the tests "
    "another way, and when there are none tell the user that this repository has no test "
    "suite and set up the other checks without one"
)


@dataclass(frozen=True)
class _Linter:
    """A lint tool and where a repository may configure it: files of its own, a key of
    `package.json`, a `[tool.<table>]` of `pyproject.toml`. `packages` are the names it is
    installed under."""

    name: str
    files: tuple[str, ...]
    packages: tuple[str, ...]
    package_key: str | None = None
    tool_table: str | None = None


LINTERS = (
    _Linter("eslint", (".eslintrc*", "eslint.config.*"), ("eslint",), package_key="eslintConfig"),
    _Linter("oxlint", (".oxlintrc*", "oxlint.config.*"), ("oxlint",)),
    _Linter("ruff", ("ruff.toml", ".ruff.toml"), ("ruff",), tool_table="ruff"),
    _Linter("ast-grep", ("sgconfig.yml",), ("@ast-grep/cli", "ast-grep-cli")),
    _Linter("biome", ("biome.json", "biome.jsonc"), ("@biomejs/biome",)),
    _Linter("flake8", (".flake8",), ("flake8",), tool_table="flake8"),
    _Linter("pylint", (".pylintrc",), ("pylint",), tool_table="pylint"),
)


class Scan(NamedTuple):
    facts: dict[str, object]
    next_step: str


def _languages(tree: Checkout) -> list[dict[str, object]]:
    endings = Counter(PurePosixPath(path).suffix for path in tree.tracked)
    files: Counter[str] = Counter()
    for ending, count in endings.items():
        if ending in LANGUAGES:
            files[LANGUAGES[ending]] += count
    return [
        {
            "language": language,
            "files": count,
            "extensions": {
                ending: endings[ending]
                for ending in sorted(endings)
                if LANGUAGES.get(ending) == language
            },
        }
        for language, count in sorted(files.items(), key=lambda item: (-item[1], item[0]))
    ]


def _lock_files(tree: Checkout) -> Iterator[tuple[str, str]]:
    for path in tree.tracked:
        manager = PACKAGE_MANAGERS.get(PurePosixPath(path).name)
        if manager:
            yield manager, path


def _pinned(tree: Checkout) -> Iterator[tuple[str, str]]:
    for path in tree.named("package.json"):
        pinned = tree.json(path).get("packageManager")
        if isinstance(pinned, str) and pinned.partition("@")[0]:
            yield pinned.partition("@")[0], f"{path} packageManager {pinned}"


def _package_managers(tree: Checkout) -> list[dict[str, object]]:
    evidence: dict[str, list[str]] = {}
    for manager, shown in (*_lock_files(tree), *_pinned(tree)):
        evidence.setdefault(manager, []).append(shown)
    return [{"name": name, "evidence": shown} for name, shown in sorted(evidence.items())]


def _declared(tree: Checkout, path: str) -> list[str] | None:
    text = tree.text(path)
    if text is None:
        return None
    try:
        return sorted({name for _, name in manifests.declared(path, text)})
    except ValueError as error:
        tree.unread.setdefault(path, f"it does not parse: {error}")
        return None


def _name(tree: Checkout, path: str) -> str | None:
    base = PurePosixPath(path).name
    name = None
    if base == "package.json":
        name = tree.json(path).get("name")
    elif base == "pyproject.toml":
        name = table(tree.toml(path).get("project")).get("name")
    return name if isinstance(name, str) else None


def _manifests(tree: Checkout) -> list[dict[str, object]]:
    return [
        {"path": path, "name": _name(tree, path), "dependencies": _declared(tree, path)}
        for path in tree.tracked
        if manifests.is_manifest(path)
    ]


def _workspace_globs(tree: Checkout) -> Iterator[tuple[str, list[str]]]:
    for path in tree.named("package.json"):
        declared = tree.json(path).get("workspaces")
        yield path, strings(table(declared).get("packages", declared))
    for path in tree.named("pnpm-workspace.yaml"):
        yield path, strings(tree.yaml(path).get("packages"))
    for path in tree.named("pyproject.toml"):
        uv = table(table(tree.toml(path).get("tool")).get("uv"))
        yield path, strings(table(uv.get("workspace")).get("members"))


def _members(tree: Checkout, source: str, globs: list[str]) -> list[str]:
    home = folder_of(source)

    def below(glob: str) -> str:
        return "/".join(part for part in (home, glob.removeprefix("./").strip("/")) if part)

    included = matches_any([below(glob) for glob in globs if not glob.startswith("!")])
    excluded = matches_any([below(glob[1:]) for glob in globs if glob.startswith("!")])
    manifest = "pyproject.toml" if source.endswith("pyproject.toml") else "package.json"
    folders = ((path, folder_of(path)) for path in tree.named(manifest) if path != source)
    return [path for path, folder in folders if included(folder) and not excluded(folder)]


def _workspaces(tree: Checkout) -> list[dict[str, object]]:
    return [
        {"path": source, "globs": globs, "members": _members(tree, source, globs)}
        for source, globs in _workspace_globs(tree)
        if globs
    ]


def _prompt_files(tree: Checkout) -> list[dict[str, object]]:
    found: list[dict[str, object]] = []
    for path in tree.named(*PROMPT_FILES):
        text = tree.text(path)
        entry: dict[str, object] = {
            "path": path,
            "lines": None if text is None else len(text.splitlines()),
        }
        if (tree.root / path).is_symlink():
            entry["linkTo"] = os.readlink(tree.root / path)
        found.append(entry)
    return found


def _configs(tree: Checkout, linter: _Linter) -> list[str]:
    found = tree.named(*linter.files)
    for path in tree.named("package.json") if linter.package_key else []:
        if linter.package_key in tree.json(path):
            found.append(f"{path} {linter.package_key}")
    for path in tree.named("pyproject.toml") if linter.tool_table else []:
        if linter.tool_table in table(tree.toml(path).get("tool")):
            found.append(f"{path} [tool.{linter.tool_table}]")
    return found


def _linters(tree: Checkout, found: list[dict[str, object]]) -> list[dict[str, object]]:
    declared = {
        cast(str, manifest["path"]): strings(manifest["dependencies"]) for manifest in found
    }
    entries: list[dict[str, object]] = []
    for linter in LINTERS:
        configs = _configs(tree, linter)
        named = [path for path, names in declared.items() if set(names) & set(linter.packages)]
        if configs or named:
            entries.append({"tool": linter.name, "configs": configs, "declaredIn": named})
    return entries


def _head(root: Path) -> str | None:
    out = git_ops.try_git("rev-parse", "--verify", "--quiet", "HEAD^{commit}", cwd=root)
    return (out or "").strip() or None


def _notices(
    tree: Checkout, probes: Mapping[str, Mapping[str, object]], scripts: Mapping[str, object]
) -> Iterator[str]:
    """What the next step has to say beside the facts: each thing the scan did not find, could
    not count or left out."""
    if not scripts["test"]:
        yield NO_TESTS
    left_out = sum(count for count in table(scripts["leftOut"]).values() if isinstance(count, int))
    if left_out:
        were = "candidate was" if left_out == 1 else "candidates were"
        yield f"{left_out} script {were} left out, scripts.leftOut counts them by kind"
    down = [name for name, entry in probes.items() if entry["status"] == "unavailable"]
    if down:
        yield (
            f"{' and '.join(down)} gave no hit counts (probes.<tool>.reason says why): fix "
            "that and run init-scan again, or tell the user the counts are missing"
        )
    if tree.unread:
        files = "file" if len(tree.unread) == 1 else "files"
        yield f"{len(tree.unread)} {files} could not be read, 'unread' lists them"


def _redacted(value: object) -> object:
    """The value with every secret in a text of it hidden, and the rest of the text as it is."""
    if isinstance(value, str):
        return secret_scan.redact_secrets(value)
    if isinstance(value, dict):
        return {key: _redacted(inner) for key, inner in cast(dict[str, object], value).items()}
    listed = items(value)
    return [_redacted(item) for item in listed] if listed else value


def scan(root: Path, probe_seconds: float = scan_probe.TIMEOUT) -> Scan:
    """The facts of the checkout at `root` as one JSON object, and what to do with them.
    `probe_seconds` is the time each lint probe gets. Whatever the facts repeat from a file, from
    git or from a tool has its secrets hidden."""
    tree = scan_files.checkout(root)
    found = _manifests(tree)
    probes = scan_probe.probe(tree, probe_seconds)
    scripts = scan_scripts.candidates(tree)
    facts: dict[str, object] = {
        "head": _head(root),
        "languages": _languages(tree),
        "packageManagers": _package_managers(tree),
        "manifests": found,
        "workspaces": _workspaces(tree),
        "scripts": scripts,
        "promptFiles": _prompt_files(tree),
        "git": {**scan_git.facts(tree), "hooksPath": scan_hooks.hooks_path(tree)},
        "hooks": scan_hooks.hooks(tree),
        "linters": _linters(tree, found),
        "probes": probes,
    }
    facts["unread"] = [
        {"path": path, "reason": reason} for path, reason in sorted(tree.unread.items())
    ]
    next_step = "; ".join([USE, *_notices(tree, probes, scripts)])
    return Scan(cast(dict[str, object], _redacted(facts)), next_step)


def _shown(value: object) -> str:
    one_line = isinstance(value, str) and "\n" not in value
    return str(value) if one_line else json.dumps(value)


def lines(value: object, label: str = "") -> Iterator[str]:
    """The facts as text: one line for each value and for each entry of a list, with the keys
    that lead to it joined by dots in front."""
    if isinstance(value, dict):
        for key, inner in cast(dict[str, object], value).items():
            yield from lines(inner, f"{label}.{key}" if label else key)
    elif items(value):
        for item in items(value):
            yield f"{label}: {_shown(item)}"
    else:
        yield f"{label}: {'none' if value is None or value == [] else _shown(value)}"


def run(root: Path, as_json: bool, probe_seconds: float) -> str:
    """Print the facts and return the next step."""
    found = scan(root, probe_seconds)
    print(json.dumps(found.facts) if as_json else "\n".join(lines(found.facts)))
    return found.next_step
