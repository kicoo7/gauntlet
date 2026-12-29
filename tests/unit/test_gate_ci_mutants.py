import argparse
from collections.abc import Callable
from pathlib import Path
from types import SimpleNamespace
from typing import Protocol, cast

import pytest

from gauntlet import cli
from gauntlet.core import config, git_ops
from gauntlet.core.config import Config
from gauntlet.gate import baseline, gate
from gauntlet.gate.protocol import locks, plan_checks
from gauntlet.gate.protocol.plan import Absent
from gauntlet.gate.testing.anticheat import Scope
from gauntlet.gate.testing.quality import Session


class _RunLike(Protocol):
    ci: bool


_CLI = vars(cli)
_validate_gate: Callable[[Path, argparse.Namespace], frozenset[str]] = _CLI["_validate_gate"]
_run_cli_gate: Callable[[argparse.Namespace], cli.Outcome] = _CLI["_gate"]

_GATE = vars(gate)
_new_run: Callable[[plan_checks.Story, Session], _RunLike] = _GATE["_Run"]
_ensure_sabotage: Callable[[Path, Config, gate.Options], object] = _GATE["_ensure_sabotage"]

_LOCKS = vars(locks)
_mirror_file: Callable[[Path], Path] = _LOCKS["_mirror_file"]
_mirror: Callable[[Path], dict[str, object]] = _LOCKS["_mirror"]
_test_files: Callable[[Path, Config, str], list[str]] = _LOCKS["_test_files"]
_has_continued_other: Callable[[plan_checks.Story, dict[str, tuple[str, str | None]]], bool] = (
    _LOCKS["_has_continued_other"]
)


def _const_path(path: Path) -> Callable[[Path], Path]:
    def _get(_root: Path) -> Path:
        return path

    return _get


def _load_default(_root: Path) -> Config:
    return Config()


def _demo_branch(_root: Path) -> str:
    return "feat/demo"


def test_validate_gate_defaults_missing_ci_attribute_to_false(tmp_path: Path) -> None:
    args = argparse.Namespace(hook=True, fast=False, only=None, base=None)
    assert _validate_gate(tmp_path, args) == frozenset()


def test_validate_gate_skips_resolve_commit_when_not_ci(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    called: list[str] = []

    def fail_resolve(_root: Path, ref: str) -> str:
        called.append(ref)
        raise AssertionError(f"resolve_commit called for {ref}")

    monkeypatch.setattr(git_ops, "resolve_commit", fail_resolve)
    args = argparse.Namespace(
        ci=False, hook=False, fast=False, only=None, base="origin/main", waive=[]
    )
    assert _validate_gate(tmp_path, args) == frozenset()
    assert called == []


def test_cli_gate_defaults_missing_ci_attribute_to_false(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen: list[gate.Options] = []

    def fake_run(_root: Path, _settings: Config, options: gate.Options) -> gate.Verdict:
        seen.append(options)
        return gate.Verdict(True, "done")

    monkeypatch.setattr(config, "repo_root", lambda: tmp_path)
    monkeypatch.setattr(config, "load", _load_default)
    monkeypatch.setattr(git_ops, "current_branch", _demo_branch)
    monkeypatch.setattr(gate, "run", fake_run)
    args = argparse.Namespace(
        hook=False,
        only=None,
        part=None,
        base=None,
        fast=False,
        no_baseline_cache=False,
        json=False,
    )
    outcome = _run_cli_gate(args)
    assert outcome.code == cli.EXIT_OK
    assert len(seen) == 1
    assert seen[0].ci is False


def test_state_dir_creates_missing_parent_directories(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    nested_git = tmp_path / "missing" / "nested" / ".git"
    monkeypatch.setattr(git_ops, "common_dir", _const_path(nested_git))
    created = git_ops.state_dir(tmp_path, create=True)
    assert created == nested_git / "gauntlet"
    assert created.is_dir()


def test_baseline_cache_file_creates_state_dir_by_default(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    git_dir = tmp_path / ".git"
    git_dir.mkdir()
    monkeypatch.setattr(git_ops, "common_dir", _const_path(git_dir))
    path = baseline.cache_file(tmp_path, "deadbeef")
    assert path == git_dir / "gauntlet" / "cache" / "baseline-deadbeef.json"
    assert (git_dir / "gauntlet").is_dir()


def test_gate_run_record_defaults_ci_to_false(tmp_path: Path) -> None:
    scope = cast(Scope, SimpleNamespace(context=SimpleNamespace(root=tmp_path)))
    story = plan_checks.Story(scope, Absent("no plan"))
    run = _new_run(story, cast(Session, None))
    assert run.ci is False


def test_ensure_sabotage_ci_passes_include_slow_false_and_save_false(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    captured: dict[str, object] = {}

    def fake_prove(
        _root: Path, _settings: Config, *, include_slow: bool = True, save: bool = True
    ) -> object:
        captured["include_slow"] = include_slow
        captured["save"] = save
        return object()

    monkeypatch.setattr("gauntlet.gate.sabotage.prove", fake_prove)
    options = gate.Options(as_json=True, ci=True)
    result = _ensure_sabotage(tmp_path, Config(), options)
    assert result is not None
    assert captured == {"include_slow": False, "save": False}


def test_mirror_file_creates_state_dir_by_default(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    git_dir = tmp_path / ".git"
    git_dir.mkdir()
    monkeypatch.setattr(git_ops, "common_dir", _const_path(git_dir))
    path = _mirror_file(tmp_path)
    assert path == git_dir / "gauntlet" / locks.CORRECTIONS_FILE
    assert (git_dir / "gauntlet").is_dir()


def test_mirror_read_does_not_create_state_dir(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    git_dir = tmp_path / ".git"
    git_dir.mkdir()
    monkeypatch.setattr(git_ops, "common_dir", _const_path(git_dir))
    assert _mirror(tmp_path) == {}
    assert not (git_dir / "gauntlet").exists()


def test_locks_test_files_requires_both_test_glob_and_existing_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "app.py").write_text("x = 1\n", encoding="utf-8")
    (tmp_path / "tests").mkdir()
    (tmp_path / "tests" / "test_live.py").write_text("def test_a(): pass\n", encoding="utf-8")

    def fake_changed(_root: Path, _base: str) -> tuple[list[str], list[str]]:
        return (["src/app.py", "tests/test_deleted.py", "tests/test_live.py"], [])

    monkeypatch.setattr(git_ops, "changed_files", fake_changed)
    assert _test_files(tmp_path, Config(), "origin/main") == ["tests/test_live.py"]


def test_has_continued_other_does_not_create_state_dir(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    git_dir = tmp_path / ".git"
    git_dir.mkdir()
    monkeypatch.setattr(git_ops, "common_dir", _const_path(git_dir))
    scope = cast(
        Scope,
        SimpleNamespace(context=SimpleNamespace(root=tmp_path, base="origin/main")),
    )
    story = plan_checks.Story(scope, Absent("no plan"), branch="feat/demo")
    assert _has_continued_other(story, {}) is False
    assert not (git_dir / "gauntlet").exists()


def test_story_defaults_ci_to_false(tmp_path: Path) -> None:
    scope = cast(Scope, SimpleNamespace(context=SimpleNamespace(root=tmp_path)))
    story = plan_checks.Story(scope, Absent("no plan"))
    assert story.ci is False
