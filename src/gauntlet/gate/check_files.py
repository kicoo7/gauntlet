"""The files that decide how the checks of a repository run, and what counts as a change to the
three kinds that are protected only in part: `package.json`, `pyproject.toml` and snapshots."""

import fnmatch
import json
import os
import posixpath
import re
import tomllib
from collections.abc import Callable, Sequence
from pathlib import Path, PurePosixPath
from typing import cast

from gauntlet.gate.gate_checks import glob_pattern

GAUNTLET = (".gauntlet.json", ".gauntlet/setup.md", ".gauntlet/memory/**")
CI = (
    ".github/workflows/**",
    ".github/actions/**",
    ".gitlab-ci.yml",
    ".circleci/**",
    "azure-pipelines.yml",
    "bitbucket-pipelines.yml",
    "Jenkinsfile",
    ".buildkite/**",
    "turbo.json",
    "nx.json",
    "Makefile",
)
RULE_CONFIGS = (
    "**/.eslintrc*",
    "**/eslint.config.*",
    "**/.oxlintrc*",
    "**/oxlint.config.*",
    "**/ruff.toml",
    "**/.ruff.toml",
)
LINT = (
    *RULE_CONFIGS,
    "**/.eslintignore",
    "**/.prettierrc*",
    "**/.prettierignore",
    "**/prettier.config.*",
    "**/biome.json*",
    "**/tsconfig*.json",
    "**/jsconfig.json",
    "**/babel.config.*",
    "**/.babelrc*",
    "**/.npmrc",
    "**/.flake8",
    "**/mypy.ini",
    "**/.mypy.ini",
    "**/.pylintrc",
    "**/setup.cfg",
    "**/pyrightconfig.json",
    "**/.stylelintrc*",
    "**/stylelint.config.*",
    "**/.gitattributes",
)
TESTS = (
    "**/jest.config.*",
    "**/jest.setup.*",
    "**/vite.config.*",
    "**/vitest.config.*",
    "**/vitest.setup.*",
    "**/vitest.workspace.*",
    "**/setupTests.*",
    "**/playwright.config.*",
    "**/cypress.config.*",
    "**/karma.conf.*",
    "**/pytest.ini",
    "**/pytest.toml",
    "**/.pytest.toml",
    "**/conftest.py",
    "**/tox.ini",
    "**/noxfile.py",
    "**/.coveragerc",
    "**/.nycrc*",
    "**/.c8rc*",
    "**/codecov.yml",
    "**/.codecov.yml",
    "**/sonar-project.properties",
    "**/.mocharc*",
    "**/ava.config.*",
)
HOOKS = (
    ".pre-commit-config.yaml",
    ".husky/**",
    "lefthook.*",
    "lefthook-local.*",
    "**/.lintstagedrc*",
)
SNAPSHOTS = ("**/__snapshots__/**", "**/*.snap")
PKG_KEYS = (
    "scripts",
    "jest",
    "eslintConfig",
    "eslintIgnore",
    "prettier",
    "nyc",
    "c8",
    "vitest",
    "mocha",
    "ava",
    "lint-staged",
    "husky",
)
# [tool.<name>*], and [tool.black] exactly
PY_TABLES = (
    "pytest",
    "coverage",
    "ruff",
    "mypy",
    "pylint",
    "pyright",
    "flake8",
    "tox",
    "vulture",
    "deptry",
)
RULES_CONFIG = "sgconfig.yml"
# What only Gauntlet's setup and learn skills write, beside the folders of the custom lint
# rules, and what setup writes once among the files a developer keeps on changing.
GAUNTLET_WRITES = (".gauntlet.json", ".gauntlet/**", RULES_CONFIG)
SETUP_WRITES = (*RULE_CONFIGS, *HOOKS)
# What setup writes inside a manifest: some of `PKG_KEYS`, the script that installs the git
# hooks, and some of `PY_TABLES`.
SETUP_PKG_KEYS = ("eslintConfig", "lint-staged", "husky")
SETUP_PKG_SCRIPTS = ("prepare",)
SETUP_PY_TABLES = ("ruff",)

_KINDS = (
    ("Gauntlet configuration", GAUNTLET),
    ("CI workflow", CI),
    ("lint, format or type configuration", LINT),
    ("test or coverage configuration", TESTS),
    ("git hook", HOOKS),
)
_PATTERNS = tuple((kind, tuple(glob_pattern(glob) for glob in globs)) for kind, globs in _KINDS)
_SNAPSHOTS = tuple(glob_pattern(glob) for glob in SNAPSHOTS)
_GAUNTLET_WRITES = tuple(glob_pattern(glob) for glob in GAUNTLET_WRITES)
_SETUP_WRITES = tuple(glob_pattern(glob) for glob in SETUP_WRITES)
_SNAP_ENTRY = re.compile(r"exports\[`((?:[^`\\]|\\.)*)`\]\s*=\s*`((?:[^`\\]|\\.)*)`;", re.DOTALL)
_NAMED_ENTRIES = 2
_SETUP_CONFIGS = (
    "jest.config.*",
    "vitest.config.*",
    "vitest.workspace.*",
    "vite.config.*",
    "package.json",
)
_SETUP_SKIP_DIRS = frozenset({".git", "node_modules", ".venv", "venv", ".tox", "dist", "build"})
_SETUP_KEY = re.compile(
    r"""(?:"|')?(?:setupFilesAfterEnv|setupFiles|globalSetup|globalTeardown)(?:"|')?\s*:\s*(\[[^\]]*\]|["'][^"']+["'])""",
    re.DOTALL,
)
_QUOTED = re.compile(r"""["']([^"']+)["']""")


def _resolve_setup_target(config_rel: str, raw: str) -> str | None:
    cleaned = raw.replace("<rootDir>", ".").strip()
    if not cleaned or cleaned.startswith(("/", "http://", "https://")):
        return None
    if not cleaned.startswith(".") and "/" not in cleaned:
        return None
    base = posixpath.dirname(config_rel)
    joined = posixpath.normpath(posixpath.join(base, cleaned)).removeprefix("./")
    return None if joined.startswith("..") else joined


def _targets_in_config(root: Path, path: Path) -> set[str]:
    rel = path.relative_to(root).as_posix()
    text = path.read_text(encoding="utf-8", errors="replace")
    found: set[str] = set()
    for match in _SETUP_KEY.finditer(text):
        for raw in _QUOTED.findall(match[1]):
            if target := _resolve_setup_target(rel, raw):
                found.add(target)
                found.add(PurePosixPath(target).with_suffix("").as_posix())
    return found


def setup_targets(root: Path) -> frozenset[str]:
    """Paths referenced by `setupFiles`, `setupFilesAfterEnv`, `globalSetup` or `globalTeardown`
    in Jest/Vitest/Vite config files or `package.json` anywhere in the repo."""
    found: set[str] = set()
    for folder, dirs, files in os.walk(root):
        dirs[:] = [name for name in dirs if name not in _SETUP_SKIP_DIRS]
        here = Path(folder)
        for name in files:
            if any(fnmatch.fnmatch(name, pat) for pat in _SETUP_CONFIGS):
                path = here / name
                if not path.is_symlink():
                    found.update(_targets_in_config(root, path))
    return frozenset(found)


def is_setup_target(path: str, targets: frozenset[str]) -> bool:
    if not targets:
        return False
    return path in targets or PurePosixPath(path).with_suffix("").as_posix() in targets


def _inside(path: str, folder: str) -> bool:
    return path == folder or path.startswith(f"{folder}/")


def kind(path: str, rule_dirs: Sequence[str]) -> str | None:
    """What kind of file the path is when a change to it changes how the checks run, or None.
    `rule_dirs` are the folders of the custom lint rules and their tests."""
    if path == RULES_CONFIG or any(_inside(path, folder) for folder in rule_dirs):
        return "custom lint rule"
    return next(
        (kind for kind, globs in _PATTERNS if any(glob.fullmatch(path) for glob in globs)), None
    )


def written_by_gauntlet(path: str, rule_dirs: Sequence[str]) -> bool:
    """Whether the path is one that only Gauntlet's setup and learn skills write:
    `.gauntlet.json`, anything in `.gauntlet/`, `sgconfig.yml` and the folders of the custom
    lint rules."""
    in_rules = any(_inside(path, folder) for folder in rule_dirs)
    return in_rules or any(glob.fullmatch(path) for glob in _GAUNTLET_WRITES)


def written_by_setup(path: str, rule_dirs: Sequence[str]) -> bool:
    """Whether the path is one that Gauntlet's setup writes when it sets a repository up: what
    `written_by_gauntlet` names, the configuration of oxlint, ruff and ESLint, and the git hook
    files."""
    by_gauntlet = written_by_gauntlet(path, rule_dirs)
    return by_gauntlet or any(glob.fullmatch(path) for glob in _SETUP_WRITES)


def snapshot(path: str) -> bool:
    """Whether the path is a snapshot a test compares its output with."""
    return any(glob.fullmatch(path) for glob in _SNAPSHOTS)


def _pkg_parts(text: str | None) -> dict[str, str] | None:
    """The check-related keys of a package.json, as canonical JSON. None if it does not
    parse."""
    if text is None:
        return {}
    try:
        loaded = cast(object, json.loads(text))
    except ValueError:
        return None
    if not isinstance(loaded, dict):
        return None
    data = cast(dict[str, object], loaded)
    return {key: json.dumps(data[key], sort_keys=True) for key in PKG_KEYS if key in data}


def _check_table(name: str) -> bool:
    return name == "black" or name.startswith(PY_TABLES)


def _py_parts(text: str | None) -> dict[str, str] | None:
    """The [tool.pytest*], [tool.coverage*], [tool.ruff*], [tool.mypy*], [tool.pylint*],
    [tool.pyright*], [tool.flake8*], [tool.tox*], [tool.vulture*], [tool.deptry*] and
    [tool.black] tables of a pyproject.toml, as canonical JSON by name. None if it does not
    parse."""
    if text is None:
        return {}
    try:
        tool = cast(object, tomllib.loads(text).get("tool") or {})
    except ValueError:
        return None
    if not isinstance(tool, dict):
        return None
    tables = cast(dict[str, object], tool)
    return {
        f"[tool.{name}]": json.dumps(table, sort_keys=True, default=str)
        for name, table in tables.items()
        if _check_table(name)
    }


_PARTS = {"package.json": _pkg_parts, "pyproject.toml": _py_parts}


def in_part(path: str) -> bool:
    """Whether the file is one of which only the check-related parts are protected."""
    return path.rsplit("/", 1)[-1] in _PARTS


def parts_changed(path: str, then: str | None, now: str | None) -> str | None:
    """How the check-related parts of a `package.json` or a `pyproject.toml` differ between its
    content on the base commit and now, or None when they are the same: a change to the
    dependencies alone is none. None for a content means the file is not there. A content that
    does not parse counts as a change."""
    read = _PARTS[path.rsplit("/", 1)[-1]]
    before, after = read(then), read(now)
    if before is None or after is None:
        return "does not parse " + ("on the base commit" if before is None else "now")
    moved = sorted(key for key in {*before, *after} if before.get(key) != after.get(key))
    return f"{', '.join(moved)} changed" if moved else None


def _without(data: dict[str, object], key: str, owned: Callable[[str], bool]) -> dict[str, object]:
    """`data` without the entries of the table `data[key]` whose name is `owned`, and without
    that table when nothing is left of it."""
    inner = data.get(key)
    if not isinstance(inner, dict):
        return data
    entries = cast(dict[str, object], inner).items()
    kept = {name: value for name, value in entries if not owned(name)}
    rest = {name: value for name, value in data.items() if name != key}
    return {**rest, key: kept} if kept else rest


def _pkg_rest(text: str) -> dict[str, object] | None:
    loaded = cast(object, json.loads(text))
    if not isinstance(loaded, dict):
        return None
    data = cast(dict[str, object], loaded)
    rest = {key: value for key, value in data.items() if key not in SETUP_PKG_KEYS}
    return _without(rest, "scripts", SETUP_PKG_SCRIPTS.__contains__)


def _py_rest(text: str) -> dict[str, object] | None:
    return _without(tomllib.loads(text), "tool", SETUP_PY_TABLES.__contains__)


_RESTS = {"package.json": _pkg_rest, "pyproject.toml": _py_rest}


def _rest(path: str, text: str) -> dict[str, object] | None:
    """What a manifest holds beside the parts that setup writes, or None when it does not
    parse."""
    try:
        return _RESTS[path.rsplit("/", 1)[-1]](text)
    except ValueError:
        return None


def only_setup_parts_changed(path: str, then: str, now: str) -> bool:
    """Whether a `package.json` or a `pyproject.toml` differs between two contents only in what
    Gauntlet's setup writes there: the `eslintConfig`, `lint-staged` and `husky` keys and the
    `prepare` script, or the `[tool.ruff]` tables. A content that does not parse counts as
    changed in full."""
    before = _rest(path, then)
    return before is not None and before == _rest(path, now)


def _comment_only(text: str) -> bool:
    return all(not line.strip() or line.lstrip().startswith("//") for line in text.splitlines())


def _snap_entries(text: str) -> dict[str, str] | None:
    """{key: value} of a Jest or Vitest `.snap` file (`exports[`name`] = `value`;` entries,
    where a backtick, a backslash or `${` in either is escaped with a backslash). None when the
    file is anything else: a key twice, or text between the entries that is not a comment
    line."""
    entries: dict[str, str] = {}
    end = 0
    for found in _SNAP_ENTRY.finditer(text):
        if not _comment_only(text[end : found.start()]) or found[1] in entries:
            return None
        entries[found[1]] = found[2]
        end = found.end()
    return entries if _comment_only(text[end:]) else None


def _named(keys: Sequence[str]) -> str:
    more = f" and {len(keys) - _NAMED_ENTRIES} more" if len(keys) > _NAMED_ENTRIES else ""
    return ", ".join(f"`{key}`" for key in keys[:_NAMED_ENTRIES]) + more


def _snap_changed(then: str, now: str) -> str:
    """How an existing `.snap` file changed: "" when only entries were added (a new snapshot for
    a new test), else which existing entries changed or were removed. When either content
    cannot be read as entries, any change counts. Line endings are not a change."""
    then, now = then.replace("\r\n", "\n"), now.replace("\r\n", "\n")
    before, after = _snap_entries(then), _snap_entries(now)
    if before is None or after is None:
        return "changed (not read as entries)" if then != now else ""
    changed = sorted(key for key in before if key in after and before[key] != after[key])
    removed = sorted(key for key in before if key not in after)
    said = [f"{_named(changed)} rewritten"] if changed else []
    said += [f"{_named(removed)} removed"] if removed else []
    return f"changed: {', '.join(said)}" if said else ""


def snapshot_changed(path: str, then: str, now: str) -> str | None:
    """How an existing snapshot differs between its content on the base commit and now, or None
    when no existing entry changed. Only a `.snap` file is read as entries: any other snapshot
    counts as changed."""
    if not path.endswith(".snap"):
        return "changed"
    return _snap_changed(then, now) or None
