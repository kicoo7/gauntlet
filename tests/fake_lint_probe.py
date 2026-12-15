"""A stand-in for ruff and for oxlint as the lint probe of `init-scan` runs them:

    fake_lint_probe.py ruff check [options] --select <rule>,<rule> -- <file>...
    fake_lint_probe.py oxlint -c <config> [options] -W <rule> -W <rule> -f json -- <file>...

It reads each file named after `--` in the current folder and prints what the real tool prints,
in the JSON shape of ruff 0.17 and of oxlint 1.98, with their messages. A line of a file is a
hit when it holds one of these marks and the command line switches the rule on:

    =[]         ruff B006
    is "        ruff F632
    debugger    oxlint eslint/no-debugger
    === NaN     oxlint eslint/use-isnan

A file that holds SYNTAX does not parse: ruff reports that with the code `invalid-syntax`,
oxlint with a diagnostic without a code and exit code 1. A file that is not UTF-8 is not read:
ruff names it in a warning on stderr and leaves it out of its JSON, oxlint prints a diagnostic
without a code and without a file name, whose message names the file, and stops with exit code
1.

FAKE_PROBE_LACKS names rules, separated by commas, that this version of the tool does not have.
Like the real tools, ruff then stops with exit code 2 and no JSON when `--select` names one,
and oxlint leaves it out without a word and counts one rule less in `number_of_rules`. oxlint
also stops, as the real one does, when the file `-c` names is not there.

A file that holds CRASH makes the tool stop as oxlint does without its native binding: error
text that ends with the line of the file, exit code 1, no JSON. A file that holds WRONG_SHAPE
makes it print JSON of another shape. A file that holds HANG makes it write its process id to
the file FAKE_PROBE_PID names and sleep for a minute. When FAKE_PROBE_LOG names a file, each
run adds one JSON line there with its arguments and the folder it ran in.
"""

import json
import os
import sys
import time
from pathlib import Path

RUFF = {
    "=[]": (
        "B006",
        "mutable-parameter-default",
        "Do not use mutable data structures for parameter defaults",
    ),
    'is "': ("F632", "is-literal", "Use `==` to compare constant literals"),
}
OXLINT = {
    "debugger": (
        "eslint/no-debugger",
        "`debugger` statement is not allowed",
        "Remove the debugger statement",
    ),
    "=== NaN": (
        "eslint/use-isnan",
        "Checking equality with NaN will always return false",
        "Use the `isNaN` function to compare with NaN.",
    ),
}
NO_BINDING = (
    "file:///usr/local/lib/node_modules/oxlint/dist/bindings.js:469\n"
    '\t\tlet error = /* @__PURE__ */ Error("Cannot find native binding. npm has a bug related to '
    "optional dependencies (https://github.com/npm/cli/issues/4828). Please try `npm i` again "
    'after removing both package-lock.json and node_modules directory.");\n'
    "\t\t                            ^\n"
    "\n"
    "Error: Cannot find native binding. npm has a bug related to optional dependencies "
    "(https://github.com/npm/cli/issues/4828). Please try `npm i` again after removing both "
    "package-lock.json and node_modules directory.\n"
    "    at file:///usr/local/lib/node_modules/oxlint/dist/bindings.js:469:31\n"
    "    at ModuleJob.run (node:internal/modules/esm/module_job:234:25)\n"
    "    at async ModuleLoader.import (node:internal/modules/esm/loader:473:24)\n"
    "    at async asyncRunEntryPointWithESMLoader (node:internal/modules/run_main:123:5) {\n"
    "  cause: Error: Cannot find module '@oxlint/binding-wasm32-wasi'\n"
    "  Require stack:\n"
    "  - /usr/local/lib/node_modules/oxlint/dist/bindings.js\n"
    "      at file:///usr/local/lib/node_modules/oxlint/dist/bindings.js:402:15\n"
    "      ... 5 lines matching cause stack trace ...\n"
    "}\n"
    "\n"
    "Node.js v20.18.0\n"
)


def _lacks() -> set[str]:
    return set(filter(None, os.environ.get("FAKE_PROBE_LACKS", "").split(",")))


def _not_utf8(name: str) -> int | None:
    """Where the first byte stands that makes the file no UTF-8, or None for a file that is."""
    try:
        Path(name).read_text(encoding="utf-8")
    except UnicodeDecodeError as error:
        return error.start
    return None


def _lines(name: str) -> list[tuple[int, str]]:
    if _not_utf8(name) is not None:
        return []
    return list(enumerate(Path(name).read_text(encoding="utf-8").splitlines(), start=1))


def _marked(name: str, mark: str) -> list[int]:
    return [number for number, line in _lines(name) if mark in line]


def _after(arguments: list[str], option: str) -> list[str]:
    return [
        value for before, value in zip(arguments, arguments[1:], strict=False) if before == option
    ]


def _ruff_syntax(name: str, row: int) -> dict[str, object]:
    return {
        "cell": None,
        "code": "invalid-syntax",
        "end_location": {"column": 1, "row": row + 1},
        "filename": str(Path(name).resolve()),
        "fix": None,
        "location": {"column": 1, "row": row},
        "message": "unexpected EOF while parsing",
        "name": "invalid-syntax",
        "noqa_row": None,
        "severity": "error",
        "url": None,
    }


def _ruff_hit(name: str, row: int, rule: tuple[str, str, str]) -> dict[str, object]:
    code, title, message = rule
    return {
        "cell": None,
        "code": code,
        "end_location": {"column": 18, "row": row},
        "filename": str(Path(name).resolve()),
        "fix": None,
        "location": {"column": 16, "row": row},
        "message": message,
        "name": title,
        "noqa_row": row,
        "severity": "error",
        "url": f"https://docs.astral.sh/ruff/rules/{title}",
    }


def _ruff(arguments: list[str], names: list[str]) -> int:
    selected = set(",".join(_after(arguments, "--select")).split(","))
    unknown = sorted(selected & _lacks())
    if unknown:
        print("ruff failed", file=sys.stderr)
        cause = f"Unknown rule selector `{unknown[0]}` in `select` from the CLI"
        print(f"  Cause: {cause}", file=sys.stderr)
        return 2
    found: list[dict[str, object]] = []
    for name in names:
        if _not_utf8(name) is not None:
            print(
                f"warning: Failed to lint {name}: stream did not contain valid UTF-8",
                file=sys.stderr,
            )
        broken = _marked(name, "SYNTAX")
        found += [_ruff_syntax(name, row) for row in broken[:1]]
        found += [
            _ruff_hit(name, row, rule)
            for mark, rule in RUFF.items()
            if rule[0] in selected and not broken
            for row in _marked(name, mark)
        ]
    print(json.dumps(found, indent=2))
    return 0 if "--exit-zero" in arguments else int(bool(found))


def _span(line: int) -> list[dict[str, object]]:
    return [{"span": {"offset": 9, "length": 1, "line": line, "column": 3}}]


def _oxlint_syntax(name: str, line: int) -> dict[str, object]:
    return {
        "message": "Unexpected token",
        "severity": "error",
        "filename": name,
        "labels": _span(line),
    }


def _oxlint_unopened(name: str, index: int) -> dict[str, object]:
    return {
        "message": (
            f"Failed to open file {Path(name).resolve()} with error "
            f'"invalid utf-8 sequence of 1 bytes from index {index}"'
        ),
        "severity": "error",
        "labels": [],
    }


def _oxlint_hit(name: str, line: int, rule: tuple[str, str, str]) -> dict[str, object]:
    code, message, advice = rule
    plugin, _, short = code.partition("/")
    return {
        "message": message,
        "code": f"{plugin}({short})",
        "severity": "warning",
        "url": f"https://oxc.rs/docs/guide/usage/linter/rules/{code}.html",
        "help": advice,
        "filename": name,
        "labels": _span(line),
    }


def _oxlint(arguments: list[str], names: list[str]) -> int:
    config = (_after(arguments, "-c") or [""])[0]
    if not Path(config).is_file():
        print("Failed to parse oxlint configuration file.\n")
        print(
            f"  x Failed to parse config {config} with error Os {{ code: 2, kind: NotFound, "
            'message: "No such file or directory" }\n'
        )
        return 1
    selected = set(_after(arguments, "-W")) - _lacks()
    found: list[dict[str, object]] = []
    failed = False
    for name in names:
        index = _not_utf8(name)
        if index is not None:
            found.append(_oxlint_unopened(name, index))
        broken = _marked(name, "SYNTAX")
        failed = failed or bool(broken) or index is not None
        found += [_oxlint_syntax(name, line) for line in broken[:1]]
        found += [
            _oxlint_hit(name, line, rule)
            for mark, rule in OXLINT.items()
            if rule[0] in selected and not broken
            for line in _marked(name, mark)
        ]
    report = {
        "diagnostics": found,
        "number_of_files": len(names),
        "number_of_rules": len(selected),
        "threads_count": 10,
        "start_time": 0.004343083,
    }
    print(json.dumps(report))
    return int(failed)


def _record(arguments: list[str]) -> None:
    log = os.environ.get("FAKE_PROBE_LOG")
    if log:
        with open(log, "a", encoding="utf-8") as handle:
            handle.write(json.dumps({"cwd": str(Path.cwd()), "arguments": arguments}) + "\n")


def _line_with(names: list[str], mark: str) -> str | None:
    lines = [line for name in names for _, line in _lines(name) if mark in line]
    return lines[0] if lines else None


def _hang() -> None:
    pid_file = os.environ.get("FAKE_PROBE_PID")
    if pid_file:
        Path(pid_file).write_text(str(os.getpid()), encoding="utf-8")
    time.sleep(60)


def main(arguments: list[str]) -> int:
    _record(arguments)
    tool, rest = arguments[0], arguments[1:]
    names = rest[rest.index("--") + 1 :] if "--" in rest else []
    crash = _line_with(names, "CRASH")
    if crash is not None:
        print(NO_BINDING + crash, file=sys.stderr)
        return 1
    if _line_with(names, "WRONG_SHAPE") is not None:
        print(json.dumps({"version": 1, "results": "none"}))
        return 0
    if _line_with(names, "HANG") is not None:
        _hang()
    return _ruff(rest, names) if tool == "ruff" else _oxlint(rest, names)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
