import json
import shutil
from pathlib import Path

import pytest

from gauntlet.gate.testing import coverage_reports
from gauntlet.gate.testing.coverage_reports import Coverage
from tests.tools import SAMPLES

ROOT = Path("/work/shop")
CART = {1: 1, 2: 1, 3: 0, 4: 1, 7: 1, 8: 0, 9: 0, 10: 0}


def sample(name: str) -> Path:
    return SAMPLES / "coverage" / name


def write(tmp_path: Path, text: str, name: str = "report") -> Path:
    path = tmp_path / name
    path.write_text(text, encoding="utf-8")
    return path


def test_an_istanbul_report_gives_the_lines_on_which_a_statement_starts() -> None:
    found = coverage_reports.load(sample("coverage-final.json"), ROOT)

    assert found == Coverage(
        "Istanbul",
        {
            "src/discount.ts": {1: 1, 4: 3, 5: 0, 7: 3, 11: 0},
            "src/rates.ts": {1: 2},
            "src/types.ts": {},
        },
        lists_untested=False,
    )


def test_a_coverage_py_report_gives_the_executed_and_the_missing_lines() -> None:
    found = coverage_reports.load(sample("coverage.json"), ROOT)

    assert found == Coverage(
        "coverage.py",
        {"src/shop/__init__.py": {}, "src/shop/cart.py": CART, "src/shop/never.py": {1: 0, 2: 0}},
        lists_untested=True,
    )


def test_an_lcov_tracefile_gives_the_lines_of_its_da_records() -> None:
    found = coverage_reports.load(sample("lcov.info"), ROOT)

    assert found == Coverage(
        "LCOV",
        {"src/shop/__init__.py": {}, "src/shop/cart.py": CART, "src/shop/never.py": {1: 0, 2: 0}},
        lists_untested=True,
    )


def test_a_line_ran_as_often_as_the_statement_on_it_that_ran_most() -> None:
    def place(line: int) -> dict[str, object]:
        return {"start": {"line": line, "column": 0}, "end": {"line": line + 5, "column": 1}}

    entry = {
        "statementMap": {"0": place(3), "1": place(3), "2": place(3), "3": place(9)},
        "s": {"0": 0, "1": 4, "2": 2, "3": 0},
    }

    found = coverage_reports.load_istanbul({"src/a.ts": entry}, ROOT)

    assert found.files == {"src/a.ts": {3: 4, 9: 0}}


def test_an_lcov_line_given_twice_keeps_its_highest_count_and_a_checksum_is_passed_over(
    tmp_path: Path,
) -> None:
    text = (
        "TN:\nSF:src/a.ts\nDA:3,0\nDA:3,2,abc123\nDA:4,-1\nDA:x,1\nDA:5\n"
        "DA:6,3\nDA:6,0\nend_of_record\n"
    )

    found = coverage_reports.load(write(tmp_path, text), ROOT)

    assert found.files == {"src/a.ts": {3: 2, 4: 0, 6: 3}}


def test_two_records_of_one_file_are_one_file(tmp_path: Path) -> None:
    first = "SF:src/a.ts\nDA:1,0\nend_of_record\nSF:src/b.ts\nDA:1,1\nend_of_record\n"
    text = first + "SF:src/a.ts\nDA:2,1\n"

    found = coverage_reports.load(write(tmp_path, text), ROOT)

    assert found.files == {"src/a.ts": {1: 0, 2: 1}, "src/b.ts": {1: 1}}
    assert found.lists_untested is False


@pytest.mark.parametrize(
    ("statements", "lists_untested"),
    [({"0": 0, "1": 0}, True), ({"0": 0, "1": 1}, False), ({}, False)],
)
def test_an_istanbul_report_lists_untested_files_when_it_holds_one(
    statements: dict[str, int], lists_untested: bool
) -> None:
    lines = {key: {"start": {"line": int(key) + 1}} for key in statements}
    data = {
        "src/a.ts": {"statementMap": {"0": {"start": {"line": 1}}}, "s": {"0": 1}},
        "src/b.ts": {"statementMap": lines, "s": statements},
    }

    assert coverage_reports.load_istanbul(data, ROOT).lists_untested is lists_untested


def test_an_lcov_tracefile_lists_untested_files_when_it_holds_one(tmp_path: Path) -> None:
    tested = "SF:src/a.ts\nDA:1,1\nDA:2,0\nend_of_record\n"
    empty = "SF:src/empty.ts\nend_of_record\n"

    assert coverage_reports.load(write(tmp_path, tested + empty), ROOT).lists_untested is False
    assert coverage_reports.load(sample("lcov.info"), ROOT).lists_untested is True


def test_a_coverage_py_report_always_counts_as_listing_untested_files() -> None:
    data = {"meta": {"version": "7.18.0"}, "files": {"a.py": {"executed_lines": [1]}}}

    assert coverage_reports.load_coveragepy(data, ROOT).lists_untested is True


@pytest.mark.parametrize(
    ("written", "name"),
    [
        ("/work/shop/src/a.ts", "src/a.ts"),
        ("src/a.ts", "src/a.ts"),
        ("./src/a.ts", "src/a.ts"),
        ("src\\a.ts", "src/a.ts"),
        ("src/ui/../a.ts", "src/a.ts"),
        ("/elsewhere/src/a.ts", "/elsewhere/src/a.ts"),
        ("/work/shop-two/src/a.ts", "/work/shop-two/src/a.ts"),
    ],
)
def test_file_names_come_back_as_paths_from_the_root(written: str, name: str) -> None:
    istanbul = coverage_reports.load_istanbul({"key": {"path": written, "statementMap": {}}}, ROOT)
    keyed = coverage_reports.load_istanbul({written: {"statementMap": {}}}, ROOT)
    coverage_py = coverage_reports.load_coveragepy({"files": {written: {}}}, ROOT)
    lcov = coverage_reports.load_lcov(f"SF:{written}\nend_of_record\n", ROOT)

    assert [list(found.files) for found in (istanbul, keyed, coverage_py, lcov)] == [[name]] * 4


def test_a_link_in_front_of_the_root_does_not_hide_a_file(tmp_path: Path) -> None:
    real = tmp_path / "real"
    (real / "src").mkdir(parents=True)
    (real / "src" / "a.ts").write_text("", encoding="utf-8")
    link = tmp_path / "link"
    link.symlink_to(real)

    through_link = coverage_reports.load_lcov(f"SF:{link}/src/a.ts\nend_of_record\n", real)
    through_root = coverage_reports.load_lcov(f"SF:{real}/src/a.ts\nend_of_record\n", link)

    assert list(through_link.files) == ["src/a.ts"]
    assert list(through_root.files) == ["src/a.ts"]


def test_the_format_is_told_by_the_content_and_not_by_the_file_name(tmp_path: Path) -> None:
    for name, kind in (
        ("coverage-final.json", "Istanbul"),
        ("coverage.json", "coverage.py"),
        ("lcov.info", "LCOV"),
    ):
        copy = tmp_path / "report.txt"
        shutil.copyfile(sample(name), copy)

        assert coverage_reports.load(copy, ROOT).format == kind


def test_a_report_with_a_byte_order_mark_or_without_files_is_read(tmp_path: Path) -> None:
    marked = write(tmp_path, "\ufeff" + sample("coverage.json").read_text(encoding="utf-8"))
    empty = write(tmp_path, "  {}\n", "empty")

    assert coverage_reports.load(marked, ROOT).format == "coverage.py"
    assert coverage_reports.load(empty, ROOT) == Coverage("Istanbul", {}, False)


@pytest.mark.parametrize(
    ("text", "problem"),
    [
        ("", "neither JSON nor an LCOV tracefile"),
        ("Coverage report\n  SF: none\n", "neither JSON nor an LCOV tracefile"),
        ('{"total": {"lines": {"pct": 80}}}', "neither an Istanbul nor a coverage.py report"),
        ('{"meta": {}, "src/a.ts": {"s": {}}}', "neither an Istanbul nor a coverage.py report"),
        ("[1, 2]", "neither an Istanbul nor a coverage.py report"),
        ("{not json", "Expecting property name"),
    ],
)
def test_anything_else_is_no_coverage_report(tmp_path: Path, text: str, problem: str) -> None:
    with pytest.raises(ValueError, match=problem):
        coverage_reports.load(write(tmp_path, text), ROOT)


def test_a_missing_report_raises_the_error_of_the_file_system(tmp_path: Path) -> None:
    with pytest.raises(FileNotFoundError):
        coverage_reports.load(tmp_path / "none.json", ROOT)


def test_values_of_the_wrong_kind_are_read_as_nothing() -> None:
    entry = {"statementMap": {"0": {"start": {"line": "3"}}, "1": "x"}, "s": {"0": True}}
    odd = {"files": {"a.py": {"executed_lines": [1, "2", True], "missing_lines": None}}}

    assert coverage_reports.load_istanbul({"a.ts": entry}, ROOT).files == {"a.ts": {0: 0}}
    assert coverage_reports.load_coveragepy(json.loads(json.dumps(odd)), ROOT).files == {
        "a.py": {1: 1}
    }
