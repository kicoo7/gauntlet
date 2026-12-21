"""Scenarios S941-S9413 (#94): Metric 11 reads the ruff config as TOML and matches selectors on
the whole alphabetic prefix of a code, as ruff does."""

from pathlib import Path

import pytest

from gauntlet.core.config import Config
from gauntlet.memory import lint_candidates
from gauntlet.memory.episodes import Episode, Handoff

NOT_TOML = "{} is not valid TOML; ruff candidates left out"
UNREADABLE = "ruff.toml could not be read; ruff candidates left out"


def _fail(text: str, story: str = "a#p1", outcome: str = "fail") -> Episode:
    branch, part = story.split("#p")
    return Episode(0.0, branch, int(part), "coder", None, text, outcome, "", "abc")


def _rejected(summary: str, story: str = "a#p1", role: str = "code-reviewer") -> Handoff:
    branch, part = story.split("#p")
    return Handoff(0.0, branch, int(part), role, "changes", "s-1", summary, "abc", None, None)


def _twice(*texts: str) -> list[Episode | Handoff]:
    return [_fail(text, story) for text in texts for story in ("a#p1", "b#p1")]


def _write(root: Path, name: str, text: str) -> None:
    (root / name).write_text(text, encoding="utf-8")


def _rank(
    root: Path, history: list[Episode | Handoff]
) -> tuple[tuple[lint_candidates.Candidate, ...], tuple[str, ...]]:
    return lint_candidates.rank(root, Config(), history)


def _offered(root: Path, *codes: str) -> set[str]:
    """The rule ids of the `ruff` candidates when each code is tagged twice, in two stories."""
    found, _ = _rank(root, _twice(*(f"ratchet: ruff:{code}" for code in codes)))
    return {c.rule_id for c in found if c.tool == "ruff"}


def test_s941_a_single_letter_selector_does_not_hide_a_code_of_a_longer_prefix(
    tmp_path: Path,
) -> None:
    _write(
        tmp_path, "ruff.toml", '[lint]\nselect = ["E", "F", "I", "B", "S", "D", "T", "C", "N"]\n'
    )
    codes = ("ERA001", "FURB101", "BLE001", "ISC001", "INP001", "EM101", "FBT001")

    assert _offered(tmp_path, *codes) == set(codes)


def test_s942_a_longer_selector_does_not_hide_a_code_of_another_prefix(tmp_path: Path) -> None:
    _write(tmp_path, "ruff.toml", '[lint]\nselect = ["PT", "RUF1"]\n')

    assert _offered(tmp_path, "PTH123", "RUF200") == {"PTH123", "RUF200"}


@pytest.mark.parametrize(
    ("line", "code"),
    [
        ('select = ["E"]', "E722"),
        ('select = ["E7"]', "E722"),
        ('select = ["E722"]', "E722"),
        ('select = ["PL"]', "PLC0415"),
        ('select = ["PLC04"]', "PLC0415"),
        ('select = ["C"]', "C901"),
        ('select = ["C90"]', "C901"),
        ('ignore = ["T20"]', "T201"),
        ("select = ['ALL']", "BLE001"),
        ('extend-select = ["BLE"]', "BLE001"),
        ('extend-ignore = ["BLE001"]', "BLE001"),
    ],
)
def test_s943_a_selector_still_hides_the_codes_ruff_selects_with_it(
    tmp_path: Path, line: str, code: str
) -> None:
    _write(tmp_path, "ruff.toml", f"[lint]\n{line}\n")

    assert _offered(tmp_path, code) == set()


def test_s944_a_lower_case_selector_hides_nothing(tmp_path: Path) -> None:
    _write(tmp_path, "ruff.toml", '[lint]\nselect = ["e"]\n')

    assert _offered(tmp_path, "E722") == {"E722"}


def test_s945_fixable_and_unfixable_are_not_selectors(tmp_path: Path) -> None:
    _write(
        tmp_path,
        "ruff.toml",
        '[lint]\nselect = ["E", "F"]\nfixable = ["ALL"]\nunfixable = ["B006"]\n',
    )
    summary = "ratchet: ruff:S602; ratchet: ruff:B006."
    history: list[Episode | Handoff] = [_rejected(summary, "a#p1"), _rejected(summary, "b#p1")]

    found, _ = _rank(tmp_path, history)

    assert sorted((c.rule_id, c.score) for c in found) == [("B006", 6), ("S602", 6)]


def test_s946_comments_per_file_ignores_and_other_tables_of_ruff_toml_are_not_selectors(
    tmp_path: Path,
) -> None:
    _write(
        tmp_path,
        "ruff.toml",
        '# select = ["S602"]\n'
        "[lint]\n"
        'select = ["F"]  # "S"\n'
        'task-tags = ["S602"]\n\n'
        "[lint.per-file-ignores]\n"
        '"tests/*" = ["S602"]\n\n'
        "[lint.extend-per-file-ignores]\n"
        '"docs/*" = ["S"]\n\n'
        "[lint.isort]\n"
        'select = ["S602"]\n\n'
        "[format]\n"
        'ignore = ["S602"]\n',
    )

    assert _offered(tmp_path, "S602") == {"S602"}


def test_s947_only_tool_ruff_and_tool_ruff_lint_of_pyproject_toml_are_read(
    tmp_path: Path,
) -> None:
    _write(
        tmp_path,
        "pyproject.toml",
        'select = ["S602"]\n\n'
        "[project]\n"
        'keywords = ["S602", "ALL"]\n\n'
        "[lint]\n"
        'select = ["S"]\n\n'
        "[tool.other]\n"
        'select = ["S"]\n\n'
        "[tool.other.lint]\n"
        'ignore = ["S602"]\n\n'
        "[tool.ruff.lint.per-file-ignores]\n"
        '"tests/*" = ["S602"]\n',
    )

    assert _offered(tmp_path, "S602") == {"S602"}


def test_s948_a_tool_ruff_table_in_ruff_toml_is_not_read(tmp_path: Path) -> None:
    _write(
        tmp_path,
        "ruff.toml",
        '[tool.ruff]\nselect = ["S"]\n\n[tool.ruff.lint]\nselect = ["S"]\n',
    )

    assert _offered(tmp_path, "S602") == {"S602"}


@pytest.mark.parametrize(
    ("name", "text"),
    [
        ("ruff.toml", 'select = ["S"]\n'),
        ("ruff.toml", '[lint]\nextend-select = ["S6"]\n'),
        (".ruff.toml", 'ignore = ["S602"]\n'),
        (".ruff.toml", '[lint]\nextend-ignore = ["S602"]\n'),
        ("pyproject.toml", '[tool.ruff]\nextend-select = ["S"]\n'),
        ("pyproject.toml", '[tool.ruff.lint]\nignore = ["S602"]\n'),
    ],
)
def test_s949_each_of_the_four_keys_hides_a_code_in_each_table_that_is_read(
    tmp_path: Path, name: str, text: str
) -> None:
    _write(tmp_path, name, text)

    assert _offered(tmp_path, "S602", "E722") == {"E722"}


@pytest.mark.parametrize(
    ("name", "text"),
    [
        ("ruff.toml", 'select = "S"\n'),
        ("ruff.toml", 'lint = "S602"\n'),
        ("ruff.toml", 'lint = ["S602"]\n'),
        ("ruff.toml", '[lint]\nselect = [602, ["S602"], { code = "S602" }]\n'),
        ("ruff.toml", '[lint.select]\ncode = "S602"\n'),
        ("pyproject.toml", 'tool = "S602"\n'),
        ("pyproject.toml", '[tool]\nruff = ["S602"]\n'),
        ("pyproject.toml", '[tool.ruff]\nlint = "S602"\n'),
    ],
)
def test_s9410_a_value_of_the_wrong_shape_is_skipped_without_an_error_or_a_note(
    tmp_path: Path, name: str, text: str
) -> None:
    _write(tmp_path, name, text)

    found, notes = _rank(tmp_path, _twice("ratchet: ruff:S602"))

    assert [c.rule_id for c in found] == ["S602"]
    assert notes == ()


def test_s9411_the_string_entries_of_a_mixed_list_still_count(tmp_path: Path) -> None:
    _write(tmp_path, "ruff.toml", '[lint]\nselect = [602, "E"]\n')

    assert _offered(tmp_path, "S602", "E722") == {"S602"}


@pytest.mark.parametrize("name", ["ruff.toml", ".ruff.toml", "pyproject.toml"])
def test_s9412_invalid_toml_leaves_out_ruff_only_with_a_note(tmp_path: Path, name: str) -> None:
    _write(tmp_path, name, '[lint\nselect = ["E"]\n')

    found, notes = _rank(tmp_path, _twice("ruff E722", "console.log", "time.sleep"))

    assert [c.rule_id for c in found] == ["eslint/no-console", "gauntlet-no-sleep-in-tests"]
    assert notes == (NOT_TOML.format(name),)


def test_s9413_a_ruff_toml_that_cannot_be_read_keeps_its_note(tmp_path: Path) -> None:
    (tmp_path / "ruff.toml").mkdir()

    found, notes = _rank(tmp_path, _twice("ruff E722", "console.log", "time.sleep"))

    assert [c.rule_id for c in found] == ["eslint/no-console", "gauntlet-no-sleep-in-tests"]
    assert notes == (UNREADABLE,)
