from pathlib import Path

from gauntlet import cli
from gauntlet.agents.shared import roles
from gauntlet.memory import episodes, recall, repo_memory
from gauntlet.memory.episodes import Episode
from tests.conftest import FakeTime, Repo, RunCli
from tests.stories import BRANCH


def _seed_memory_and_episode(repo: Repo, at: float) -> None:
    repo.story_branch(BRANCH)
    repo.write(
        ".gauntlet/memory/lessons.md",
        "## [PITFALL]\n- Guard src/app.py on empty input.\n\n## [CONSTRAINT]\n- Keep CRAP <= 6.\n",
    )
    repo_memory.upsert_compacted(
        repo.root,
        repo_memory.CompactedEpisode(
            branch="fix/app-null",
            part=1,
            task_type="bugfix",
            files=("src/app.py",),
            outcome="pass",
            episodes_raw=2,
            changes=0,
            lessons=("Check empty input in app.py",),
        ),
    )
    repo_memory.upsert_compacted(
        repo.root,
        repo_memory.CompactedEpisode(
            branch="feat/other",
            part=1,
            task_type="feature",
            files=("src/other.py",),
            outcome="pass",
            episodes_raw=1,
            changes=0,
            lessons=("Other lesson",),
        ),
    )
    head = repo.commit("Seed repo memory")
    episodes.add_episode(
        repo.root,
        Episode(at, BRANCH, 1, "coder", "TASK-01", "handle empty list", "fail", "IndexError", head),
        10,
    )


def test_s616_prompt_with_context_stitches_recall_and_validates_flags(
    js_repo: Repo, tmp_path: Path, fake_time: FakeTime, run_cli: RunCli
) -> None:
    assert callable(cli.build_parser)
    _seed_memory_and_episode(js_repo, fake_time.at)

    res = run_cli("prompt", "coder", "--with-context", "--path", "src/app.py", cwd=js_repo.root)
    assert res.code == 0, res.err
    expected_ctx = recall.for_role(js_repo.root, "coder", ["src/app.py"])
    assert expected_ctx
    assert "Guard src/app.py on empty input." in expected_ctx
    assert "handle empty list" in expected_ctx
    assert "src/other.py" not in expected_ctx
    assert res.out == f"{roles.read_prompt('coder')}\n\n---\n\n{expected_ctx}"
    assert "\x1b" not in res.out
    assert len(res.next_lines) == 1

    # Repeatable --path and flag-before-role ordering work cleanly on Python 3.12+.
    multi = run_cli(
        "prompt",
        "coder",
        "--with-context",
        "--path",
        "src/app.py",
        "--path",
        "src/other.py",
        cwd=js_repo.root,
    )
    assert multi.code == 0, multi.err
    multi_ctx = recall.for_role(js_repo.root, "coder", ["src/app.py", "src/other.py"])
    assert "src/other.py" in multi_ctx
    assert multi.out == f"{roles.read_prompt('coder')}\n\n---\n\n{multi_ctx}"

    # Role scoping is respected (code-reviewer receives lessons, not Story Episodes).
    rev = run_cli("prompt", "code-reviewer", "--with-context", cwd=js_repo.root)
    assert rev.code == 0, rev.err
    rev_ctx = recall.for_role(js_repo.root, "code-reviewer", [])
    assert rev.out == f"{roles.read_prompt('code-reviewer')}\n\n---\n\n{rev_ctx}"
    assert "## Story Episodes" not in rev.out

    reordered = run_cli(
        "prompt", "--with-context", "coder", "--path", "src/app.py", cwd=js_repo.root
    )
    assert reordered.code == 0 and reordered.out == res.out

    # Omitting --with-context works outside git and stays byte-identical to roles.read_prompt.
    outside = tmp_path / "outside"
    outside.mkdir()
    plain = run_cli("prompt", "coder", cwd=outside)
    assert plain.code == 0 and plain.out == roles.read_prompt("coder")

    # --with-context outside a git repo fails closed.
    outside_ctx = run_cli("prompt", "coder", "--with-context", cwd=outside)
    assert outside_ctx.code == 2 and outside_ctx.out == ""

    # --path without --with-context raises UsageError (exit 2).
    bad = run_cli("prompt", "coder", "--path", "src/app.py", cwd=js_repo.root)
    assert bad.code == 2
    assert bad.out == ""
    assert "--with-context" in bad.err
    assert len(bad.next_lines) == 1

    # Abbreviated flags are rejected (allow_abbrev=False).
    assert run_cli("prompt", "coder", "--with-c", cwd=js_repo.root).code == 2
    assert (
        run_cli("prompt", "coder", "--with-context", "--pat", "src/app.py", cwd=js_repo.root).code
        == 2
    )


def test_s616_prompt_with_context_omits_separator_when_recall_is_empty(
    python_repo: Repo, run_cli: RunCli
) -> None:
    res = run_cli("prompt", "code-reviewer", "--with-context", cwd=python_repo.root)
    assert res.code == 0, res.err
    assert res.out == roles.read_prompt("code-reviewer")
    assert "\n\n---\n\n" not in res.out
