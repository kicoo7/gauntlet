from pathlib import Path

import pytest

from gauntlet.core import workers


def test_addopts_with_an_unclosed_quote_gives_no_words(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / "tox.ini").write_text("[pytest]\naddopts = -n 4 'open\n", encoding="utf-8")
    monkeypatch.setenv("PYTEST_ADDOPTS", '-n auto "open')

    assert workers.capped("pytest {tests}", tmp_path, 4) == ("pytest {tests}", {})
    assert workers.read("pytest {tests}", tmp_path).own == "1"


def test_addopts_of_pytests_native_toml_table_turns_xdist_on(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("PYTEST_ADDOPTS", raising=False)
    toml = '[tool.pytest]\naddopts = ["--numprocesses", "logical"]\n'
    (tmp_path / "pyproject.toml").write_text(toml, encoding="utf-8")

    assert workers.read("pytest {tests}", tmp_path).own is None
    assert workers.capped("pytest {tests}", tmp_path, 3) == ("pytest {tests} -n 3", {})
