import json
import shutil
from pathlib import Path

import pytest

from gauntlet import cli
from gauntlet.core import brand, config, git_ops, spike
from gauntlet.core.config import Memory
from gauntlet.core.errors import UsageError
from gauntlet.memory import commands, episodes, lint_candidates, repo_memory, retro
from gauntlet.memory.episodes import Episode, Handoff, SpikeEpisode
from tests.conftest import FakeTime, Repo, RunCli, run_git
from tests.stories import write_plan


def _spike_ep(
    *,
    slug: str = "probe-api",
    outcome: str = "verified",
    summary: str = "Verified API shape",
    branch: str = "feat/spike-edges",
    part: int = 1,
    at: float = 100.0,
) -> SpikeEpisode:
    return SpikeEpisode(
        at=at,
        branch=branch,
        part=part,
        slug=slug,
        outcome=outcome,
        summary=summary,
        head="a" * 40,
    )


def test_spike_episode_serialization_validation_and_parse_errors(python_repo: Repo) -> None:
    python_repo.story_branch("feat/spike-edges")
    root = python_repo.root
    mem = Memory(handoff_chars=20)

    exact = _spike_ep(summary="x" * 20)
    episodes.add_spike(root, exact, mem)
    aborted = _spike_ep(slug="probe-drop", outcome="aborted", summary="aborted", part=2, at=101.0)
    episodes.add_spike(root, aborted, mem)

    raw_lines = episodes.store_file(root).read_text(encoding="utf-8").splitlines()
    assert raw_lines[0] == json.dumps(exact.to_dict(), sort_keys=True)
    stored = episodes.read_all(root)
    assert stored == [exact, aborted]
    assert exact.to_dict() == {
        "v": 1,
        "kind": "spike",
        "at": 100.0,
        "branch": "feat/spike-edges",
        "part": 1,
        "slug": "probe-api",
        "outcome": "verified",
        "summary": "x" * 20,
        "head": "a" * 40,
    }
    assert episodes.digest(stored, 500) == [
        "[spike p2 probe-drop aborted] aborted",
        f"[spike p1 probe-api verified] {'x' * 20}",
    ]
    assert episodes.verified(stored) == stored

    with pytest.raises(UsageError, match="not a valid spike slug"):
        episodes.add_spike(root, _spike_ep(slug="BadSlug"), mem)
    with pytest.raises(UsageError, match="outcome must be one of verified, aborted"):
        episodes.add_spike(root, _spike_ep(outcome="pass"), mem)
    with pytest.raises(UsageError, match="non-empty and <= 20 chars"):
        episodes.add_spike(root, _spike_ep(summary="   "), mem)
    with pytest.raises(UsageError, match="non-empty and <= 20 chars"):
        episodes.add_spike(root, _spike_ep(summary="x" * 21), mem)

    store = episodes.store_file(root)
    for bad_row, pattern in (
        ({"v": 1, "kind": ["unhashable"]}, "'try', 'handoff', or 'spike'"),
        ({"v": 1, "kind": "unknown"}, "'try', 'handoff', or 'spike'"),
        ({**exact.to_dict(), "outcome": "pass"}, "verified, aborted"),
        ({**exact.to_dict(), "summary": ""}, "field 'summary'"),
        ({**exact.to_dict(), "slug": ""}, "field 'slug'"),
        ({**exact.to_dict(), "part": 0}, "field 'part'"),
    ):
        store.write_text(json.dumps(bad_row) + "\n", encoding="utf-8")
        with pytest.raises(UsageError, match=pattern):
            episodes.read_all(root)


def test_spike_episode_compat_with_repeats_lint_candidates_retro_and_compact(
    python_repo: Repo,
) -> None:
    branch = "feat/spike-compat"
    python_repo.story_branch(branch)
    root = python_repo.root
    head = python_repo.head()
    mem = Memory()

    episodes.add_spike(
        root,
        SpikeEpisode(
            at=10.0,
            branch=branch,
            part=1,
            slug="probe-lint",
            outcome="verified",
            summary="ruff F401 bare except console.log lint types",
            head=head,
        ),
        mem,
    )
    episodes.add_spike(
        root,
        SpikeEpisode(
            at=11.0,
            branch=branch,
            part=1,
            slug="probe-lint-two",
            outcome="aborted",
            summary="ruff F401 bare except console.log lint types",
            head=head,
        ),
        mem,
    )
    # Adding Episode and Handoff after SpikeEpisodes exercises _same_fail/_same_round/verified.
    ep = Episode(12.0, branch, 1, "coder", "TASK-01", "try x", "fail", "E722 bare except", head)
    episodes.add_episode(root, ep, mem.max_repeats)
    episodes.add_episode(
        root,
        Episode(
            13.0, branch, 1, "coder", "TASK-01", "try y", "blocked", "lint E722 bare except", head
        ),
        mem.max_repeats,
    )
    episodes.add_handoff(
        root,
        Handoff(14.0, branch, 1, "plan-reviewer", "changes", "pr-1", "tighten", head, None, None),
        mem,
    )
    episodes.add_handoff(
        root,
        Handoff(
            15.0,
            branch,
            1,
            "code-reviewer",
            "changes",
            "cr-1",
            "bare except F401",
            head,
            None,
            None,
        ),
        mem,
    )
    episodes.add_handoff(
        root,
        Handoff(16.0, branch, 1, "code-reviewer", "approved", "cr-2", "fixed", head, None, None),
        mem,
    )

    history = episodes.read_all(root)
    settings = config.load(root)
    # SpikeEpisodes must not trigger F401 lint candidates even when mentioning ruff F401 twice.
    candidates, _ = lint_candidates.rank(root, settings, history)
    rule_ids = {c.rule_id for c in candidates}
    assert "F401" not in rule_ids
    # Failed/blocked Episode items still produce E722 (CHECK_WEIGHT=2, count=2 -> score 4).
    e722 = [c for c in candidates if c.rule_id == "E722"]
    assert len(e722) == 1
    assert e722[0].score == 4
    assert e722[0].evidence.count == 2

    # Unanswered code-reviewer rejection produces REVIEW_WEIGHT = 3.
    unanswered = [
        SpikeEpisode(1.0, branch, 1, "s1", "verified", "ruff F401", head),
        Handoff(2.0, branch, 1, "code-reviewer", "changes", "r1", "ruff F401", head, None, None),
        Handoff(
            3.0, branch, 1, "code-reviewer", "changes", "r2", "ruff F401", "b" * 40, None, None
        ),
    ]
    rev_candidates, _ = lint_candidates.rank(root, settings, unanswered)
    assert len(rev_candidates) == 1
    assert rev_candidates[0].rule_id == "F401"
    assert rev_candidates[0].score == 6

    report = retro.analyze(root, settings)
    assert report.facts["failed_episodes"] == 1
    assert report.facts["plan_rounds"] == 1
    assert report.facts["escaped_bugs"] == 0

    compacted = repo_memory.compact(root)
    assert compacted.episodes_raw == 7
    assert compacted.changes == 1
    assert compacted.outcome == "pass"


def test_spike_cli_over_budget_missing_tree_detached_plan_part_and_arg_edges(
    python_repo: Repo, run_cli: RunCli, fake_time: FakeTime, tmp_path: Path
) -> None:
    branch = "feat/spike-edges"
    python_repo.story_branch(branch)
    root = python_repo.root

    assert brand.CLI_PHASES["spike"] == "Spike"
    assert brand.verdict_word("spike", 0) == ("OK", brand.GREEN)
    assert brand.shows_mascot("spike", None, "hybrid", True) is False
    assert cli.build_parser().allow_abbrev is False
    assert callable(commands.run_spike)

    # Missing subcommand fails in argparse (not KeyError) and conflicting finish flags exit 2.
    missing_action = run_cli("spike", cwd=root)
    assert missing_action.code == 2
    assert "internal error" not in missing_action.err
    assert "required" in missing_action.err
    for argv in (
        ("spike", "finish", "probe-x"),
        ("spike", "finish", "probe-x", "--summary", "ok", "--abort"),
        ("spike", "finish", "probe-x", "--summary", "ok", "--summary-file", "f.txt"),
    ):
        res = run_cli(*argv, cwd=root)
        assert res.code == 2, argv
        assert "internal error" not in res.err, (argv, res.err)

    start_res = run_cli("spike", "start", "probe-budget", cwd=root)
    assert start_res.code == 0, start_res.err
    assert "cap 10m / 15 turns / 3 probes" in start_res.out
    assert "gauntlet-next spike finish probe-budget" in start_res.err

    rec = spike.active_for_branch(root, branch)[0]
    fake_time.wait(11)

    # Detached inside spike worktree still reports over-budget status.
    run_git(rec.worktree, "checkout", "--detach", "HEAD")
    over_json = run_cli("spike", "status", "--json", cwd=rec.worktree)
    assert over_json.code == 0, over_json.err
    over_data = json.loads(over_json.out)
    assert over_data["branch"] is None
    assert len(over_data["spikes"]) == 1
    assert over_data["spikes"][0]["overBudget"] is True
    assert over_data["spikes"][0]["remainingSeconds"] == 0.0
    assert over_data["spikes"][0]["elapsedSeconds"] == 660.0

    # Text status shows OVER BUDGET and (missing) when worktree directory is gone.
    shutil.rmtree(rec.worktree)
    over_txt = run_cli("spike", "status", cwd=root)
    assert over_txt.code == 0, over_txt.err
    assert "OVER BUDGET" in over_txt.out
    assert "(missing)" in over_txt.out
    assert "gauntlet-next spike finish probe-budget" in over_txt.err

    # Unreadable directory as --summary-file exits 2 and preserves active spike state.
    dir_err = run_cli("spike", "finish", "probe-budget", "--summary-file", str(tmp_path), cwd=root)
    assert dir_err.code == 2
    assert len(spike.active_for_branch(root, branch)) == 1

    # With a plan starting at Part 2, spike finish records part=2.
    plan = (
        f"# Plan: Spike part test\n\n"
        f"- **Branch:** `{branch}` · **Base:** `origin/main`\n\n"
        f"## 2. Gherkin Scenarios\n\n```gherkin\nFeature: Demo\n"
        f"  Scenario: S1 — demo\n    Given a\n    When b\n    Then c\n```\n\n"
        f"## 3. Tasks\n\n### Part 2 of 3 · Second · [S1]\n\n"
        f"<details>\n<summary><strong>TASK-01</strong> · [S1] · Do</summary>\n\n"
        f"- **Read:** `src/shop/cart.py`\n- **Change:** `src/shop/cart.py`\n"
        f"- **Steps:**\n  1. Go.\n\n</details>\n\n"
        f"### Part 3 of 3 · Third · [S1]\n\n"
        f"<details>\n<summary><strong>TASK-02</strong> · [S1] · Done</summary>\n\n"
        f"- **Read:** `src/shop/cart.py`\n- **Change:** `src/shop/cart.py`\n"
        f"- **Steps:**\n  1. Done.\n\n</details>\n"
    )
    write_plan(python_repo, plan)

    fin = run_cli("spike", "finish", "probe-budget", "--abort", cwd=root)
    assert fin.code == 0, fin.err
    assert "finished spike 'probe-budget' (aborted): aborted" in fin.out
    assert "episode list" in fin.err

    saved = episodes.read_all(root)
    assert len(saved) == 1
    assert isinstance(saved[0], SpikeEpisode)
    assert saved[0].part == 2
    assert saved[0].branch == branch
    assert saved[0].outcome == "aborted"
    assert saved[0].summary == "aborted"

    # episode list filters by --part cleanly for SpikeEpisode.
    part3 = run_cli("episode", "list", "--part", "3", "--json", cwd=root)
    assert part3.code == 0
    assert json.loads(part3.out)["items"] == []
    part2 = run_cli("episode", "list", "--part", "2", "--json", cwd=root)
    assert part2.code == 0
    assert len(json.loads(part2.out)["items"]) == 1

    # Empty status hint guides starting a spike.
    empty = run_cli("spike", "status", cwd=root)
    assert empty.code == 0
    assert "no active discovery spikes" in empty.out
    assert "gauntlet-next spike start" in empty.err
    assert (
        git_ops.try_git(
            "show-ref", "--verify", "--quiet", "refs/heads/spike/probe-budget", cwd=root
        )
        is None
    )
