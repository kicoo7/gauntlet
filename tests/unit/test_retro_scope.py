"""Retro scopes hook events and approvals to the part and reads both names of a renamed story
(Rules A to C of #93)."""

import json
from pathlib import Path

import pytest

from gauntlet import git_ops
from gauntlet.agents.shared import records
from gauntlet.approvals import APPROVALS_FILE
from gauntlet.core import config
from gauntlet.core.config import Config
from gauntlet.memory import episodes, retro
from gauntlet.memory.episodes import Handoff
from gauntlet.memory.retro import Anomaly, Report
from gauntlet.plan import parse
from tests.conftest import FakeTime, Repo
from tests.hook_calls import own_home
from tests.stories import BRANCH, approve, write_plan

RENAMED = "feat/cart-v2"
MEMORY = config.Memory(max_repeats=10, max_plan_rounds=10)
CODER, REVIEWER = "gauntlet-coder", "gauntlet-code-reviewer"
THRESHOLDS = Config(
    retro=config.Retro(max_role_respawns=3, max_guard_denials=2, max_tool_failures=5)
)


@pytest.fixture
def home(monkeypatch: pytest.MonkeyPatch, tmp_path_factory: pytest.TempPathFactory) -> Path:
    return own_home(monkeypatch, tmp_path_factory)


def _plan(branch: str = BRANCH) -> str:
    """A plan of two parts: part 1 lists S1 and part 2 lists S2."""
    return (
        "# Plan: Audit the shop\n\n"
        f"- **Branch:** `{branch}` · **Base:** `origin/main`\n\n"
        "## 1. Problem & Goal\nAudit the shop.\n\n"
        "## 2. Gherkin Scenarios\n```gherkin\nFeature: Shop\n\n"
        "  Scenario: S1 Tax\n    Given a cart\n\n"
        "  Scenario: S2 Fee\n    Given a cart\n```\n\n"
        "## 3. Tasks\n\n"
        "### Part 1 of 2: Tax [S1]\n\n"
        "Estimated non-test diff: ~20 lines (`src/shop/tax.py`).\n\n"
        "<details><summary><strong>TASK-01</strong> · [S1] · Tax</summary>\n\n"
        "- **Change:** `src/shop/tax.py`\n\n</details>\n\n"
        "### Part 2 of 2: Fee [S2]\n\n"
        "Estimated non-test diff: ~5 lines (`src/shop/fee.py`).\n\n"
        "<details><summary><strong>TASK-02</strong> · [S2] · Fee</summary>\n\n"
        "- **Change:** `src/shop/fee.py`\n\n</details>\n"
    )


def _story(repo: Repo) -> str:
    """A committed story branch with the two-part plan; its HEAD."""
    repo.story_branch(BRANCH)
    write_plan(repo, _plan())
    repo.write("src/shop/tax.py", "RATE = 1\n")
    repo.write("tests/test_tax.py", "def test_tax() -> None:\n    assert True\n")
    return repo.commit("Add tax")


def _event(
    root: Path,
    at: float,
    kind: str,
    agent_id: str,
    agent_type: str = CODER,
    branch: str = BRANCH,
    session: str = "s-1",
    tool: str | None = None,
) -> None:
    role = "coder" if kind in ("denial", "failure") else None
    found = records.Event(
        at, kind, session, agent_id, agent_type, branch, "abc", role=role, tool=tool
    )
    records.append(root, found)


def _receipt(root: Path, at: float, part: int, role: str, verdict: str) -> None:
    ho = Handoff(at, BRANCH, part, role, verdict, f"s-{role}", "summary", "abc", None, "h" * 8)
    episodes.add_handoff(root, ho, MEMORY)


def _keys(report: Report) -> list[str]:
    return [anomaly.key for anomaly in report.anomalies]


def _one(report: Report, key: str) -> Anomaly:
    found = [anomaly for anomaly in report.anomalies if anomaly.key == key]
    assert len(found) == 1, (key, report.anomalies)
    return found[0]


def test_s1_an_unlock_test_approval_counts_only_on_the_part_of_its_scenario(
    python_repo: Repo, home: Path, fake_time: FakeTime
) -> None:
    root = python_repo.root
    _story(python_repo)
    approve(python_repo, items=["unlock-test:S1"])

    second = retro.analyze(root, Config(), part=2)

    assert second.facts["interventions"] == 0
    assert "interventions" not in _keys(second)

    first = retro.analyze(root, Config(), part=1)

    assert first.facts["interventions"] == 1
    assert _one(first, "interventions").evidence == ("unlock-test:S1",)


def test_s2_hook_events_of_part_1_stay_off_part_2_and_a_stop_after_its_receipt_closes_its_part(
    python_repo: Repo, home: Path, fake_time: FakeTime
) -> None:
    root = python_repo.root
    _story(python_repo)
    t = fake_time.at
    turns = [("c-0", 1, 2), ("c-1", 1, 2), ("c-2", 1, 1), ("c-3", 0, 1)]
    for n, (agent, denials, failures) in enumerate(turns):
        began = t + n * 100
        _event(root, began, "start", agent)
        for k in range(denials):
            _event(root, began + 10 + k, "denial", agent, tool="Write")
        for k in range(failures):
            _event(root, began + 20 + k, "failure", agent, tool="Bash")
        _event(root, began + 50, "stop", agent)
    review = t + 1000
    _event(root, review, "start", "r-1", REVIEWER)
    _receipt(root, review + 600, 1, "code-reviewer", "approved")
    _event(root, review + 700, "stop", "r-1", REVIEWER)
    coding = t + 2000
    _event(root, coding, "start", "c-9")
    _event(root, coding + 10, "denial", "c-9", tool="Write")
    _receipt(root, coding + 100, 2, "coder", "done")
    _event(root, coding + 150, "stop", "c-9")

    first = retro.analyze(root, THRESHOLDS, part=1)

    assert first.facts["denials"] == 3
    assert first.facts["tool_failures"] == 6
    assert first.facts["subagent_runs"] == 5
    assert first.facts["crashed_subagents"] == 0
    assert "subagent-crash" not in _keys(first)
    assert first.facts["slowest_subagent_s"] == 700.0
    assert _one(first, "role-respawns").subject == "coder"

    second = retro.analyze(root, THRESHOLDS, part=2)

    assert second.facts["denials"] == 1
    assert second.facts["tool_failures"] == 0
    assert second.facts["subagent_runs"] == 1
    assert second.facts["crashed_subagents"] == 0
    assert "subagent-crash" not in _keys(second)
    assert {"role-respawns", "guard-denials", "tool-failures"}.isdisjoint(_keys(second))


def test_s3_records_under_the_new_name_count_after_an_honest_branch_rename(
    python_repo: Repo, home: Path, fake_time: FakeTime
) -> None:
    root = python_repo.root
    commit = _story(python_repo)
    python_repo.git("branch", "-m", RENAMED)
    git_ops.exclude_local_paths(root)
    kept = {"planHash": parse(_plan()).content_hash, "commit": commit}
    renamed = {"items": [{"id": "extend-caps:1", "commit": commit}]}
    python_repo.write(APPROVALS_FILE, json.dumps({BRANCH: kept, RENAMED: renamed}))
    _event(root, fake_time.at, "denial", "c-1", branch=RENAMED, tool="Write")

    report = retro.analyze(root, Config(), part=1)

    assert report.branch == BRANCH
    assert report.facts["denials"] == 1
    assert report.facts["interventions"] == 1
    assert _one(report, "interventions").evidence == ("extend-caps:1",)


def test_s4_what_cannot_be_scoped_stays_counted(
    python_repo: Repo, home: Path, fake_time: FakeTime
) -> None:
    root = python_repo.root
    _story(python_repo)
    approve(python_repo, items=["unlock-test:S9"])
    for n in range(3):
        _event(root, fake_time.at + n, "denial", "c-1", tool="Write")

    for part in (1, 2):
        report = retro.analyze(root, Config(), part=part)

        assert (report.facts["denials"], report.facts["interventions"]) == (3, 1), part


def test_an_event_after_the_last_receipt_counts_on_the_part_of_that_receipt(
    python_repo: Repo, home: Path, fake_time: FakeTime
) -> None:
    root = python_repo.root
    _story(python_repo)
    t = fake_time.at
    _receipt(root, t + 100, 1, "coder", "done")
    _receipt(root, t + 200, 2, "coder", "done")
    _event(root, t + 300, "denial", "c-9", tool="Write")

    assert retro.analyze(root, Config(), part=1).facts["denials"] == 0
    assert retro.analyze(root, Config(), part=2).facts["denials"] == 1
