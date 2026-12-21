from pathlib import Path

import pytest

from gauntlet import caps
from gauntlet.agents.shared import records
from gauntlet.core import config, state
from gauntlet.core.config import Config, Retro
from gauntlet.memory import episodes, gate_runs, retro
from gauntlet.memory.episodes import Episode, Handoff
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


def _branch(repo: Repo, plan: str = PLAN) -> str:
    repo.story_branch(BRANCH)
    write_plan(repo, plan)
    repo.write("src/shop/tax.py", "RATE = 1\n")
    return repo.commit("Add tax")


def _event(root: Path, at: float, kind: str, agent: str | None, agent_type: str | None) -> None:
    records.append(root, records.Event(at, kind, "s-1", agent, agent_type, BRANCH, "abc"))


def _handoff(root: Path, role: str, verdict: str) -> None:
    ho = Handoff(state.now(), BRANCH, 1, role, verdict, "s-1", "", "abc", None, "h" * 8)
    episodes.add_handoff(root, ho, config.Memory(max_plan_rounds=10))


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


def test_a_part_exactly_at_every_threshold_reports_nothing(
    python_repo: Repo, home: Path, fake_time: FakeTime
) -> None:
    root = python_repo.root
    head = _branch(python_repo, PLAN.replace("~0 lines", "~1 lines"))
    state.resume_clock(root, BRANCH, 1)
    fake_time.wait(60)
    state.pause_clock(root, BRANCH, 1, tokens=5000)
    gate_runs.record_pass(
        root, GateRun(BRANCH, 1, head, fake_time.at, False, 300.0, {"tests": 300.0})
    )
    for _ in range(2):
        _handoff(root, "plan-reviewer", "changes")
        records.append(root, records.Event(fake_time.at, "denial", "s-1", None, None, BRANCH, "a"))
    edge = Config(max_diff_lines=1, coder_token_cap=5000, retro=Retro(size_ratio_max=1.0))

    report = retro.analyze(root, edge)

    assert report.anomalies == ()
    wanted = {
        "working_s": 3600.0,
        "slowest_check_s": 300.0,
        "plan_rounds": 2,
        "tokens": 5000,
        "tokens_per_line": 5000.0,
        "denials": 2,
        "diff_lines": 1,
        "size_ratio": 1.0,
    }
    assert {key: report.facts[key] for key in wanted} == wanted


def test_slow_checks_are_listed_slowest_first(
    python_repo: Repo, home: Path, fake_time: FakeTime
) -> None:
    head = _branch(python_repo)
    checks = {"lint": 301.0, "mutation": 420.5, "tests": 350.0}
    gate_runs.record_pass(
        python_repo.root, GateRun(BRANCH, 1, head, fake_time.at, False, 1071.5, checks)
    )

    report = retro.analyze(python_repo.root, Config())

    (latency,) = report.anomalies
    assert latency.message == "3 gate checks took over maxCheckSec 300s; slowest mutation 420.5s"
    assert latency.evidence == ("mutation: 420.5s", "tests: 350.0s", "lint: 301.0s")


def test_test_files_and_test_support_files_are_each_left_out_of_the_diff(
    python_repo: Repo, home: Path, fake_time: FakeTime
) -> None:
    _branch(python_repo)
    python_repo.write("src/shop/test_rates.py", "def test_rates() -> None:\n    assert True\n")
    python_repo.write("tests/helpers.py", "HELP = 1\n")
    python_repo.commit("Add a test and a test helper")

    report = retro.analyze(python_repo.root, Config())

    assert report.facts["diff_lines"] == 1


def test_a_repetition_names_the_task_of_each_attempt_or_a_dash(
    python_repo: Repo, home: Path, fake_time: FakeTime
) -> None:
    root = python_repo.root
    _branch(python_repo)
    for task, tried in (("TASK-01", "run the tests"), (None, "fix the lint")):
        for _ in range(2):
            ep = Episode(state.now(), BRANCH, 1, "coder", task, tried, "fail", "exit 1", "abc")
            episodes.add_episode(root, ep, 10)

    report = retro.analyze(root, Config())

    assert sorted(line for a in report.anomalies for line in a.evidence) == [
        "[p1 - coder fail] fix the lint — exit 1",
        "[p1 - coder fail] fix the lint — exit 1",
        "[p1 TASK-01 coder fail] run the tests — exit 1",
        "[p1 TASK-01 coder fail] run the tests — exit 1",
    ]
