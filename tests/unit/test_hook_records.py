import hashlib
import json
import os
import subprocess
from pathlib import Path

import pytest

from gauntlet.agents.shared import guard as guard_module
from gauntlet.agents.shared import records
from gauntlet.agents.shared.records import Event
from gauntlet.core.errors import UsageError
from gauntlet.gate.protocol import plan
from gauntlet.memory import recall, repo_memory, story
from tests.conftest import Repo, RunCli
from tests.hook_calls import as_main_agent, guard, own_home, payload
from tests.stories import approve, plan_text, write_plan


@pytest.fixture(autouse=True)
def home(monkeypatch: pytest.MonkeyPatch, tmp_path_factory: pytest.TempPathFactory) -> Path:
    return own_home(monkeypatch, tmp_path_factory)


PLAN = "# Plan: Cart\n\n**Branch:** `feat/cart`\n\n## 3. Tasks\n\n- TASK-01 add the total\n"


def _key(repo: Repo) -> str:
    return hashlib.sha256(os.fsencode((repo.root / ".git").resolve())).hexdigest()[:12]


def _patch_id(repo: Repo, sha: str) -> str:
    shown = repo.git("show", sha)
    done = subprocess.run(
        ["git", "patch-id", "--stable"], input=shown + "\n", capture_output=True, text=True
    )
    return done.stdout.split()[0]


def _story(repo: Repo, *names: str) -> list[str]:
    repo.story_branch()
    shas: list[str] = []
    for name in names:
        repo.write(f"src/{name}.ts", f"export const {name} = 1;\n")
        shas.append(repo.commit(f"Add {name}"))
    return shas


def _commit_events(repo: Repo) -> list[Event]:
    return [event for event in records.events(repo.root) if event.kind == "commits"]


def test_a_coder_start_is_recorded_under_the_home_folder_with_branch_and_head(
    js_repo: Repo, home: Path, run_cli: RunCli, monkeypatch: pytest.MonkeyPatch
) -> None:
    js_repo.story_branch()
    result = guard(run_cli, monkeypatch, payload("subagent-start", js_repo.root), js_repo.root)
    assert (result.code, result.err) == (0, "next: go on\n")
    [event] = records.events(js_repo.root)
    assert (event.kind, event.agent_id, event.agent_type) == (
        "start",
        "agent-abc123",
        "gauntlet-coder",
    )
    assert (event.branch, event.head, event.session) == ("feat/cart", js_repo.head(), "abc123")
    assert (home / ".gauntlet" / "records" / _key(js_repo) / "events.jsonl").is_file()


def test_a_planner_stop_holds_the_hash_of_the_plan_on_the_branch(
    js_repo: Repo, run_cli: RunCli, monkeypatch: pytest.MonkeyPatch
) -> None:
    js_repo.story_branch()
    js_repo.write(".gauntlet/plan.md", PLAN)
    guard(run_cli, monkeypatch, payload("subagent-stop", js_repo.root), js_repo.root)
    [event] = records.events(js_repo.root)
    assert (event.kind, event.agent_type) == ("stop", "gauntlet-planner")
    assert event.plan_hash == plan.parse(PLAN).content_hash


def test_a_stop_holds_no_plan_hash_when_the_plan_is_another_branchs(
    js_repo: Repo, run_cli: RunCli, monkeypatch: pytest.MonkeyPatch
) -> None:
    js_repo.story_branch("feat/other")
    js_repo.write(".gauntlet/plan.md", PLAN)
    guard(run_cli, monkeypatch, payload("subagent-stop", js_repo.root), js_repo.root)
    assert [event.plan_hash for event in records.events(js_repo.root)] == [None]


def test_a_stop_follows_an_honest_branch_rename_for_plan_hash_and_tolerates_story_key_error(
    js_repo: Repo, run_cli: RunCli, monkeypatch: pytest.MonkeyPatch
) -> None:
    js_repo.story_branch()
    scenario = "  Scenario: S1 — adds discount\n    Given a cart\n    When total runs\n    Then 2\n"
    text = plan_text(scenario, ["src/cart.test.ts"], ["src/cart.ts"])
    write_plan(js_repo, text)
    js_repo.write("src/cart.ts", "export const x = 1;\n")
    commit = js_repo.commit("Start")
    expected = plan.parse(text).content_hash
    approve(js_repo, planHash=expected, commit=commit)
    js_repo.git("branch", "-m", "feat/cart-v2")

    guard(run_cli, monkeypatch, payload("subagent-stop", js_repo.root), js_repo.root)
    stops = [e.plan_hash for e in records.events(js_repo.root) if e.kind == "stop"]
    assert stops == [expected]

    def _boom(*_a: object, **_kw: object) -> tuple[str, int]:
        raise UsageError("broken")

    monkeypatch.setattr(story, "key", _boom)
    guard(run_cli, monkeypatch, payload("subagent-stop", js_repo.root), js_repo.root)
    stops = [e.plan_hash for e in records.events(js_repo.root) if e.kind == "stop"]
    assert stops == [expected, None]


@pytest.mark.parametrize("agent_type", ["Explore", "gauntlet-qa", ""])
def test_other_subagents_are_not_recorded(
    js_repo: Repo, home: Path, run_cli: RunCli, monkeypatch: pytest.MonkeyPatch, agent_type: str
) -> None:
    for sample in ("subagent-start", "subagent-stop"):
        sent = payload(sample, js_repo.root, agent_type=agent_type)
        assert guard(run_cli, monkeypatch, sent, js_repo.root).code == 0
    assert records.events(js_repo.root) == []
    assert not (home / ".gauntlet").exists()


def test_new_commits_are_recorded_once_with_their_patch_ids(
    js_repo: Repo, run_cli: RunCli, monkeypatch: pytest.MonkeyPatch
) -> None:
    js_repo.story_branch()
    records.set_head(js_repo.root, "feat/cart", js_repo.head())
    shas = _story_commits(js_repo, "tax", "fee")
    sent = payload("post-tool-use", js_repo.root)
    guard(run_cli, monkeypatch, sent, js_repo.root)
    guard(run_cli, monkeypatch, sent, js_repo.root)
    [event] = _commit_events(js_repo)
    assert (event.agent_type, event.agent_id, event.head) == (
        "gauntlet-coder",
        "agent-abc123",
        shas[-1],
    )
    assert event.commits == tuple((sha, _patch_id(js_repo, sha)) for sha in shas)
    assert records.last_head(js_repo.root, "feat/cart") == shas[-1]


def _story_commits(repo: Repo, *names: str) -> list[str]:
    shas: list[str] = []
    for name in names:
        repo.write(f"src/{name}.ts", f"export const {name} = 1;\n")
        shas.append(repo.commit(f"Add {name}"))
    return shas


def test_the_first_record_of_a_branch_lists_its_commits_since_the_default_branch(
    js_repo: Repo, run_cli: RunCli, monkeypatch: pytest.MonkeyPatch
) -> None:
    shas = _story(js_repo, "tax", "fee")
    guard(run_cli, monkeypatch, payload("post-tool-use", js_repo.root), js_repo.root)
    assert [sha for sha, _ in _commit_events(js_repo)[0].commits] == shas


def test_merge_commits_are_left_out(
    js_repo: Repo, run_cli: RunCli, monkeypatch: pytest.MonkeyPatch
) -> None:
    [tax] = _story(js_repo, "tax")
    js_repo.git("switch", "--create", "side", "main")
    [fee] = _story_commits(js_repo, "fee")
    js_repo.git("switch", "feat/cart")
    js_repo.git("merge", "--no-ff", "--no-edit", "side")
    guard(run_cli, monkeypatch, payload("post-tool-use", js_repo.root), js_repo.root)
    assert sorted(sha for sha, _ in _commit_events(js_repo)[0].commits) == sorted([tax, fee])


def test_a_commit_before_a_failing_command_is_the_coders(
    js_repo: Repo, run_cli: RunCli, monkeypatch: pytest.MonkeyPatch
) -> None:
    [sha] = _story(js_repo, "tax")
    failed = payload("post-tool-use-failure", js_repo.root)
    guard(run_cli, monkeypatch, failed, js_repo.root)
    later = as_main_agent(payload("post-tool-use", js_repo.root))
    guard(run_cli, monkeypatch, later, js_repo.root)
    [event] = _commit_events(js_repo)
    assert (event.agent_type, [found for found, _ in event.commits]) == ("gauntlet-coder", [sha])


def test_a_coder_stop_records_its_commits_before_the_stop(
    js_repo: Repo, run_cli: RunCli, monkeypatch: pytest.MonkeyPatch
) -> None:
    [sha] = _story(js_repo, "tax")
    stop = payload("subagent-stop", js_repo.root, agent_type="gauntlet-coder")
    guard(run_cli, monkeypatch, stop, js_repo.root)
    found = [
        (e.kind, e.agent_type, [c for c, _ in e.commits]) for e in records.events(js_repo.root)
    ]
    assert found == [("commits", "gauntlet-coder", [sha]), ("stop", "gauntlet-coder", [])]


def test_a_rebase_is_recorded_with_new_shas_and_the_same_patch_ids_under_the_main_agent(
    js_repo: Repo, run_cli: RunCli, monkeypatch: pytest.MonkeyPatch
) -> None:
    old = _story(js_repo, "tax", "fee")
    guard(run_cli, monkeypatch, payload("post-tool-use", js_repo.root), js_repo.root)
    js_repo.git("switch", "main")
    _story_commits(js_repo, "base")
    js_repo.git("push", "origin", "main")
    js_repo.git("switch", "feat/cart")
    js_repo.git("rebase", "origin/main")
    guard(run_cli, monkeypatch, as_main_agent(payload("post-tool-use", js_repo.root)), js_repo.root)
    first, rebased = _commit_events(js_repo)
    assert rebased.agent_type is None
    assert [sha for sha, _ in rebased.commits] != old
    assert [p for _, p in rebased.commits] == [p for _, p in first.commits]


def test_a_post_tool_event_of_another_tool_records_nothing(
    js_repo: Repo, run_cli: RunCli, monkeypatch: pytest.MonkeyPatch
) -> None:
    _story(js_repo, "tax")
    sent = payload("post-tool-use", js_repo.root, tool_name="Edit")
    guard(run_cli, monkeypatch, sent, js_repo.root)
    assert records.events(js_repo.root) == []


def test_a_detached_head_records_nothing(
    js_repo: Repo, run_cli: RunCli, monkeypatch: pytest.MonkeyPatch
) -> None:
    _story(js_repo, "tax")
    js_repo.git("switch", "--detach")
    guard(run_cli, monkeypatch, payload("post-tool-use", js_repo.root), js_repo.root)
    assert records.events(js_repo.root) == []


def test_a_recording_event_answers_go_on(js_repo: Repo) -> None:
    js_repo.story_branch()
    for sample in ("subagent-start", "subagent-stop", "post-tool-use", "post-tool-use-failure"):
        assert guard_module.handle(payload(sample, js_repo.root)) == (0, "", "go on")
    assert [event.kind for event in records.events(js_repo.root)] == ["start", "stop", "failure"]


def test_without_origin_head_commits_count_from_main(
    js_repo: Repo, run_cli: RunCli, monkeypatch: pytest.MonkeyPatch
) -> None:
    js_repo.git("remote", "set-head", "origin", "--delete")
    shas = _story(js_repo, "tax")
    guard(run_cli, monkeypatch, payload("post-tool-use", js_repo.root), js_repo.root)
    assert [sha for sha, _ in _commit_events(js_repo)[0].commits] == shas


def test_a_branch_without_a_default_branch_to_start_from_records_nothing(
    js_repo: Repo, run_cli: RunCli, monkeypatch: pytest.MonkeyPatch
) -> None:
    _story(js_repo, "tax")
    js_repo.git("branch", "--delete", "--force", "main")
    js_repo.git("remote", "remove", "origin")
    guard(run_cli, monkeypatch, payload("post-tool-use", js_repo.root), js_repo.root)
    assert records.events(js_repo.root) == []
    assert records.last_head(js_repo.root, "feat/cart") is None


@pytest.mark.parametrize(
    "error",
    [
        UsageError("corrupt memory"),
        OSError("disk error"),
        UnicodeDecodeError("utf-8", b"\xff", 0, 1, "bad byte"),
    ],
)
def test_subagent_start_suppresses_context_errors_and_still_records_start(
    js_repo: Repo,
    run_cli: RunCli,
    monkeypatch: pytest.MonkeyPatch,
    error: Exception,
) -> None:
    js_repo.story_branch()

    def _fail(*_args: object, **_kwargs: object) -> str:
        raise error

    monkeypatch.setattr(recall, "for_role", _fail)
    sent = payload("subagent-start", js_repo.root, agent_type="gauntlet-planner")
    result = guard(run_cli, monkeypatch, sent, js_repo.root)
    assert (result.code, result.out, result.err) == (0, "", "next: go on\n")
    [event] = records.events(js_repo.root)
    assert (event.kind, event.agent_type) == ("start", "gauntlet-planner")


def test_subagent_start_handle_answers_go_on_and_prints_context_json(
    js_repo: Repo, capsys: pytest.CaptureFixture[str]
) -> None:
    js_repo.story_branch()
    lessons = repo_memory.lessons_file(js_repo.root)
    lessons.parent.mkdir(parents=True, exist_ok=True)
    lessons.write_text("## [PITFALL] Traps\n- watch out\n", encoding="utf-8")
    sent = payload("subagent-start", js_repo.root, agent_type="gauntlet-coder")
    assert guard_module.handle(sent) == (0, "", "go on")
    out = capsys.readouterr().out
    parsed = json.loads(out)
    assert parsed == {
        "hookSpecificOutput": {
            "hookEventName": "SubagentStart",
            "additionalContext": "## [PITFALL] Traps\n- watch out",
        }
    }
    [event] = records.events(js_repo.root)
    assert (event.kind, event.agent_type) == ("start", "gauntlet-coder")


def test_receipt_event_records_none_without_plan_and_tracks_plan_hash_after_rename(
    js_repo: Repo, run_cli: RunCli, monkeypatch: pytest.MonkeyPatch
) -> None:
    js_repo.story_branch()
    sent = payload(
        "post-tool-use",
        js_repo.root,
        agent_type="gauntlet-plan-reviewer",
        tool_name="Bash",
        tool_input={
            "command": (
                "gauntlet-next receipt record --role plan-reviewer --verdict approved"
                " --session r1 --summary ok"
            )
        },
    )
    assert guard(run_cli, monkeypatch, sent, js_repo.root).code == 0
    receipts = [e for e in records.events(js_repo.root) if e.kind == "receipt"]
    assert [e.plan_hash for e in receipts] == [None]

    scenario = "  Scenario: S1 — adds discount\n    Given a cart\n    When total runs\n    Then 2\n"
    text = plan_text(scenario, ["src/cart.test.ts"], ["src/cart.ts"])
    write_plan(js_repo, text)
    js_repo.write("src/cart.ts", "export const x = 1;\n")
    commit = js_repo.commit("Start")
    expected = plan.parse(text).content_hash
    approve(js_repo, planHash=expected, commit=commit)
    js_repo.git("branch", "-m", "feat/cart-v2")

    assert guard(run_cli, monkeypatch, sent, js_repo.root).code == 0
    receipts = [e for e in records.events(js_repo.root) if e.kind == "receipt"]
    assert [e.plan_hash for e in receipts] == [None, expected]
