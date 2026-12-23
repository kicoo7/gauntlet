"""A review round counts once: the Verifier's receipt speaks for the Review it answered
(Rule D of #93), for Metric 6 and for Metric 11."""

from pathlib import Path

import pytest

from gauntlet.core import config, state
from gauntlet.core.config import Config
from gauntlet.memory import episodes, lint_candidates, retro
from gauntlet.memory.episodes import Episode, Handoff
from gauntlet.memory.retro import Report
from tests.conftest import FakeTime, Repo
from tests.hook_calls import own_home
from tests.stories import BRANCH, write_plan

MEMORY = config.Memory(max_repeats=10, max_plan_rounds=10)
HEAD, FIXED = "a" * 40, "b" * 40
PLAN = (
    "# Plan: Audit the shop\n\n"
    f"- **Branch:** `{BRANCH}` · **Base:** `origin/main`\n\n"
    "## 1. Problem & Goal\nAudit the shop.\n\n"
    "## 2. Gherkin Scenarios\n```gherkin\nFeature: Shop\n\n"
    "  Scenario: S1 Tax\n    Given a cart\n```\n\n"
    "## 3. Tasks\n\n"
    "### Part 1 of 1: Tax [S1]\n\n"
    "Estimated non-test diff: ~20 lines (`src/shop/tax.py`).\n\n"
    "<details><summary><strong>TASK-01</strong> · [S1] · Tax</summary>\n\n"
    "- **Change:** `src/shop/tax.py`\n\n</details>\n"
)


@pytest.fixture
def home(monkeypatch: pytest.MonkeyPatch, tmp_path_factory: pytest.TempPathFactory) -> Path:
    return own_home(monkeypatch, tmp_path_factory)


def _story(repo: Repo) -> None:
    repo.story_branch(BRANCH)
    write_plan(repo, PLAN)
    repo.write("src/shop/tax.py", "RATE = 1\n")
    repo.write("tests/test_tax.py", "def test_tax() -> None:\n    assert True\n")
    repo.commit("Add tax")


def _receipt(
    verdict: str, summary: str, head: str = HEAD, branch: str = BRANCH, part: int = 1
) -> Handoff:
    """A code-reviewer receipt: a Review, or the Verifier that answers it."""
    return Handoff(
        state.now(), branch, part, "code-reviewer", verdict, "s-1", summary, head, None, "h" * 8
    )


def _record(root: Path, *receipts: Handoff) -> None:
    for ho in receipts:
        episodes.add_handoff(root, ho, MEMORY)


def _keys(report: Report) -> list[str]:
    return [anomaly.key for anomaly in report.anomalies]


def _ranked(
    root: Path, history: list[Episode | Handoff]
) -> list[tuple[str, int, int, tuple[str, ...]]]:
    found, _ = lint_candidates.rank(root, Config(), history)
    return [(c.rule_id, c.evidence.count, c.score, c.evidence.stories) for c in found]


def test_s5_a_review_the_verifier_disproved_is_no_escaped_bug(
    python_repo: Repo, home: Path, fake_time: FakeTime
) -> None:
    root = python_repo.root
    _story(python_repo)
    _record(root, _receipt("changes", "off-by-one in tax"), _receipt("approved", "not a bug"))

    report = retro.analyze(root, Config(), part=1)

    assert report.facts["escaped_bugs"] == 0
    assert "escaped-bugs" not in _keys(report)


def test_s6_a_review_the_verifier_confirmed_is_one_escaped_bug(
    python_repo: Repo, home: Path, fake_time: FakeTime
) -> None:
    root = python_repo.root
    _story(python_repo)
    review = _receipt("changes", "off-by-one (review)")
    _record(root, review, _receipt("changes", "off-by-one (verified)"))
    state.record_attempt(root, BRANCH, 1, "review")

    report = retro.analyze(root, Config(), part=1)

    assert report.facts["escaped_bugs"] == 1
    escaped = [a for a in report.anomalies if a.key == "escaped-bugs"]
    assert [a.evidence for a in escaped] == [("off-by-one (verified)",)]


def _confirmed(branch: str) -> list[Episode | Handoff]:
    return [
        _receipt("changes", "bare except in foo.py", branch=branch),
        _receipt("changes", "bare except in foo.py ratchet: ruff:E722", branch=branch),
    ]


def test_s7_metric_11_counts_a_confirmed_round_once(tmp_path: Path) -> None:
    assert _ranked(tmp_path, _confirmed("feat/x")) == []

    both = _confirmed("feat/x") + _confirmed("feat/y")

    assert _ranked(tmp_path, both) == [("E722", 2, 6, ("feat/x#p1", "feat/y#p1"))]


def test_s8_metric_11_never_scores_a_disproved_review(tmp_path: Path) -> None:
    history: list[Episode | Handoff] = [
        receipt
        for branch in ("feat/x", "feat/y")
        for receipt in (
            _receipt("changes", "console.log left in cart.ts", branch=branch),
            _receipt("approved", "no console.log there", branch=branch),
        )
    ]

    assert _ranked(tmp_path, history) == []


def test_s9_an_unverified_rejection_and_a_new_round_after_a_fix_still_count(
    python_repo: Repo, home: Path, fake_time: FakeTime, tmp_path: Path
) -> None:
    root = python_repo.root
    _story(python_repo)
    rounds = [_receipt("changes", "ruff E722 in foo.py"), _receipt("changes", "ruff E722", FIXED)]
    _record(root, *rounds)

    report = retro.analyze(root, Config(), part=1)

    assert report.facts["escaped_bugs"] == 2
    assert [(rule, count) for rule, count, _, _ in _ranked(tmp_path, [*rounds])] == [("E722", 2)]
