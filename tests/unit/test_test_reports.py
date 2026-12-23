import json
from pathlib import Path

import pytest

from gauntlet.gate.testing.suite_reports import (
    Case,
    LoadError,
    Report,
    failed_files,
    jest_json,
    pytest_junit,
    read,
)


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


JUNIT = Path(__file__).parents[1] / "samples" / "junit"


def shop(tmp_path: Path, *files: str) -> Path:
    """A project folder that holds these files, empty."""
    root = tmp_path / "shop"
    for name in files:
        (root / name).parent.mkdir(parents=True, exist_ok=True)
        (root / name).write_text("", encoding="utf-8")
    return root


def test_a_pytest_report_gives_counts_files_and_every_test(tmp_path: Path) -> None:
    root = shop(tmp_path, "tests/test_cart.py", "tests/test_total.py")

    found = pytest_junit(JUNIT / "pytest.xml", root)

    assert (found.total, found.passed, found.failed, found.skipped) == (7, 4, 2, 1)
    assert found.files == ("tests/test_cart.py", "tests/test_total.py")
    assert found.load_errors == ()
    assert [(test.file, test.full_name, test.status) for test in found.tests] == [
        ("tests/test_cart.py", "tests.test_cart.TestCart::test_adds", "passed"),
        ("tests/test_cart.py", "tests.test_cart.TestCart::test_fails", "failed"),
        ("tests/test_cart.py", "tests.test_cart::test_plain", "passed"),
        ("tests/test_cart.py", "tests.test_cart::test_skipped", "skipped"),
        ("tests/test_cart.py", "tests.test_cart::test_many[1]", "passed"),
        ("tests/test_cart.py", "tests.test_cart::test_many[2]", "failed"),
        ("tests/test_total.py", "tests.test_total::test_total", "passed"),
    ]
    failed = found.tests[1]
    assert (failed.title, failed.message) == ("test_fails", "assert (1 + 1) == 3")
    assert failed.text.startswith("assert (1 + 1) == 3\nself = <test_cart.TestCart object")
    assert failed.text.endswith("tests/test_cart.py:9: AssertionError")
    assert found.tests[0] == Case(
        "tests/test_cart.py", "test_adds", "tests.test_cart.TestCart::test_adds", "passed"
    )
    assert failed_files(found) == ["tests/test_cart.py"]


def test_a_test_file_pytest_could_not_collect_is_a_load_error(tmp_path: Path) -> None:
    root = shop(tmp_path, "tests/test_broken.py")

    found = pytest_junit(JUNIT / "collection-error.xml", root)

    assert found == Report(
        total=0,
        passed=0,
        failed=1,
        skipped=0,
        files=("tests/test_broken.py",),
        tests=(),
        load_errors=(LoadError("tests/test_broken.py", "collection failure"),),
    )
    assert failed_files(found) == ["tests/test_broken.py"]


def junit(tmp_path: Path, cases: str, top: str = "testsuite") -> Path:
    path = tmp_path / "report.xml"
    path.write_text(f'<?xml version="1.0"?>\n<{top}>{cases}</{top}>', encoding="utf-8")
    return path


def test_the_file_of_a_test_is_the_longest_start_of_its_class_name_that_is_a_file(
    tmp_path: Path,
) -> None:
    root = shop(tmp_path, "tests/test_cart.py", "tests/unit/test_tax.py", "tests/unit.py")
    cases = (
        '<testcase classname="tests.test_cart.TestCart.TestInner" name="a"/>'
        '<testcase classname="tests.unit.test_tax" name="b"/>'
        '<testcase classname="tests.unit.test_gone.TestGone" name="c"/>'
        '<testcase classname="lib.test_missing" name="d"/>'
        '<testcase name="e"/>'
        f'<testcase classname="ignored" file="{root}/spec/test_named.py" name="f"/>'
        '<testcase classname="ignored" file="spec/test_other.py" name="g"/>'
        "<testcase/>"
    )

    found = pytest_junit(junit(tmp_path, cases), root)

    assert [test.file for test in found.tests] == [
        "tests/test_cart.py",
        "tests/unit/test_tax.py",
        "tests/unit.py",
        "lib/test_missing.py",
        "e.py",
        "spec/test_named.py",
        "spec/test_other.py",
        "",
    ]
    assert found.tests[4].full_name == "e"
    assert "" not in found.files
    assert len(found.files) == 7


def test_an_error_inside_a_test_fails_it_and_a_report_may_be_one_suite_or_many(
    tmp_path: Path,
) -> None:
    cases = (
        '<testcase classname="tests.test_cart" name="test_setup">'
        '<error message="failed on setup with &quot;RuntimeError&quot;">trace</error>'
        "</testcase>"
        '<testcase classname="tests.test_cart" name="test_plain"><failure>only text\nmore'
        "</failure></testcase>"
    )
    nested = f"<testsuite>{cases}</testsuite><testsuite></testsuite>"

    one = pytest_junit(junit(tmp_path, cases), tmp_path)
    many = pytest_junit(junit(tmp_path, nested, "testsuites"), tmp_path)

    assert one == many
    assert one.load_errors == ()
    assert (one.total, one.failed, one.passed) == (2, 2, 0)
    assert [(test.status, test.message, test.text) for test in one.tests] == [
        (
            "failed",
            'failed on setup with "RuntimeError"',
            'failed on setup with "RuntimeError"\ntrace',
        ),
        ("failed", "only text", "only text\nmore"),
    ]


@pytest.mark.parametrize(
    ("text", "problem"),
    [
        ("<testsuite><testcase", "does not hold XML"),
        ("", "does not hold XML"),
        ("<html><body>502</body></html>", "does not hold a JUnit report"),
    ],
)
def test_xml_that_is_no_junit_report_is_refused(tmp_path: Path, text: str, problem: str) -> None:
    path = tmp_path / "report.xml"
    path.write_text(text, encoding="utf-8")

    with pytest.raises(ValueError, match=problem):
        pytest_junit(path, tmp_path)


def test_read_tells_the_two_report_shapes_apart_by_their_content(tmp_path: Path) -> None:
    root = shop(tmp_path, "tests/test_cart.py")
    as_json = tmp_path / "report.xml"
    as_json.write_text(
        json.dumps(
            {
                "testResults": [
                    {
                        "name": str(root / "src" / "cart.test.ts"),
                        "status": "failed",
                        "assertionResults": [{"title": "adds", "status": "failed"}],
                    },
                    {"name": "src/tax.test.ts", "status": "failed", "message": "no module"},
                    {
                        "name": "src/ok.test.ts",
                        "status": "passed",
                        "assertionResults": [{"title": "fine", "status": "passed"}],
                    },
                ]
            }
        ),
        encoding="utf-8",
    )
    as_xml = tmp_path / "report.json"
    as_xml.write_text((JUNIT / "pytest.xml").read_text(encoding="utf-8"), encoding="utf-8")

    assert failed_files(read(as_json, root)) == ["src/cart.test.ts", "src/tax.test.ts"]
    assert failed_files(read(as_xml, root)) == ["tests/test_cart.py"]


def test_read_refuses_what_is_neither_shape_and_a_missing_file(tmp_path: Path) -> None:
    garbage = tmp_path / "report"
    garbage.write_text("ran 3 tests\n", encoding="utf-8")

    with pytest.raises(ValueError):
        read(garbage, tmp_path)
    with pytest.raises(FileNotFoundError):
        read(tmp_path / "none", tmp_path)


def test_a_report_without_a_failure_names_no_failed_file(tmp_path: Path) -> None:
    passing = (
        '<testcase classname="tests.test_cart" name="a"/><testcase name="b"><skipped/></testcase>'
    )

    assert failed_files(pytest_junit(junit(tmp_path, passing), tmp_path)) == []
