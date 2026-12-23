import re
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

from gauntlet.gate.testing.suite_reports import COLOUR, relpath

NO_CODE = "error"

# A file name may hold brackets of its own, as in the Next.js folder "app/(shop)": it ends where
# "(line,column): error" begins.
_TSC = re.compile(
    r"^(?P<file>\S.*?)\((?P<line>\d+),\d+\):\s+error\s+(?P<code>TS\d+):\s*(?P<msg>.*)$"
)
_TSC_PRETTY = re.compile(
    r"^(?P<file>(?:[A-Za-z]:[\\/])?[^\s:][^:]*):(?P<line>\d+):\d+\s+-\s+error\s+"
    r"(?P<code>TS\d+):\s*(?P<msg>.*)$"
)
_MYPY = re.compile(
    r"^(?P<file>(?:[A-Za-z]:[\\/])?[^\s:][^:]*):(?P<line>\d+):(?:\d+:)?\s+error:\s*(?P<msg>.*?)"
    r"(?:\s+\[(?P<code>[\w-]+)\])?$"
)
_PYRIGHT = re.compile(
    r"^\s*(?P<file>(?:/|[A-Za-z]:[\\/])[^:]+):(?P<line>\d+):\d+\s+-\s+error:\s*(?P<msg>.*?)"
    r"(?:\s+\((?P<code>report\w+)\))?$"
)
_PATTERNS = (_TSC, _TSC_PRETTY, _MYPY, _PYRIGHT)


@dataclass(frozen=True)
class Diagnostic:
    """One error of a type checker. `file` is a path from the folder the checker ran in and
    `code` its error code or rule, `NO_CODE` for an error the checker printed without one."""

    file: str
    line: int
    code: str
    message: str


def _via_dep(resolved: Path, home: Path, dep_dirs: Sequence[str]) -> str | None:
    for dep in dep_dirs:
        folder = (home / dep).resolve()
        if resolved.is_relative_to(folder):
            return f"{dep.rstrip('/')}/{resolved.relative_to(folder).as_posix()}"
    return None


def _escaped(raw: str, root: Path, origin: Path | None, dep_dirs: Sequence[str]) -> str | None:
    """The name from `origin` (or from `root`) of a path that escaped `root` through a symlink:
    back into `origin`, or into the folder a dependency folder of `dep_dirs` links to."""
    resolved = (root / raw.replace("\\", "/")).resolve()
    if origin is not None and resolved.is_relative_to(origin.resolve()):
        return resolved.relative_to(origin.resolve()).as_posix()
    return _via_dep(resolved, origin or root, dep_dirs)


def _relpath(raw: str, root: Path, origin: Path | None = None, dep_dirs: Sequence[str] = ()) -> str:
    clean = relpath(raw, root).replace("\\", "/")
    if clean.startswith("../") and (mapped := _escaped(raw, root, origin, dep_dirs)):
        return mapped
    prefix = str(root).replace("\\", "/").rstrip("/") + "/"
    if len(prefix) > 3 and prefix[1:3] == ":/" and clean.lower().startswith(prefix.lower()):
        return clean[len(prefix) :]
    return clean


def _diagnostic(
    line: str, root: Path, origin: Path | None, dep_dirs: Sequence[str]
) -> Diagnostic | None:
    found = next((match for pattern in _PATTERNS if (match := pattern.match(line))), None)
    if found is None:
        return None
    return Diagnostic(
        file=_relpath(found["file"], root, origin, dep_dirs),
        line=int(found["line"]),
        code=found["code"] or NO_CODE,
        message=found["msg"],
    )


def diagnostics(
    text: str, root: Path, origin: Path | None = None, dep_dirs: Sequence[str] = ()
) -> list[Diagnostic]:
    """The errors in what `tsc` (plain or `--pretty`), `mypy` or `pyright` printed when it ran
    in the folder `root`, in the order they were printed. Warnings, notes and every other line
    are left out. When `origin` is given, paths that escaped `root` through a symlink back into
    `origin` (such as a linked dependency folder) are named from `origin`. A path inside the
    folder that a dependency folder of `dep_dirs` links to (such as the main worktree's
    `node_modules`) is named under that dependency folder, so the base commit and the branch
    name it alike."""
    lines = (line.rstrip() for line in COLOUR.sub("", text).splitlines())
    found = (_diagnostic(line, root, origin, dep_dirs) for line in lines)
    return [diagnostic for diagnostic in found if diagnostic is not None]


def fingerprint(found: Sequence[Diagnostic]) -> list[str]:
    """One `<file>: <code>` per error, sorted. The line and the message are left out, so an
    error that moves in its file or gets reworded keeps its fingerprint."""
    return sorted(f"{diagnostic.file}: {diagnostic.code}" for diagnostic in found)
