from pathlib import Path

import pytest

from gauntlet import caps
from gauntlet.agents.shared import records
from gauntlet.config import Config, Retro
from gauntlet.memory import gate_runs, retro
from gauntlet.memory.gate_runs import GateRun
from tests.conftest import FakeTime, Repo
from tests.hook_calls import own_home
from tests.stories import BRANCH, write_plan

PLAN = (
    "# Plan: Shop\n\n"
    f"- **Branch:** `{BRANCH}` · **Base:** `origin/main`\n\n"
    "## 3. Tasks\n\n"
    "### Part 1 of 1: Tax [S1]\n\n"
    "Estimated non-test diff: ~0 lines.\n"
)


@pytest.fixture
def home(monkeypatch: pytest.MonkeyPatch, tmp_path_factory: pytest.TempPathFactory) -> Path:
    return own_home(monkeypatch, tmp_path_factory)


def _branch(repo: Repo) -> str:
    repo.story_branch(BRANCH)
    write_plan(repo, PLAN)
    repo.write("src/shop/tax.py", "RATE = 1\n")
    return repo.commit("Add tax")


def _event(root: Path, at: float, kind: str, agent: str | None, agent_type: str | None) -> None:
    records.append(root, records.Event(at, kind, "s-1", agent, agent_type, BRANCH, "abc"))


def _no_base(root: Path) -> caps.Source:
    return caps.Source(Config(), None, f"built-in caps for {root.name}")


def test_a_gate_run_with_a_total_but_no_check_timings_has_no_slowest_check(
    python_repo: Repo, home: Path, fake_time: FakeTime
) -> None:
    head = _branch(python_repo)
    gate_runs.record_pass(python_repo.root, GateRun(BRANCH, 1, head, fake_time.at, False, 9.5))

    report = retro.analyze(python_repo.root, Config())

    assert (report.facts["gate_duration_s"], report.facts["slowest_check"]) == (9.5, None)
    assert report.facts["slowest_check_s"] is None
    assert report.anomalies == ()


def test_a_zero_estimate_gives_no_ratio(python_repo: Repo, home: Path, fake_time: FakeTime) -> None:
    _branch(python_repo)

    report = retro.analyze(python_repo.root, Config())

    assert (report.facts["diff_lines"], report.facts["estimate_lines"]) == (1, 0)
    assert report.facts["size_ratio"] is None


def test_without_a_base_commit_no_line_is_counted(
    python_repo: Repo, home: Path, fake_time: FakeTime, monkeypatch: pytest.MonkeyPatch
) -> None:
    _branch(python_repo)
    monkeypatch.setattr(caps, "committed", _no_base)

    report = retro.analyze(python_repo.root, Config())

    assert report.facts["diff_lines"] == 0
    assert report.facts["tokens_per_line"] is None


def test_subagents_are_named_by_role_else_agent_type_else_main(
    python_repo: Repo, home: Path, fake_time: FakeTime
) -> None:
    root = python_repo.root
    _branch(python_repo)
    t = fake_time.at
    _event(root, t, "start", None, None)
    _event(root, t + 1, "start", "x-1", "helper")
    _event(root, t + 2, "stop", "x-1", "helper")
    _event(root, t + 3, "stop", "x-2", "helper")
    _event(root, t + 4, "start", None, "gauntlet-coder")

    tight = Config(retro=Retro(max_role_respawns=1))
    report = retro.analyze(root, tight)

    crashes = sorted(a.message for a in report.anomalies if a.key == "subagent-crash")
    assert crashes == ["coder - started and never stopped", "main - started and never stopped"]
    assert [a.key for a in report.anomalies if a.key == "role-respawns"] == []
    assert (report.facts["subagent_runs"], report.facts["crashed_subagents"]) == (3, 2)
    assert report.facts["slowest_subagent_s"] == 1.0
