"""Scenario tests S508-S513 for guaranteed role context and hash-bound receipt events."""

import json
import sys
from pathlib import Path
from typing import Any

import pytest

from gauntlet.agents.shared import records
from gauntlet.gate.protocol import plan
from gauntlet.memory import episodes, recall, repo_memory
from gauntlet.memory.episodes import Episode
from gauntlet.memory.repo_memory import CompactedEpisode
from tests.conftest import Repo, RunCli
from tests.hook_calls import guard, own_home, payload
from tests.stories import plan_text, write_plan


@pytest.fixture(autouse=True)
def home(monkeypatch: pytest.MonkeyPatch, tmp_path_factory: pytest.TempPathFactory) -> Path:
    return own_home(monkeypatch, tmp_path_factory)


_SCENARIO = "  Scenario: S1 — adds discount\n    Given a cart\n    When total runs\n    Then 2\n"

_LESSONS = (
    "# Repo Lessons\n\n"
    "## [CHURN-ALERT] Hot Files\n"
    "- cart churn note\n\n"
    "## [ARCHITECTURE] Layout\n"
    "- cart architecture note\n\n"
    "## [CONSTRAINT] Invariants\n"
    "- cart constraint note\n\n"
    "## [PITFALL] Traps\n"
    "- cart pitfall note\n"
)


def _seed_s508_repo(repo: Repo) -> str:
    repo.story_branch()
    text = plan_text(_SCENARIO, ["src/cart.test.ts"], ["src/cart.ts"])
    write_plan(repo, text)
    lessons_path = repo_memory.lessons_file(repo.root)
    lessons_path.parent.mkdir(parents=True, exist_ok=True)
    lessons_path.write_text(_LESSONS, encoding="utf-8")
    for idx in range(1, 4):
        repo_memory.upsert_compacted(
            repo.root,
            CompactedEpisode(
                branch=f"fix/cart-{idx}",
                part=1,
                task_type="fix",
                files=("src/cart.ts",),
                outcome="pass",
                episodes_raw=2,
                changes=0,
                lessons=(f"matched-cart-lesson-{idx}",),
            ),
        )
    repo_memory.upsert_compacted(
        repo.root,
        CompactedEpisode(
            branch="feat/other",
            part=1,
            task_type="feature",
            files=("src/unrelated.ts",),
            outcome="pass",
            episodes_raw=1,
            changes=0,
            lessons=("unrelated-lesson",),
        ),
    )
    episodes.add_episode(
        repo.root,
        Episode(
            at=1.0,
            branch="feat/cart",
            part=1,
            role="coder",
            task="TASK-01",
            tried="tried-branch-fix",
            outcome="fail",
            reason="branch-fail-reason",
            head=repo.head(),
        ),
        max_repeats=5,
    )
    return plan.parse(text).content_hash


def _parse_context(stdout: str) -> str:
    lines = stdout.splitlines()
    assert len(lines) == 1, f"expected one JSON line on stdout, got {len(lines)}: {stdout!r}"
    data: dict[str, Any] = json.loads(lines[0])
    assert isinstance(data, dict)
    hook_out: dict[str, Any] = data["hookSpecificOutput"]
    assert isinstance(hook_out, dict)
    assert hook_out["hookEventName"] == "SubagentStart"
    ctx = hook_out["additionalContext"]
    assert isinstance(ctx, str) and ctx
    return ctx


@pytest.mark.parametrize(
    ("agent_type", "expected_sections", "absent_sections"),
    [
        (
            "gauntlet-planner",
            (
                "cart churn note",
                "cart architecture note",
                "cart constraint note",
                "cart pitfall note",
                "src/cart.ts touched in 3",
            ),
            (),
        ),
        (
            "gauntlet-plan-reviewer",
            (
                "cart churn note",
                "cart architecture note",
                "cart constraint note",
                "cart pitfall note",
                "src/cart.ts touched in 3",
            ),
            (),
        ),
        (
            "gauntlet-coder",
            ("cart constraint note", "cart pitfall note"),
            ("cart architecture note", "cart churn note", "src/cart.ts touched in 3"),
        ),
    ],
)
def test_s508_planner_plan_reviewer_and_coder_start_receives_role_context(
    js_repo: Repo,
    run_cli: RunCli,
    monkeypatch: pytest.MonkeyPatch,
    agent_type: str,
    expected_sections: tuple[str, ...],
    absent_sections: tuple[str, ...],
) -> None:
    _seed_s508_repo(js_repo)
    sent = payload("subagent-start", js_repo.root, agent_type=agent_type)
    result = guard(run_cli, monkeypatch, sent, js_repo.root)
    assert result.code == 0
    assert result.err.strip().endswith("next: go on")
    ctx = _parse_context(result.out)
    for expected in expected_sections:
        assert expected in ctx
    for absent in absent_sections:
        assert absent not in ctx
    assert "## Matching Episodes" in ctx
    assert "matched-cart-lesson-1" in ctx
    assert "unrelated-lesson" not in ctx
    assert "## Story Episodes" in ctx
    assert "tried-branch-fix" in ctx
    assert "branch-fail-reason" in ctx


def test_s509_code_reviewer_never_receives_branch_episodes_or_alerts(
    js_repo: Repo, run_cli: RunCli, monkeypatch: pytest.MonkeyPatch
) -> None:
    _seed_s508_repo(js_repo)
    sent = payload("subagent-start", js_repo.root, agent_type="gauntlet-code-reviewer")
    result = guard(run_cli, monkeypatch, sent, js_repo.root)
    assert result.code == 0
    assert result.err.strip().endswith("next: go on")
    ctx = _parse_context(result.out)
    assert "## [PITFALL]" in ctx
    assert "cart pitfall note" in ctx
    assert "## [CONSTRAINT]" in ctx
    assert "cart constraint note" in ctx
    assert "tried-branch-fix" not in ctx
    assert "## Story Episodes" not in ctx
    assert "matched-cart-lesson" not in ctx
    assert "## Matching Episodes" not in ctx
    assert "[CHURN-ALERT]" not in ctx
    assert "cart architecture note" not in ctx


def _sized_section(heading: str, marker: str, total: int) -> str:
    prefix = f"{heading}\n- "
    pad = total - len(prefix) - len(marker)
    assert pad > 0
    return f"{prefix}{'x' * pad}{marker}"


def test_s510_context_over_cap_drops_whole_units_and_never_cuts_one(js_repo: Repo) -> None:
    js_repo.story_branch()
    write_plan(js_repo, plan_text(_SCENARIO, ["src/cart.test.ts"], ["src/cart.ts"]))
    sections = (
        _sized_section("## [CHURN-ALERT] Churn", "END-CHURN", 1600),
        _sized_section("## [ARCHITECTURE] Arch", "END-ARCH", 1600),
        _sized_section("## [CONSTRAINT] Cons", "END-CONS", 1600),
        _sized_section("## [PITFALL] Pit", "END-PIT", 1594),
    )
    lessons_text = "\n\n".join(sections)
    assert len(lessons_text) == 6400
    lessons_path = repo_memory.lessons_file(js_repo.root)
    lessons_path.parent.mkdir(parents=True, exist_ok=True)
    lessons_path.write_text(lessons_text, encoding="utf-8")

    for idx in range(1, 4):
        episodes.add_episode(
            js_repo.root,
            Episode(
                at=float(idx),
                branch="feat/cart",
                part=1,
                role="coder",
                task="TASK-01",
                tried=f"ep-{idx}-" + ("a" * 380) + f"-ENDT{idx}",
                outcome="fail",
                reason=f"rsn-{idx}-" + ("b" * 380) + f"-ENDR{idx}",
                head=js_repo.head(),
            ),
            max_repeats=5,
        )

    branch_items = [x for x in episodes.read_all(js_repo.root) if x.branch == "feat/cart"]
    whole_lines = episodes.digest(branch_items, sys.maxsize)
    assert len(whole_lines) == 3

    ctx = recall.for_role(js_repo.root, "planner")
    assert len(ctx) <= 8000
    for sec in sections:
        assert sec in ctx
    assert whole_lines[0] in ctx
    assert whole_lines[1] not in ctx
    assert whole_lines[2] not in ctx
    for line in ctx.splitlines():
        if line.startswith("[try "):
            assert line in whole_lines
    last_line = ctx.splitlines()[-1]
    assert last_line.startswith("(more: ")
    assert "gauntlet-next memory recall --role planner" in last_line
    assert "--context" in last_line


def test_s511_start_with_nothing_to_recall_or_other_subagent_prints_nothing(
    js_repo: Repo, run_cli: RunCli, monkeypatch: pytest.MonkeyPatch
) -> None:
    js_repo.story_branch()
    planner = guard(
        run_cli,
        monkeypatch,
        payload("subagent-start", js_repo.root, agent_type="gauntlet-planner"),
        js_repo.root,
    )
    other = guard(
        run_cli,
        monkeypatch,
        payload("subagent-start", js_repo.root, agent_type="Explore"),
        js_repo.root,
    )
    assert (planner.code, planner.out) == (0, "")
    assert (other.code, other.out) == (0, "")


def test_s512_hook_receipt_event_carries_plan_hash(
    js_repo: Repo, run_cli: RunCli, monkeypatch: pytest.MonkeyPatch
) -> None:
    js_repo.story_branch()
    text = plan_text(_SCENARIO, ["src/cart.test.ts"], ["src/cart.ts"])
    write_plan(js_repo, text)
    expected = plan.parse(text).content_hash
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
    result = guard(run_cli, monkeypatch, sent, js_repo.root)
    assert result.code == 0
    receipts = [event for event in records.events(js_repo.root) if event.kind == "receipt"]
    assert len(receipts) == 1
    assert receipts[0].plan_hash == expected


def test_s513_unwritable_records_folder_still_injects_context(
    js_repo: Repo, home: Path, run_cli: RunCli, monkeypatch: pytest.MonkeyPatch
) -> None:
    _seed_s508_repo(js_repo)
    sent = payload("subagent-start", js_repo.root, agent_type="gauntlet-planner")
    home.chmod(0o500)
    try:
        result = guard(run_cli, monkeypatch, sent, js_repo.root)
    finally:
        home.chmod(0o700)
    assert result.code == 0
    assert "warning:" in result.err
    assert "nothing recorded" in result.err
    ctx = _parse_context(result.out)
    assert "cart constraint note" in ctx
    assert "cart pitfall note" in ctx
    assert not (home / ".gauntlet").exists()
