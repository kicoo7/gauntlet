"""A stand-in for a test runner: `fake_runner.py [--junit] <report> <test file>...`.

It reads each test file in the current folder and writes a report in the shape Jest and Vitest
share, or with `--junit` the JUnit XML that pytest writes. A test file holds one instruction
per line:

    needs <path>                     the file fails to load unless <path> exists
    test <name> | <path> | <text>    passes when the file <path> contains <text>
    alone <name>                     passes when the file is the only test file of the run
    skip <name>                      is reported as pending

An instruction may stand behind `// ` or `# `, so that the test file is JavaScript or Python that
parses. It exits with 1 when anything failed, as a real runner does. When FAKE_RUNNER_LOG names
a file, each run adds one line there with the test files it was given.
"""

import json
import os
import sys
from pathlib import Path
from typing import cast
from xml.etree import ElementTree


def _case(instruction: str) -> dict[str, object]:
    name, source, text = (part.strip() for part in instruction.split("|"))
    file = Path(source)
    passed = file.is_file() and text in file.read_text(encoding="utf-8")
    return {
        "ancestorTitles": [],
        "title": name,
        "fullName": name,
        "status": "passed" if passed else "failed",
        "failureMessages": [] if passed else [f"Error: {source} lacks {text}\n    at {source}:1"],
    }


def _alone(name: str, alone: bool) -> dict[str, object]:
    return {
        "ancestorTitles": [],
        "title": name,
        "fullName": name,
        "status": "passed" if alone else "failed",
        "failureMessages": [] if alone else ["Error: another test file left its state behind"],
    }


def _suite(name: str, alone: bool) -> dict[str, object]:
    written = Path(name).read_text(encoding="utf-8").splitlines()
    lines = [line.removeprefix("// ").removeprefix("# ") for line in written]
    path = str(Path(name).resolve())
    needed = [line.removeprefix("needs ") for line in lines if line.startswith("needs ")]
    missing = [source for source in needed if not Path(source).exists()]
    if missing:
        message = f"● Test suite failed to run\n\nCannot find module '{missing[0]}'"
        return {"name": path, "status": "failed", "message": message, "assertionResults": []}
    cases = [_case(line.removeprefix("test ")) for line in lines if line.startswith("test ")]
    cases += [
        _alone(line.removeprefix("alone "), alone) for line in lines if line.startswith("alone ")
    ]
    cases += [
        {
            "title": line.removeprefix("skip "),
            "fullName": line.removeprefix("skip "),
            "status": "pending",
        }
        for line in lines
        if line.startswith("skip ")
    ]
    failed = any(case["status"] == "failed" for case in cases)
    status = "failed" if failed else "passed"
    return {"name": path, "status": status, "message": "", "assertionResults": cases}


def _module(path: str) -> str:
    return str(Path(path).relative_to(Path.cwd()).with_suffix("")).replace("/", ".")


def _junit_case(suite: ElementTree.Element, module: str, case: dict[str, object]) -> None:
    element = ElementTree.SubElement(
        suite, "testcase", classname=module, name=str(case["title"]), time="0.001"
    )
    if case["status"] == "failed":
        message = "\n".join(cast(list[str], case["failureMessages"]))
        ElementTree.SubElement(element, "failure", message=message).text = f"E   {message}"
    if case["status"] == "pending":
        ElementTree.SubElement(element, "skipped", type="pytest.skip", message="later")


def _junit(suites: list[dict[str, object]]) -> str:
    """The suites as pytest writes them with `--junitxml`: one test case per test, with the
    dotted module as its class name, and a file that did not load as a case without one."""
    top = ElementTree.Element("testsuites", name="pytest tests")
    suite = ElementTree.SubElement(top, "testsuite", name="pytest")
    for found in suites:
        module = _module(str(found["name"]))
        cases = cast(list[dict[str, object]], found["assertionResults"])
        for case in cases:
            _junit_case(suite, module, case)
        if found["status"] == "failed" and not cases:
            broken = ElementTree.SubElement(suite, "testcase", classname="", name=module)
            error = ElementTree.SubElement(broken, "error", message="collection failure")
            error.text = str(found["message"])
    return ElementTree.tostring(top, encoding="unicode", xml_declaration=True)


def _record(names: list[str]) -> None:
    log = os.environ.get("FAKE_RUNNER_LOG")
    if log:
        with open(log, "a", encoding="utf-8") as handle:
            handle.write(json.dumps(names) + "\n")


def main(arguments: list[str]) -> int:
    junit = arguments[:1] == ["--junit"]
    report, *names = arguments[1:] if junit else arguments
    _record(names)
    suites = [_suite(name, len(names) == 1) for name in names]
    print(f"ran {len(names)} test files in {Path.cwd()}")
    text = _junit(suites) if junit else json.dumps({"testResults": suites})
    Path(report).write_text(text, encoding="utf-8")
    return 1 if any(suite["status"] == "failed" for suite in suites) else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
