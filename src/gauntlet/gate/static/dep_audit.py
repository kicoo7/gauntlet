"""The gate's `deps-audit` check: the branch adds no dependency the user did not approve, and
no package it adds or moves to another version has a high or critical security advisory."""

import json
import tomllib
from collections.abc import Callable, Iterable, Mapping, Sequence
from contextlib import suppress
from pathlib import Path, PurePosixPath
from typing import NamedTuple, cast

from gauntlet.core import git_ops
from gauntlet.gate import gate_checks, manifests
from gauntlet.gate.gate_checks import Context, Result
from gauntlet.gate.static import advisories
from gauntlet.gate.static.advisories import Advisory
from gauntlet.gate.testing.anticheat import Item, Scope, many, plain_text

NAME = "deps-audit"
NOT_CONFIGURED = "advisories not checked, no commands.audit configured"
NOTHING_TO_AUDIT = "no dependency added or moved to another version"

type _Key = tuple[str, str]
type _Specs = dict[_Key, str]
type _Reader = Callable[[str, str], _Specs]


class _Sides(NamedTuple):
    """What the dependency files hold on the base commit and now. `where` names the manifest
    that declares each dependency now."""

    declared_then: _Specs
    declared_now: _Specs
    locked_then: _Specs
    locked_now: _Specs
    where: Mapping[_Key, str]
    workspace_names: frozenset[str] = frozenset()
    changed_npm_nodes: frozenset[str] | None = None


class _Audit(NamedTuple):
    """What the advisories part found: `items` are approvable advisories, `problems` are
    non-approvable errors, `note` says what was looked at and `output` is what the audit command
    printed when it could not be read."""

    items: Sequence[Item]
    problems: Sequence[str]
    note: str
    output: str | None = None


def _dependency_files(context: Context, paths: Iterable[str]) -> list[str]:
    """The manifests and lock files among `paths` that lie outside every dependency folder."""
    dep_dirs = {PurePosixPath(folder).name for folder in context.settings.dep_dirs}
    return sorted(
        path
        for path in paths
        if (manifests.is_manifest(path) or manifests.is_lock(path))
        and not dep_dirs & set(PurePosixPath(path).parts[:-1])
    )


def _merged(found: Iterable[_Specs]) -> _Specs:
    return manifests.merged(
        (ecosystem, name, spec) for specs in found for (ecosystem, name), spec in specs.items()
    )


def _lenient(read: _Reader) -> _Reader:
    """A reader that takes a file it cannot read for a file without dependencies."""

    def reader(path: str, text: str) -> _Specs:
        try:
            return read(path, text)
        except ValueError:
            return {}

    return reader


def _str_field(mapping: object, key: str) -> str | None:
    if isinstance(mapping, dict):
        val = cast(dict[object, object], mapping).get(key)
        return val if isinstance(val, str) else None
    return None


def _package_name(path: str, text: str) -> str | None:
    name = PurePosixPath(path).name
    with suppress(ValueError, KeyError, TypeError):
        if name == "package.json":
            return _str_field(cast(object, json.loads(text)), "name")
        if name == "pyproject.toml":
            pkg = _str_field(tomllib.loads(text).get("project"), "name")
            return manifests.python_name(pkg) if pkg else None
    return None


def _parse_npm_packages(text: str) -> dict[str, str] | None:
    with suppress(ValueError, TypeError):
        data = cast(object, json.loads(text))
        if isinstance(data, dict):
            pkgs = cast(dict[object, object], data).get("packages")
            if isinstance(pkgs, dict):
                return {
                    node: ver
                    for node, info in cast(dict[object, object], pkgs).items()
                    if isinstance(node, str)
                    and isinstance(info, dict)
                    and isinstance((ver := cast(dict[object, object], info).get("version")), str)
                }
    return None


def _npm_lock_nodes(texts: Mapping[str, str]) -> dict[str, str] | None:
    found: dict[str, str] = {}
    saw_lock = False
    for path, text in texts.items():
        if PurePosixPath(path).name == "package-lock.json":
            parsed = _parse_npm_packages(text)
            if parsed is not None:
                saw_lock = True
                found.update(parsed)
    return found if saw_lock else None


def _changed_npm_nodes(then: Mapping[str, str], now: Mapping[str, str]) -> frozenset[str] | None:
    now_nodes = _npm_lock_nodes(now)
    if now_nodes is None:
        return None
    then_nodes = _npm_lock_nodes(then) or {}
    return frozenset(node for node, ver in now_nodes.items() if then_nodes.get(node) != ver)


def _clean_globs(items: object) -> list[str]:
    if not isinstance(items, list):
        return []
    return [
        item.rstrip("/")
        for item in cast(list[object], items)
        if isinstance(item, str) and item.rstrip("/") and not item.startswith("!")
    ]


def _pnpm_workspace_globs(text: str) -> list[str]:
    lines = [raw for raw in text.splitlines() if raw.strip() and not raw.strip().startswith("#")]
    start = next(
        (i + 1 for i, raw in enumerate(lines) if raw.strip().startswith("packages:")), None
    )
    if start is None:
        return []
    globs: list[str] = []
    for raw in lines[start:]:
        if not raw.startswith((" ", "\t", "-")):
            break
        stripped = raw.strip()
        if stripped.startswith("-"):
            item = stripped[1:].strip().strip("'\"").rstrip("/")
            if item and not item.startswith("!"):
                globs.append(item)
    return globs


def _pkg_workspace_globs(text: str) -> list[str]:
    with suppress(ValueError, TypeError):
        data = cast(object, json.loads(text))
        if isinstance(data, dict):
            ws = cast(dict[object, object], data).get("workspaces")
            if isinstance(ws, dict):
                ws = cast(dict[object, object], ws).get("packages")
            return _clean_globs(ws)
    return []


def _uv_workspace_globs(text: str) -> list[str]:
    with suppress(ValueError, TypeError):
        data = tomllib.loads(text)
        members = data.get("tool", {}).get("uv", {}).get("workspace", {}).get("members")
        return _clean_globs(members)
    return []


def _base_workspace_globs(scope: Scope, then: Mapping[str, str]) -> list[str]:
    globs: list[str] = []
    if pkg_text := then.get("package.json"):
        globs.extend(_pkg_workspace_globs(pkg_text))
    if pnpm_text := scope.base_texts(["pnpm-workspace.yaml"]).get("pnpm-workspace.yaml"):
        globs.extend(_pnpm_workspace_globs(pnpm_text))
    if py_text := then.get("pyproject.toml"):
        globs.extend(_uv_workspace_globs(py_text))
    return globs


def _workspace_names(
    scope: Scope, then: Mapping[str, str], now: Mapping[str, str]
) -> frozenset[str]:
    globs = _base_workspace_globs(scope, then)
    if not globs:
        return frozenset()
    is_member = gate_checks.matches_any(globs)
    return frozenset(
        pkg
        for path, text in now.items()
        if (parent := PurePosixPath(path).parent.as_posix()) != "."
        and is_member(parent)
        and (pkg := _package_name(path, text)) is not None
    )


def _sides(scope: Scope) -> _Sides:
    """Raises ValueError when a manifest of the checkout does not parse."""
    context = scope.context
    then = scope.base_texts(_dependency_files(context, scope.base_files))
    files = _dependency_files(context, git_ops.present_files(context.root))
    now = {path: text for path in files if (text := plain_text(context.root / path)) is not None}
    declared = {path: manifests.declared(path, text) for path, text in now.items()}
    where = {key: path for path in reversed(declared) for key in declared[path]}
    return _Sides(
        _merged(_lenient(manifests.declared)(path, text) for path, text in then.items()),
        _merged(declared.values()),
        _merged(_lenient(manifests.locked)(path, text) for path, text in then.items()),
        _merged(_lenient(manifests.locked)(path, text) for path, text in now.items()),
        where,
        _workspace_names(scope, then, now),
        _changed_npm_nodes(then, now),
    )


def _moved(then: _Specs, now: _Specs) -> set[_Key]:
    return {key for key, spec in now.items() if then.get(key) != spec}


def _valid_local_dep(root: Path, manifest_path: str, name: str, spec: str) -> bool:
    rel = spec.split(":", 1)[1]
    if not rel:
        return False
    base_dir = (root / PurePosixPath(manifest_path).parent).resolve()
    target = (base_dir / rel).resolve()
    repo_root = root.resolve()
    if not target.is_relative_to(repo_root) or not target.is_dir():
        return False
    for filename in ("package.json", "pyproject.toml"):
        candidate = target / filename
        if (
            candidate.is_file()
            and (text := plain_text(candidate)) is not None
            and _package_name(filename, text) == name
        ):
            return True
    return False


def _is_internal(
    root: Path, manifest_path: str, name: str, spec: str, workspace_names: frozenset[str]
) -> bool:
    if spec.startswith("workspace:"):
        return name in workspace_names
    if spec.startswith(("file:", "link:")):
        return _valid_local_dep(root, manifest_path, name, spec)
    return name in workspace_names


def _new(root: Path, sides: _Sides) -> list[Item]:
    added = sorted(
        key
        for key in sides.declared_now
        if key not in sides.declared_then
        and not _is_internal(
            root, sides.where[key], key[1], sides.declared_now[key], sides.workspace_names
        )
    )
    return [
        Item(f"new-dep:{name}", f"{name} is a new dependency in {sides.where[ecosystem, name]}")
        for ecosystem, name in added
    ]


def _named(advisory: Advisory) -> str:
    graded = f"{advisory.severity}: " if advisory.severity else ""
    return f"{advisory.package}: {graded}{advisory.title}"


def _split_versions(spec: str | None) -> set[str]:
    return {part.strip() for part in (spec or "").split(",") if part.strip()}


def _is_preexisting_version(item: Advisory, sides: _Sides) -> bool:
    key = (item.ecosystem, item.package)
    if item.versions:
        then_v = _split_versions(sides.locked_then.get(key))
        now_v = _split_versions(sides.locked_now.get(key))
        added_v = now_v - then_v
        if added_v and then_v and not (set(item.versions) & added_v):
            return True
    return bool(
        item.nodes
        and sides.changed_npm_nodes is not None
        and not (set(item.nodes) & sides.changed_npm_nodes)
    )


def _advisories(context: Context, line: str, changed: set[_Key], sides: _Sides) -> _Audit:
    expanded = gate_checks.expand(line, context, context.scratch / f"{NAME}.json")
    ran = gate_checks.run_shell_apart(expanded, context.root, context.settings.env_keep)
    try:
        found = advisories.parse(ran.stdout)
    except ValueError:
        problem = (
            "commands.audit printed nothing the gate reads as the JSON of npm audit, pnpm audit "
            f"or pip-audit (exit code {ran.code}): {' '.join(line.split())}"
        )
        return _Audit([], [problem], "", gate_checks.tail(ran.stdout + ran.stderr))
    severe = [
        item
        for item in found
        if item.severe
        and (item.ecosystem, item.package) in changed
        and not _is_preexisting_version(item, sides)
    ]
    packages = many(len(changed), "added or changed package")
    items = [
        Item(f"advisory:{item.id or item.package}", f"advisory on {_named(item)}")
        for item in severe
    ]
    return _Audit(items, [], f"no high or critical advisory on {packages}")


def _audit(context: Context, sides: _Sides) -> _Audit:
    line = context.settings.commands.audit
    if not line:
        return _Audit([], [], NOT_CONFIGURED)
    changed = _moved(sides.declared_then, sides.declared_now)
    changed |= _moved(sides.locked_then, sides.locked_now)
    if not changed:
        return _Audit([], [], NOTHING_TO_AUDIT)
    return _advisories(context, line, changed, sides)


def _settled(scope: Scope, items: Sequence[Item], audit: _Audit) -> Result:
    all_items = [*items, *audit.items]
    used = tuple(
        dict.fromkeys(item.approval for item in all_items if item.approval in scope.approved)
    )
    left = [f"{item.text} [{item.approval}]" for item in all_items if item.approval not in used]
    problems = [*left, *audit.problems]
    if problems:
        return Result(NAME, "fail", "; ".join(problems), audit.output, approvals=used)
    new = f"no unapproved new dependency, {len(used)} approved" if used else "no new dependency"
    return Result(NAME, "pass", f"{new}, {audit.note}", approvals=used)


def check(scope: Scope) -> Result:
    """Every dependency a manifest declares now and none declared on the base commit is
    approved with `new-dep:<name>`. With `commands.audit` configured, no package the branch
    adds or moves to another version, in a manifest or a lock file, has an advisory graded high
    or critical, or any advisory where the audit tool does not grade."""
    present, deleted = scope.changes
    if not _dependency_files(scope.context, (*present, *deleted)):
        return Result(NAME, "pass", "no dependency changed")
    try:
        sides = _sides(scope)
    except ValueError as error:
        return Result(NAME, "fail", str(error))
    return _settled(scope, _new(scope.context.root, sides), _audit(scope.context, sides))
