import json
from pathlib import Path
from typing import cast

import pytest

from gauntlet.core import state
from gauntlet.core.errors import UsageError
from gauntlet.memory import retro_ledger
from gauntlet.memory.retro_ledger import RetroEntry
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


def _entry(branch: str, part: int, head: str, tokens: int, at: float = 1.0) -> RetroEntry:
    return RetroEntry(at, branch, part, head, 60.0, 1, tokens, 0, 2, 0, 10, ("token-cap",))


def test_entry_round_trips_and_rejects_malformed_rows(repo: Repo) -> None:
    entry = _entry("feat/a", 2, "a" * 40, 500)
    row = entry.to_dict()

    assert RetroEntry.from_dict(row, "w") == entry
    assert row["anomalies"] == ["token-cap"] and row["escapedBugs"] == 0
    assert RetroEntry.from_dict({**row, "anomalies": []}, "w").anomalies == ()
    for bad_row in (
        {**row, "tokens": True},
        {**row, "tokens": -1},
        {**row, "tokens": 1.5},
        {**row, "durationS": -1.0},
        {**row, "anomalies": "token-cap"},
        {**row, "anomalies": [3]},
        {key: value for key, value in row.items() if key != "diffLines"},
    ):
        with pytest.raises(UsageError):
            RetroEntry.from_dict(bad_row, "w")


def test_entries_reads_nothing_without_a_ledger_and_refuses_a_broken_one(repo: Repo) -> None:
    assert retro_ledger.entries(repo.root) == []
    assert retro_ledger.ledger_file(repo.root) == _ledger(repo.root)

    _ledger(repo.root).write_text("{not json\n", encoding="utf-8")

    with pytest.raises(UsageError, match="retro.jsonl:1"):
        retro_ledger.entries(repo.root)

    _ledger(repo.root).unlink()
    _ledger(repo.root).mkdir()

    with pytest.raises(UsageError, match="cannot read"):
        retro_ledger.entries(repo.root)


def test_record_replaces_the_row_of_the_same_commit_and_appends_other_commits(repo: Repo) -> None:
    root = repo.root
    retro_ledger.record(root, _entry("feat/a", 1, "a" * 40, 1, at=1.0))
    retro_ledger.record(root, _entry("feat/b", 1, "b" * 40, 2, at=2.0))
    retro_ledger.record(root, _entry("feat/a", 1, "a" * 40, 3, at=3.0))
    retro_ledger.record(root, _entry("feat/a", 1, "c" * 40, 4, at=4.0))
    retro_ledger.record(root, _entry("feat/a", 2, "c" * 40, 5, at=5.0))

    assert [(e.branch, e.part, e.head[0], e.tokens) for e in retro_ledger.entries(root)] == [
        ("feat/b", 1, "b", 2),
        ("feat/a", 1, "a", 3),
        ("feat/a", 1, "c", 4),
        ("feat/a", 2, "c", 5),
    ]
    lines = _ledger(root).read_text(encoding="utf-8").splitlines()
    assert all(list(json.loads(ln)) == sorted(json.loads(ln)) for ln in lines)


def test_metrics_refuse_a_metric_name_without_a_value(monkeypatch: pytest.MonkeyPatch) -> None:
    entry = _entry("feat/a", 1, "a" * 40, 1)
    monkeypatch.setattr(retro_ledger, "METRICS", (*retro_ledger.METRICS, "unknown"))

    with pytest.raises(ValueError, match="zip"):
        entry.metrics()


def test_trend_compares_with_the_latest_row_of_every_other_story_part() -> None:
    current = _entry("feat/c", 1, "c" * 40, 30)
    history = [
        _entry("feat/a", 1, "a" * 40, 1000),
        _entry("feat/a", 1, "b" * 40, 10),
        _entry("feat/b", 2, "b" * 40, 20),
        _entry("feat/c", 1, "0" * 40, 9999),
    ]

    found = retro_ledger.trend(current, history)

    assert found.prior_parts == 2
    assert found.metrics["tokens"] == retro_ledger.TrendLine(30, 15.0, 15.0)
    assert found.metrics["anomalies"] == retro_ledger.TrendLine(1, 1.0, 0.0)
    assert list(found.metrics) == list(retro_ledger.METRICS)
    assert retro_ledger.lines(found)[0] == "trend vs 2 prior story parts in retro.jsonl:"
    assert "  tokens: 30 vs mean 15 (+15)" in retro_ledger.lines(found)
    assert "  duration_s: 60 vs mean 60 (+0)" in retro_ledger.lines(found)


def test_trend_without_other_story_parts_says_so() -> None:
    current = _entry("feat/c", 1, "c" * 40, 30)

    found = retro_ledger.trend(current, [_entry("feat/c", 1, "0" * 40, 7)])

    assert found == retro_ledger.Trend(0, {})
    assert retro_ledger.lines(found) == ["trend: no prior story parts in retro.jsonl yet"]
    assert retro_ledger.lines(retro_ledger.trend(current, [])) == retro_ledger.lines(found)


def test_trend_numbers_keep_one_decimal_only_when_needed() -> None:
    line = retro_ledger.TrendLine(7, 20 / 3, 7 - 20 / 3)

    assert retro_ledger.lines(retro_ledger.Trend(3, {"tokens": line}))[1] == (
        "  tokens: 7 vs mean 6.7 (+0.3)"
    )


def test_s612_retro_unmeasured_columns_display_na_without_statistics_error(
    python_repo: Repo, home: Path, fake_time: FakeTime, run_cli: RunCli
) -> None:
    # Backward-compatible parsing when "unmeasured" is omitted.
    legacy = _prior("feat/legacy", "1" * 40, 60.0, 100, 10)
    parsed_legacy = RetroEntry.from_dict(legacy, "w")
    assert parsed_legacy.unmeasured == ()

    # Round-trip with explicit unmeasured columns and all-unmeasured trend computation.
    unmeasured_cols = ("duration_s", "tokens", "denials", "failures")
    prior_unmeasured = RetroEntry(
        1.0, "feat/prior", 1, "2" * 40, 0.0, 0, 0, 0, 0, 0, 5, (), unmeasured_cols
    )
    assert RetroEntry.from_dict(prior_unmeasured.to_dict(), "w") == prior_unmeasured

    current_unmeasured = RetroEntry(
        2.0, BRANCH, 1, "3" * 40, 0.0, 0, 0, 0, 0, 0, 8, (), unmeasured_cols
    )
    found_trend = retro_ledger.trend(current_unmeasured, [prior_unmeasured])
    for col in unmeasured_cols:
        assert found_trend.metrics[col] == retro_ledger.TrendLine(None, None, None)
    assert found_trend.metrics["attempts"] == retro_ledger.TrendLine(0, 0.0, 0.0)
    rendered_lines = retro_ledger.lines(found_trend)
    for col in unmeasured_cols:
        assert f"  {col}: n/a vs mean n/a (n/a)" in rendered_lines
    assert "  attempts: 0 vs mean 0 (+0)" in rendered_lines

    # End-to-end CLI in agent mode: no clock, 0 token_counts, 0 hook events, 0 attempts.
    root = python_repo.root
    python_repo.story_branch(BRANCH)
    write_plan(python_repo, PLAN)
    python_repo.write("src/shop/tax.py", "RATE = 1\n")
    python_repo.commit("Add tax")
    retro_ledger.record(root, prior_unmeasured)

    cli_text = run_cli("retro", "--part", "1", cwd=root)
    assert cli_text.code == 0
    for col in unmeasured_cols:
        assert f"  {col}: n/a vs mean n/a (n/a)" in cli_text.out
    assert "  attempts: 0 vs mean 0 (+0)" in cli_text.out

    saved = retro_ledger.entries(root)[-1]
    assert set(saved.unmeasured) == set(unmeasured_cols)
    assert "attempts" not in saved.unmeasured

    cli_json = run_cli("retro", "--part", "1", "--json", cwd=root)
    assert cli_json.code == 0
    payload = json.loads(cli_json.out)
    for col in unmeasured_cols:
        assert payload["trend"]["metrics"][col] == {
            "current": None,
            "priorMean": None,
            "delta": None,
        }
    assert payload["trend"]["metrics"]["attempts"]["current"] == 0
