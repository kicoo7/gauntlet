import json
from pathlib import Path
from typing import cast

import pytest

from gauntlet import state
from tests.conftest import FakeTime, Repo, RunCli, run_git
from tests.hook_calls import own_home
from tests.stories import BRANCH, write_plan

PLAN = (
    "# Plan: Shop\n\n"
    f"- **Branch:** `{BRANCH}` · **Base:** `origin/main`\n\n"
    "## 3. Tasks\n\n"
    "### Part 1 of 2: Tax [S1]\n\n"
    "Estimated non-test diff: ~20 lines.\n\n"
    "### Part 2 of 2: Fee [S2]\n\n"
    "Estimated non-test diff: ~20 lines.\n"
)


@pytest.fixture
def home(monkeypatch: pytest.MonkeyPatch, tmp_path_factory: pytest.TempPathFactory) -> Path:
    return own_home(monkeypatch, tmp_path_factory)


def _prior(branch: str, head: str, seconds: float, tokens: int, lines: int) -> dict[str, object]:
    return {
        "v": 1,
        "at": 1.0,
        "branch": branch,
        "part": 1,
        "head": head,
        "durationS": seconds,
        "attempts": 1,
        "tokens": tokens,
        "denials": 0,
        "failures": 0,
        "escapedBugs": 0,
        "diffLines": lines,
        "anomalies": [],
    }


def _ledger(root: Path) -> Path:
    common = run_git(root, "rev-parse", "--path-format=absolute", "--git-common-dir")
    return Path(common.strip()) / "gauntlet" / "retro.jsonl"


def _rows(root: Path) -> list[dict[str, object]]:
    lines = _ledger(root).read_text(encoding="utf-8").splitlines()
    return [cast(dict[str, object], json.loads(line)) for line in lines if line.strip()]


def _keys(root: Path) -> list[tuple[object, object, object]]:
    return [(row["branch"], row["part"], row["head"]) for row in _rows(root)]


def test_s8_retro_ledger_records_idempotently_and_computes_trends(
    python_repo: Repo, home: Path, fake_time: FakeTime, run_cli: RunCli
) -> None:
    root = python_repo.root
    python_repo.story_branch(BRANCH)
    write_plan(python_repo, PLAN)
    python_repo.write("src/shop/tax.py", "".join(f"RATE_{i} = {i}\n" for i in range(10)))
    head = python_repo.commit("Add tax")
    state.resume_clock(root, BRANCH, 1)
    fake_time.wait(30)
    state.pause_clock(root, BRANCH, 1, tokens=20_000)
    seeded = [
        _prior("feat/a", "a" * 40, 900.0, 999_999, 999),
        _prior("feat/a", "b" * 40, 1200.0, 10_000, 20),
        _prior("feat/b", "c" * 40, 2400.0, 20_000, 40),
    ]
    _ledger(root).parent.mkdir(parents=True, exist_ok=True)
    _ledger(root).write_text("".join(json.dumps(row) + "\n" for row in seeded), encoding="utf-8")

    text = run_cli("retro", cwd=root)

    assert text.code == 0
    assert "PASS retro: no anomalies" in text.out
    assert "trend vs 2 prior story parts" in text.out
    assert "tokens: 20000 vs mean 15000 (+5000)" in text.out
    assert "duration_s: 1800 vs mean 1800 (+0)" in text.out
    assert "diff_lines: 10 vs mean 30 (-20)" in text.out
    assert len(_rows(root)) == 4
    current = _rows(root)[-1]
    assert (current["branch"], current["part"], current["head"]) == (BRANCH, 1, head)
    assert (current["durationS"], current["tokens"], current["diffLines"]) == (1800.0, 20_000, 10)
    assert current["anomalies"] == []

    fake_time.wait(5)
    again = run_cli("retro", "--json", cwd=root)

    assert again.code == 0
    found = json.loads(again.out)
    assert (found["branch"], found["part"], found["head"]) == (BRANCH, 1, head)
    assert found["trend"]["priorParts"] == 2
    assert found["trend"]["metrics"]["tokens"] == {
        "current": 20_000,
        "priorMean": 15_000.0,
        "delta": 5_000.0,
    }
    assert found["trend"]["metrics"]["diff_lines"] == {
        "current": 10,
        "priorMean": 30.0,
        "delta": -20.0,
    }
    assert _keys(root).count((BRANCH, 1, head)) == 1
    assert len(_rows(root)) == 4

    python_repo.write("src/shop/tax.py", "".join(f"RATE_{i} = {i}\n" for i in range(12)))
    newer = python_repo.commit("Add more rates")

    moved = json.loads(run_cli("retro", "--json", cwd=root).out)

    assert len(_rows(root)) == 5
    assert (BRANCH, 1, newer) in _keys(root)
    assert moved["trend"]["priorParts"] == 2
    assert moved["trend"]["metrics"]["diff_lines"]["current"] == 12

    second = json.loads(run_cli("retro", "--part", "2", "--json", cwd=root).out)

    assert len(_rows(root)) == 6
    assert _keys(root)[-1] == (BRANCH, 2, newer)
    assert second["trend"]["priorParts"] == 3
    assert second["trend"]["metrics"]["tokens"] == {
        "current": 0,
        "priorMean": 50_000 / 3,
        "delta": -50_000 / 3,
    }
    assert _rows(root)[:3] == seeded
