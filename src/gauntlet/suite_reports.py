import json
import os
import re
from collections.abc import Iterator, Sequence
from contextlib import suppress
from dataclasses import dataclass, field
from pathlib import Path
from typing import cast
from xml.etree import ElementTree

from gauntlet.core.config import Json

COLOUR = re.compile(r"\x1b\[[0-9;]*m")
_SUITE_HEADING = ("● Test suite failed to run",)
_STATUS = {"passed": "passed", "failed": "failed"}
_TEXT_LIMIT = 20_000


@dataclass(frozen=True)
class Case:
    """One test of a report. `status` is "passed", "failed" or "skipped", `message` the first
    line of a failure and `text` the whole of it."""

    file: str
    title: str
    full_name: str
    status: str
    message: str = ""
    text: str = ""


@dataclass(frozen=True)
class LoadError:
    file: str
    message: str
    text: str = field(default="", compare=False)


@dataclass(frozen=True)
class Report:
    """What a test run reported. `failed` counts the files that did not load too."""

    total: int
    passed: int
    failed: int
    skipped: int
    files: tuple[str, ...]
    tests: tuple[Case, ...]
    load_errors: tuple[LoadError, ...]


def relpath(path: str, root: Path) -> str:
    path = path.replace("\\", "/")
    if os.path.isabs(path):
        # On Windows no relative path leads from one drive to another.
        with suppress(ValueError):
            path = os.path.relpath(path, root)
    return path.removeprefix("./")


def _first_line(message: str, skip: Sequence[str] = ()) -> str:
    lines = (line.strip() for line in COLOUR.sub("", message).splitlines())
    return next((line for line in lines if line and line not in skip), "")


def _text(value: Json) -> str:
    return value if isinstance(value, str) else ""


def _count(value: Json) -> int:
    return value if isinstance(value, int) and not isinstance(value, bool) else 0


def _objects(value: Json) -> list[dict[str, Json]]:
    return [item for item in value if isinstance(item, dict)] if isinstance(value, list) else []


def _texts(value: Json) -> list[str]:
    return [item for item in value if isinstance(item, str)] if isinstance(value, list) else []


def _full_name(assertion: dict[str, Json]) -> str:
    title = _text(assertion.get("title"))
    return _text(assertion.get("fullName")) or " ".join(
        [*_texts(assertion.get("ancestorTitles")), title]
    )


def _case(file: str, assertion: dict[str, Json]) -> Case:
    full_name = _full_name(assertion)
    title = _text(assertion.get("title")) or full_name
    status = _STATUS.get(_text(assertion.get("status")), "skipped")
    if status != "failed":
        return Case(file, title, full_name, status)
    messages = _texts(assertion.get("failureMessages"))
    text = COLOUR.sub("", "\n".join(messages))[:_TEXT_LIMIT]
    return Case(file, title, full_name, status, _first_line("".join(messages[:1])), text)


def _load_error(
    file: str, suite: dict[str, Json], assertions: list[dict[str, Json]]
) -> LoadError | None:
    if suite.get("status") != "failed" or assertions:
        return None
    raw = _text(suite.get("message")) or _text(suite.get("failureMessage"))
    return LoadError(file, _first_line(raw, _SUITE_HEADING), COLOUR.sub("", raw)[:_TEXT_LIMIT])


def _read(path: Path) -> dict[str, Json]:
    raw = cast(Json, json.loads(path.read_text(encoding="utf-8")))
    if not isinstance(raw, dict):
        raise ValueError(f"{path} does not hold one JSON object")
    return raw


def jest_json(path: Path, root: Path) -> Report:
    """Read the report Jest writes with `--json` and Vitest with `--reporter=json`: they share
    one shape. File names come back relative to `root`. Raises OSError when the file cannot be
    read and ValueError when it is not such a report."""
    raw = _read(path)
    files: list[str] = []
    tests: list[Case] = []
    load_errors: list[LoadError] = []
    for suite in _objects(raw.get("testResults")):
        file = relpath(_text(suite.get("name")) or _text(suite.get("testFilePath")), root)
        assertions = _objects(suite.get("assertionResults")) or _objects(suite.get("testResults"))
        files.append(file)
        tests += [_case(file, assertion) for assertion in assertions]
        error = _load_error(file, suite, assertions)
        if error is not None:
            load_errors.append(error)
    return Report(
        total=_count(raw.get("numTotalTests")),
        passed=_count(raw.get("numPassedTests")),
        failed=_count(raw.get("numFailedTests")) + len(load_errors),
        skipped=_count(raw.get("numPendingTests")) + _count(raw.get("numTodoTests")),
        files=tuple(files),
        tests=tuple(tests),
        load_errors=tuple(load_errors),
    )


def _module_file(module: str, root: Path) -> str:
    """The file of a dotted pytest name such as `tests.test_cart.TestCart`: the longest start
    of it that is a Python file below `root`, so that the class is left out."""
    parts = module.split(".")
    for size in range(len(parts), 0, -1):
        name = "/".join(parts[:size]) + ".py"
        if (root / name).is_file():
            return name
    return "/".join(parts) + ".py"


def _junit_file(case: ElementTree.Element, root: Path) -> str:
    written = case.get("file")
    if written:
        return relpath(written, root)
    # pytest reports a file that does not load as a case without a class, named after the file.
    module = case.get("classname") or case.get("name") or ""
    return _module_file(module, root) if module else ""


def _junit_failure(case: ElementTree.Element) -> ElementTree.Element | None:
    failure = case.find("failure")
    return failure if failure is not None else case.find("error")


def _junit_status(case: ElementTree.Element) -> str:
    if _junit_failure(case) is not None:
        return "failed"
    return "skipped" if case.find("skipped") is not None else "passed"


def _junit_case(case: ElementTree.Element, root: Path) -> Case:
    owner, title = case.get("classname", ""), case.get("name", "")
    full_name = f"{owner}::{title}" if owner else title
    file, status = _junit_file(case, root), _junit_status(case)
    failure = _junit_failure(case)
    if failure is None:
        return Case(file, title, full_name, status)
    said = [part for part in (failure.get("message"), failure.text) if part]
    text = COLOUR.sub("", "\n".join(said))[:_TEXT_LIMIT]
    return Case(file, title, full_name, status, _first_line("".join(said[:1])), text)


def _junit_cases(top: ElementTree.Element) -> Iterator[ElementTree.Element]:
    suites = [top] if top.tag == "testsuite" else list(top.iter("testsuite"))
    for suite in suites:
        yield from suite.iter("testcase")


def _unloaded(case: ElementTree.Element) -> bool:
    return case.find("error") is not None and not case.get("classname")


def pytest_junit(path: Path, root: Path) -> Report:
    """Read the JUnit XML report pytest writes with `--junitxml`. File names come back relative
    to `root`: the `file` of a test case when it has one, else the file its class name leads
    to. A file that could not be collected is a load error. Raises OSError when the file cannot
    be read and ValueError when it is not such a report."""
    try:
        top = ElementTree.parse(path).getroot()
    except ElementTree.ParseError as error:
        raise ValueError(f"{path} does not hold XML: {error}") from error
    if top.tag not in ("testsuite", "testsuites"):
        raise ValueError(f"{path} does not hold a JUnit report")
    cases = list(_junit_cases(top))
    tests = [_junit_case(case, root) for case in cases if not _unloaded(case)]
    broken = [_junit_case(case, root) for case in cases if _unloaded(case)]
    statuses = [test.status for test in tests]
    files = {case.file for case in (*tests, *broken)}
    return Report(
        total=len(tests),
        passed=statuses.count("passed"),
        failed=statuses.count("failed") + len(broken),
        skipped=statuses.count("skipped"),
        files=tuple(sorted(files - {""})),
        tests=tuple(tests),
        load_errors=tuple(LoadError(case.file, case.message, case.text) for case in broken),
    )


def read(path: Path, root: Path) -> Report:
    """Read a test report of either shape, told apart by its content: the JSON of Jest and
    Vitest, or the JUnit XML of pytest. Raises OSError when the file cannot be read and
    ValueError when it is neither."""
    with path.open(encoding="utf-8", errors="replace") as handle:
        start = handle.read(256).lstrip("\ufeff \t\r\n")
    return pytest_junit(path, root) if start.startswith("<") else jest_json(path, root)


def failed_files(report: Report) -> list[str]:
    """The test files of the report that hold a failed test or did not load, sorted."""
    failed = {test.file for test in report.tests if test.status == "failed"}
    return sorted(name for name in failed | {error.file for error in report.load_errors} if name)
