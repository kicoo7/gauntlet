from pathlib import Path

from gauntlet.core import config, git_ops, models, spike
from gauntlet.gate import gate, gate_checks
from gauntlet.gate.protocol.plan import Part, Scenario, Task, parse
from tests.conftest import Repo, RunCli

ROOT = Path(__file__).parents[2]
PLAN_SKILL_PATH = ROOT / "skills" / "gauntlet-plan" / "SKILL.md"
README_PATH = ROOT / "README.md"


def _section(text: str, heading: str) -> str:
    lines = text.splitlines()
    if heading not in lines:
        return ""
    start = lines.index(heading) + 1
    end = next((i for i in range(start, len(lines)) if lines[i].startswith("## ")), len(lines))
    return "\n".join(lines[start:end])


def _model_names() -> set[str]:
    values = models.load().values
    return {
        value.lower()
        for key, value in values.items()
        if key[0] == "families" and key[-1] in ("model", "prefix") and isinstance(value, str)
    }


def test_s8_clean_tree_fails_on_open_spike_for_current_branch_only(
    python_repo: Repo, run_cli: RunCli, tmp_path: Path
) -> None:
    assert gate.CHECKS[0] == "clean-tree"
    assert gate.ONLY[: len(gate.CHECKS)] == gate.CHECKS
    assert not any("spike" in name for name in (*gate.CHECKS, *gate.ONLY))

    root = python_repo.root
    base = python_repo.head()
    python_repo.story_branch("feat/story-a")
    python_repo.write(python_repo.source, "VALUE = 2\n")
    python_repo.commit("Update source on story-a")

    before = run_cli("gate", "--only", "clean-tree", cwd=root)
    assert before.code == 0, before.err
    assert before.out == "PASS clean-tree: nothing uncommitted or untracked\n"

    settings = config.load(root)
    record = spike.start(root, settings, "probe-auth")
    assert record.slug == "probe-auth"
    assert record.worktree.is_dir()

    failed = run_cli("gate", "--only", "clean-tree", cwd=root)
    assert failed.code == 1
    assert failed.out.startswith("FAIL clean-tree:")
    assert "probe-auth" in failed.out
    assert "gauntlet-next spike finish" in failed.out
    assert failed.next_lines
    assert "gauntlet-next spike finish" in failed.next_lines[0]
    assert "abort" in failed.next_lines[0]

    python_repo.git("checkout", "-b", "feat/story-b", base)
    python_repo.write(python_repo.source, "VALUE = 3\n")
    python_repo.commit("Update source on story-b")
    other_branch = run_cli("gate", "--only", "clean-tree", cwd=root)
    assert other_branch.code == 0, other_branch.err
    assert other_branch.out == "PASS clean-tree: nothing uncommitted or untracked\n"

    python_repo.git("checkout", "feat/story-a")
    python_repo.git("checkout", "--detach", "HEAD")
    assert git_ops.current_branch(root) is None
    detached_ctx = gate_checks.context(root, settings, base, tmp_path / "scratch-detached")
    detached_res = gate_checks.clean_tree(detached_ctx)
    assert detached_res.status == "pass"

    python_repo.git("checkout", "feat/story-a")
    finished = run_cli("spike", "finish", "probe-auth", "--summary", "Verified auth flow", cwd=root)
    assert finished.code == 0, finished.err

    after_finish = run_cli("gate", "--only", "clean-tree", cwd=root)
    assert after_finish.code == 0, after_finish.err
    assert after_finish.out == "PASS clean-tree: nothing uncommitted or untracked\n"

    aborted_rec = spike.start(root, settings, "probe-abort")
    assert aborted_rec.slug == "probe-abort"
    failed_again = run_cli("gate", "--only", "clean-tree", cwd=root)
    assert failed_again.code == 1
    assert "probe-abort" in failed_again.out

    aborted = run_cli("spike", "finish", "probe-abort", "--abort", cwd=root)
    assert aborted.code == 0, aborted.err

    after_abort = run_cli("gate", "--only", "clean-tree", cwd=root)
    assert after_abort.code == 0, after_abort.err
    assert after_abort.out == "PASS clean-tree: nothing uncommitted or untracked\n"


def test_s9_gauntlet_plan_skill_and_readme_document_spike_workflow() -> None:
    skill_text = PLAN_SKILL_PATH.read_text(encoding="utf-8")
    skill_lines = skill_text.splitlines()
    assert 0 < len(skill_lines) <= 60

    skill_lower = skill_text.lower()
    named_models = sorted(name for name in _model_names() if name in skill_lower)
    assert named_models == []

    written = skill_text.split("````markdown\n")[1].split("````")[0]
    found = parse(written)
    assert found.branch == "<prefix>/<slug>"
    assert found.sections == {"problem", "boundaries", "scenarios", "tasks", "ledger"}
    assert found.scenarios == (Scenario("S1", "S1 — <happy path>", False),)
    assert found.parts == (Part(1, "<what this pull request delivers>", ("S1",)),)
    assert found.tasks == (
        Task(
            "TASK-01",
            "Commit failing scenario tests",
            ("S1",),
            change=("<test files only>",),
            read=("<files>",),
            part=1,
        ),
    )

    assert "stage 0" in skill_lower
    assert "context ladder" in skill_lower
    assert "memory recall --role planner" in skill_text
    assert "episode list" in skill_text
    assert ".gauntlet/setup.md" in skill_text
    assert ".gauntlet.json" in skill_text
    assert "unit test" in skill_lower
    assert "skip stage 1" in skill_lower

    assert "stage 1" in skill_lower
    assert "gauntlet-planner" in skill_text
    assert "blocked" in skill_lower
    assert "orchestrator" in skill_lower
    assert "spike start" in skill_text
    assert "spike finish" in skill_text
    assert "subagent" in skill_lower
    assert "500" in skill_text

    readme = README_PATH.read_text(encoding="utf-8")
    works = _section(readme, "## What works today").replace("\\|", "|")
    assert "gauntlet-next spike" in works
    assert "start" in works and "status" in works and "finish" in works

    assert "`spikeMaxMinutes` | `10`" in readme
    assert "`spikeMaxTurns` | `15`" in readme
    assert "`spikeMaxProbes` | `3`" in readme

    gate_section = _section(readme, "## The gate")
    clean_tree_line = next(
        (line for line in gate_section.splitlines() if line.startswith("| `clean-tree` |")),
        "",
    )
    assert clean_tree_line
    assert "spike" in clean_tree_line.lower()
