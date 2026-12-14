"""A stand-in for a type checker: `fake_type_checker.py`, without arguments.

It reads every `.ts`, `.tsx` and `.py` file below the current folder, itself left out, and
prints one error for each line that holds a marker:

    TYPE-ERROR <code> <message>

An error in a `.py` file is printed as mypy prints it, with the summary line mypy ends with,
and an error in any other file as tsc prints it. Like the real ones it exits with 0 when it
found nothing, with 1 after a mypy error and with 2 after a tsc error.
"""

import os
import re
import sys
from pathlib import Path

MARKER = re.compile(r"TYPE-ERROR (\S+) (.*)")
SKIPPED = ("node_modules",)


def _files() -> list[Path]:
    found: list[Path] = []
    for folder, folders, names in os.walk("."):
        folders[:] = [name for name in folders if not name.startswith(".") and name not in SKIPPED]
        found += [Path(folder) / name for name in names if name.endswith((".ts", ".tsx", ".py"))]
    own = Path(__file__).resolve()
    return sorted(path for path in found if path.resolve() != own)


def _errors(path: Path) -> list[str]:
    lines = path.read_text(encoding="utf-8").splitlines()
    marked = [
        (number, found) for number, line in enumerate(lines, 1) if (found := MARKER.search(line))
    ]
    name = path.as_posix()
    if path.suffix == ".py":
        return [f"{name}:{number}: error: {found[2]}  [{found[1]}]" for number, found in marked]
    return [f"{name}({number},1): error {found[1]}: {found[2]}" for number, found in marked]


def _mypy_summary(files: list[Path], errors: dict[Path, list[str]]) -> str:
    checked = sum(path.suffix == ".py" for path in files)
    broken = [path for path, found in errors.items() if found and path.suffix == ".py"]
    if not broken:
        return f"Success: no issues found in {checked} source files"
    count = sum(len(errors[path]) for path in broken)
    return f"Found {count} errors in {len(broken)} files (checked {checked} source files)"


def main() -> int:
    files = _files()
    errors = {path: _errors(path) for path in files}
    for found in errors.values():
        print("\n".join(found), end="\n" if found else "")
    if any(path.suffix == ".py" for path in files):
        print(_mypy_summary(files, errors))
    codes = [1 if path.suffix == ".py" else 2 for path, found in errors.items() if found]
    return max(codes, default=0)


if __name__ == "__main__":
    sys.exit(main())
