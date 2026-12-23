import json
import os
import shlex
import stat
import subprocess
import sys
import time
from pathlib import Path

import pytest
from tests.conftest import Repo, RunCli, trees

from gauntlet import cli
from gauntlet.core import git_ops
from gauntlet.gate import sabotage
from gauntlet.gate.gate_checks import Result
from gauntlet.gate.testing import anticheat


def test_sabotage_proves_core_checks_without_touching_checkout_and_leaves_no_trees(
    repo: Repo, run_cli: RunCli, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("XDG_CACHE_HOME", str((tmp_path / "xdg-cache").resolve()))
    result = run_cli("sabotage", "--json", cwd=repo.root)

    assert result.code == 0, result.out + result.err
    payload = json.loads(result.out)
    assert payload["ok"] is True
    assert payload["cached"] is False
    assert payload["failed"] == []
    assert set(sabotage.CORE_CHECKS).issubset(payload["proved"])
    assert "test-count" in payload["proved"]
    assert "assertions-kept" in payload["proved"]
    assert set(sabotage.NOT_COVERED) == set(payload["notCovered"])
    assert repo.git("status", "--porcelain") == ""
    assert trees(repo) == []


def test_sabotage_caches_proof_and_invalidates_on_config_version_or_corruption(
    python_repo: Repo, run_cli: RunCli, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("XDG_CACHE_HOME", str((tmp_path / "xdg-cache").resolve()))
    python_repo.write(".gauntlet.json", json.dumps({"linters": {"ruff": True}}))
    python_repo.write("ruff.toml", "line-length = 100\n")
    python_repo.commit("Configure ruff and ruff.toml")

    first = run_cli("sabotage", "--json", cwd=python_repo.root)
    assert first.code == 0
    assert json.loads(first.out)["cached"] is False

    second = run_cli("sabotage", "--json", cwd=python_repo.root)
    assert second.code == 0
    assert json.loads(second.out)["cached"] is True

    # Corrupting the cache file invalidates its SHA-256 corruption check.
    cache_file = git_ops.common_dir(python_repo.root) / "gauntlet" / sabotage.CACHE_FILE
    corrupted = json.loads(cache_file.read_text(encoding="utf-8"))
    corrupted["proved"].append("fake-check")
    cache_file.write_text(json.dumps(corrupted), encoding="utf-8")
    after_corrupt = run_cli("sabotage", "--json", cwd=python_repo.root)
    assert after_corrupt.code == 0
    assert json.loads(after_corrupt.out)["cached"] is False

    # Changing a configured linter's own config file invalidates the cache.
    python_repo.write("ruff.toml", "line-length = 88\n")
    after_linter_cfg = run_cli("sabotage", "--json", cwd=python_repo.root)
    assert after_linter_cfg.code == 0
    assert json.loads(after_linter_cfg.out)["cached"] is False

    # Changing .gauntlet.json invalidates the cache.
    python_repo.write(
        ".gauntlet.json", json.dumps({"linters": {"ruff": True}, "maxDiffLines": 350})
    )
    after_cfg = run_cli("sabotage", "--json", cwd=python_repo.root)
    assert after_cfg.code == 0
    assert json.loads(after_cfg.out)["cached"] is False

    # Changing version invalidates the cache.
    monkeypatch.setattr(sabotage, "__version__", "9.9.9-test")
    after_ver = run_cli("sabotage", "--json", cwd=python_repo.root)
    assert after_ver.code == 0
    assert json.loads(after_ver.out)["cached"] is False

    # --force always re-proves even when cached.
    forced = run_cli("sabotage", "--json", "--force", cwd=python_repo.root)
    assert forced.code == 0
    assert json.loads(forced.out)["cached"] is False


def test_sabotage_reports_missing_linter_as_unproved_and_proves_real_ruff(
    python_repo: Repo, run_cli: RunCli, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("XDG_CACHE_HOME", str((tmp_path / "xdg-cache").resolve()))
    python_repo.write(
        ".gauntlet.json",
        json.dumps({"linters": {"ruff": True, "eslint": "no-such-eslint-binary"}}),
    )
    python_repo.commit("Configure real ruff and missing eslint")

    result = run_cli("sabotage", "--json", cwd=python_repo.root)

    assert result.code == 0, result.out + result.err
    payload = json.loads(result.out)
    assert "rules:ruff" in payload["proved"]
    assert "rules:eslint" in payload["unproved"]
    assert "rules:eslint" not in payload["proved"]
    assert "not installed" in payload["unproved"]["rules:eslint"]


def test_sabotage_proves_real_pytest_mutation_and_unit_repeat(
    python_repo: Repo, run_cli: RunCli, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("XDG_CACHE_HOME", str((tmp_path / "xdg-cache").resolve()))
    pytest_cmd = (
        f"PYTHONPATH=src {shlex.quote(sys.executable)} -m pytest -q -p no:cacheprovider "
        "--junitxml={out} {tests}"
    )
    python_repo.write(
        ".gauntlet.json",
        json.dumps({"commands": {"scenarioTest": pytest_cmd}, "repeatCount": 2}),
    )
    python_repo.commit("Configure real pytest scenarioTest")

    result = run_cli("sabotage", "--json", cwd=python_repo.root)

    assert result.code == 0, result.out + result.err
    payload = json.loads(result.out)
    assert "mutation" in payload["proved"]
    assert "unit-repeat" in payload["proved"]
    assert trees(python_repo) == []


def test_sabotage_keeps_the_linked_venv_that_a_directory_only_ignore_pattern_does_not_cover(
    python_repo: Repo, run_cli: RunCli, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`.venv/` ignores only a directory, so git sees the tree's `.venv` link as untracked. The
    probes reset the tree between plants and must not clean the link away: the mutation probe's
    tests run through it."""
    monkeypatch.setenv("XDG_CACHE_HOME", str((tmp_path / "xdg-cache").resolve()))
    (python_repo.root / ".venv").mkdir(exist_ok=True)
    (python_repo.root / ".venv" / "marker").write_text("", encoding="utf-8")
    gitignore = python_repo.root / ".gitignore"
    old = gitignore.read_text(encoding="utf-8") if gitignore.exists() else ""
    python_repo.write(".gitignore", old + ".venv/\n")
    pytest_cmd = (
        f"test -e .venv/marker && PYTHONPATH=src {shlex.quote(sys.executable)} -m pytest -q "
        "-p no:cacheprovider --junitxml={out} {tests}"
    )
    python_repo.write(
        ".gauntlet.json",
        json.dumps({"commands": {"scenarioTest": pytest_cmd}, "repeatCount": 2}),
    )
    python_repo.commit("Configure scenarioTest that needs the linked venv")

    result = run_cli("sabotage", "--json", cwd=python_repo.root)

    assert result.code == 0, result.out + result.err
    payload = json.loads(result.out)
    assert "mutation" in payload["proved"], payload["unproved"]
    assert "unit-repeat" in payload["proved"], payload["unproved"]
    assert trees(python_repo) == []


def test_sabotage_fails_loudly_when_a_check_misses_a_planted_violation(
    python_repo: Repo, run_cli: RunCli, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("XDG_CACHE_HOME", str((tmp_path / "xdg-cache").resolve()))
    real_check = anticheat.check

    def blind_secrets(name: str, scope: anticheat.Scope) -> Result:
        if name == "secrets":
            return Result("secrets", "pass", "blinded")
        return real_check(name, scope)

    monkeypatch.setattr(anticheat, "check", blind_secrets)

    result = run_cli("sabotage", cwd=python_repo.root)

    assert result.code == 1
    assert "FAIL sabotage (secrets): planted violation was not caught" in result.out
    assert not (git_ops.common_dir(python_repo.root) / "gauntlet" / sabotage.CACHE_FILE).exists()


def test_full_gate_runs_sabotage_automatically_and_caches_for_second_run(
    python_repo: Repo, run_cli: RunCli, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("XDG_CACHE_HOME", str((tmp_path / "xdg-cache").resolve()))
    python_repo.story_branch()
    python_repo.write(
        "src/shop/cart.py",
        "def total(prices: list[float]) -> float:\n    return float(sum(prices))\n",
    )
    python_repo.commit("Return float total")

    first = run_cli("gate", "--json", cwd=python_repo.root)
    second = run_cli("gate", "--json", cwd=python_repo.root)

    assert first.code == 0
    assert second.code == 0
    assert json.loads(first.out)["sabotage"]["cached"] is False
    assert json.loads(second.out)["sabotage"]["cached"] is True


def test_hook_passes_quickly_on_empty_or_clean_staged_changes(
    python_repo: Repo, run_cli: RunCli, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("XDG_CACHE_HOME", str((tmp_path / "xdg-cache").resolve()))

    empty = run_cli("gate", "--hook", cwd=python_repo.root)
    assert empty.code == 0
    assert "no staged files" in empty.out

    python_repo.write("src/shop/clean.py", "def add(a: int, b: int) -> int:\n    return a + b\n")
    python_repo.git("add", "src/shop/clean.py")
    start = time.monotonic()
    clean = run_cli("gate", "--hook", cwd=python_repo.root)
    elapsed = time.monotonic() - start

    assert clean.code == 0
    assert elapsed < 2.0


def test_hook_fails_immediately_on_partially_staged_file_and_names_it(
    js_repo: Repo, run_cli: RunCli, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("XDG_CACHE_HOME", str((tmp_path / "xdg-cache").resolve()))
    js_repo.write("src/cart.ts", "export const a = 1;\n")
    js_repo.git("add", "src/cart.ts")
    js_repo.write("src/cart.ts", "export const a = 2;\n")

    result = run_cli("gate", "--hook", cwd=js_repo.root)

    assert result.code == 1
    assert "partially staged files: src/cart.ts" in result.out
    assert "src/cart.ts" in result.next_lines[0]


def test_hook_compares_real_ruff_hits_against_head_across_renames(
    python_repo: Repo, run_cli: RunCli, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("XDG_CACHE_HOME", str((tmp_path / "xdg-cache").resolve()))
    python_repo.write(".gauntlet.json", json.dumps({"linters": {"ruff": True}}))
    python_repo.write("src/shop/legacy.py", "import os\nimport sys\n\nX = 1\n")
    python_repo.commit("Commit legacy file with 2 F401 hits")

    # Rename keeping the same 2 hits -> must PASS (0 net-new hits).
    python_repo.git("mv", "src/shop/legacy.py", "src/shop/renamed.py")
    same_hits = run_cli("gate", "--hook", cwd=python_repo.root)
    assert same_hits.code == 0, same_hits.out + same_hits.err
    assert "2 existing hits kept, 0 new" in same_hits.out

    # Stage a 3rd unused import -> must FAIL naming the net-new hit at HEAD.
    python_repo.write("src/shop/renamed.py", "import json\nimport os\nimport sys\n\nX = 1\n")
    python_repo.git("add", "src/shop/renamed.py")
    added_hit = run_cli("gate", "--hook", cwd=python_repo.root)
    assert added_hit.code == 1
    assert "1 new" in added_hit.out
    assert "F401" in added_hit.out
    assert "at HEAD" in added_hit.out
    assert "on the base commit" not in added_hit.out

    # Brand-new file with 1 hit compares against 0 at HEAD -> must FAIL.
    python_repo.git("reset", "--hard", "HEAD")
    python_repo.write("src/shop/brand_new.py", "import os\n")
    python_repo.git("add", "src/shop/brand_new.py")
    new_file_hit = run_cli("gate", "--hook", cwd=python_repo.root)
    assert new_file_hit.code == 1
    assert "1 new" in new_file_hit.out


def test_hook_blocks_net_new_suppression_or_focused_test_and_allows_existing_ones(
    js_repo: Repo, run_cli: RunCli, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("XDG_CACHE_HOME", str((tmp_path / "xdg-cache").resolve()))
    js_repo.write("src/cart.ts", "// eslint-disable-next-line no-console\nexport const x = 1;\n")
    js_repo.write("src/cart.test.ts", 'test.only("legacy", () => { expect(1).toBe(1); });\n')
    js_repo.commit("Legacy suppression and focused test")

    # Touching unrelated lines without adding new suppressions/focused tests passes.
    js_repo.write("src/cart.ts", "// eslint-disable-next-line no-console\nexport const x = 2;\n")
    js_repo.git("add", "src/cart.ts")
    assert run_cli("gate", "--hook", cwd=js_repo.root).code == 0

    # Adding a new suppression fails.
    js_repo.write(
        "src/cart.ts",
        "// eslint-disable-next-line no-console\n// @ts-ignore\nexport const x = 2;\n",
    )
    js_repo.git("add", "src/cart.ts")
    sup_fail = run_cli("gate", "--hook", cwd=js_repo.root)
    assert sup_fail.code == 1
    assert "@ts-ignore" in sup_fail.out

    # Adding a new focused test fails.
    js_repo.git("reset", "--hard", "HEAD")
    js_repo.write(
        "src/cart.test.ts",
        'test.only("legacy", () => { expect(1).toBe(1); });\n'
        'test.only("added", () => { expect(2).toBe(2); });\n',
    )
    js_repo.git("add", "src/cart.test.ts")
    focus_fail = run_cli("gate", "--hook", cwd=js_repo.root)
    assert focus_fail.code == 1
    assert 'focused test "added"' in focus_fail.out


def test_real_git_pre_commit_hook_line_is_teammate_safe_and_enforces_with_v2(
    python_repo: Repo, tmp_path: Path
) -> None:
    marker = tmp_path / "existing_hook.log"
    hook_path = python_repo.root / ".git" / "hooks" / "pre-commit"
    hook_path.parent.mkdir(parents=True, exist_ok=True)
    hook_path.write_text(
        "#!/bin/sh\n"
        f'echo "EXISTING_HOOK_RAN" >> {shlex.quote(str(marker))}\n'
        f"{sabotage.hook_line(cli.PROG)}\n",
        encoding="utf-8",
    )
    hook_path.chmod(hook_path.stat().st_mode | stat.S_IXUSR)

    empty_bin = tmp_path / "empty-bin"
    empty_bin.mkdir()
    v1_bin = tmp_path / "v1-bin"
    v1_bin.mkdir()
    v1_prog = v1_bin / cli.PROG
    v1_prog.write_text("#!/bin/sh\necho 1\n", encoding="utf-8")
    v1_prog.chmod(0o755)

    v2_bin = tmp_path / "v2-bin"
    v2_bin.mkdir()
    v2_prog = v2_bin / cli.PROG
    v2_prog.write_text(
        f"#!/bin/sh\nexec {shlex.quote(sys.executable)} -c "
        '"import sys; from gauntlet.cli import main; sys.exit(main(sys.argv[1:]))" "$@"\n',
        encoding="utf-8",
    )
    v2_prog.chmod(0o755)

    def git_commit_with(path_prefix: Path, msg: str) -> subprocess.CompletedProcess[str]:
        env = {
            **os.environ,
            "PATH": f"{path_prefix}{os.pathsep}/usr/bin{os.pathsep}/bin",
            "XDG_CACHE_HOME": str((tmp_path / "xdg-cache").resolve()),
        }
        return subprocess.run(
            ["git", "-c", "commit.gpgsign=false", "commit", "-m", msg],
            cwd=python_repo.root,
            env=env,
            capture_output=True,
            text=True,
        )

    # 1. Teammate without gauntlet-next on PATH: commits cleanly and existing hook runs.
    python_repo.write("src/shop/a.py", "x = 1  # noqa: F401\n")
    python_repo.git("add", "src/shop/a.py")
    assert git_commit_with(empty_bin, "Commit without binary").returncode == 0
    assert marker.read_text(encoding="utf-8").splitlines() == ["EXISTING_HOOK_RAN"]

    # 2. Teammate with pre-hook binary (hook-api prints 1): commits cleanly and existing hook runs.
    python_repo.write("src/shop/b.py", "y = 1  # noqa: F401\n")
    python_repo.git("add", "src/shop/b.py")
    assert git_commit_with(v1_bin, "Commit with hook-api 1 binary").returncode == 0
    assert len(marker.read_text(encoding="utf-8").splitlines()) == 2

    # 3. Developer with v2 binary: blocked on suppression, succeeds once fixed.
    python_repo.write("src/shop/c.py", "z = 1  # noqa: F401\n")
    python_repo.git("add", "src/shop/c.py")
    blocked = git_commit_with(v2_bin, "Blocked commit")
    assert blocked.returncode == 1
    assert "no-suppressions" in (blocked.stdout + blocked.stderr)

    python_repo.write("src/shop/c.py", "z = 1\n")
    python_repo.git("add", "src/shop/c.py")
    allowed = git_commit_with(v2_bin, "Clean commit")
    assert allowed.returncode == 0


def test_hook_rejects_incompatible_full_gate_flags(python_repo: Repo, run_cli: RunCli) -> None:
    result = run_cli("gate", "--hook", "--only", "clean-tree", cwd=python_repo.root)

    assert result.code == 2
    assert "--hook cannot be combined" in result.err


def test_sabotage_fails_when_config_blinds_repo_language_and_tests(
    js_repo: Repo, run_cli: RunCli, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("XDG_CACHE_HOME", str((tmp_path / "xdg-cache").resolve()))
    js_repo.write(
        ".gauntlet.json",
        json.dumps({"sourceExts": [".py"], "testGlobs": ["nothing/**/*.py"]}),
    )
    js_repo.commit("Misconfigure sourceExts and testGlobs on TS repo")

    result = run_cli("sabotage", "--json", cwd=js_repo.root)

    assert result.code == 1
    payload = json.loads(result.out)
    assert payload["ok"] is False
    assert "no-suppressions" in payload["failed"]
    assert "no-skip-only" in payload["failed"]
    assert "test-count" in payload["failed"]
    assert "assertions-kept" in payload["failed"]


def test_sabotage_marks_linter_unproved_when_no_enabled_rule_fires(
    python_repo: Repo, run_cli: RunCli, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("XDG_CACHE_HOME", str((tmp_path / "xdg-cache").resolve()))
    python_repo.write(".gauntlet.json", json.dumps({"linters": {"ruff": True}}))
    python_repo.write("ruff.toml", '[lint]\nselect = ["N801"]\n')
    python_repo.commit("Select only N801 in ruff.toml")

    result = run_cli("sabotage", "--json", cwd=python_repo.root)

    assert result.code == 0, result.out + result.err
    payload = json.loads(result.out)
    assert payload["ok"] is True
    assert "rules:ruff" in payload["unproved"]
    assert "no enabled ruff rule fired" in payload["unproved"]["rules:ruff"]
    assert "rules:ruff" not in payload["failed"]


def test_hook_handles_git_commit_dash_a_and_commit_with_path(
    python_repo: Repo, tmp_path: Path
) -> None:
    hook_path = python_repo.root / ".git" / "hooks" / "pre-commit"
    hook_path.parent.mkdir(parents=True, exist_ok=True)
    v2_bin = tmp_path / "v2-bin"
    v2_bin.mkdir()
    v2_prog = v2_bin / cli.PROG
    v2_prog.write_text(
        f"#!/bin/sh\nexec {shlex.quote(sys.executable)} -c "
        '"import sys; from gauntlet.cli import main; sys.exit(main(sys.argv[1:]))" "$@"\n',
        encoding="utf-8",
    )
    v2_prog.chmod(0o755)
    hook_path.write_text(f"#!/bin/sh\n{sabotage.hook_line(cli.PROG)}\n", encoding="utf-8")
    hook_path.chmod(hook_path.stat().st_mode | stat.S_IXUSR)

    def run_commit(*args: str) -> subprocess.CompletedProcess[str]:
        env = {
            **os.environ,
            "PATH": f"{v2_bin}{os.pathsep}/usr/bin{os.pathsep}/bin",
            "XDG_CACHE_HOME": str((tmp_path / "xdg-cache").resolve()),
        }
        return subprocess.run(
            ["git", "-c", "commit.gpgsign=false", "commit", *args],
            cwd=python_repo.root,
            env=env,
            capture_output=True,
            text=True,
        )

    # 1. `git commit -a` must catch a suppression (must not skip hook via scrubbed GIT_INDEX_FILE).
    python_repo.write("src/shop/cart.py", "x = 1  # noqa: F401\n")
    blocked_a = run_commit("-a", "-m", "Commit -a with suppression")
    assert blocked_a.returncode == 1, blocked_a.stdout + blocked_a.stderr
    assert "no-suppressions" in (blocked_a.stdout + blocked_a.stderr)
    # One noqa suppression is reported once, not counted twice.
    assert (blocked_a.stdout + blocked_a.stderr).count("src/shop/cart.py:") == 1

    # 2. `git commit -a` after a partial stage must NOT falsely fail as "partially staged".
    python_repo.write("src/shop/cart.py", "x = 1\n")
    python_repo.git("add", "src/shop/cart.py")
    python_repo.write("src/shop/cart.py", "x = 2\n")
    allowed_a = run_commit("-a", "-m", "Commit -a after partial stage")
    assert allowed_a.returncode == 0, allowed_a.stdout + allowed_a.stderr

    # 3. `git commit <path>` must catch a suppression and allow a clean edit.
    python_repo.write("src/shop/cart.py", "x = 3  # noqa: F401\n")
    blocked_path = run_commit("src/shop/cart.py", "-m", "Commit path with suppression")
    assert blocked_path.returncode == 1, blocked_path.stdout + blocked_path.stderr
    assert "no-suppressions" in (blocked_path.stdout + blocked_path.stderr)

    python_repo.write("src/shop/cart.py", "x = 3\n")
    allowed_path = run_commit("src/shop/cart.py", "-m", "Commit clean path")
    assert allowed_path.returncode == 0, allowed_path.stdout + allowed_path.stderr


def test_hook_lints_blobs_without_checking_out_a_worktree(
    python_repo: Repo, run_cli: RunCli, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("XDG_CACHE_HOME", str((tmp_path / "xdg-cache").resolve()))
    python_repo.write(".gauntlet.json", json.dumps({"linters": {"ruff": True}}))
    python_repo.write("src/shop/legacy.py", "import os\n\nX = 1\n")
    python_repo.commit("Commit file with 1 F401 hit")

    def forbid_tree(*_args: object, **_kwargs: object) -> Path:
        raise AssertionError("gate --hook must not create a throwaway worktree")

    monkeypatch.setattr(git_ops, "create_tree", forbid_tree)

    python_repo.write("src/shop/legacy.py", "import os\n\nX = 2\n")
    python_repo.git("add", "src/shop/legacy.py")
    ok = run_cli("gate", "--hook", cwd=python_repo.root)
    assert ok.code == 0, ok.out + ok.err
    assert "1 existing hits kept, 0 new" in ok.out


def test_hook_allows_existing_hits_from_merge_head_and_blocks_net_new_ones(
    python_repo: Repo, run_cli: RunCli, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("XDG_CACHE_HOME", str((tmp_path / "xdg-cache").resolve()))
    python_repo.write(".gauntlet.json", json.dumps({"linters": {"ruff": True}}))
    python_repo.write("src/shop/shared.py", "X = 1\n")
    python_repo.commit("Base shared file")

    python_repo.git("switch", "-c", "other")
    python_repo.write("src/shop/shared.py", "import os\n\nX = 2  # noqa: F401\n")
    python_repo.commit("Other branch adds legacy hit and suppression")

    python_repo.git("switch", "main")
    python_repo.write("src/shop/shared.py", "import sys\n\nX = 3  # noqa: E501\n")
    python_repo.commit("Main adds its own legacy hit and suppression")

    # Start a conflicted merge so MERGE_HEAD exists (merge base had 0, each side added 1).
    merged = subprocess.run(
        ["git", "merge", "--no-commit", "other"],
        cwd=python_repo.root,
        capture_output=True,
        text=True,
    )
    assert merged.returncode != 0

    # Resolve keeping both sides' hits and suppressions (2 total = 0 base + 1 + 1) -> must PASS.
    python_repo.write(
        "src/shop/shared.py",
        "import os\nimport sys\n\nX = 4  # noqa: F401\nY = 3  # noqa: E501\n",
    )
    python_repo.git("add", "src/shop/shared.py")
    ok = run_cli("gate", "--hook", cwd=python_repo.root)
    assert ok.code == 0, ok.out + ok.err

    # Adding a brand-new 3rd suppression during merge resolution -> must FAIL.
    python_repo.write(
        "src/shop/shared.py",
        "import os\nimport sys\n\nX = 4  # noqa: F401\nY = 3  # noqa: E501\nZ = 1  # noqa: E501\n",
    )
    python_repo.git("add", "src/shop/shared.py")
    blocked = run_cli("gate", "--hook", cwd=python_repo.root)
    assert blocked.code == 1
    assert "no-suppressions" in blocked.out


def test_hook_warns_and_exits_zero_on_invalid_gauntlet_json(
    python_repo: Repo, run_cli: RunCli
) -> None:
    python_repo.write(".gauntlet.json", "{not valid json")
    python_repo.git("add", ".gauntlet.json")

    result = run_cli("gate", "--hook", cwd=python_repo.root)

    assert result.code == 0
    assert "warning:" in result.err


def test_hook_line_defaults_to_running_binary_name(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sys, "argv", ["/usr/local/bin/gauntlet"])
    assert sabotage.hook_line() == (
        'if [ "$(gauntlet hook-api 2>/dev/null)" -ge 2 ] 2>/dev/null; then gauntlet gate --hook; fi'
    )
    monkeypatch.setattr(sys, "argv", ["/path/to/gauntlet/__main__.py"])
    assert sabotage.hook_line() == (
        'if [ "$(gauntlet-next hook-api 2>/dev/null)" -ge 2 ] 2>/dev/null; '
        "then gauntlet-next gate --hook; fi"
    )


def test_vitest_detection_checks_package_json(tmp_path: Path) -> None:
    (tmp_path / "package.json").write_text(
        json.dumps({"devDependencies": {"vitest": "^2.0.0"}}), encoding="utf-8"
    )
    from gauntlet.core import config

    assert sabotage.uses_vitest(tmp_path, config.Config()) is True


def test_sabotage_handles_mixed_language_repo_with_python_script_in_ts_repo(
    js_repo: Repo, run_cli: RunCli, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("XDG_CACHE_HOME", str((tmp_path / "xdg-cache").resolve()))
    js_repo.write(".gauntlet.json", json.dumps({"testGlobs": ["**/*.spec.ts"]}))
    js_repo.write("src/cart.spec.ts", 'test("works", () => { expect(1).toBe(1); });\n')
    for idx in range(3):
        js_repo.write(
            f".github/scripts/test_release_{idx}.py", f"def test_r{idx}() -> None:\n    assert 1\n"
        )
    js_repo.commit("Add TS spec and multiple Python helper script tests")

    result = run_cli("sabotage", "--json", cwd=js_repo.root)

    assert result.code == 0, result.out + result.err
    payload = json.loads(result.out)
    assert payload["ok"] is True
    assert "no-skip-only" in payload["proved"]
    assert payload["failed"] == []


def test_sabotage_handles_playwright_e2e_and_picks_majority_test_group(
    js_repo: Repo, run_cli: RunCli, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("XDG_CACHE_HOME", str((tmp_path / "xdg-cache").resolve()))
    js_repo.write(".gauntlet.json", json.dumps({"testGlobs": ["src/**/*.test.ts"]}))
    for idx in range(5):
        js_repo.write(
            f"specs/flow_{idx}.spec.ts",
            'import { test, expect } from "@playwright/test";\n'
            f'test("e2e {idx}", () => {{ expect(1).toBe(1); }});\n',
        )
    js_repo.write("a_legacy/old.test.ts", 'test("old", () => { expect(1).toBe(1); });\n')
    for idx in range(3):
        js_repo.write(
            f"src/unit_{idx}.test.ts", f'test("unit {idx}", () => {{ expect(1).toBe(1); }});\n'
        )
    js_repo.commit("Add Playwright import specs, legacy test, and src unit tests")

    result = run_cli("sabotage", "--json", cwd=js_repo.root)

    assert result.code == 0, result.out + result.err
    payload = json.loads(result.out)
    assert payload["ok"] is True
    assert "no-skip-only" in payload["proved"]
    assert payload["failed"] == []


def test_oxlintrc_json_is_hashed_into_cache_and_linked_for_hook_parent_runs(
    js_repo: Repo, run_cli: RunCli, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("XDG_CACHE_HOME", str((tmp_path / "xdg-cache").resolve()))
    stub = tmp_path / "fake-oxlint.py"
    stub.write_text(
        "import json, pathlib, sys\n"
        "cfg = pathlib.Path('.oxlintrc.json')\n"
        "rules = json.loads(cfg.read_text()).get('rules', {}) if cfg.is_file() else {}\n"
        "diags = []\n"
        "if rules.get('no-console') == 'error':\n"
        "    for arg in sys.argv[1:]:\n"
        "        if arg.startswith('-'): continue\n"
        "        for idx, line in enumerate(pathlib.Path(arg).read_text().splitlines(), 1):\n"
        "            if 'console.log' in line:\n"
        "                diags.append({'filename': arg, 'code': 'no-console', "
        "'message': 'no console', 'labels': [{'span': {'line': idx}}]})\n"
        "print(json.dumps({'diagnostics': diags}))\n",
        encoding="utf-8",
    )
    cmd = f"{shlex.quote(sys.executable)} {shlex.quote(str(stub))}"
    js_repo.write(".gauntlet.json", json.dumps({"linters": {"oxlint": cmd}}))
    js_repo.write(".oxlintrc.json", json.dumps({"rules": {"no-console": "error"}}))
    js_repo.write("packages/web/.oxlintrc.json", json.dumps({"rules": {}}))
    js_repo.write("src/cart.ts", 'console.log("existing");\n')
    js_repo.commit("Configure oxlint with .oxlintrc.json")

    first = run_cli("sabotage", "--json", cwd=js_repo.root)
    assert first.code == 0, first.out + first.err
    assert "rules:oxlint" in json.loads(first.out)["proved"]

    # Editing nested .oxlintrc.json invalidates the sabotage cache.
    js_repo.write("packages/web/.oxlintrc.json", json.dumps({"rules": {"no-console": "warn"}}))
    after_edit = run_cli("sabotage", "--json", cwd=js_repo.root)
    assert after_edit.code == 0
    assert json.loads(after_edit.out)["cached"] is False

    # Hook must see .oxlintrc.json in both staged and parent runs: 1 existing hit passes, 2 fails.
    js_repo.write("src/cart.ts", 'console.log("existing");\nexport const x = 1;\n')
    js_repo.git("add", "src/cart.ts")
    kept = run_cli("gate", "--hook", cwd=js_repo.root)
    assert kept.code == 0, kept.out + kept.err
    assert "1 existing hits kept, 0 new" in kept.out

    js_repo.write("src/cart.ts", 'console.log("existing");\nconsole.log("new");\n')
    js_repo.git("add", "src/cart.ts")
    blocked = run_cli("gate", "--hook", cwd=js_repo.root)
    assert blocked.code == 1
    assert "1 new" in blocked.out


def test_hook_batches_linter_runs_across_multiple_staged_files(
    python_repo: Repo, run_cli: RunCli, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from gauntlet.gate.static import linters

    monkeypatch.setenv("XDG_CACHE_HOME", str((tmp_path / "xdg-cache").resolve()))
    python_repo.write(".gauntlet.json", json.dumps({"linters": {"ruff": True}}))
    for idx in range(5):
        python_repo.write(f"src/shop/clean_{idx}.py", f"X = {idx}\n")
    python_repo.commit("Add 5 clean files")

    cwds: list[Path] = []
    real_run = linters.run_shell_apart

    def recorded(
        line: str,
        cwd: Path,
        keep: list[str] | tuple[str, ...],
        env: dict[str, str] | None = None,
        stdin_bytes: bytes | None = None,
    ) -> object:
        cwds.append(cwd.resolve())
        return real_run(line, cwd, keep, env, stdin_bytes)

    monkeypatch.setattr(linters, "run_shell_apart", recorded)

    for idx in range(5):
        python_repo.write(f"src/shop/clean_{idx}.py", f"X = {idx + 10}\n")
        python_repo.git("add", f"src/shop/clean_{idx}.py")

    res = run_cli("gate", "--hook", cwd=python_repo.root)
    assert res.code == 0, res.out + res.err
    assert "0 existing hits kept, 0 new" in res.out
    # Staged side batches all 5 files into 1 launch directly from the repo root (not a temp dir).
    assert cwds == [python_repo.root.resolve()]


def test_hook_ruff_parent_preserves_isort_first_party_and_nested_config(
    python_repo: Repo, run_cli: RunCli, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("XDG_CACHE_HOME", str((tmp_path / "xdg-cache").resolve()))
    python_repo.write(".gauntlet.json", json.dumps({"linters": {"ruff": True}}))
    python_repo.write(
        "pyproject.toml",
        '[tool.ruff]\nsrc = ["src"]\n\n[tool.ruff.lint]\nselect = ["I"]\n',
    )
    python_repo.write("src/billing/__init__.py", "X = 1\n")
    python_repo.write("src/app.py", "from billing import X\nimport requests\n\nY = (X, requests)\n")
    python_repo.write("packages/api/ruff.toml", '[lint]\nselect = ["F401"]\n')
    python_repo.write("packages/api/mod.py", "import os\n\nZ = 1\n")
    python_repo.commit("Add isort first-party sibling package and nested ruff.toml")

    # Touching src/app.py with a comment must keep the 1 existing I001 hit (not report 0 at HEAD).
    python_repo.write(
        "src/app.py", "# touched\nfrom billing import X\nimport requests\n\nY = (X, requests)\n"
    )
    python_repo.write("packages/api/mod.py", "# touched\nimport os\n\nZ = 2\n")
    python_repo.git("add", "src/app.py", "packages/api/mod.py")

    res = run_cli("gate", "--hook", cwd=python_repo.root)
    assert res.code == 0, res.out + res.err
    assert "2 existing hits kept, 0 new" in res.out

    # Editing nested ruff.toml must invalidate the sabotage config hash.
    from gauntlet.core import config

    settings = config.load(python_repo.root)
    before = sabotage.config_hash(python_repo.root, settings)
    python_repo.write("packages/api/ruff.toml", '[lint]\nselect = ["E"]\n')
    after = sabotage.config_hash(python_repo.root, settings)
    assert after != before


def test_hook_eslint_parent_runs_batched_lint_text_from_repo_root(
    js_repo: Repo, run_cli: RunCli, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import shutil

    if not shutil.which("node"):
        pytest.skip("node not installed")

    from gauntlet.gate.static import linters

    monkeypatch.setenv("XDG_CACHE_HOME", str((tmp_path / "xdg-cache").resolve()))
    js_repo.write(".gauntlet.json", json.dumps({"linters": {"eslint": True}}))
    js_repo.write("package.json", json.dumps({"name": "demo"}))
    js_repo.write("tsconfig.base.json", json.dumps({"compilerOptions": {"strict": True}}))
    js_repo.write("tsconfig.json", json.dumps({"extends": "./tsconfig.base.json"}))
    js_repo.write("src/lib.ts", "export const lib = (): number => 1;\n")
    js_repo.write("src/a.ts", "import { lib } from './lib';\nexport const a = lib() as number;\n")
    js_repo.write("src/b.ts", "import { lib } from './lib';\nexport const b = lib() as number;\n")
    js_repo.commit("Add TS project with extended tsconfig and sibling lib")

    # Install a local mock `eslint` package that requires loadESLint({cwd}), requires cwd to have
    # tsconfig.base.json and src/lib.ts, and requires filePath to exist on disk (catching old paths
    # on renames).
    eslint_pkg = js_repo.root / "node_modules" / "eslint"
    eslint_pkg.mkdir(parents=True, exist_ok=True)
    (eslint_pkg / "package.json").write_text(
        json.dumps({"name": "eslint", "main": "index.js"}), encoding="utf-8"
    )
    (eslint_pkg / "index.js").write_text(
        'const fs = require("node:fs");\n'
        'const path = require("node:path");\n'
        "class FlatESLint {\n"
        "  constructor(opts = {}) { this.cwd = opts.cwd || process.cwd(); }\n"
        "  async lintText(text, { filePath }) {\n"
        "    const hasRepo = fs.existsSync(path.join(this.cwd, 'tsconfig.base.json')) "
        "&& fs.existsSync(path.join(this.cwd, 'src/lib.ts')) "
        "&& fs.existsSync(filePath);\n"
        "    const messages = [];\n"
        "    if (hasRepo && path.isAbsolute(filePath) && text.includes('as number')) {\n"
        "      messages.push({ ruleId: '@typescript-eslint/no-unnecessary-type-assertion', "
        "severity: 2, line: 2, message: 'unnecessary' });\n"
        "    }\n"
        "    if (text.includes('WARN_ME')) {\n"
        "      messages.push({ ruleId: 'no-warning-comments', severity: 1, line: 1, "
        "message: 'warn' });\n"
        "    }\n"
        "    return [{ filePath, messages, source: text }];\n"
        "  }\n"
        "}\n"
        "class LegacyESLint {\n"
        "  async lintText() { throw new Error('No ESLint configuration found'); }\n"
        "}\n"
        "async function loadESLint() { return FlatESLint; }\n"
        "module.exports = { ESLint: LegacyESLint, loadESLint };\n",
        encoding="utf-8",
    )
    bin_dir = js_repo.root / "node_modules" / ".bin"
    bin_dir.mkdir(parents=True, exist_ok=True)
    eslint_bin = bin_dir / "eslint"
    eslint_bin.write_text(
        "#!/usr/bin/env node\n"
        'const fs = require("node:fs");\n'
        'const path = require("node:path");\n'
        'const { loadESLint } = require("../eslint");\n'
        "(async () => {\n"
        "  const ESLint = await loadESLint({ cwd: process.cwd() });\n"
        "  const eslint = new ESLint({ cwd: process.cwd() });\n"
        "  const argv = process.argv.slice(2);\n"
        "  if (argv.includes('--stdin')) {\n"
        "    const fnIdx = argv.indexOf('--stdin-filename');\n"
        "    const abs = path.resolve(process.cwd(), argv[fnIdx + 1]);\n"
        "    const text = fs.readFileSync(0, 'utf8');\n"
        "    const out = await eslint.lintText(text, { filePath: abs });\n"
        "    process.stdout.write(JSON.stringify(out));\n"
        "    return;\n"
        "  }\n"
        "  const quiet = argv.includes('--quiet');\n"
        "  const files = argv.filter((a) => !a.startsWith('-') && a !== 'json');\n"
        "  const out = [];\n"
        "  for (const f of files) {\n"
        "    const abs = path.resolve(process.cwd(), f);\n"
        "    const src = fs.readFileSync(abs, 'utf8');\n"
        "    for (const r of await eslint.lintText(src, { filePath: abs })) {\n"
        "      if (quiet) r.messages = r.messages.filter((m) => m.severity === 2 || m.fatal);\n"
        "      out.push(r);\n"
        "    }\n"
        "  }\n"
        "  process.stdout.write(JSON.stringify(out));\n"
        "})();\n",
        encoding="utf-8",
    )
    eslint_bin.chmod(0o755)

    launches = 0
    real_run = linters.run_shell_apart

    def counted(*args: object, **kwargs: object) -> object:
        nonlocal launches
        launches += 1
        return real_run(*args, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(linters, "run_shell_apart", counted)

    # Touch src/b.ts and rename src/a.ts -> src/renamed.ts: staged (1) + parent lintText (1) = 2.
    js_repo.git("mv", "src/a.ts", "src/renamed.ts")
    js_repo.write(
        "src/b.ts", "// comment\nimport { lib } from './lib';\nexport const b = lib() as number;\n"
    )
    js_repo.git("add", "src/b.ts")

    res = run_cli("gate", "--hook", cwd=js_repo.root)
    assert res.code == 0, res.out + res.err
    assert "2 existing hits kept, 0 new" in res.out
    assert launches == 2

    # Custom eslint line resolving to eslint with --quiet uses lintText and drops severity 1.
    js_repo.write(
        "src/b.ts",
        "// WARN_ME\nimport { lib } from './lib';\nexport const b = lib() as number;\n",
    )
    js_repo.git("add", "src/b.ts")
    custom_cmd = f"{shlex.quote(str(eslint_bin))} --format json --quiet"
    js_repo.write(".gauntlet.json", json.dumps({"linters": {"eslint": custom_cmd}}))
    launches = 0
    custom_res = run_cli("gate", "--hook", cwd=js_repo.root)
    assert custom_res.code == 0, custom_res.out + custom_res.err
    assert "2 existing hits kept, 0 new" in custom_res.out
    assert launches == 2


def test_hook_warns_visibly_when_npm_wrapper_ignores_stdin(
    js_repo: Repo, run_cli: RunCli, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import shutil

    if not shutil.which("npm"):
        pytest.skip("npm not installed")

    monkeypatch.setenv("XDG_CACHE_HOME", str((tmp_path / "xdg-cache").resolve()))
    # A real npm script wrapper that ignores stdin and always prints diagnostics for working tree.
    js_repo.write(
        "package.json",
        json.dumps(
            {
                "name": "wrapper-demo",
                "scripts": {
                    "lint:json": (
                        'node -e \'console.log(JSON.stringify([{filePath:"src/a.ts",'
                        'source:"WRONG_TEXT",messages:[{ruleId:"no-console",line:1,'
                        'message:"no"}]}]))\''
                    )
                },
            }
        ),
    )
    js_repo.write(".gauntlet.json", json.dumps({"linters": {"eslint": "npm run -s lint:json"}}))
    js_repo.write("src/a.ts", "export const a = 1;\n")
    js_repo.commit("Add npm wrapper script")

    js_repo.write("src/a.ts", "export const a = 2;\n")
    js_repo.git("add", "src/a.ts")
    res = run_cli("gate", "--hook", cwd=js_repo.root)
    assert res.code == 0, res.out + res.err
    assert "rules not checked by the hook: the eslint line does not read stdin" in res.out


def test_sabotage_ignores_vitest_helpers_and_catches_blinded_integration_tests(
    js_repo: Repo, run_cli: RunCli, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("XDG_CACHE_HOME", str((tmp_path / "xdg-cache").resolve()))
    # 1. Vitest helpers (test/setup.ts, test/utils.ts, test/mocks/handlers.ts) are not test-named.
    js_repo.write(".gauntlet.json", json.dumps({"testGlobs": ["src/**/*.test.ts"]}))
    js_repo.write("src/a.test.ts", 'test("a", () => { expect(1).toBe(1); });\n')
    js_repo.write("src/b.test.ts", 'test("b", () => { expect(1).toBe(1); });\n')
    js_repo.write("test/setup.ts", "export const setup = () => {};\n")
    js_repo.write("test/utils.ts", "export const util = () => 1;\n")
    js_repo.write("test/mocks/handlers.ts", "export const handlers = [];\n")
    js_repo.commit("Add Vitest unit tests and non-test helper files")

    ok = run_cli("sabotage", "--json", cwd=js_repo.root)
    assert ok.code == 0, ok.out + ok.err
    assert json.loads(ok.out)["ok"] is True

    # 2. 6 tests/integration/*.test.ts beside 2 tests/unit/*.test.ts -> blinded (2 of 8)!
    js_repo.write(".gauntlet.json", json.dumps({"testGlobs": ["tests/unit/**/*.test.ts"]}))
    for idx in range(2):
        js_repo.write(
            f"tests/unit/u{idx}.test.ts", f'test("u{idx}", () => {{ expect(1).toBe(1); }});\n'
        )
    for idx in range(6):
        js_repo.write(
            f"tests/integration/i{idx}.test.ts",
            f'test("i{idx}", () => {{ expect(1).toBe(1); }});\n',
        )
    for f in ("src/a.test.ts", "src/b.test.ts", "src/cart.test.ts"):
        p = js_repo.root / f
        if p.exists():
            p.unlink()
    js_repo.commit("Add 6 integration tests outside unit testGlobs")

    blinded = run_cli("sabotage", cwd=js_repo.root)
    assert blinded.code == 1
    assert "testGlobs match 2 of 8 test files" in blinded.out


def test_sabotage_e2e_signals_playwright_path_join_and_cypress_folder(
    js_repo: Repo, run_cli: RunCli, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("XDG_CACHE_HOME", str((tmp_path / "xdg-cache").resolve()))
    # 1. Playwright testDir via path.join(__dirname, 'e2e') with custom fixtures import.
    js_repo.write(".gauntlet.json", json.dumps({"testGlobs": ["src/**/*.test.ts"]}))
    js_repo.write(
        "playwright.config.ts",
        'import path from "node:path";\nexport default { testDir: path.join(__dirname, "e2e") };\n',
    )
    for idx in range(5):
        js_repo.write(
            f"e2e/flow_{idx}.spec.ts",
            f'import {{ test, expect }} from "./fixtures";\n'
            f'test("pw {idx}", () => {{ expect(1).toBe(1); }});\n',
        )
    js_repo.write("src/unit.test.ts", 'test("u", () => { expect(1).toBe(1); });\n')
    js_repo.commit("Add Playwright path.join testDir with custom fixtures")

    pw_res = run_cli("sabotage", "--json", cwd=js_repo.root)
    assert pw_res.code == 0, pw_res.out + pw_res.err
    assert json.loads(pw_res.out)["ok"] is True

    # 2. cypress/ folder alone (no playwright.config, no imports) excludes cypress specs.
    (js_repo.root / "playwright.config.ts").unlink()
    for idx in range(5):
        (js_repo.root / f"e2e/flow_{idx}.spec.ts").unlink()
        js_repo.write(
            f"cypress/e2e/spec_{idx}.spec.ts",
            f'it("cy {idx}", () => {{ expect(1).toBe(1); }});\n',
        )
    js_repo.commit("Switch to cypress folder specs")

    cy_res = run_cli("sabotage", "--json", cwd=js_repo.root)
    assert cy_res.code == 0, cy_res.out + cy_res.err
    assert json.loads(cy_res.out)["ok"] is True


def test_gate_caches_and_shows_partial_test_coverage_on_second_run(
    js_repo: Repo, run_cli: RunCli, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("XDG_CACHE_HOME", str((tmp_path / "xdg-cache").resolve()))
    for idx in range(4):
        js_repo.write(f"src/a/u{idx}.test.ts", f'test("a{idx}", () => {{ expect(1).toBe(1); }});\n')
        js_repo.write(f"src/b/u{idx}.test.ts", f'test("b{idx}", () => {{ expect(1).toBe(1); }});\n')
    cart_test = js_repo.root / "src" / "cart.test.ts"
    if cart_test.exists():
        cart_test.unlink()
    js_repo.write(".gauntlet.json", json.dumps({"testGlobs": ["src/a/**/*.test.ts"]}))
    js_repo.commit("Match 4 of 8 tests")
    js_repo.story_branch()
    js_repo.write("src/cart.ts", "export const x = 2;\n")
    js_repo.commit("Touch cart")

    first = run_cli("gate", "--fast", cwd=js_repo.root)
    second = run_cli("gate", "--fast", cwd=js_repo.root)
    assert "testGlobs match 4 of 8 test files" in first.out
    assert "testGlobs match 4 of 8 test files" in second.out
    assert "(cached)" in second.out


def test_hook_merge_budget_allows_both_sides_adding_a_focused_test(
    js_repo: Repo, run_cli: RunCli, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("XDG_CACHE_HOME", str((tmp_path / "xdg-cache").resolve()))
    js_repo.write("src/cart.test.ts", 'test("base", () => { expect(1).toBe(1); });\n')
    js_repo.commit("Base test file with 0 focused tests")

    js_repo.git("switch", "-c", "other")
    js_repo.write(
        "src/cart.test.ts",
        'test("base", () => { expect(1).toBe(1); });\n'
        'test.only("from-other", () => { expect(1).toBe(1); });\n',
    )
    js_repo.commit("Other branch adds 1 focused test")

    js_repo.git("switch", "main")
    js_repo.write(
        "src/cart.test.ts",
        'test("base", () => { expect(1).toBe(1); });\n'
        'test.only("from-main", () => { expect(2).toBe(2); });\n',
    )
    js_repo.commit("Main adds 1 focused test")

    merged = subprocess.run(
        ["git", "merge", "--no-commit", "other"],
        cwd=js_repo.root,
        capture_output=True,
        text=True,
    )
    assert merged.returncode != 0

    # Keeping both parents' focused tests passes; adding a 3rd fails.
    js_repo.write(
        "src/cart.test.ts",
        'test("base", () => { expect(1).toBe(1); });\n'
        'test.only("from-main", () => { expect(2).toBe(2); });\n'
        'test.only("from-other", () => { expect(1).toBe(1); });\n',
    )
    js_repo.git("add", "src/cart.test.ts")
    ok = run_cli("gate", "--hook", cwd=js_repo.root)
    assert ok.code == 0, ok.out + ok.err

    js_repo.write(
        "src/cart.test.ts",
        'test("base", () => { expect(1).toBe(1); });\n'
        'test.only("from-main", () => { expect(2).toBe(2); });\n'
        'test.only("from-other", () => { expect(1).toBe(1); });\n'
        'test.only("from-merge", () => { expect(3).toBe(3); });\n',
    )
    js_repo.git("add", "src/cart.test.ts")
    blocked = run_cli("gate", "--hook", cwd=js_repo.root)
    assert blocked.code == 1
    assert 'focused test "from-merge"' in blocked.out


def test_sabotage_detects_playwright_config_test_dir_and_imports(
    js_repo: Repo, run_cli: RunCli, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("XDG_CACHE_HOME", str((tmp_path / "xdg-cache").resolve()))
    js_repo.write(".gauntlet.json", json.dumps({"testGlobs": ["src/**/*.test.ts"]}))
    js_repo.write("playwright.config.ts", 'export default { testDir: "./tests" };\n')
    for idx in range(5):
        js_repo.write(
            f"tests/flow_{idx}.spec.ts",
            f'import {{ test, expect }} from "@playwright/test";\n'
            f'test("pw {idx}", () => {{ expect(1).toBe(1); }});\n',
        )
    js_repo.write("src/unit.test.ts", 'test("unit", () => { expect(1).toBe(1); });\n')
    js_repo.commit("Add Playwright config testDir specs beside src unit test")

    result = run_cli("sabotage", "--json", cwd=js_repo.root)
    assert result.code == 0, result.out + result.err
    payload = json.loads(result.out)
    assert payload["ok"] is True
    assert "no-skip-only" in payload["proved"]


def test_sabotage_pins_fifty_percent_test_glob_coverage_and_reports_partial(
    js_repo: Repo, run_cli: RunCli, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("XDG_CACHE_HOME", str((tmp_path / "xdg-cache").resolve()))
    for idx in range(2):
        js_repo.write(
            f"src/part_a/u{idx}.test.ts", f'test("a{idx}", () => {{ expect(1).toBe(1); }});\n'
        )
    for idx in range(2):
        js_repo.write(
            f"src/part_b/u{idx}.test.ts", f'test("b{idx}", () => {{ expect(1).toBe(1); }});\n'
        )
    for idx in range(4):
        js_repo.write(
            f"src/part_c/u{idx}.test.ts", f'test("c{idx}", () => {{ expect(1).toBe(1); }});\n'
        )
    cart_test = js_repo.root / "src" / "cart.test.ts"
    if cart_test.exists():
        cart_test.unlink()
    # 2 of 8 matched (25% < 50%) -> must FAIL as blinded.
    js_repo.write(".gauntlet.json", json.dumps({"testGlobs": ["src/part_a/**/*.test.ts"]}))
    js_repo.commit("Match only 2 of 8 unit tests")

    below = run_cli("sabotage", "--json", cwd=js_repo.root)
    assert below.code == 1
    assert "no-skip-only" in json.loads(below.out)["failed"]

    # 4 of 8 matched (50% >= 50%) -> must PASS and report "proved for 4 of 8 test files".
    js_repo.write(".gauntlet.json", json.dumps({"testGlobs": ["src/part_c/**/*.test.ts"]}))
    js_repo.commit("Match 4 of 8 unit tests")

    at_half = run_cli("sabotage", cwd=js_repo.root)
    assert at_half.code == 0, at_half.out + at_half.err
    assert "proved for 4 of 8 test files" in at_half.out
    at_half_json = run_cli("sabotage", "--json", "--force", cwd=js_repo.root)
    assert json.loads(at_half_json.out)["testCoverage"] == {"matched": 4, "total": 8}


def test_hook_ruff_parent_uses_stdin_filename_flag(
    python_repo: Repo, run_cli: RunCli, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from gauntlet.gate.static import linters

    monkeypatch.setenv("XDG_CACHE_HOME", str((tmp_path / "xdg-cache").resolve()))
    python_repo.write(".gauntlet.json", json.dumps({"linters": {"ruff": True}}))
    python_repo.write("src/shop/legacy.py", "import os\n\nX = 1\n")
    python_repo.commit("Add legacy file")

    lines: list[str] = []
    real_run = linters.run_shell_apart

    def recorded(
        line: str,
        cwd: Path,
        keep: list[str] | tuple[str, ...],
        env: dict[str, str] | None = None,
        stdin_bytes: bytes | None = None,
    ) -> object:
        lines.append(line)
        return real_run(line, cwd, keep, env, stdin_bytes)

    monkeypatch.setattr(linters, "run_shell_apart", recorded)

    python_repo.write("src/shop/legacy.py", "import os\n\nX = 2\n")
    python_repo.git("add", "src/shop/legacy.py")
    res = run_cli("gate", "--hook", cwd=python_repo.root)
    assert res.code == 0
    assert any("--stdin-filename" in cmd for cmd in lines)


def test_s4_sabotage_core_probes_restore_directly_without_per_probe_git_reset(
    python_repo: Repo, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from collections.abc import Callable
    from typing import cast

    from gauntlet.core import config

    monkeypatch.setenv("XDG_CACHE_HOME", str((tmp_path / "xdg-cache").resolve()))
    python_repo.write(".gitignore", ".venv/\n__pycache__/\n.gauntlet/\n")
    python_repo.commit("Ignore .gauntlet directory")

    orig_reset = cast(Callable[[Path, str, config.Config], None], sabotage.__dict__["_reset_tree"])
    detect_layout = cast(
        Callable[[Path, str, config.Config], object], sabotage.__dict__["_detect_layout"]
    )
    run_core = cast(
        Callable[[Path, config.Config, str, Path, object], tuple[list[str], list[str]]],
        sabotage.__dict__["_run_core_probes"],
    )
    reset_calls: list[Path] = []

    def spy_reset(tree: Path, base: str, settings: config.Config) -> None:
        reset_calls.append(tree)
        orig_reset(tree, base, settings)

    monkeypatch.setattr(sabotage, "_reset_tree", spy_reset)

    probe_names = (
        "_probe_clean_tree",
        "_probe_secrets",
        "_probe_no_skip_only",
        "_probe_no_suppressions",
        "_probe_checks_unchanged",
        "_probe_plan",
        "_probe_plan_drift",
        "_probe_part_size",
    )
    dirty_before_probe: list[tuple[str, str]] = []

    for attr in probe_names:
        orig_fn = cast(Callable[..., object], sabotage.__dict__[attr])

        def make_wrapper(name: str, fn: Callable[..., object]) -> Callable[..., object]:
            def wrapped(tree: Path, *args: object, **kwargs: object) -> object:
                status = git_ops.git("status", "--porcelain", "--ignored", cwd=tree)
                if status:
                    dirty_before_probe.append((name, status))
                return fn(tree, *args, **kwargs)

            return wrapped

        monkeypatch.setattr(sabotage, attr, make_wrapper(attr, orig_fn))

    # Case 1: repo without a pre-existing .gauntlet.json.
    cfg_none = config.load(python_repo.root)
    base_none = git_ops.resolve_commit(python_repo.root, "HEAD")
    layout_none = detect_layout(python_repo.root, base_none, cfg_none)
    tree_none = git_ops.create_tree(python_repo.root, base_none, "s4-no-cfg", (), ())
    try:
        scratch_none = tmp_path / "scratch-none"
        scratch_none.mkdir()
        proved, failed = run_core(tree_none, cfg_none, base_none, scratch_none, layout_none)
        assert proved == list(sabotage.CORE_CHECKS)
        assert failed == []
        assert len(reset_calls) <= 1, f"expected <= 1 _reset_tree call, got {len(reset_calls)}"
        assert dirty_before_probe == []
        assert git_ops.git("status", "--porcelain", "--ignored", cwd=tree_none) == ""
        assert not (tree_none / ".gauntlet.json").exists()
        assert not (tree_none / ".gauntlet").exists()
    finally:
        git_ops.remove_tree(python_repo.root, "s4-no-cfg", ())

    # Case 2: repo with a pre-existing .gauntlet.json.
    orig_cfg = json.dumps({"maxDiffLines": 400}) + "\n"
    python_repo.write(".gauntlet.json", orig_cfg)
    python_repo.commit("Add pre-existing .gauntlet.json")
    reset_calls.clear()
    dirty_before_probe.clear()

    cfg_with = config.load(python_repo.root)
    base_with = git_ops.resolve_commit(python_repo.root, "HEAD")
    layout_with = detect_layout(python_repo.root, base_with, cfg_with)
    tree_with = git_ops.create_tree(python_repo.root, base_with, "s4-with-cfg", (), ())
    try:
        scratch_with = tmp_path / "scratch-with"
        scratch_with.mkdir()
        proved, failed = run_core(tree_with, cfg_with, base_with, scratch_with, layout_with)
        assert proved == list(sabotage.CORE_CHECKS)
        assert failed == []
        assert len(reset_calls) <= 1, f"expected <= 1 _reset_tree call, got {len(reset_calls)}"
        assert dirty_before_probe == []
        assert git_ops.git("status", "--porcelain", "--ignored", cwd=tree_with) == ""
        assert (tree_with / ".gauntlet.json").read_text(encoding="utf-8") == orig_cfg
        assert not (tree_with / ".gauntlet").exists()
    finally:
        git_ops.remove_tree(python_repo.root, "s4-with-cfg", ())


def test_sabotage_sandbox_restores_double_writes_and_prunes_nested_dirs_on_error(
    tmp_path: Path,
) -> None:
    from collections.abc import Callable
    from contextlib import AbstractContextManager
    from typing import cast

    sandboxed = cast(
        Callable[[Path], AbstractContextManager[None]], sabotage.__dict__["_sandboxed"]
    )
    write_in = cast(Callable[[Path, str, str], None], sabotage.__dict__["_write_in"])

    existing = tmp_path / "kept" / "file.txt"
    existing.parent.mkdir(parents=True)
    existing.write_text("original\n", encoding="utf-8")

    with pytest.raises(RuntimeError, match="boom"), sandboxed(tmp_path):
        write_in(tmp_path, "kept/file.txt", "first-edit\n")
        write_in(tmp_path, "kept/file.txt", "second-edit\n")
        write_in(tmp_path, "kept/new_sibling.txt", "temp\n")
        write_in(tmp_path, "kept/already_gone.txt", "gone\n")
        (tmp_path / "kept" / "already_gone.txt").unlink()
        write_in(tmp_path, "nested/deep/created.txt", "temp\n")
        raise RuntimeError("boom")

    assert existing.read_text(encoding="utf-8") == "original\n"
    assert not (tmp_path / "kept" / "new_sibling.txt").exists()
    assert (tmp_path / "kept").is_dir()
    assert not (tmp_path / "nested").exists()


def _py_shell(code: str) -> str:
    return f"{shlex.quote(sys.executable)} -c {shlex.quote(code)}"


def _hook_dead_code(out: str) -> tuple[dict[str, object], dict[str, object] | None]:
    from typing import cast

    payload = cast(dict[str, object], json.loads(out))
    checks = cast(list[dict[str, object]], payload["checks"])
    found = next((check for check in checks if check["name"] == "dead-code"), None)
    return payload, found


def test_s32_hook_runs_dead_code_on_staged_code_and_manifest_changes_and_blocks_failures(
    python_repo: Repo, run_cli: RunCli, tmp_path: Path
) -> None:
    fail_cmd = _py_shell("import sys; print('unused function dead_fn'); sys.exit(3)")
    pass_cmd = _py_shell("import sys; sys.exit(0)")
    marker = tmp_path / "dead_code_marker"
    marker_cmd = _py_shell(
        f"from pathlib import Path; Path({str(marker)!r}).write_text('ran', encoding='utf-8')"
    )

    python_repo.write(".gauntlet.json", json.dumps({"commands": {"deadCode": fail_cmd}}))
    python_repo.write("src/shop/caller.py", "CALLER = 1\n")
    python_repo.write("src/shop/cached_only.py", "CACHED = 1\n")
    python_repo.commit("Configure deadCode and add caller modules")

    # 1. Staged source file fails dead-code with output tail, then passes once fixed.
    python_repo.write("src/shop/cart.py", "def total(x: int) -> int:\n    return x\n")
    python_repo.git("add", "src/shop/cart.py")
    blocked = run_cli("gate", "--hook", "--json", cwd=python_repo.root)
    assert blocked.code == 1, blocked.out + blocked.err
    payload, dead = _hook_dead_code(blocked.out)
    assert payload["ok"] is False
    assert dead is not None
    assert dead["status"] == "fail"
    assert "3" in str(dead["detail"])
    assert "unused function dead_fn" in str(dead.get("output", ""))

    python_repo.write(".gauntlet.json", json.dumps({"commands": {"deadCode": pass_cmd}}))
    python_repo.git("add", ".gauntlet.json", "src/shop/cart.py")
    fixed = run_cli("gate", "--hook", "--json", cwd=python_repo.root)
    assert fixed.code == 0, fixed.out + fixed.err
    payload_ok, dead_ok = _hook_dead_code(fixed.out)
    assert payload_ok["ok"] is True
    assert dead_ok is not None
    assert dead_ok["status"] == "pass"
    python_repo.commit("Commit passing source change")

    # 2. Staged test file, manifest file, and deleted caller all trigger dead-code.
    python_repo.write(".gauntlet.json", json.dumps({"commands": {"deadCode": fail_cmd}}))
    python_repo.commit("Restore failing deadCode")

    python_repo.write("tests/test_extra.py", "def test_placeholder() -> None:\n    assert True\n")
    python_repo.git("add", "tests/test_extra.py")
    test_res = run_cli("gate", "--hook", "--json", cwd=python_repo.root)
    assert test_res.code == 1
    assert (_hook_dead_code(test_res.out)[1] or {}).get("status") == "fail"
    python_repo.git("reset", "HEAD", "tests/test_extra.py")
    (python_repo.root / "tests/test_extra.py").unlink()

    pyproject = python_repo.root / "pyproject.toml"
    pyproject.write_text(pyproject.read_text(encoding="utf-8") + "\n# trigger\n", encoding="utf-8")
    python_repo.git("add", "pyproject.toml")
    manifest_res = run_cli("gate", "--hook", "--json", cwd=python_repo.root)
    assert manifest_res.code == 1
    assert (_hook_dead_code(manifest_res.out)[1] or {}).get("status") == "fail"
    python_repo.git("reset", "HEAD", "pyproject.toml")
    python_repo.git("checkout", "--", "pyproject.toml")

    python_repo.git("rm", "src/shop/caller.py")
    deleted_res = run_cli("gate", "--hook", "--json", cwd=python_repo.root)
    assert deleted_res.code == 1
    assert (_hook_dead_code(deleted_res.out)[1] or {}).get("status") == "fail"
    python_repo.git("reset", "HEAD", "src/shop/caller.py")
    python_repo.git("checkout", "--", "src/shop/caller.py")

    # 3. git rm --cached with file still on disk fails dead-code before running commands.deadCode.
    python_repo.write(".gauntlet.json", json.dumps({"commands": {"deadCode": marker_cmd}}))
    python_repo.commit("Configure marker deadCode")
    python_repo.git("rm", "--cached", "src/shop/cached_only.py")
    assert (python_repo.root / "src/shop/cached_only.py").exists()

    cached_res = run_cli("gate", "--hook", "--json", cwd=python_repo.root)
    assert cached_res.code == 1, cached_res.out + cached_res.err
    cached_payload, cached_dead = _hook_dead_code(cached_res.out)
    assert cached_payload["ok"] is False
    assert cached_dead is not None
    assert cached_dead["status"] == "fail"
    assert "src/shop/cached_only.py" in str(cached_dead["detail"])
    assert "on disk" in str(cached_dead["detail"]).lower()
    assert not marker.exists()

    (python_repo.root / "src/shop/cached_only.py").unlink()
    after_unlink = run_cli("gate", "--hook", "--json", cwd=python_repo.root)
    assert after_unlink.code == 0, after_unlink.out + after_unlink.err
    assert (_hook_dead_code(after_unlink.out)[1] or {}).get("status") == "pass"
    assert marker.exists()


def test_s33_hook_is_backwards_compatible_and_skips_dead_code_for_docs_only(
    python_repo: Repo, run_cli: RunCli, tmp_path: Path
) -> None:
    python_repo.write("src/shop/cart.py", "def total(x: int) -> int:\n    return x + 1\n")
    python_repo.git("add", "src/shop/cart.py")
    without_cfg = run_cli("gate", "--hook", "--json", cwd=python_repo.root)
    assert without_cfg.code == 0, without_cfg.out + without_cfg.err
    payload_no_cfg, dead_no_cfg = _hook_dead_code(without_cfg.out)
    assert payload_no_cfg["ok"] is True
    assert dead_no_cfg is None
    python_repo.commit("Commit source change without deadCode configured")

    marker = tmp_path / "should_not_run"
    fail_marker_cmd = _py_shell(
        f"import sys; from pathlib import Path; "
        f"Path({str(marker)!r}).write_text('ran', encoding='utf-8'); sys.exit(1)"
    )
    python_repo.write(".gauntlet.json", json.dumps({"commands": {"deadCode": fail_marker_cmd}}))
    python_repo.commit("Configure failing marker deadCode")

    python_repo.write("README.md", "# Docs only\n")
    python_repo.git("add", "README.md")
    docs_only = run_cli("gate", "--hook", "--json", cwd=python_repo.root)
    assert docs_only.code == 0, docs_only.out + docs_only.err
    payload_docs, dead_docs = _hook_dead_code(docs_only.out)
    assert payload_docs["ok"] is True
    assert dead_docs is not None
    assert dead_docs["status"] == "pass"
    assert not marker.exists()
