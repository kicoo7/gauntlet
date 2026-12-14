import re
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

from gauntlet.test_reports import COLOUR, relpath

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


def _via_origin(raw: str, root: Path, origin: Path) -> str | None:
    resolved = (root / raw.replace("\\", "/")).resolve()
    home = origin.resolve()
    if resolved.is_relative_to(home):
        return resolved.relative_to(home).as_posix()
    return None


def _relpath(raw: str, root: Path, origin: Path | None = None) -> str:
    clean = relpath(raw, root).replace("\\", "/")
    if (
        origin is not None
        and clean.startswith("../")
        and (mapped := _via_origin(raw, root, origin))
    ):
        return mapped
    prefix = str(root).replace("\\", "/").rstrip("/") + "/"
    if len(prefix) > 3 and prefix[1:3] == ":/" and clean.lower().startswith(prefix.lower()):
        return clean[len(prefix) :]
    return clean


def _diagnostic(line: str, root: Path, origin: Path | None = None) -> Diagnostic | None:
    found = next((match for pattern in _PATTERNS if (match := pattern.match(line))), None)
    if found is None:
        return None
    return Diagnostic(
        file=_relpath(found["file"], root, origin),
        line=int(found["line"]),
        code=found["code"] or NO_CODE,
        message=found["msg"],
    )


def diagnostics(text: str, root: Path, origin: Path | None = None) -> list[Diagnostic]:
    """The errors in what `tsc` (plain or `--pretty`), `mypy` or `pyright` printed when it ran
    in the folder `root`, in the order they were printed. Warnings, notes and every other line
    are left out. When `origin` is given, paths that escaped `root` through a symlink back into
    `origin` (such as a linked dependency folder) are named from `origin`."""
    lines = (line.rstrip() for line in COLOUR.sub("", text).splitlines())
    return [found for line in lines if (found := _diagnostic(line, root, origin)) is not None]


def fingerprint(found: Sequence[Diagnostic]) -> list[str]:
    """One `<file>: <code>` per error, sorted. The line and the message are left out, so an
    error that moves in its file or gets reworded keeps its fingerprint."""
    return sorted(f"{diagnostic.file}: {diagnostic.code}" for diagnostic in found)
