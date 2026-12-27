import json
from pathlib import Path

from gauntlet.core import approvals, config, git_ops
from gauntlet.gate import check_files, gate_checks
from gauntlet.gate.protocol import memory_check
from gauntlet.gate.testing.anticheat import Scope
from tests.conftest import Repo
from tests.stories import publish, story

LESSONS = memory_check.LESSONS
EPISODES = memory_check.EPISODES

BASE_LESSONS = (
    "# Lessons\n\n"
    "## [ARCHITECTURE] Bounds\n"
    "- Keep CI real.\n\n"
    "## [PITFALL] Traps\n"
    "- Trap one.\n"
    "- Trap two.\n"
)


def _ep(branch: str, part: int = 1, lessons: list[str] | None = None) -> str:
    return json.dumps(
        {
            "v": 1,
            "branch": branch,
            "part": part,
            "task_type": "feature",
            "files": ["src/cart.ts"],
            "outcome": "pass",
            "episodes_raw": 1,
            "changes": 0,
            "lessons": lessons if lessons is not None else ["l1"],
            "prs": [],
        },
        sort_keys=True,
    )


def _scope(repo: Repo, tmp_path: Path, approved: frozenset[str] = frozenset()) -> Scope:
    settings = config.load(repo.root)
    base = git_ops.base_commit(repo.root, "main")
    ctx = gate_checks.context(repo.root, settings, base, tmp_path / "scratch")
    return Scope(ctx, approved)


def test_memory_check_skip_when_absent_and_pass_when_valid(js_repo: Repo, tmp_path: Path) -> None:
    story(js_repo, {"src/cart.ts": "export const a = 1;\n"})
    res = memory_check.check(_scope(js_repo, tmp_path), "feat/story", 1)
    assert (res.name, res.status, res.detail) == ("repo-memory", "skip", "no repo memory files")

    js_repo.write(LESSONS, BASE_LESSONS)
    js_repo.write(EPISODES, _ep("feat/story", 1) + "\n")
    ok = memory_check.check(_scope(js_repo, tmp_path), "feat/story", 1)
    assert ok.status == "pass"
    assert ok.detail == "repo memory valid and append-only"


def test_memory_check_hard_fails_dir_file_dups_and_symlinks(js_repo: Repo, tmp_path: Path) -> None:
    story(js_repo, {"src/cart.ts": "export const a = 1;\n"})

    # .gauntlet/memory as a regular file instead of directory
    js_repo.write(".gauntlet/memory", "not a dir\n")
    res_file = memory_check.check(_scope(js_repo, tmp_path), "feat/story", 1, waive_edits=True)
    assert res_file.status == "fail"
    assert "must be a directory" in res_file.detail
    (js_repo.root / ".gauntlet/memory").unlink()

    # lessons.md as a directory instead of regular file
    (js_repo.root / LESSONS).mkdir(parents=True)
    res_dir = memory_check.check(_scope(js_repo, tmp_path), "feat/story", 1, waive_edits=True)
    assert res_dir.status == "fail"
    assert "must be a regular file" in res_dir.detail
    (js_repo.root / LESSONS).rmdir()

    # Duplicate (branch, part) keys in episodes.jsonl hard-fail even with waive_edits=True
    dup_text = _ep("feat/story", 1, ["a"]) + "\n" + _ep("feat/story", 1, ["b"]) + "\n"
    js_repo.write(EPISODES, dup_text)
    res_dup = memory_check.check(_scope(js_repo, tmp_path), "feat/story", 1, waive_edits=True)
    assert res_dup.status == "fail"
    assert "duplicate (branch, part)" in res_dup.detail
    assert "feat/story part 1" in res_dup.detail
    assert "[memory-edit:" not in res_dup.detail
    (js_repo.root / EPISODES).unlink()

    # Symlink at .gauntlet itself hard-fails
    (js_repo.root / ".gauntlet/memory").rmdir()
    (js_repo.root / ".gauntlet").rmdir()
    outside = tmp_path / "outside-gauntlet"
    outside.mkdir()
    (js_repo.root / ".gauntlet").symlink_to(outside)
    res_sym = memory_check.check(_scope(js_repo, tmp_path), "feat/story", 1, waive_edits=True)
    assert res_sym.status == "fail"
    assert ".gauntlet must not be a symlink" in res_sym.detail


def test_memory_check_deletions_waive_edits_detached_and_corrupt_base(
    js_repo: Repo, tmp_path: Path
) -> None:
    publish(
        js_repo,
        {
            LESSONS: BASE_LESSONS,
            EPISODES: _ep("feat/prior", 1) + "\n",
        },
    )
    story(js_repo, {"src/cart.ts": "export const a = 1;\n"})

    # Deleting both files fails with both memory-edit approval IDs.
    (js_repo.root / LESSONS).unlink()
    (js_repo.root / EPISODES).unlink()
    (js_repo.root / ".gauntlet/memory").rmdir()
    res_del = memory_check.check(_scope(js_repo, tmp_path), "feat/story", 1)
    assert res_del.status == "fail"
    assert f"[memory-edit:{LESSONS}]" in res_del.detail
    assert f"[memory-edit:{EPISODES}]" in res_del.detail

    # waive_edits=True waives approvable edit/deletion violations cleanly.
    res_waived = memory_check.check(_scope(js_repo, tmp_path), "feat/story", 1, waive_edits=True)
    assert res_waived.status == "pass"
    assert "waived" in res_waived.detail

    # Restore valid lessons & episodes; test detached HEAD (branch=None) adding new row fails.
    js_repo.write(LESSONS, BASE_LESSONS)
    js_repo.write(EPISODES, _ep("feat/prior", 1) + "\n" + _ep("feat/story", 1) + "\n")
    res_detached = memory_check.check(_scope(js_repo, tmp_path), None, 1)
    assert res_detached.status == "fail"
    assert f"[memory-edit:{EPISODES}]" in res_detached.detail

    # Detached HEAD leaving base episodes unchanged passes.
    js_repo.write(EPISODES, _ep("feat/prior", 1) + "\n")
    assert memory_check.check(_scope(js_repo, tmp_path), None, 1).status == "pass"

    # Valid part in valid_parts passes; part outside valid_parts fails.
    js_repo.write(EPISODES, _ep("feat/prior", 1) + "\n" + _ep("feat/story", 2) + "\n")
    assert (
        memory_check.check(_scope(js_repo, tmp_path), "feat/story", 1, valid_parts=(1, 2)).status
        == "pass"
    )
    bad_part = memory_check.check(_scope(js_repo, tmp_path), "feat/story", 1, valid_parts=(1,))
    assert bad_part.status == "fail"
    assert "feat/story part 2" in bad_part.detail

    # Blank lines in episodes.jsonl and corrupt base text are handled safely via public check().
    assert approvals.is_approvable(f"memory-edit:{LESSONS}")
    assert not approvals.is_approvable("memory-edit:")
    assert not approvals.is_approvable("memory-edit: bad")
    assert check_files.kind(LESSONS, ("rules",)) is None
    assert check_files.kind(EPISODES, ("rules",)) is None
    assert git_ops.is_gauntlet_artifact(LESSONS)
    assert git_ops.is_gauntlet_artifact(EPISODES)
    assert not git_ops.is_gauntlet_artifact(".gauntlet/memory/other.md")


def test_memory_check_handles_corrupt_base_episodes(js_repo: Repo, tmp_path: Path) -> None:
    publish(js_repo, {EPISODES: "not-valid-json\n"})
    story(js_repo, {EPISODES: "\n" + _ep("feat/story", 1) + "\n\n"})
    res = memory_check.check(_scope(js_repo, tmp_path), "feat/story", 1)
    assert res.status == "pass"


def test_memory_check_handles_blank_lines_in_base_episodes(js_repo: Repo, tmp_path: Path) -> None:
    publish(js_repo, {EPISODES: "\n" + _ep("feat/prior", 1) + "\n\n"})
    story(js_repo, {EPISODES: _ep("feat/prior", 1) + "\n" + _ep("feat/story", 1) + "\n"})
    res_blank = memory_check.check(_scope(js_repo, tmp_path), "feat/story", 1)
    assert res_blank.status == "pass"


def test_memory_check_handles_deleted_memory_directory(js_repo: Repo, tmp_path: Path) -> None:
    import shutil

    publish(js_repo, {LESSONS: BASE_LESSONS})
    story(js_repo, {"src/cart.ts": "export const x = 2;\n"})
    shutil.rmtree(js_repo.root / ".gauntlet" / "memory")
    js_repo.commit("Delete entire memory directory")
    assert not (js_repo.root / ".gauntlet" / "memory").exists()
    res = memory_check.check(_scope(js_repo, tmp_path), "feat/cart", 1)
    assert res.status == "fail"
    assert f"[memory-edit:{LESSONS}]" in res.detail
    waived = memory_check.check(_scope(js_repo, tmp_path), "feat/cart", 1, waive_edits=True)
    assert waived.status == "pass"


def test_memory_check_catches_git_mv_rename_of_memory_folder_and_single_file(
    js_repo: Repo, tmp_path: Path
) -> None:
    publish(js_repo, {LESSONS: BASE_LESSONS, EPISODES: _ep("feat/prior", 1) + "\n"})
    js_repo.story_branch("feat/cart")
    (js_repo.root / "tests" / "fixtures").mkdir(parents=True, exist_ok=True)
    js_repo.git("mv", ".gauntlet/memory", "tests/fixtures/memory")
    js_repo.commit("Rename memory directory away")

    res = memory_check.check(_scope(js_repo, tmp_path / "both"), "feat/cart", 1)
    assert res.status == "fail"
    assert f"[memory-edit:{LESSONS}]" in res.detail
    assert f"[memory-edit:{EPISODES}]" in res.detail
    waived = memory_check.check(
        _scope(js_repo, tmp_path / "both-waive"), "feat/cart", 1, waive_edits=True
    )
    assert waived.status == "pass"


def test_memory_check_catches_git_mv_rename_of_lessons_only_base(
    js_repo: Repo, tmp_path: Path
) -> None:
    publish(js_repo, {LESSONS: BASE_LESSONS})
    js_repo.story_branch("feat/cart")
    (js_repo.root / "tests" / "fixtures").mkdir(parents=True, exist_ok=True)
    js_repo.git("mv", LESSONS, "tests/fixtures/lessons.md")
    js_repo.commit("Rename only lessons.md away")

    res = memory_check.check(_scope(js_repo, tmp_path / "one"), "feat/cart", 1)
    assert res.status == "fail"
    assert f"[memory-edit:{LESSONS}]" in res.detail
    waived = memory_check.check(
        _scope(js_repo, tmp_path / "one-waive"), "feat/cart", 1, waive_edits=True
    )
    assert waived.status == "pass"


def test_memory_check_preserves_valid_base_rows_when_base_has_a_junk_line(
    js_repo: Repo, tmp_path: Path
) -> None:
    publish(js_repo, {EPISODES: _ep("feat/prior", 1) + "\nnot-valid-json\n"})
    story(js_repo, {EPISODES: ""})

    wiped = memory_check.check(_scope(js_repo, tmp_path / "wiped"), "feat/cart", 1)
    assert wiped.status == "fail"
    assert f"[memory-edit:{EPISODES}]" in wiped.detail

    js_repo.write(EPISODES, _ep("feat/prior", 1) + "\n")
    cleaned = memory_check.check(_scope(js_repo, tmp_path / "cleaned"), "feat/cart", 1)
    assert cleaned.status == "pass"


def test_memory_check_allows_appending_after_base_line_with_trailing_spaces(
    js_repo: Repo, tmp_path: Path
) -> None:
    spaced_base = "# Lessons\n\n## [PITFALL] Traps\n- Keep CRAP low.   \n"
    publish(js_repo, {LESSONS: spaced_base})
    story(js_repo, {LESSONS: spaced_base + "- New bullet.\n"})

    res = memory_check.check(_scope(js_repo, tmp_path / "spaced"), "feat/cart", 1)
    assert res.status == "pass"


def test_memory_check_rejects_fifo_without_hanging(js_repo: Repo, tmp_path: Path) -> None:
    import os

    publish(js_repo, {LESSONS: BASE_LESSONS})
    story(js_repo, {"src/cart.ts": "export const y = 1;\n"})
    (js_repo.root / LESSONS).unlink()
    os.mkfifo(js_repo.root / LESSONS)
    try:
        res = memory_check.check(_scope(js_repo, tmp_path / "fifo"), "feat/cart", 1)
        assert res.status == "fail"
        assert "must be a regular file" in res.detail
    finally:
        (js_repo.root / LESSONS).unlink()
