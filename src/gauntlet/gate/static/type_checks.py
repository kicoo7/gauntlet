"""The gate's `types` check: the type checker may report the errors the base commit has, and no
new one. Without errors of the base commit to compare with, its exit code decides."""

from collections import Counter
from collections.abc import Mapping, Sequence
from typing import NamedTuple

from gauntlet.core import git_ops
from gauntlet.gate import gate_checks
from gauntlet.gate.baseline import BaseTypes
from gauntlet.gate.gate_checks import Context, Ran, Result
from gauntlet.gate.static import type_reports
from gauntlet.gate.static.type_reports import Diagnostic
from gauntlet.gate.testing.anticheat import many

NAME = "types"
SHOWN = 20
NOT_LOADED = BaseTypes(unmeasured="the baseline was not loaded")
NO_DIAGNOSTICS = "its output holds no error the gate can read"


class _More(NamedTuple):
    """A fingerprint that occurs more often now than on the base commit. `file` is the path the
    type checker names now and `base_file` the path the file had on the base commit."""

    file: str
    code: str
    now: int
    base: int
    base_file: str


def _by_exit_code(line: str, ran: Ran, why: str) -> Result:
    shown = f"{' '.join(line.split())} (judged by its exit code: {why})"
    if ran.code == 0:
        return Result(NAME, "pass", shown)
    return Result(NAME, "fail", f"exit code {ran.code}: {shown}", gate_checks.tail(ran.output))


def _more(found: Sequence[Diagnostic], base: Sequence[str], old: Mapping[str, str]) -> list[_More]:
    before = Counter(base)
    now = Counter((diagnostic.file, diagnostic.code) for diagnostic in found)
    more: list[_More] = []
    for (file, code), count in sorted(now.items()):
        base_file = old.get(file, file)
        had = before[f"{base_file}: {code}"]
        if count > had:
            more.append(_More(file, code, count, had, base_file))
    return more


def _named(more: _More) -> str:
    moved = "" if more.base_file == more.file else f" as {more.base_file}"
    return f"{more.file}: {more.now} of {more.code}, {more.base} on the base commit{moved}"


def _listed(found: Sequence[Diagnostic], more: Sequence[_More]) -> str:
    grown = {(item.file, item.code) for item in more}
    lines = [
        f"{diagnostic.file}:{diagnostic.line}: {diagnostic.code}: {diagnostic.message}"
        for diagnostic in found
        if (diagnostic.file, diagnostic.code) in grown
    ]
    rest = [f"and {len(lines) - SHOWN} more"] if len(lines) > SHOWN else []
    return "\n".join(lines[:SHOWN] + rest)


def _compared(context: Context, found: Sequence[Diagnostic], base: BaseTypes) -> Result:
    moved = git_ops.renamed(context.root, context.base)
    more = _more(found, base.fingerprints, {new: old for old, new in moved.items()})
    errors = many(len(found), "error")
    if not more:
        return Result(NAME, "pass", f"{errors}, none new")
    new = sum(item.now - item.base for item in more)
    named = "; ".join(_named(item) for item in more)
    return Result(NAME, "fail", f"{errors}, {new} new: {named}", _listed(found, more))


def _judged(context: Context, line: str, ran: Ran, base: BaseTypes) -> Result:
    if base.unmeasured is not None:
        why = f"the type errors of the base commit could not be measured, {base.unmeasured}"
        return _by_exit_code(line, ran, why)
    found = type_reports.diagnostics(ran.output, context.root, dep_dirs=context.settings.dep_dirs)
    if found:
        return _compared(context, found, base)
    if ran.code == 0:
        return Result(NAME, "pass", "no errors")
    return _by_exit_code(line, ran, NO_DIAGNOSTICS)


def check(context: Context, base: BaseTypes = NOT_LOADED) -> Result:
    """Run `commands.types`. With the type errors of the base commit at hand, the check fails
    only when a file has more errors of one code than it had there, where a renamed file is
    compared with itself under its old name. Without them, or when the command prints no error
    the gate can read, the check passes when the command exits with 0."""
    line = context.settings.commands.types
    if not line:
        return Result(NAME, "skip", "no command configured")
    nothing = gate_checks.empty_list(line, context)
    if nothing:
        return Result(NAME, "skip", nothing)
    expanded = gate_checks.expand(line, context, context.scratch / f"{NAME}.json")
    ran = gate_checks.run_shell(expanded, context.root, context.settings.env_keep)
    return _judged(context, line, ran, base)
