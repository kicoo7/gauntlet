"""Coverage reports read into one shape: the lines of each file that the report knows as
executable, with how often each ran. Three formats are read and told apart by their content:
Istanbul's `coverage-final.json`, the JSON of coverage.py (`coverage json`) and LCOV."""

import json
import os
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import cast

ISTANBUL = "Istanbul"
COVERAGE_PY = "coverage.py"
LCOV = "LCOV"

type Lines = dict[int, int]
type _Table = Mapping[str, object]


@dataclass(frozen=True)
class Coverage:
    """What a coverage report holds. `files` gives, for each file as a path from the root of
    the repository, {line: how often it ran} for the lines the report knows as executable.
    `lists_untested` says whether the report also lists files that no test ran, so that a file
    it leaves out is one the coverage run does not measure."""

    format: str
    files: Mapping[str, Lines]
    lists_untested: bool


def _table(value: object) -> _Table:
    return cast(_Table, value) if isinstance(value, dict) else {}


def _number(value: object) -> int:
    return value if isinstance(value, int) and not isinstance(value, bool) else 0


def _numbers(value: object) -> list[int]:
    items = cast(list[object], value) if isinstance(value, list) else []
    return [item for item in items if isinstance(item, int) and not isinstance(item, bool)]


def _inside(path: str, root: Path) -> str:
    """The path as one from `root` with forward slashes. A link in front of either, as macOS
    has for its temporary folders, does not keep a file of the checkout from being found."""
    path = path.replace("\\", "/")
    if not os.path.isabs(path):
        return os.path.normpath(path).replace(os.sep, "/")
    for name, folder in ((path, str(root)), (os.path.realpath(path), os.path.realpath(root))):
        if Path(name).is_relative_to(folder):
            return Path(name).relative_to(folder).as_posix()
    return path


def _untested(lines: Lines) -> bool:
    return bool(lines) and not any(lines.values())


def _istanbul_lines(entry: _Table) -> Lines:
    counts = _table(entry.get("s"))
    lines: Lines = {}
    for key, place in _table(entry.get("statementMap")).items():
        line = _number(_table(_table(place).get("start")).get("line"))
        lines[line] = max(lines.get(line, 0), _number(counts.get(key)))
    return lines


def load_istanbul(data: _Table, root: Path) -> Coverage:
    """Istanbul's `coverage-final.json`, as nyc, c8, Jest and Vitest write it: a line is
    executable when a statement starts on it, and ran as often as the statement there that ran
    most. The report lists untested files when one of its files has statements and none ran,
    which only a run that includes all files reports."""
    files: dict[str, Lines] = {}
    for key, value in data.items():
        entry = _table(value)
        written = entry.get("path")
        name = _inside(written if isinstance(written, str) else key, root)
        files[name] = _istanbul_lines(entry)
    return Coverage(ISTANBUL, files, any(_untested(lines) for lines in files.values()))


def load_coveragepy(data: _Table, root: Path) -> Coverage:
    """The JSON report of coverage.py: `executed_lines` ran and `missing_lines` did not."""
    files: dict[str, Lines] = {}
    for key, value in _table(data.get("files")).items():
        entry = _table(value)
        lines = dict.fromkeys(_numbers(entry.get("executed_lines")), 1)
        lines.update(dict.fromkeys(_numbers(entry.get("missing_lines")), 0))
        files[_inside(key, root)] = lines
    return Coverage(COVERAGE_PY, files, True)


def _lcov_count(written: str) -> tuple[int, int] | None:
    line, _, rest = written.partition(",")
    hits = rest.partition(",")[0]
    if not (line.isdecimal() and hits.lstrip("-").isdecimal()):
        return None
    return int(line), int(hits)


def load_lcov(text: str, root: Path) -> Coverage:
    """An LCOV tracefile: each `SF:` record names a file and each `DA:<line>,<hits>` of it an
    executable line. Untested files count as listed when a record has lines and none ran."""
    files: dict[str, Lines] = {}
    lines: Lines = {}
    for record in text.splitlines():
        kind, _, value = record.strip().partition(":")
        if kind == "SF":
            lines = files.setdefault(_inside(value, root), {})
        count = _lcov_count(value) if kind == "DA" else None
        if count is not None:
            lines[count[0]] = max(lines.get(count[0], 0), count[1])
    return Coverage(LCOV, files, any(_untested(found) for found in files.values()))


def _is_istanbul(data: _Table) -> bool:
    return all("statementMap" in _table(entry) for entry in data.values())


def _from_json(data: object, root: Path) -> Coverage:
    table = _table(data)
    if "meta" in table and "files" in table:
        return load_coveragepy(table, root)
    if isinstance(data, dict) and _is_istanbul(table):
        return load_istanbul(table, root)
    raise ValueError("JSON that is neither an Istanbul nor a coverage.py report")


def load(path: Path, root: Path) -> Coverage:
    """Read the coverage report at `path`, whatever its format. File names come back relative
    to `root`. Raises OSError when the file cannot be read and ValueError when it is not one of
    the three formats."""
    text = path.read_text(encoding="utf-8-sig", errors="replace")
    if text.lstrip()[:1] in ("{", "["):
        return _from_json(cast(object, json.loads(text)), root)
    if any(line.startswith("SF:") for line in text.splitlines()):
        return load_lcov(text, root)
    raise ValueError("neither JSON nor an LCOV tracefile")
