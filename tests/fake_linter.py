"""A stand-in for a lint tool: `fake_linter.py <tool> [--config <file>] [options] <file>...`.

It reads each named file in the current folder and prints what it finds in the JSON shape of
<tool>: eslint, oxlint, ruff or ast-grep. A line of a file is a hit when it holds one of:

    console.log    rule no-console
    debugger       rule no-debugger

With `--config <file>` only the rules that file lists, one per line, are switched on, and a
missing file stops the tool with an error and no JSON, as a real tool without its configuration
stops. In the eslint shape, a file that holds SYNTAX did not parse: it gets one fatal message
without a rule and no other.

The hits of a file come last line first, as a real tool promises no order. A file that holds
CRASH makes it stop with 50 lines of error text and no JSON, and a file that holds GARBAGE
makes it print text that is not JSON. Like ESLint it exits with 1 when it found something. When
FAKE_LINTER_LOG names a file, each run adds one JSON line there with its arguments and the
folder it ran in.
"""

import json
import os
import sys
from pathlib import Path

RULES = {"console.log": "no-console", "debugger": "no-debugger"}
ON = set(RULES.values())
MESSAGES = {"no-console": "Unexpected console statement.", "no-debugger": "Unexpected debugger."}


def _found(name: str) -> list[tuple[int, str]]:
    lines = Path(name).read_text(encoding="utf-8").splitlines()
    found = [
        (number, rule)
        for number, line in enumerate(lines, start=1)
        for mark, rule in RULES.items()
        if mark in line and rule in ON
    ]
    return found[::-1]


def _messages(name: str) -> list[dict[str, object]]:
    lines = Path(name).read_text(encoding="utf-8").splitlines()
    broken = [number for number, line in enumerate(lines, start=1) if "SYNTAX" in line]
    if broken:
        message = "Parsing error: Unexpected token"
        return [
            {"ruleId": None, "fatal": True, "severity": 2, "message": message, "line": broken[0]}
        ]
    return [
        {"ruleId": rule, "severity": 2, "message": MESSAGES[rule], "line": line}
        for line, rule in _found(name)
    ]


def _eslint(names: list[str]) -> object:
    return [
        {
            "filePath": str(Path(name).resolve()),
            "messages": _messages(name),
            "suppressedMessages": [],
            "errorCount": len(_messages(name)),
        }
        for name in names
    ]


def _oxlint(names: list[str]) -> object:
    diagnostics = [
        {
            "message": MESSAGES[rule],
            "code": f"eslint({rule})",
            "severity": "warning",
            "filename": name,
            "labels": [{"span": {"offset": 0, "length": 1, "line": line, "column": 1}}],
        }
        for name in names
        for line, rule in _found(name)
    ]
    return {"diagnostics": diagnostics, "number_of_files": len(names), "number_of_rules": 2}


def _ruff(names: list[str]) -> object:
    return [
        {
            "cell": None,
            "code": rule,
            "filename": str(Path(name).resolve()),
            "location": {"column": 1, "row": line},
            "message": MESSAGES[rule],
            "severity": "error",
        }
        for name in names
        for line, rule in _found(name)
    ]


def _ast_grep(names: list[str]) -> object:
    return [
        {
            "text": "matched",
            "range": {"start": {"line": line - 1, "column": 0}, "end": {"line": line - 1}},
            "file": name,
            "ruleId": rule,
            "severity": "error",
            "message": f"{MESSAGES[rule]}\nFix: use the logger\n",
        }
        for name in names
        for line, rule in _found(name)
    ]


SHAPES = {"eslint": _eslint, "oxlint": _oxlint, "ruff": _ruff, "ast-grep": _ast_grep}


def _record(arguments: list[str]) -> None:
    log = os.environ.get("FAKE_LINTER_LOG")
    if log:
        with open(log, "a", encoding="utf-8") as handle:
            handle.write(json.dumps({"cwd": str(Path.cwd()), "arguments": arguments}) + "\n")


def _configure(arguments: list[str]) -> list[str]:
    """Switch on the rules of the `--config` file and return the other arguments."""
    if "--config" not in arguments:
        return arguments
    at = arguments.index("--config")
    config = Path(arguments[at + 1])
    if not config.is_file():
        print(f"Error: no configuration file {config} in {Path.cwd()}", file=sys.stderr)
        sys.exit(2)
    ON.intersection_update(config.read_text(encoding="utf-8").split())
    return arguments[:at] + arguments[at + 2 :]


def main(arguments: list[str]) -> int:
    _record(arguments)
    arguments = _configure(arguments)
    names = [name for name in arguments[1:] if Path(name).is_file()]
    text = "".join(Path(name).read_text(encoding="utf-8") for name in names)
    if "CRASH" in text:
        print("starting")
        print("\n".join(f"error line {number}" for number in range(1, 51)), file=sys.stderr)
        return 2
    if "GARBAGE" in text:
        print("3 problems found in [src]")
        return 0
    report = SHAPES[arguments[0]](names)
    print(json.dumps(report))
    return 1 if any(_found(name) for name in names) else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
