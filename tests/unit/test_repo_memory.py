import io
import json
import sys
from argparse import Namespace
from collections.abc import Sequence
from pathlib import Path

import pytest

from gauntlet.core import caps
from gauntlet.core.config import Config, Memory
from gauntlet.core.errors import EXIT_OK, EXIT_USAGE, UsageError
from gauntlet.memory import episodes, repo_memory, retro
from gauntlet.memory.episodes import Episode, Handoff
from tests.conftest import FakeTime, Repo, RunCli
from tests.stories import BRANCH, plan_text, write_plan

_SCENARIO = "  Scenario: S1 — adds discount\n    Given a cart\n    When total runs\n    Then 2\n"


def _ep(
    branch: str = "feat/demo",
    part: int = 1,
    task_type: str = "bugfix",
    files: Sequence[str] = ("src/shop/cart.py",),
    outcome: str = "pass",
    episodes_raw: int = 4,
    changes: int = 0,
    lessons: Sequence[str] = ("Keep it small",),
    prs: Sequence[int] = (),
    at: float | None = None,
) -> repo_memory.CompactedEpisode:
    return repo_memory.CompactedEpisode(
        branch=branch,
        part=part,
        task_type=task_type,
        files=tuple(files),
        outcome=outcome,
        episodes_raw=episodes_raw,
        changes=changes,
        lessons=tuple(lessons),
        prs=tuple(prs),
        at=at,
    )


def _write_jsonl(root: Path, rows: Sequence[object]) -> Path:
    path = repo_memory.episodes_file(root)
    path.parent.mkdir(parents=True, exist_ok=True)
    lines = [row if isinstance(row, str) else json.dumps(row) for row in rows]
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return path


def _setup_story(repo: Repo, branch: str = BRANCH) -> str:
    repo.story_branch(branch)
    write_plan(repo, plan_text(_SCENARIO, ["tests/test_cart.py"], ["src/shop/cart.py"], branch))
    repo.write("src/shop/cart.py", "def total(prices: list[float]) -> float:\n    return 0.0\n")
    return repo.commit("Update cart")


def test_s1_compact_writes_schema_v1_upserts_in_place_and_keeps_raw_store(
    python_repo: Repo, fake_time: FakeTime
) -> None:
    root = python_repo.root
    head = _setup_story(python_repo, "feat/fix-bom")
    mem = Memory()
    episodes.add_episode(
        root,
        Episode(1.0, "feat/fix-bom", 1, "coder", "TASK-01", "try 1", "fail", "bom", head),
        mem.max_repeats,
    )
    episodes.add_episode(
        root,
        Episode(2.0, "feat/fix-bom", 1, "coder", "TASK-01", "try 2", "pass", "", head),
        mem.max_repeats,
    )
    episodes.add_handoff(
        root,
        Handoff(
            3.0, "feat/fix-bom", 1, "plan-reviewer", "changes", "s1", "split", head, None, None
        ),
        mem,
    )
    episodes.add_handoff(
        root,
        Handoff(4.0, "feat/fix-bom", 1, "code-reviewer", "changes", "s2", "nit", head, None, None),
        mem,
    )
    episodes.add_handoff(
        root,
        Handoff(5.0, "feat/fix-bom", 1, "code-reviewer", "approved", "s3", "ok", head, None, None),
        mem,
    )
    raw_before = episodes.store_file(root).read_bytes()

    saved = repo_memory.compact(root, task_type="bugfix", lessons=("Check BOM",), prs=(124,))

    lines = repo_memory.episodes_file(root).read_text(encoding="utf-8").splitlines()
    assert len(lines) == 1
    row = json.loads(lines[0])
    assert row == {
        "v": 1,
        "branch": "feat/fix-bom",
        "part": 1,
        "task_type": "bugfix",
        "files": ["src/shop/cart.py"],
        "outcome": "pass",
        "episodes_raw": 5,
        "changes": 1,
        "lessons": ["Check BOM"],
        "prs": [124],
        "at": fake_time.at,
    }
    assert repo_memory.read_compacted(root) == [saved]

    other = repo_memory.upsert_compacted(root, _ep(branch="feat/other", part=1))
    updated = repo_memory.compact(
        root, task_type="bugfix", lessons=("Check BOM", "Check EOF"), prs=(124, 125)
    )

    records = repo_memory.read_compacted(root)
    assert records == [updated, other]
    assert updated.files == ("src/shop/cart.py",)
    assert updated.lessons == ("Check BOM", "Check EOF")
    assert updated.prs == (124, 125)
    assert episodes.store_file(root).read_bytes() == raw_before


@pytest.mark.parametrize(
    "bad_row",
    [
        "{not valid json",
        ["not", "an", "object"],
        {
            "branch": "b",
            "part": 1,
            "task_type": "fix",
            "files": [],
            "outcome": "pass",
            "episodes_raw": 0,
            "changes": 0,
            "lessons": [],
        },
        {
            "v": 2,
            "branch": "b",
            "part": 1,
            "task_type": "fix",
            "files": [],
            "outcome": "pass",
            "episodes_raw": 0,
            "changes": 0,
            "lessons": [],
        },
        {
            "v": True,
            "branch": "b",
            "part": 1,
            "task_type": "fix",
            "files": [],
            "outcome": "pass",
            "episodes_raw": 0,
            "changes": 0,
            "lessons": [],
        },
        {
            "v": 1,
            "branch": "b",
            "part": True,
            "task_type": "fix",
            "files": [],
            "outcome": "pass",
            "episodes_raw": 0,
            "changes": 0,
            "lessons": [],
        },
        {
            "v": 1,
            "branch": "b",
            "part": 0,
            "task_type": "fix",
            "files": [],
            "outcome": "pass",
            "episodes_raw": 0,
            "changes": 0,
            "lessons": [],
        },
        {
            "v": 1,
            "branch": "b",
            "part": 1,
            "task_type": "fix",
            "files": [],
            "outcome": "pass",
            "episodes_raw": False,
            "changes": 0,
            "lessons": [],
        },
        {
            "v": 1,
            "branch": "b",
            "part": 1,
            "task_type": "fix",
            "files": [],
            "outcome": "pass",
            "episodes_raw": -1,
            "changes": 0,
            "lessons": [],
        },
        {
            "v": 1,
            "branch": "b",
            "part": 1,
            "task_type": "fix",
            "files": [],
            "outcome": "pass",
            "episodes_raw": 0,
            "changes": True,
            "lessons": [],
        },
        {
            "v": 1,
            "branch": "b",
            "part": 1,
            "task_type": "fix",
            "files": [],
            "outcome": "pass",
            "episodes_raw": 0,
            "changes": -1,
            "lessons": [],
        },
        {
            "v": 1,
            "branch": "b",
            "part": 1,
            "task_type": "fix",
            "files": [],
            "outcome": "pass",
            "episodes_raw": 0,
            "changes": 0,
            "lessons": [],
            "prs": [True],
        },
        {
            "v": 1,
            "branch": "b",
            "part": 1,
            "task_type": "fix",
            "files": [],
            "outcome": "pass",
            "episodes_raw": 0,
            "changes": 0,
            "lessons": [],
            "prs": [0],
        },
        {
            "v": 1,
            "branch": "b",
            "part": 1,
            "task_type": "fix",
            "files": [],
            "outcome": "pass",
            "episodes_raw": 0,
            "changes": 0,
            "lessons": [],
            "prs": None,
        },
        {
            "v": 1,
            "branch": "b",
            "part": 1,
            "task_type": "fix",
            "files": [],
            "outcome": "pass",
            "episodes_raw": 0,
            "changes": 0,
            "lessons": [],
            "at": True,
        },
        {
            "v": 1,
            "branch": "",
            "task_type": "fix",
            "part": 1,
            "files": [],
            "outcome": "pass",
            "episodes_raw": 0,
            "changes": 0,
            "lessons": [],
        },
    ],
)
def test_s1_invalid_compacted_records_fail_closed(tmp_path: Path, bad_row: object) -> None:
    _write_jsonl(tmp_path, [bad_row])

    with pytest.raises(UsageError):
        repo_memory.read_compacted(tmp_path)


def test_s1_omitted_optional_fields_default_and_direct_bool_fails(tmp_path: Path) -> None:
    _write_jsonl(
        tmp_path,
        [
            {
                "v": 1,
                "branch": "feat/clean",
                "part": 1,
                "task_type": "feature",
                "files": ["src/a.py"],
                "outcome": "pass",
                "episodes_raw": 0,
                "changes": 0,
                "lessons": [],
            }
        ],
    )

    loaded = repo_memory.read_compacted(tmp_path)

    assert loaded == [
        _ep(
            branch="feat/clean",
            task_type="feature",
            files=("src/a.py",),
            episodes_raw=0,
            lessons=(),
        )
    ]
    assert "at" not in loaded[0].to_dict()
    assert loaded[0].to_dict()["prs"] == []
    with pytest.raises(UsageError):
        _ep(part=True)
    with pytest.raises(UsageError):
        _ep(prs=(0,))


def test_s2_check_memory_passes_when_absent_or_within_cap(tmp_path: Path) -> None:
    empty = repo_memory.check_memory(tmp_path)
    assert (empty.ok, empty.episodes_count, empty.chars, empty.problems) == (True, 0, 0, ())

    lessons = repo_memory.lessons_file(tmp_path)
    lessons.parent.mkdir(parents=True, exist_ok=True)
    lessons.write_text("x" * 6000, encoding="utf-8")
    only_lessons = repo_memory.check_memory(tmp_path)
    assert (only_lessons.ok, only_lessons.episodes_count, only_lessons.chars) == (True, 0, 6000)

    _write_jsonl(tmp_path, [_ep(branch="feat/a").to_dict(), "", _ep(branch="feat/b").to_dict()])
    both = repo_memory.check_memory(tmp_path)
    assert both.ok is True
    assert (both.episodes_count, both.chars, both.max_chars, both.problems) == (2, 6000, 6000, ())
    assert both.to_dict() == {
        "ok": True,
        "episodesCount": 2,
        "chars": 6000,
        "maxChars": 6000,
        "problems": [],
    }


def test_s2_check_memory_reports_all_problems_and_rejects_bad_max_chars(tmp_path: Path) -> None:
    lessons = repo_memory.lessons_file(tmp_path)
    lessons.parent.mkdir(parents=True, exist_ok=True)
    lessons.write_text("x" * 6001, encoding="utf-8")
    _write_jsonl(
        tmp_path,
        [
            _ep(branch="feat/ok").to_dict(),
            "{bad json",
            {**_ep(branch="feat/v2").to_dict(), "v": 2},
        ],
    )

    result = repo_memory.check_memory(tmp_path)

    assert result.ok is False
    assert (result.episodes_count, result.chars) == (1, 6001)
    assert len(result.problems) == 3

    for bad_cap in (0, -1, True, False):
        with pytest.raises(UsageError):
            repo_memory.check_memory(tmp_path, max_chars=bad_cap)


def test_s3_churn_alerts_orders_file_and_branch_alerts_deterministically(tmp_path: Path) -> None:
    outside_window = [
        _ep(branch="old/1", task_type="bugfix", files=("old.py",), episodes_raw=50, changes=10),
        _ep(branch="old/2", task_type="bugfix", files=("old.py",), episodes_raw=20, changes=5),
    ]
    recent = [
        _ep(branch="f/1", task_type="bugfix", files=("hot.py", "hot.py", "a.py", "b.py", "old.py")),
        _ep(branch="f/2", task_type="lock-HARDENING", files=("hot.py", "a.py", "b.py")),
        _ep(branch="f/3", task_type="retro-fix", files=("hot.py", "a.py", "b.py")),
        _ep(branch="f/4", task_type="guard-hardening", files=("hot.py", "feat.py")),
        _ep(branch="f/5", task_type="bugfix", files=("feat.py", "once.py", "once.py", "once.py")),
        _ep(
            branch="f/6",
            task_type="product-feature",
            files=("feat.py",),
            episodes_raw=15,
            changes=3,
        ),
        _ep(branch="f/7", task_type="product-feature", files=("feat.py",)),
        _ep(branch="f/8", task_type="product-feature", files=("feat.py",)),
        _ep(branch="fix/beta", part=2, task_type="feature", files=(), episodes_raw=16, changes=1),
        _ep(branch="fix/alpha", part=1, task_type="feature", files=(), episodes_raw=16, changes=0),
        _ep(branch="fix/gamma", part=1, task_type="feature", files=(), episodes_raw=4, changes=4),
        _ep(branch="f/12", task_type="feature", files=()),
        _ep(branch="f/13", task_type="feature", files=()),
        _ep(branch="f/14", task_type="feature", files=()),
        _ep(branch="f/15", task_type="feature", files=()),
    ]
    all_eps = outside_window + recent

    alerts = repo_memory.churn_alerts(all_eps)

    assert [(a.kind, a.subject, a.count) for a in alerts] == [
        ("file", "hot.py", 4),
        ("file", "a.py", 3),
        ("file", "b.py", 3),
        ("branch", "fix/alpha part 1", 16),
        ("branch", "fix/beta part 2", 16),
        ("branch", "fix/gamma part 1", 4),
    ]
    assert all(a.message.startswith("[CHURN-ALERT]") for a in alerts)
    assert "hot.py" in alerts[0].message and "4" in alerts[0].message
    assert "fix/beta" in alerts[4].message and "part 2" in alerts[4].message
    assert "16" in alerts[4].message and "1" in alerts[4].message
    assert repo_memory.churn_alerts_for(tmp_path) == ()

    _write_jsonl(tmp_path, [ep.to_dict() for ep in all_eps])
    assert repo_memory.churn_alerts_for(tmp_path) == alerts

    for bad_win in (0, True):
        with pytest.raises(UsageError):
            repo_memory.churn_alerts([], window=bad_win)


def test_s5_retro_surfaces_churn_alerts_and_keeps_absent_behavior(
    python_repo: Repo,
    fake_time: FakeTime,
    run_cli: RunCli,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    root = python_repo.root
    _setup_story(python_repo)

    with monkeypatch.context() as mp:
        mp.chdir(root)
        buf = io.StringIO()
        mp.setattr(sys, "stdout", buf)
        code, _ = retro.run(Namespace(part=None, json=False))
    assert code == EXIT_OK
    assert buf.getvalue().splitlines()[0] == "PASS retro: no anomalies"
    assert "[CHURN-ALERT]" not in buf.getvalue()

    absent_json = json.loads(run_cli("retro", "--json", cwd=root).out)
    assert absent_json["churnAlerts"] == []

    _write_jsonl(
        root,
        [
            _ep(branch="fix/1", task_type="bugfix", files=("src/shop/cart.py",)).to_dict(),
            _ep(branch="fix/2", task_type="hardening", files=("src/shop/cart.py",)).to_dict(),
            _ep(
                branch="fix/3",
                part=2,
                task_type="bugfix",
                files=("src/shop/cart.py",),
                episodes_raw=20,
                changes=5,
            ).to_dict(),
        ],
    )

    text = run_cli("retro", cwd=root)
    lines = text.out.splitlines()
    assert text.code == EXIT_OK
    assert lines[0] == "PASS retro: no anomalies"
    trend_idx = next(i for i, ln in enumerate(lines) if ln.startswith("trend"))
    churn_idxs = [i for i, ln in enumerate(lines) if ln.startswith("[CHURN-ALERT]")]
    assert len(churn_idxs) == 2
    assert churn_idxs[0] > trend_idx

    payload = json.loads(run_cli("retro", "--json", cwd=root).out)
    assert [(a["kind"], a["subject"], a["count"]) for a in payload["churnAlerts"]] == [
        ("file", "src/shop/cart.py", 3),
        ("branch", "fix/3 part 2", 20),
    ]


def test_s5_retro_fails_closed_with_exit_2_on_malformed_repo_memory(
    python_repo: Repo, fake_time: FakeTime, run_cli: RunCli
) -> None:
    root = python_repo.root
    _setup_story(python_repo)

    _write_jsonl(root, ["{corrupt json"])
    assert run_cli("retro", cwd=root).code == EXIT_USAGE

    _write_jsonl(root, [{**_ep().to_dict(), "v": 2}])
    assert run_cli("retro", "--json", cwd=root).code == EXIT_USAGE


def test_non_list_files_and_unreadable_utf8_fail_closed(tmp_path: Path) -> None:
    _write_jsonl(tmp_path, [{**_ep().to_dict(), "files": "src/a.py"}])
    with pytest.raises(UsageError):
        repo_memory.read_compacted(tmp_path)

    ep_path = repo_memory.episodes_file(tmp_path)
    ep_path.write_bytes(b"\xff\xfe")
    with pytest.raises(UsageError):
        repo_memory.read_compacted(tmp_path)

    lessons_path = repo_memory.lessons_file(tmp_path)
    lessons_path.write_bytes(b"\xff\xfe")
    checked = repo_memory.check_memory(tmp_path)
    assert checked.ok is False
    assert len(checked.problems) == 2
    assert all("cannot read" in problem for problem in checked.problems)


def test_compact_explicit_target_and_absent_base(
    python_repo: Repo, fake_time: FakeTime, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = python_repo.root
    explicit = repo_memory.compact(
        root,
        branch="feat/explicit",
        part=2,
        files=("src/x.py",),
        outcome="blocked",
    )
    assert (explicit.branch, explicit.part, explicit.files, explicit.outcome) == (
        "feat/explicit",
        2,
        ("src/x.py",),
        "blocked",
    )

    def _no_base(_root: Path) -> caps.Source:
        return caps.Source(Config(), None, "built-in caps")

    monkeypatch.setattr(caps, "committed", _no_base)
    no_base = repo_memory.compact(root, branch="feat/no-base", part=1)
    assert (no_base.files, no_base.outcome, no_base.episodes_raw, no_base.changes) == (
        (),
        "pass",
        0,
        0,
    )
