import argparse
import json
import shutil
from pathlib import Path
from typing import cast

from gauntlet import cli
from gauntlet.core import brand, config, git_ops, spike
from gauntlet.memory import commands, episodes, lint_candidates, repo_memory, retro
from tests.conftest import FakeTime, Repo, RunCli


def _subparsers(parser: argparse.ArgumentParser) -> dict[str, argparse.ArgumentParser]:
    for action in cast(list[argparse.Action], vars(parser)["_actions"]):
        choices: object = action.choices
        if isinstance(choices, dict):
            return cast(dict[str, argparse.ArgumentParser], choices)
    return {}


def test_s5_spike_cli_lifecycle_and_episode_compatibility(
    python_repo: Repo, run_cli: RunCli, fake_time: FakeTime
) -> None:
    python_repo.story_branch("feat/spike-cli")
    root = python_repo.root
    assert brand.CLI_PHASES.get("spike") == "Spike"
    assert callable(getattr(commands, "run_spike", None))

    start_json = run_cli("spike", "start", "probe-pkce", "--json", cwd=root)
    assert start_json.code == 0, start_json.err
    started = json.loads(start_json.out)
    assert started["slug"] == "probe-pkce"
    assert started["storyBranch"] == "feat/spike-cli"
    assert started["spikeBranch"] == "spike/probe-pkce"
    tree = Path(started["worktree"])
    assert tree.is_dir()

    (tree / "scratch_probe.py").write_text("PROBE = True\n", encoding="utf-8")
    assert git_ops.git("status", "--porcelain", cwd=root) == ""

    fake_time.wait(2)
    status_json = run_cli("spike", "status", "--json", cwd=root)
    assert status_json.code == 0, status_json.err
    status_data = json.loads(status_json.out)
    assert status_data["branch"] == "feat/spike-cli"
    assert len(status_data["spikes"]) == 1
    assert status_data["spikes"][0]["slug"] == "probe-pkce"
    assert status_data["spikes"][0]["elapsedSeconds"] == 120.0
    assert status_data["spikes"][0]["overBudget"] is False
    assert status_data["spikes"][0]["worktreeExists"] is True

    finish_json = run_cli(
        "spike",
        "finish",
        "probe-pkce",
        "--summary",
        "Verified PKCE requirement",
        "--json",
        cwd=root,
    )
    assert finish_json.code == 0, finish_json.err
    finished = json.loads(finish_json.out)
    assert finished["slug"] == "probe-pkce"
    assert finished["storyBranch"] == "feat/spike-cli"
    assert finished["worktreeRemoved"] is True
    assert finished["branchDeleted"] is True
    assert finished["episode"]["kind"] == "spike"
    assert finished["episode"]["slug"] == "probe-pkce"
    assert finished["episode"]["outcome"] == "verified"
    assert finished["episode"]["branch"] == "feat/spike-cli"
    assert finished["episode"]["part"] == 1
    assert finished["episode"]["summary"] == "Verified PKCE requirement"
    assert not tree.exists()
    assert git_ops.git("status", "--porcelain", cwd=root) == ""

    start_txt = run_cli("spike", "start", "probe-text", cwd=root)
    assert start_txt.code == 0, start_txt.err
    assert "probe-text" in start_txt.out

    status_txt = run_cli("spike", "status", cwd=root)
    assert status_txt.code == 0, status_txt.err
    assert "probe-text" in status_txt.out

    python_repo.git("switch", "-c", "feat/other-branch")
    finish_txt = run_cli("spike", "finish", "probe-text", "--summary", "Text mode ok", cwd=root)
    assert finish_txt.code == 0, finish_txt.err
    assert "probe-text" in finish_txt.out
    python_repo.git("switch", "feat/spike-cli")

    empty_status = run_cli("spike", "status", cwd=root)
    assert empty_status.code == 0, empty_status.err
    assert "no active" in empty_status.out.lower()

    listed = run_cli("episode", "list", cwd=root)
    assert listed.code == 0, listed.err
    assert "[spike p1 probe-pkce verified] Verified PKCE requirement" in listed.out
    assert "[spike p1 probe-text verified] Text mode ok" in listed.out

    listed_json = run_cli("episode", "list", "--json", cwd=root)
    assert listed_json.code == 0, listed_json.err
    items = json.loads(listed_json.out)["items"]
    assert len(items) == 2
    assert all(item["kind"] == "spike" for item in items)

    filtered = run_cli("episode", "list", "--task", "TASK-01", "--json", cwd=root)
    assert filtered.code == 0, filtered.err
    assert json.loads(filtered.out)["items"] == []

    stored = episodes.read_all(root)
    assert len(stored) == 2
    settings = config.load(root)
    report = retro.analyze(root, settings)
    assert report.branch == "feat/spike-cli"
    assert report.part == 1
    candidates, notes = lint_candidates.rank(root, settings, stored)
    assert candidates == ()
    assert isinstance(notes, tuple)
    compacted = repo_memory.compact(root)
    assert compacted.branch == "feat/spike-cli"
    assert compacted.episodes_raw == 2
    assert compacted.outcome == "pass"


def test_s6_spike_cli_abort_summary_file_and_error_handling(
    python_repo: Repo, run_cli: RunCli, tmp_path: Path
) -> None:
    python_repo.story_branch("feat/spike-abort")
    root = python_repo.root

    bad_slug = run_cli("spike", "start", "--", "-flag", cwd=root)
    assert bad_slug.code == 2
    assert "not a valid spike slug" in bad_slug.err
    assert spike.active_for_branch(root, "feat/spike-abort") == ()

    started_abort = run_cli("spike", "start", "probe-abort", "--json", cwd=root)
    assert started_abort.code == 0, started_abort.err
    abort_tree = Path(json.loads(started_abort.out)["worktree"])
    shutil.rmtree(abort_tree)

    aborted = run_cli("spike", "finish", "probe-abort", "--abort", "--json", cwd=root)
    assert aborted.code == 0, aborted.err
    aborted_data = json.loads(aborted.out)
    assert aborted_data["branchDeleted"] is True
    assert aborted_data["episode"]["kind"] == "spike"
    assert aborted_data["episode"]["outcome"] == "aborted"
    assert aborted_data["episode"]["summary"] == "aborted"
    assert spike.active_for_branch(root, "feat/spike-abort") == ()
    assert (
        git_ops.try_git("show-ref", "--verify", "--quiet", "refs/heads/spike/probe-abort", cwd=root)
        is None
    )

    started_file = run_cli("spike", "start", "probe-file", "--json", cwd=root)
    assert started_file.code == 0, started_file.err
    file_tree = Path(json.loads(started_file.out)["worktree"])

    bad_utf8 = tmp_path / "invalid.bin"
    bad_utf8.write_bytes(b"\xff\xfe\x00")
    too_long = "x" * (config.Memory().handoff_chars + 1)

    for argv, cwd in (
        (("spike", "finish", "probe-file", "--summary-file", str(bad_utf8)), root),
        (("spike", "finish", "probe-file", "--summary-file", str(tmp_path / "missing.txt")), root),
        (("spike", "finish", "unknown-slug", "--summary", "ok"), root),
        (("spike", "finish", "probe-file", "--summary", "   "), root),
        (("spike", "finish", "probe-file", "--summary", too_long), root),
        (("spike", "finish", "probe-file", "--summary", "inside"), file_tree),
    ):
        failed = run_cli(*argv, cwd=cwd)
        assert failed.code == 2, (argv, failed.out, failed.err)

    assert len(spike.active_for_branch(root, "feat/spike-abort")) == 1
    assert file_tree.is_dir()

    findings = tmp_path / "findings.md"
    findings.write_text("UTF-8 finding: verified\n", encoding="utf-8")
    finished = run_cli(
        "spike", "finish", "probe-file", "--summary-file", str(findings), "--json", cwd=root
    )
    assert finished.code == 0, finished.err
    episode = json.loads(finished.out)["episode"]
    assert episode["outcome"] == "verified"
    assert episode["summary"] == "UTF-8 finding: verified"
    assert spike.active_for_branch(root, "feat/spike-abort") == ()


def test_s7_spike_subparsers_enforce_full_option_names(python_repo: Repo, run_cli: RunCli) -> None:
    python_repo.story_branch("feat/spike-abbrev")
    root = python_repo.root

    top = _subparsers(cli.build_parser())
    assert "spike" in top
    spike_parser = top["spike"]
    assert spike_parser.allow_abbrev is False
    actions = _subparsers(spike_parser)
    assert set(actions) == {"start", "status", "finish"}
    assert all(sub.allow_abbrev is False for sub in actions.values())

    for argv in (
        ("spike", "start", "probe-abbrev", "--js"),
        ("spike", "status", "--js"),
        ("spike", "finish", "probe-abbrev", "--sum", "ok"),
        ("spike", "finish", "probe-abbrev", "--ab"),
        ("spike", "finish", "probe-abbrev", "--summary-f", "notes.txt"),
    ):
        res = run_cli(*argv, cwd=root)
        assert res.code == 2, argv
        assert "unrecognized arguments" in res.err, (argv, res.err)
