import itertools
import time
from pathlib import Path

import pytest

from gauntlet import baseline, config, gate, sabotage
from gauntlet.errors import UsageError
from gauntlet.memory import gate_runs
from gauntlet.memory.gate_runs import GateRun
from tests.conftest import Repo
from tests.stories import BRANCH


def _fake_baseline(
    _root: Path, _settings: config.Config, base: str, _fresh: bool
) -> baseline.Baseline:
    return baseline.Baseline(
        base,
        True,
        0.0,
        baseline.BaseTests((), None),
        baseline.BaseTypes(()),
        baseline.BaseImports((), ()),
    )


def _fake_prove(
    _root: Path, _settings: config.Config, *, include_slow: bool = True
) -> sabotage.Proof:
    _ = include_slow
    return sabotage.Proof(True, True, 0.0, (), {}, ())


def test_gate_run_records_bounded_monotonic_durations(
    js_repo: Repo, monkeypatch: pytest.MonkeyPatch
) -> None:
    js_repo.story_branch(BRANCH)
    js_repo.write("README.md", "# Shop\n\nMonotonic timing check.\n")
    js_repo.commit("Update README")

    ticks = itertools.count(1000.0, 0.25)
    monkeypatch.setattr(time, "monotonic", lambda: next(ticks))
    monkeypatch.setattr(baseline, "load", _fake_baseline)
    monkeypatch.setattr(sabotage, "prove", _fake_prove)

    verdict = gate.run(
        js_repo.root, config.load(js_repo.root), gate.Options(fast=True, as_json=True)
    )
    assert verdict.ok

    recorded = gate_runs.last_pass(js_repo.root, BRANCH, 1)
    assert recorded is not None
    assert 0.0 < recorded.duration_s < 100.0
    assert "clean-tree" in recorded.checks
    assert all(0.0 < elapsed < 100.0 for elapsed in recorded.checks.values())


def test_gate_run_accepts_zero_check_duration_and_rejects_string_duration() -> None:
    parsed = GateRun.from_dict(
        {
            "branch": "feat/cart",
            "part": 1,
            "head": "a" * 40,
            "at": 10.0,
            "fast": False,
            "durationS": 0.0,
            "checks": {"clean-tree": 0.0},
        },
        "gate-runs.json",
    )
    assert parsed.duration_s == 0.0
    assert parsed.checks == {"clean-tree": 0.0}

    with pytest.raises(UsageError, match="durationS"):
        GateRun.from_dict(
            {
                "branch": "feat/cart",
                "part": 1,
                "head": "a" * 40,
                "at": 10.0,
                "fast": False,
                "durationS": "1.0",
            },
            "gate-runs.json",
        )
