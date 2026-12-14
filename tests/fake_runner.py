"""A stand-in for a JavaScript test runner: `fake_runner.py <report> <test file>...`.

It reads each test file in the current folder and writes a report in the shape Jest and Vitest
share. A test file holds one instruction per line:

    needs <path>                     the file fails to load unless <path> exists
    test <name> | <path> | <text>    passes when the file <path> contains <text>
    skip <name>                      is reported as pending

An instruction may stand behind `// `, so that the test file is JavaScript that parses. It exits
with 1 when anything failed, as a real runner does.
"""

import json
import sys
from pathlib import Path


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


def _suite(name: str) -> dict[str, object]:
    written = Path(name).read_text(encoding="utf-8").splitlines()
    lines = [line.removeprefix("// ") for line in written]
    path = str(Path(name).resolve())
    needed = [line.removeprefix("needs ") for line in lines if line.startswith("needs ")]
    missing = [source for source in needed if not Path(source).exists()]
    if missing:
        message = f"● Test suite failed to run\n\nCannot find module '{missing[0]}'"
        return {"name": path, "status": "failed", "message": message, "assertionResults": []}
    cases = [_case(line.removeprefix("test ")) for line in lines if line.startswith("test ")]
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


def main(arguments: list[str]) -> int:
    report, names = arguments[0], arguments[1:]
    suites = [_suite(name) for name in names]
    print(f"ran {len(names)} test files in {Path.cwd()}")
    Path(report).write_text(json.dumps({"testResults": suites}), encoding="utf-8")
    return 1 if any(suite["status"] == "failed" for suite in suites) else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
