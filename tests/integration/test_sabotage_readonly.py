from pathlib import Path

import pytest
from tests.conftest import Repo

from gauntlet.core import git_ops
from gauntlet.core.config import Config
from gauntlet.gate import sabotage


def test_sabotage_prove_save_false_never_creates_git_state_dir(
    js_repo: Repo, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("XDG_CACHE_HOME", str((tmp_path / "xdg-cache").resolve()))
    state_dir = git_ops.common_dir(js_repo.root) / "gauntlet"
    assert not state_dir.exists()

    proof = sabotage.prove(js_repo.root, Config(), include_slow=False, save=False)

    assert proof.ok is True
    assert proof.cached is False
    assert not state_dir.exists()

    saved = sabotage.prove(js_repo.root, Config(), include_slow=False, save=True)
    assert saved.ok is True
    assert (state_dir / sabotage.CACHE_FILE).is_file()


def test_sabotage_prove_failure_skips_cache_and_records_blinded_reasons(
    js_repo: Repo, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("XDG_CACHE_HOME", str((tmp_path / "xdg-cache").resolve()))
    state_dir = git_ops.common_dir(js_repo.root) / "gauntlet"
    assert not state_dir.exists()

    blinded = Config(test_globs=("**/never_matches_*.ts",))
    proof = sabotage.prove(js_repo.root, blinded, include_slow=False, save=True)

    assert proof.ok is False
    assert "no-skip-only" in proof.failed
    assert proof.failed_reasons["no-skip-only"] == "testGlobs match 0 of 1 test files"
    assert not (state_dir / sabotage.CACHE_FILE).exists()
