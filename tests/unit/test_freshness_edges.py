import json
from pathlib import Path

import pytest

from tests.conftest import Repo, RunCli


def _setup(repo: Repo, first_line: str) -> None:
    repo.write(".gauntlet/setup.md", f"{first_line}\n\n# Setup\n")


def _last_scan_path(repo: Repo) -> Path:
    return repo.root / repo.git("rev-parse", "--git-common-dir") / "gauntlet" / "last_scan"


def test_a_bare_commit_on_line_1_is_read_as_the_scanned_commit(
    python_repo: Repo, run_cli: RunCli
) -> None:
    head = python_repo.head()
    _setup(python_repo, head)

    result = run_cli("check-freshness", cwd=python_repo.root)

    assert result.out.splitlines() == [f"fresh: 0 files changed since {head[:12]}"]


@pytest.mark.parametrize("first_line", ["# Setup", "<!-- scanned: abc123 -->", ""])
def test_a_first_line_without_a_commit_is_missing(
    python_repo: Repo, run_cli: RunCli, first_line: str
) -> None:
    _setup(python_repo, first_line)

    result = run_cli("check-freshness", cwd=python_repo.root)

    assert result.code == 0
    assert result.out.startswith("missing: line 1 of .gauntlet/setup.md is not")


def test_a_commit_this_clone_does_not_have_is_missing(python_repo: Repo, run_cli: RunCli) -> None:
    _setup(python_repo, f"<!-- scanned: {'ab' * 20} -->")

    result = run_cli("check-freshness", cwd=python_repo.root)

    assert result.code == 0
    assert result.out.splitlines() == [
        f"missing: .gauntlet/setup.md names commit {'ab' * 6}, which this repository does not have"
    ]


@pytest.mark.parametrize("written", ["", "not a commit\n", "-x\n"])
def test_a_last_scan_that_names_no_commit_is_ignored_with_the_reason(
    python_repo: Repo, run_cli: RunCli, written: str
) -> None:
    head = python_repo.head()
    _setup(python_repo, head)
    path = _last_scan_path(python_repo)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(written, encoding="utf-8")

    result = run_cli("check-freshness", "--json", cwd=python_repo.root)

    found = json.loads(result.out)
    assert found["status"] == "fresh"
    assert found["setupCommit"] == head
    assert "names no commit in this repository" in found["reason"]


def test_a_setup_file_that_is_a_folder_is_missing(python_repo: Repo, run_cli: RunCli) -> None:
    (python_repo.root / ".gauntlet" / "setup.md").mkdir(parents=True)

    result = run_cli("check-freshness", cwd=python_repo.root)

    assert result.out.splitlines() == ["missing: no .gauntlet/setup.md"]
