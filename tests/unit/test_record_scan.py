import json
from pathlib import Path

import pytest

from gauntlet import cli
from gauntlet.core import git_ops
from gauntlet.core.errors import UsageError
from gauntlet.setup import freshness
from tests.conftest import Repo, RunCli, run_git

UNKNOWN_SHA = "1234567890abcdef1234567890abcdef12345678"


def _commit_setup(repo: Repo, sha: str | None = None) -> str:
    scanned = sha or repo.head()
    repo.write(freshness.SETUP_FILE, f"<!-- scanned: {scanned} -->\n# Setup\n")
    repo.commit("Add setup notes")
    return scanned


def _state_dir(root: Path) -> Path:
    return git_ops.common_dir(root) / "gauntlet"


def test_record_scan_truncates_fractional_clock_to_utc_seconds_and_leaves_no_tmp_files(
    js_repo: Repo,
) -> None:
    _commit_setup(js_repo)
    head = js_repo.head()

    record = freshness.record_scan(js_repo.root, 1_700_000_000.99)

    assert record == freshness.ScanRecord(head=head, recorded_at="2023-11-14T22:13:20Z")
    assert record.as_json() == {"head": head, "recordedAt": "2023-11-14T22:13:20Z"}
    assert record.line() == f"recorded scan at {head} (2023-11-14T22:13:20Z)"
    state_dir = _state_dir(js_repo.root)
    assert sorted(p.name for p in state_dir.iterdir()) == [freshness.LAST_SCAN]
    assert (state_dir / freshness.LAST_SCAN).read_text(encoding="utf-8") == (
        f"{head} 2023-11-14T22:13:20Z\n"
    )


def test_run_record_scan_prints_plain_and_json_and_returns_next_step(
    js_repo: Repo, capsys: pytest.CaptureFixture[str]
) -> None:
    _commit_setup(js_repo)
    head = js_repo.head()

    def fixed_clock() -> float:
        return 1_700_000_000.4

    plain_next = freshness.run_record_scan(js_repo.root, False, clock=fixed_clock)
    plain_out = capsys.readouterr().out
    assert plain_out == f"recorded scan at {head} (2023-11-14T22:13:20Z)\n"
    assert plain_next == "run gauntlet-next check-freshness to verify setup is fresh"

    json_next = freshness.run_record_scan(js_repo.root, True, clock=fixed_clock)
    json_out = capsys.readouterr().out
    assert json.loads(json_out) == {"head": head, "recordedAt": "2023-11-14T22:13:20Z"}
    assert json_next == "run gauntlet-next check-freshness to verify setup is fresh"


def test_record_scan_overwrites_existing_last_scan_atomically(js_repo: Repo) -> None:
    _commit_setup(js_repo)
    first_head = js_repo.head()
    freshness.record_scan(js_repo.root, 1_700_000_000.0)

    js_repo.write("src/cart.ts", "export const total = (): number => 2;\n")
    second_head = js_repo.commit("Update cart")
    assert second_head != first_head

    record = freshness.record_scan(js_repo.root, 1_700_000_120.0)
    assert record == freshness.ScanRecord(head=second_head, recorded_at="2023-11-14T22:15:20Z")
    state_dir = _state_dir(js_repo.root)
    assert sorted(p.name for p in state_dir.iterdir()) == [freshness.LAST_SCAN]
    assert (state_dir / freshness.LAST_SCAN).read_text(encoding="utf-8") == (
        f"{second_head} 2023-11-14T22:15:20Z\n"
    )


def test_record_scan_error_paths_never_create_state_dir(js_repo: Repo, tmp_path: Path) -> None:
    empty = tmp_path / "empty"
    empty.mkdir()
    run_git(empty, "init")
    run_git(empty, "config", "user.name", "Test User")
    run_git(empty, "config", "user.email", "test@example.com")
    with pytest.raises(UsageError) as no_commit:
        freshness.record_scan(empty, 1_700_000_000.0)
    assert no_commit.value.next_step == freshness.NO_COMMIT
    assert not _state_dir(empty).exists()

    with pytest.raises(UsageError) as missing:
        freshness.record_scan(js_repo.root, 1_700_000_000.0)
    assert freshness.SETUP_FILE in str(missing.value)
    assert "gauntlet-setup" in missing.value.next_step
    assert not _state_dir(js_repo.root).exists()

    _commit_setup(js_repo, sha=UNKNOWN_SHA)
    with pytest.raises(UsageError) as unknown:
        freshness.record_scan(js_repo.root, 1_700_000_000.0)
    assert UNKNOWN_SHA in str(unknown.value)
    assert "gauntlet-setup" in unknown.value.next_step
    assert not _state_dir(js_repo.root).exists()


def test_record_scan_cli_rejects_invalid_config_before_creating_state_dir(
    js_repo: Repo, run_cli: RunCli
) -> None:
    _commit_setup(js_repo)
    js_repo.write(".gauntlet.json", "{broken")

    result = run_cli("record-scan", "--json", cwd=js_repo.root)

    assert result.code == 2
    assert ".gauntlet.json" in result.err
    assert not _state_dir(js_repo.root).exists()
    assert cli.build_parser().allow_abbrev is False
