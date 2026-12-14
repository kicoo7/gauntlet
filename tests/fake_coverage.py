"""A stand-in for the coverage part of a test runner:
`fake_coverage.py <format> <report> <spec>`.

It writes a coverage report in the shape of <format> to the file <report>:

    istanbul      the `coverage-final.json` of nyc, c8, Jest and Vitest
    coveragepy    the JSON report of coverage.py
    lcov          an LCOV tracefile

What the report says comes from the JSON file <spec>: {file: {line: hits}} for every line that
can run. In the Istanbul shape, `hits` may be a list, for a line on which several statements
start. A missing <spec> writes no report, as a coverage run that broke off.
"""

import json
import sys
from pathlib import Path

type Spec = dict[str, dict[str, int | list[int]]]


def _hits(value: int | list[int]) -> list[int]:
    return value if isinstance(value, list) else [value]


def _istanbul_file(name: str, lines: dict[str, int | list[int]]) -> dict[str, object]:
    statements = [(int(line), hits) for line, value in lines.items() for hits in _hits(value)]
    places = {
        str(number): {"start": {"line": line, "column": 0}, "end": {"line": line, "column": 20}}
        for number, (line, _) in enumerate(statements)
    }
    counts = {str(number): hits for number, (_, hits) in enumerate(statements)}
    return {
        "path": str(Path(name).resolve()),
        "statementMap": places,
        "fnMap": {},
        "branchMap": {},
        "s": counts,
        "f": {},
        "b": {},
    }


def _istanbul(spec: Spec) -> str:
    return json.dumps(
        {str(Path(name).resolve()): _istanbul_file(name, lines) for name, lines in spec.items()}
    )


def _coveragepy_file(lines: dict[str, int | list[int]]) -> dict[str, object]:
    executed = sorted(int(line) for line, value in lines.items() if max(_hits(value)) > 0)
    missing = sorted(int(line) for line, value in lines.items() if max(_hits(value)) == 0)
    total = len(executed) + len(missing)
    return {
        "executed_lines": executed,
        "summary": {
            "covered_lines": len(executed),
            "num_statements": total,
            "percent_covered": 100.0 * len(executed) / total if total else 100.0,
            "missing_lines": len(missing),
            "excluded_lines": 0,
        },
        "missing_lines": missing,
        "excluded_lines": [],
    }


def _coveragepy(spec: Spec) -> str:
    meta = {
        "format": 3,
        "version": "7.18.0",
        "timestamp": "2026-01-01T00:00:00.000000",
        "branch_coverage": False,
        "show_contexts": False,
    }
    files = {name: _coveragepy_file(lines) for name, lines in spec.items()}
    return json.dumps({"meta": meta, "files": files, "totals": {}})


def _lcov(spec: Spec) -> str:
    records: list[str] = []
    for name, lines in spec.items():
        counts = [(int(line), max(_hits(value))) for line, value in lines.items()]
        records += ["TN:", f"SF:{name}"]
        records += [f"DA:{line},{hits}" for line, hits in sorted(counts)]
        records += [f"LF:{len(counts)}", f"LH:{sum(hits > 0 for _, hits in counts)}"]
        records.append("end_of_record")
    return "\n".join(records) + "\n"


SHAPES = {"istanbul": _istanbul, "coveragepy": _coveragepy, "lcov": _lcov}


def main(arguments: list[str]) -> int:
    shape, report, spec = arguments
    if not Path(spec).is_file():
        print(f"coverage run broke off: no {spec}", file=sys.stderr)
        return 1
    text = SHAPES[shape](json.loads(Path(spec).read_text(encoding="utf-8")))
    Path(report).parent.mkdir(parents=True, exist_ok=True)
    Path(report).write_text(text, encoding="utf-8")
    print(f"coverage written to {report}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
