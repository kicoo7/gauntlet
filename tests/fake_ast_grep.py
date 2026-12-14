"""A stand-in for the ast-grep binary, for the two ways `rule verify` calls it.

    test --skip-snapshot-tests --test-dir <folder> --filter <regex>
        runs the test files in <folder> whose rule id matches <regex>. A test file that holds
        MISMATCH fails, and so does a run that finds no test file.
    scan --rule <rule file> --json
        prints one match per line that holds `fetch(` in the .ts files below the current
        folder, in the JSON shape of ast-grep, the last file first. A rule file that holds
        BROKEN stops it with an error and no JSON.

When FAKE_AST_GREP_LOG names a file, each run adds one JSON line there with its arguments and
the folder it ran in.
"""

import json
import os
import re
import sys
from pathlib import Path

SKIPPED = {".git", "node_modules"}


def _record(arguments: list[str]) -> None:
    log = os.environ.get("FAKE_AST_GREP_LOG")
    if log:
        with open(log, "a", encoding="utf-8") as handle:
            handle.write(json.dumps({"cwd": str(Path.cwd()), "arguments": arguments}) + "\n")


def _option(arguments: list[str], name: str) -> str:
    return arguments[arguments.index(name) + 1]


def _test(arguments: list[str]) -> int:
    wanted = re.compile(_option(arguments, "--filter"))
    files = sorted(Path(_option(arguments, "--test-dir")).glob("*-test.yml"))
    mine = [file for file in files if wanted.search(file.name.removesuffix("-test.yml"))]
    print(f"Running {len(mine)} tests")
    if not mine:
        print("Error: No test cases were run.", file=sys.stderr)
        return 4
    if any("MISMATCH" in file.read_text(encoding="utf-8") for file in mine):
        print("[Missing] Expect rule to report issues, but none found in:\n\n  MISMATCH\n")
        print("Error: test failed. 0 passed; 1 failed;", file=sys.stderr)
        return 4
    print("test result: ok. 1 passed; 0 failed;")
    return 0


def _matches(rule_id: str) -> list[dict[str, object]]:
    found: list[dict[str, object]] = []
    for path in sorted(Path.cwd().rglob("*.ts"), reverse=True):
        name = path.relative_to(Path.cwd())
        if SKIPPED & set(name.parts):
            continue
        for number, line in enumerate(path.read_text(encoding="utf-8").splitlines()):
            if "fetch(" in line:
                found.append(
                    {
                        "text": line.strip(),
                        "range": {"start": {"line": number, "column": 0}},
                        "file": name.as_posix(),
                        "ruleId": rule_id,
                        "severity": "error",
                        "message": "Raw fetch is banned.",
                    }
                )
    return found


def _scan(arguments: list[str]) -> int:
    rule = Path(_option(arguments, "--rule")).read_text(encoding="utf-8")
    if "BROKEN" in rule:
        print("Error: Cannot parse rule", file=sys.stderr)
        return 8
    rule_id = rule.splitlines()[0].removeprefix("id:").strip()
    print(json.dumps(_matches(rule_id), indent=2))
    return 0


def main(arguments: list[str]) -> int:
    _record(arguments)
    if arguments == ["--version"]:
        print("ast-grep 0.0.0")
        return 0
    return _test(arguments) if arguments[0] == "test" else _scan(arguments)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
