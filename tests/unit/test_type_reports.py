from pathlib import Path

import pytest

from gauntlet.gate.static import type_reports
from gauntlet.gate.static.type_reports import Diagnostic

ROOT = Path("/work/shop")

TSC = """\
src/cart.ts(3,5): error TS2322: Type 'string' is not assignable to type 'number'.
src/app/(shop)/[id]/page.tsx(12,21): error TS2345: Argument of type 'string' is not assignable \
to parameter of type 'number'.
src/tax.ts(7,3): error TS2554: Expected 2 arguments, but got 1 (see total(a, b)): fix it.
error TS6053: File 'src/missing.ts' not found.
"""
TSC_PRETTY = """\
\x1b[96msrc/cart.ts\x1b[0m:\x1b[93m3\x1b[0m:\x1b[93m5\x1b[0m - \x1b[91merror\x1b[0m\x1b[90m \
TS2322: \x1b[0mType 'string' is not assignable to type 'number'.

\x1b[7m3\x1b[0m   const total: number = "three";
\x1b[7m \x1b[0m \x1b[91m        ~~~~~\x1b[0m

src/tax.ts:7:3 - error TS2554: Expected 2 arguments, but got 1.


Found 2 errors in 2 files.

Errors  Files
     1  src/cart.ts\x1b[90m:3\x1b[0m
     1  src/tax.ts\x1b[90m:7\x1b[0m
"""
MYPY = """\
src/shop/cart.py:2: error: Incompatible return value type (got "str", expected "float")  \
[return-value]
src/shop/cart.py:5:12: error: Argument 1 to "total" has incompatible type "str"; expected \
"list[float]"  [arg-type]
src/shop/cart.py:5: note: See https://mypy.readthedocs.io/en/stable/common_issues.html
src/shop/tax.py:9: error: Name "rate" is not defined
Found 3 errors in 2 files (checked 4 source files)
"""
PYRIGHT = """\
/work/shop/src/shop/cart.py
  /work/shop/src/shop/cart.py:2:12 - error: Type "str" is not assignable to return type "float"
    "str" is not assignable to "float" (reportReturnType)
  /work/shop/src/shop/cart.py:7:5 - error: "rate" is not defined (reportUndefinedVariable)
  /work/shop/src/shop/cart.py:9:8 - warning: Import "yaml" could not be resolved from source \
(reportMissingModuleSource)
/work/shop/src/shop/tax.py
  /work/shop/src/shop/tax.py:4:1 - error: Expected expression
3 errors, 1 warning, 0 informations
"""


def test_tsc_errors_are_read_with_file_line_code_and_message() -> None:
    assert type_reports.diagnostics(TSC, ROOT) == [
        Diagnostic("src/cart.ts", 3, "TS2322", "Type 'string' is not assignable to type 'number'."),
        Diagnostic(
            "src/app/(shop)/[id]/page.tsx",
            12,
            "TS2345",
            "Argument of type 'string' is not assignable to parameter of type 'number'.",
        ),
        Diagnostic(
            "src/tax.ts", 7, "TS2554", "Expected 2 arguments, but got 1 (see total(a, b)): fix it."
        ),
    ]


def test_pretty_tsc_errors_are_read_without_their_colours() -> None:
    assert type_reports.diagnostics(TSC_PRETTY, ROOT) == [
        Diagnostic("src/cart.ts", 3, "TS2322", "Type 'string' is not assignable to type 'number'."),
        Diagnostic("src/tax.ts", 7, "TS2554", "Expected 2 arguments, but got 1."),
    ]


def test_mypy_errors_are_read_with_or_without_a_column_and_notes_are_left_out() -> None:
    assert type_reports.diagnostics(MYPY, ROOT) == [
        Diagnostic(
            "src/shop/cart.py",
            2,
            "return-value",
            'Incompatible return value type (got "str", expected "float")',
        ),
        Diagnostic(
            "src/shop/cart.py",
            5,
            "arg-type",
            'Argument 1 to "total" has incompatible type "str"; expected "list[float]"',
        ),
        Diagnostic("src/shop/tax.py", 9, "error", 'Name "rate" is not defined'),
    ]


def test_pyright_errors_get_paths_from_the_root_and_warnings_are_left_out() -> None:
    assert type_reports.diagnostics(PYRIGHT, ROOT) == [
        Diagnostic(
            "src/shop/cart.py", 2, "error", 'Type "str" is not assignable to return type "float"'
        ),
        Diagnostic("src/shop/cart.py", 7, "reportUndefinedVariable", '"rate" is not defined'),
        Diagnostic("src/shop/tax.py", 4, "error", "Expected expression"),
    ]


def test_a_windows_path_comes_back_with_forward_slashes() -> None:
    line = "src\\cart.ts(3,5): error TS2322: Type 'string' is not assignable to type 'number'.\r\n"

    assert [found.file for found in type_reports.diagnostics(line, ROOT)] == ["src/cart.ts"]


def test_windows_drive_paths_from_pyright_mypy_and_tsc_get_paths_from_the_root() -> None:
    win_root = Path("C:/work/shop")
    lines = (
        '  C:\\work\\shop\\src\\shop\\cart.py:7:5 - error: "rate" is not defined '
        "(reportUndefinedVariable)\r\n"
        'C:\\work\\shop\\src\\shop\\tax.py:9: error: Name "rate" is not defined  [name-defined]\r\n'
        "C:\\work\\shop\\src\\cart.ts:3:5 - error TS2322: Wrong type.\r\n"
    )

    assert type_reports.diagnostics(lines, win_root) == [
        Diagnostic("src/shop/cart.py", 7, "reportUndefinedVariable", '"rate" is not defined'),
        Diagnostic("src/shop/tax.py", 9, "name-defined", 'Name "rate" is not defined'),
        Diagnostic("src/cart.ts", 3, "TS2322", "Wrong type."),
    ]


def test_a_symlinked_dependency_error_in_a_throwaway_tree_maps_back_to_origin(
    tmp_path: Path,
) -> None:
    origin = tmp_path / "checkout"
    bad = origin / "node_modules" / "badlib" / "index.d.ts"
    bad.parent.mkdir(parents=True)
    bad.write_text("export type X = Missing;\n", encoding="utf-8")
    tree = tmp_path / "cache" / "tree"
    tree.mkdir(parents=True)
    line = f"{bad}(1,1): error TS2304: Cannot find name 'Missing'.\n"

    assert type_reports.diagnostics(line, tree, origin) == [
        Diagnostic("node_modules/badlib/index.d.ts", 1, "TS2304", "Cannot find name 'Missing'.")
    ]


def test_a_line_that_ends_in_white_space_keeps_its_code() -> None:
    lines = (
        'src/shop/cart.py:2: error: Name "rate" is not defined  [name-defined]\r\n'
        '  /work/shop/src/shop/tax.py:7:5 - error: "rate" is not defined '
        "(reportUndefinedVariable) \n"
    )

    assert type_reports.diagnostics(lines, ROOT) == [
        Diagnostic("src/shop/cart.py", 2, "name-defined", 'Name "rate" is not defined'),
        Diagnostic("src/shop/tax.py", 7, "reportUndefinedVariable", '"rate" is not defined'),
    ]


@pytest.mark.parametrize(
    "text",
    [
        "",
        "Success: no issues found in 4 source files\n",
        "0 errors, 0 warnings, 0 informations\n",
        "sh: tsc: command not found\n",
        "  src/cart.ts(3,5): error TS2322: an indented line is not what tsc prints\n",
        "src/cart.ts(3,5): warning TS2322: not an error\n",
        "src/cart.ts:3:5 - warning TS2322: not an error\n",
        "src/shop/cart.py:2: warning: not an error  [misc]\n",
        "  src/shop/cart.py:2:12 - error: pyright names files from the root of the disk\n",
    ],
)
def test_output_without_an_error_line_gives_nothing(text: str) -> None:
    assert type_reports.diagnostics(text, ROOT) == []


def test_a_fingerprint_is_the_file_and_the_code_of_each_error_sorted() -> None:
    found = type_reports.diagnostics(TSC + MYPY, ROOT)

    assert type_reports.fingerprint(found) == [
        "src/app/(shop)/[id]/page.tsx: TS2345",
        "src/cart.ts: TS2322",
        "src/shop/cart.py: arg-type",
        "src/shop/cart.py: return-value",
        "src/shop/tax.py: error",
        "src/tax.ts: TS2554",
    ]


def test_a_fingerprint_stays_when_the_line_or_the_message_of_an_error_changes() -> None:
    before = (
        "src/cart.ts(3,5): error TS2322: Type 'string' is not assignable to type 'number'.\n"
        "src/cart.ts(9,1): error TS2322: Type 'null' is not assignable to type 'number'.\n"
    )
    moved_and_reworded = (
        "src/cart.ts(40,2): error TS2322: Type 'boolean' is not assignable to type 'Price'.\n"
        "src/cart.ts(4,5): error TS2322: Type 'string' is not assignable to type 'number'.\n"
    )
    other_code = before.replace("TS2322: Type 'null'", "TS2345: Type 'null'")
    other_file = before.replace("src/cart.ts(9", "src/tax.ts(9")

    def fingerprint(text: str) -> list[str]:
        return type_reports.fingerprint(type_reports.diagnostics(text, ROOT))

    assert fingerprint(before) == ["src/cart.ts: TS2322", "src/cart.ts: TS2322"]
    assert fingerprint(moved_and_reworded) == fingerprint(before)
    assert fingerprint(other_code) == ["src/cart.ts: TS2322", "src/cart.ts: TS2345"]
    assert fingerprint(other_file) == ["src/cart.ts: TS2322", "src/tax.ts: TS2322"]
