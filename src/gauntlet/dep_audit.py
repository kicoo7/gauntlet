"""The gate's `deps-audit` check: the branch adds no dependency the user did not approve, and
no package it adds or moves to another version has a high or critical security advisory."""

from collections.abc import Callable, Iterable, Mapping, Sequence
from pathlib import PurePosixPath
from typing import NamedTuple

from gauntlet import advisories, gate_checks, git_ops, manifests
from gauntlet.advisories import Advisory
from gauntlet.anticheat import Item, Scope, many, plain_text
from gauntlet.gate_checks import Context, Result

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


class _Audit(NamedTuple):
    """What the advisories part found: `problems` fail the check, `note` says what was looked
    at and `output` is what the audit command printed when it could not be read."""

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
    )


def _moved(then: _Specs, now: _Specs) -> set[_Key]:
    return {key for key, spec in now.items() if then.get(key) != spec}


def _new(sides: _Sides) -> list[Item]:
    added = sorted(key for key in sides.declared_now if key not in sides.declared_then)
    return [
        Item(f"new-dep:{name}", f"{name} is a new dependency in {sides.where[ecosystem, name]}")
        for ecosystem, name in added
    ]


def _named(advisory: Advisory) -> str:
    graded = f"{advisory.severity}: " if advisory.severity else ""
    return f"{advisory.package}: {graded}{advisory.title}"


def _advisories(context: Context, line: str, changed: set[_Key]) -> _Audit:
    expanded = gate_checks.expand(line, context, context.scratch / f"{NAME}.json")
    ran = gate_checks.run_shell_apart(expanded, context.root, context.settings.env_keep)
    try:
        found = advisories.parse(ran.stdout)
    except ValueError:
        problem = (
            "commands.audit printed nothing the gate reads as the JSON of npm audit, pnpm audit "
            f"or pip-audit (exit code {ran.code}): {' '.join(line.split())}"
        )
        return _Audit([problem], "", gate_checks.tail(ran.stdout + ran.stderr))
    severe = [item for item in found if item.severe and (item.ecosystem, item.package) in changed]
    packages = many(len(changed), "added or changed package")
    problems = [f"advisory on {_named(item)}" for item in severe]
    return _Audit(problems, f"no high or critical advisory on {packages}")


def _audit(context: Context, sides: _Sides) -> _Audit:
    line = context.settings.commands.audit
    if not line:
        return _Audit([], NOT_CONFIGURED)
    changed = _moved(sides.declared_then, sides.declared_now)
    changed |= _moved(sides.locked_then, sides.locked_now)
    if not changed:
        return _Audit([], NOTHING_TO_AUDIT)
    return _advisories(context, line, changed)


def _settled(scope: Scope, items: Sequence[Item], audit: _Audit) -> Result:
    used = tuple(dict.fromkeys(item.approval for item in items if item.approval in scope.approved))
    left = [f"{item.text} [{item.approval}]" for item in items if item.approval not in used]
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
    return _settled(scope, _new(sides), _audit(scope.context, sides))
