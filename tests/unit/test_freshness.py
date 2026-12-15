import json
import time
from datetime import UTC, datetime
from pathlib import Path

import pytest

from tests.conftest import Repo, RunCli

DAY = 86_400


def _dated_commit(
    repo: Repo, monkeypatch: pytest.MonkeyPatch, message: str, days_ago: float = 0
) -> str:
    when = datetime.fromtimestamp(time.time() - days_ago * DAY, UTC).isoformat()
    monkeypatch.setenv("GIT_COMMITTER_DATE", when)
    monkeypatch.setenv("GIT_AUTHOR_DATE", when)
    repo.git("add", "--all")
    repo.git("commit", "--allow-empty", "--message", message)
    return repo.head()


def _scanned(repo: Repo, sha: str) -> None:
    repo.write(".gauntlet/setup.md", f"<!-- scanned: {sha} -->\n\n# Setup\n")


def _git_folder(repo: Repo) -> dict[str, tuple[int, int]]:
    folder = repo.root / ".git"
    return {
        str(path.relative_to(folder)): (path.stat().st_size, path.stat().st_mtime_ns)
        for path in sorted(folder.rglob("*"))
        if path.is_file()
    }


def test_s1_no_setup_file_is_missing(python_repo: Repo, run_cli: RunCli) -> None:
    result = run_cli("check-freshness", cwd=python_repo.root)

    assert result.code == 0
    assert result.out.splitlines()[0] == "missing: no .gauntlet/setup.md"


def test_s2_nothing_changed_since_the_scan_is_fresh(python_repo: Repo, run_cli: RunCli) -> None:
    head = python_repo.head()
    _scanned(python_repo, head)

    result = run_cli("check-freshness", cwd=python_repo.root)

    assert result.code == 0
    assert result.out.splitlines() == [f"fresh: 0 files changed since {head[:12]}"]


def test_s3_a_changed_manifest_or_tool_config_is_stale_at_once(
    python_repo: Repo, run_cli: RunCli, monkeypatch: pytest.MonkeyPatch
) -> None:
    _scanned(python_repo, python_repo.head())
    python_repo.write("pyproject.toml", '[project]\nname = "shop"\nversion = "0.2.0"\n')
    python_repo.write("src/app.py", "VALUE = 1\n")
    _dated_commit(python_repo, monkeypatch, "Change the manifest and the app")

    result = run_cli("check-freshness", cwd=python_repo.root)

    lines = result.out.splitlines()
    assert result.code == 0
    assert lines[0] == "stale (config changed): pyproject.toml"
    assert {line.strip() for line in lines[1:]} == {"pyproject.toml", "src/app.py"}


def test_s4_old_setup_with_changed_source_files_is_stale_and_nothing_is_written(
    python_repo: Repo, run_cli: RunCli, monkeypatch: pytest.MonkeyPatch
) -> None:
    python_repo.write(".gauntlet.json", '{"setupMaxAgeDays": 3}')
    scan = _dated_commit(python_repo, monkeypatch, "Scanned long ago", days_ago=5)
    _scanned(python_repo, scan)
    names = [f"src/shop/part{number}.py" for number in range(8)]
    for name in names:
        python_repo.write(name, f"VALUE = '{name}'\n")
    _dated_commit(python_repo, monkeypatch, "Add eight modules")
    status_before = python_repo.git("--no-optional-locks", "status", "--porcelain")
    folder_before = _git_folder(python_repo)

    result = run_cli("check-freshness", cwd=python_repo.root)

    lines = result.out.splitlines()
    assert result.code == 0
    assert lines[0] == "stale (setup is 5 days old, limit 3): 8 files changed"
    assert sorted(line.strip() for line in lines[1:]) == sorted(names)
    assert _git_folder(python_repo) == folder_before
    assert python_repo.git("--no-optional-locks", "status", "--porcelain") == status_before


def test_s5_young_setup_with_changed_source_files_stays_fresh(
    python_repo: Repo, run_cli: RunCli, monkeypatch: pytest.MonkeyPatch
) -> None:
    scan = _dated_commit(python_repo, monkeypatch, "Scanned yesterday", days_ago=1)
    _scanned(python_repo, scan)
    python_repo.write("src/shop/one.py", "ONE = 1\n")
    python_repo.write("src/shop/two.py", "TWO = 2\n")
    _dated_commit(python_repo, monkeypatch, "Add two modules")

    result = run_cli("check-freshness", cwd=python_repo.root)

    assert result.code == 0
    assert result.out.splitlines()[0] == f"fresh: 2 files changed since {scan[:12]}"


def _last_scan(repo: Repo, sha: str) -> None:
    folder = (repo.root / repo.git("rev-parse", "--git-common-dir")) / "gauntlet"
    folder.mkdir(parents=True, exist_ok=True)
    Path(folder, "last_scan").write_text(f"{sha}\n", encoding="utf-8")


def test_s6_a_later_recorded_scan_wins_when_it_continues_the_setup_commit(
    python_repo: Repo, run_cli: RunCli, monkeypatch: pytest.MonkeyPatch
) -> None:
    _scanned(python_repo, python_repo.head())
    python_repo.write("src/shop/one.py", "ONE = 1\n")
    later = _dated_commit(python_repo, monkeypatch, "Add one")
    python_repo.write("src/shop/two.py", "TWO = 2\n")
    _dated_commit(python_repo, monkeypatch, "Add two")
    _last_scan(python_repo, later)

    result = run_cli("check-freshness", cwd=python_repo.root)

    assert result.out.splitlines()[0] == f"fresh: 1 file changed since {later[:12]}"


def test_s6_a_last_scan_outside_the_history_is_ignored_with_the_reason(
    python_repo: Repo, run_cli: RunCli, monkeypatch: pytest.MonkeyPatch
) -> None:
    scan = python_repo.head()
    python_repo.git("switch", "--create", "elsewhere")
    python_repo.write("src/shop/other.py", "OTHER = 1\n")
    stray = _dated_commit(python_repo, monkeypatch, "Work on another branch")
    python_repo.git("switch", "main")
    _scanned(python_repo, scan)
    python_repo.write("src/shop/one.py", "ONE = 1\n")
    _dated_commit(python_repo, monkeypatch, "Add one")
    _last_scan(python_repo, stray)

    result = run_cli("check-freshness", cwd=python_repo.root)

    lines = result.out.splitlines()
    assert lines[0] == f"fresh: 1 file changed since {scan[:12]}"
    assert any("ignored last_scan" in line and "not between" in line for line in lines)


def test_s7_files_gauntlet_writes_do_not_count(
    python_repo: Repo, run_cli: RunCli, monkeypatch: pytest.MonkeyPatch
) -> None:
    head = python_repo.head()
    _scanned(python_repo, head)
    python_repo.write(".gauntlet/plan.md", "# Plan\n")
    python_repo.write(".gauntlet/memory/notes.md", "notes\n")
    _dated_commit(python_repo, monkeypatch, "Commit what Gauntlet wrote")

    result = run_cli("check-freshness", cwd=python_repo.root)

    assert result.out.splitlines() == [f"fresh: 0 files changed since {head[:12]}"]


def test_s8_json_for_the_skills(python_repo: Repo, run_cli: RunCli) -> None:
    head = python_repo.head()
    _scanned(python_repo, head)

    result = run_cli("check-freshness", "--json", cwd=python_repo.root)

    found = json.loads(result.out)
    assert result.code == 0
    assert set(found) == {"status", "setupCommit", "reason", "changed", "limitDays"}
    assert found["status"] == "fresh"
    assert found["setupCommit"] == head
    assert found["changed"] == []
    assert found["limitDays"] == 3
