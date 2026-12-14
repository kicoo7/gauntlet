import json
from pathlib import Path

import pytest

from gauntlet.test_reports import Case, LoadError, Report, jest_json


def write(folder: Path, report: object) -> Path:
    path = folder / "report.json"
    path.write_text(json.dumps(report), encoding="utf-8")
    return path


def test_a_jest_report_gives_counts_files_and_every_test(tmp_path: Path) -> None:
    root = tmp_path / "shop"
    report: dict[str, object] = {
        "numTotalTests": 4,
        "numPassedTests": 1,
        "numFailedTests": 1,
        "numPendingTests": 1,
        "numTodoTests": 1,
        "testResults": [
            {
                "name": str(root / "src" / "cart.test.ts"),
                "status": "failed",
                "message": "",
                "assertionResults": [
                    {
                        "ancestorTitles": ["cart"],
                        "title": "S1 adds the prices",
                        "fullName": "cart S1 adds the prices",
                        "status": "passed",
                        "failureMessages": [],
                    },
                    {
                        "ancestorTitles": ["cart"],
                        "title": "S2 applies the discount",
                        "fullName": "cart S2 applies the discount",
                        "status": "failed",
                        "failureMessages": [
                            "\n\x1b[31mError: expected 90\x1b[39m\n    at cart.test.ts:9",
                            "Error: second",
                            7,
                        ],
                    },
                    {"ancestorTitles": ["cart"], "title": "later", "status": "pending"},
                    {"ancestorTitles": ["cart", "tax"], "title": "one day", "status": "todo"},
                ],
            }
        ],
    }

    assert jest_json(write(tmp_path, report), root) == Report(
        total=4,
        passed=1,
        failed=1,
        skipped=2,
        files=("src/cart.test.ts",),
        tests=(
            Case("src/cart.test.ts", "S1 adds the prices", "cart S1 adds the prices", "passed"),
            Case(
                "src/cart.test.ts",
                "S2 applies the discount",
                "cart S2 applies the discount",
                "failed",
                "Error: expected 90",
                "\nError: expected 90\n    at cart.test.ts:9\nError: second",
            ),
            Case("src/cart.test.ts", "later", "cart later", "skipped"),
            Case("src/cart.test.ts", "one day", "cart tax one day", "skipped"),
        ),
        load_errors=(),
    )


def test_a_file_that_failed_to_load_is_a_load_error_and_counts_as_failed(tmp_path: Path) -> None:
    report: dict[str, object] = {
        "numTotalTests": 0,
        "numFailedTests": 0,
        "testResults": [
            {
                "name": str(tmp_path / "src" / "new.test.ts"),
                "status": "failed",
                "message": (
                    "  \x1b[1m● Test suite failed to run\x1b[22m\n\n  Cannot find module './new'\n"
                ),
                "assertionResults": [],
            },
            {
                "testFilePath": str(tmp_path / "src" / "old.test.ts"),
                "status": "failed",
                "failureMessage": "SyntaxError: Unexpected token",
            },
        ],
    }

    found = jest_json(write(tmp_path, report), tmp_path)

    assert found.load_errors == (
        LoadError("src/new.test.ts", "Cannot find module './new'"),
        LoadError("src/old.test.ts", "SyntaxError: Unexpected token"),
    )
    assert found.failed == 2
    assert found.tests == ()
    assert found.files == ("src/new.test.ts", "src/old.test.ts")


def test_a_failed_file_with_tests_is_not_a_load_error(tmp_path: Path) -> None:
    report: dict[str, object] = {
        "testResults": [
            {
                "name": "./src/cart.test.ts",
                "status": "failed",
                "message": "1 failed",
                "testResults": [{"title": "adds", "status": "failed", "failureMessages": []}],
            }
        ]
    }

    found = jest_json(write(tmp_path, report), tmp_path)

    assert found.load_errors == ()
    assert found.tests == (Case("src/cart.test.ts", "adds", "adds", "failed"),)


@pytest.mark.parametrize(
    ("name", "expected"),
    [
        ("src\\cart.test.ts", "src/cart.test.ts"),
        ("./src/cart.test.ts", "src/cart.test.ts"),
        ("src/cart.test.ts", "src/cart.test.ts"),
        ("", ""),
    ],
)
def test_a_file_name_is_given_relative_with_forward_slashes(
    tmp_path: Path, name: str, expected: str
) -> None:
    report: dict[str, object] = {
        "testResults": [{"name": name, "status": "passed", "assertionResults": []}]
    }

    assert jest_json(write(tmp_path, report), tmp_path).files == (expected,)


def test_entries_of_the_wrong_type_are_skipped(tmp_path: Path) -> None:
    report: dict[str, object] = {
        "numTotalTests": "3",
        "numPassedTests": True,
        "testResults": [
            "junk",
            {"name": 5, "status": "passed", "assertionResults": [None, {"status": 1}]},
            {"name": "a.test.ts", "assertionResults": "none", "testResults": {"title": "x"}},
        ],
    }

    assert jest_json(write(tmp_path, report), tmp_path) == Report(
        total=0,
        passed=0,
        failed=0,
        skipped=0,
        files=("", "a.test.ts"),
        tests=(Case("", "", "", "skipped"),),
        load_errors=(),
    )


def test_a_report_without_tests_is_empty(tmp_path: Path) -> None:
    assert jest_json(write(tmp_path, {}), tmp_path) == Report(0, 0, 0, 0, (), (), ())


@pytest.mark.parametrize("text", ["", "{", "[]", '"report"', "null"])
def test_a_file_that_is_not_a_json_object_is_refused(tmp_path: Path, text: str) -> None:
    path = tmp_path / "report.json"
    path.write_text(text, encoding="utf-8")

    with pytest.raises(ValueError):
        jest_json(path, tmp_path)


def test_a_file_that_is_not_text_is_refused(tmp_path: Path) -> None:
    path = tmp_path / "report.json"
    path.write_bytes(b"\xff\xfe\x00")

    with pytest.raises(ValueError):
        jest_json(path, tmp_path)


def test_a_missing_file_raises_an_os_error(tmp_path: Path) -> None:
    with pytest.raises(FileNotFoundError):
        jest_json(tmp_path / "report.json", tmp_path)
