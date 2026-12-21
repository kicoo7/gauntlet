import json
from collections.abc import Sequence
from pathlib import Path

import pytest

from gauntlet import cli
from gauntlet.core import git_ops
from gauntlet.core.config import Memory
from gauntlet.memory import commands, episodes, recall, repo_memory
from gauntlet.memory.episodes import Handoff
from tests.conftest import Repo, RunCli
from tests.stories import BRANCH, plan_text, write_plan

_SCENARIO = "  Scenario: S1 — adds discount\n    Given a cart\n    When total runs\n    Then 2\n"

_REORDERED_LESSONS = """# Living Observational Memory

> Preamble text ignored by section parser.

## [GRADUATED] Mechanical Ratchets
- Graduated rule already enforced mechanically.

## [PITFALL] Verified Technical Traps
- Handle UTF-8 BOM when parsing config files.

## [ARCHITECTURE] Honest Threat Model
- GitHub Actions CI is the only out-of-process security boundary.

## Unrecognized Heading
- Unrecognized heading body should not leak into known sections.

## [CONSTRAINT] Gate Invariants
- Keep every changed function at CRAP <= 6.

## [CHURN-ALERT] Cross-PR Oscillation
- Avoid adding another exemption heuristic to locks.py.
"""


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
    )


def _write_jsonl(root: Path, rows: Sequence[object]) -> Path:
    path = repo_memory.episodes_file(root)
    path.parent.mkdir(parents=True, exist_ok=True)
    lines = [row if isinstance(row, str) else json.dumps(row) for row in rows]
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return path


def _write_lessons(root: Path, text: str) -> Path:
    path = repo_memory.lessons_file(root)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def _setup_story(repo: Repo, branch: str = BRANCH) -> str:
    repo.story_branch(branch)
    write_plan(repo, plan_text(_SCENARIO, ["tests/test_cart.py"], ["src/shop/cart.py"], branch))
    repo.write("src/shop/cart.py", "def total(prices: list[float]) -> float:\n    return 0.0\n")
    return repo.commit("Update cart")


def _seed_recall_repo(repo: Repo) -> None:
    head = _setup_story(repo, "feat/recall-demo")
    _write_lessons(repo.root, _REORDERED_LESSONS)
    rows = [
        _ep(
            branch="fix/old-locks",
            task_type="lock-hardening",
            files=("src/gauntlet/locks.py",),
            lessons=("Old locks fix",),
        ).to_dict(),
        _ep(
            branch="fix/mid-locks",
            task_type="bugfix",
            files=("src/gauntlet/locks.py",),
            lessons=("Mid locks fix",),
        ).to_dict(),
        _ep(
            branch="fix/new-locks",
            task_type="lock-hardening",
            files=("src/gauntlet/locks.py",),
            lessons=("New locks fix",),
        ).to_dict(),
        _ep(
            branch="feat/protocol-dir",
            task_type="refactor",
            files=("src/gauntlet/gate/protocol/",),
            lessons=("Protocol dir refactor",),
        ).to_dict(),
        _ep(
            branch="feat/exact-locks",
            task_type="feature",
            files=("src/gauntlet/gate/protocol/locks.py",),
            lessons=("Exact locks feature",),
        ).to_dict(),
        _ep(
            branch="feat/kw-locks",
            task_type="feature",
            files=("src/gauntlet/other.py",),
            lessons=("Avoid locks contention",),
        ).to_dict(),
        _ep(
            branch="feat/unrelated",
            task_type="feature",
            files=("src/shop/cart.py",),
            lessons=("Discount math",),
        ).to_dict(),
    ]
    _write_jsonl(repo.root, rows)
    episodes.add_handoff(
        repo.root,
        Handoff(
            1.0,
            "feat/recall-demo",
            1,
            "coder",
            "done",
            "s-coder",
            "RAW_CODER_HANDOFF_SECRET",
            head,
            None,
            None,
        ),
        Memory(),
    )


def test_s4_recall_roles_section_reordering_stem_match_and_live_churn(
    python_repo: Repo, run_cli: RunCli
) -> None:
    _seed_recall_repo(python_repo)
    query = "src/gauntlet/gate/protocol/locks.py"

    default_res = run_cli("memory", "recall", query, cwd=python_repo.root)
    assert default_res.code == 0, default_res.err
    for expected in (
        "[CHURN-ALERT]",
        "[ARCHITECTURE]",
        "[CONSTRAINT]",
        "[PITFALL]",
        "[CHURN-ALERT] src/gauntlet/locks.py touched in 3 fix/hardening episodes (last 15)",
        "feat/exact-locks",
        "feat/protocol-dir",
        "fix/new-locks",
        "src/gauntlet/locks.py",
    ):
        assert expected in default_res.out
    for excluded in (
        "[GRADUATED]",
        "Unrecognized heading body",
        "RAW_CODER_HANDOFF_SECRET",
        "fix/mid-locks",
        "fix/old-locks",
        "feat/kw-locks",
        "feat/unrelated",
    ):
        assert excluded not in default_res.out

    plan_rev = run_cli("memory", "recall", "--role", "plan-reviewer", query, cwd=python_repo.root)
    assert plan_rev.code == 0, plan_rev.err
    assert "[CHURN-ALERT]" in plan_rev.out
    assert "[ARCHITECTURE]" in plan_rev.out
    assert "[CONSTRAINT]" in plan_rev.out
    assert "[PITFALL]" in plan_rev.out
    assert "fix/new-locks" in plan_rev.out

    coder = run_cli("memory", "recall", "--role", "coder", query, cwd=python_repo.root)
    assert coder.code == 0, coder.err
    assert "[PITFALL]" in coder.out
    assert "[CONSTRAINT]" in coder.out
    assert "feat/exact-locks" in coder.out
    assert "fix/new-locks" in coder.out
    assert "[CHURN-ALERT]" not in coder.out
    assert "[ARCHITECTURE]" not in coder.out
    assert "[GRADUATED]" not in coder.out

    reviewer = run_cli("memory", "recall", "--role", "code-reviewer", query, cwd=python_repo.root)
    assert reviewer.code == 0, reviewer.err
    assert "[PITFALL]" in reviewer.out
    assert "[CONSTRAINT]" in reviewer.out
    for hidden in (
        "[CHURN-ALERT]",
        "[ARCHITECTURE]",
        "[GRADUATED]",
        "feat/exact-locks",
        "feat/protocol-dir",
        "fix/new-locks",
        "RAW_CODER_HANDOFF_SECRET",
    ):
        assert hidden not in reviewer.out


def test_s4_recall_ranking_missing_sections_and_json_contract(
    python_repo: Repo, run_cli: RunCli
) -> None:
    _seed_recall_repo(python_repo)
    query = "src/gauntlet/gate/protocol/locks.py"

    as_json = run_cli("memory", "recall", "--json", query, cwd=python_repo.root)
    assert as_json.code == 0, as_json.err
    payload = json.loads(as_json.out)
    assert payload["role"] == "planner"
    assert set(payload["sections"]) == {
        "[CHURN-ALERT]",
        "[ARCHITECTURE]",
        "[CONSTRAINT]",
        "[PITFALL]",
    }
    assert [ep["branch"] for ep in payload["episodes"]] == [
        "feat/exact-locks",
        "feat/protocol-dir",
        "fix/new-locks",
    ]
    assert payload["alerts"][0]["subject"] == "src/gauntlet/locks.py"
    assert payload["overCap"] is False

    partial = recall.parse_lessons("## [CONSTRAINT]\n- One\n\n## [PITFALL]\n- Two\n")
    assert set(partial) == {"[CONSTRAINT]", "[PITFALL]"}

    items = [
        _ep(branch="b-kw-old", files=("src/x/other.py",), lessons=("locks retry",)),
        _ep(branch="b-kw-new", files=("src/y/other.py",), lessons=("locks retry",)),
        _ep(branch="b-stem-old", files=("src/legacy/locks.py",)),
        _ep(branch="b-stem-new", files=("src/old/locks.py",)),
        _ep(branch="b-prefix", files=("src/gauntlet/gate/",)),
        _ep(branch="b-exact", files=("src/gauntlet/gate/protocol/locks.py",)),
    ]
    ranked = recall.match_episodes(items, (query,), limit=4)
    assert [ep.branch for ep in ranked] == ["b-exact", "b-prefix", "b-stem-new", "b-stem-old"]
    kw_only = recall.match_episodes(items[:2], ("src/z/locks.py",), limit=2)
    assert [ep.branch for ep in kw_only] == ["b-kw-new", "b-kw-old"]


def test_s4_recall_read_only_absent_over_cap_and_malformed(
    python_repo: Repo, run_cli: RunCli, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = python_repo.root

    def _forbid_state_dir(_root: Path) -> Path:
        raise AssertionError("recall must be read-only and never call git_ops.state_dir")

    monkeypatch.setattr(git_ops, "state_dir", _forbid_state_dir)

    absent = run_cli("memory", "recall", cwd=root)
    assert absent.code == 0, absent.err
    assert absent.out == ""
    assert "warning" not in absent.err.lower()

    _write_lessons(root, "## [PITFALL] Big\n- " + ("x" * 6005) + "\n")
    over = run_cli("memory", "recall", "--role", "coder", cwd=root)
    assert over.code == 0
    assert "[PITFALL]" in over.out
    assert "6000" in over.err
    assert recall.recall(root, role="coder").over_cap is True

    _write_jsonl(root, ["{not valid json"])
    assert run_cli("memory", "recall", cwd=root).code == 2

    non_v1 = {**_ep().to_dict(), "v": 2}
    _write_jsonl(root, [non_v1])
    assert run_cli("memory", "recall", "--role", "code-reviewer", cwd=root).code == 2


def test_s9_memory_compact_cli_writes_and_prints_json(python_repo: Repo, run_cli: RunCli) -> None:
    _setup_story(python_repo, "feat/cli-compact")

    res = run_cli(
        "memory",
        "compact",
        "--task-type",
        "bugfix",
        "--lesson",
        "Handle BOM",
        "--pr",
        "124",
        "--json",
        cwd=python_repo.root,
    )
    assert res.code == 0, res.err
    payload = json.loads(res.out)
    assert payload["v"] == 1
    assert payload["branch"] == "feat/cli-compact"
    assert payload["part"] == 1
    assert payload["task_type"] == "bugfix"
    assert payload["files"] == ["src/shop/cart.py"]
    assert payload["outcome"] == "pass"
    assert payload["lessons"] == ["Handle BOM"]
    assert payload["prs"] == [124]

    stored = repo_memory.read_compacted(python_repo.root)
    assert len(stored) == 1
    assert stored[0].to_dict() == payload

    plain = run_cli(
        "memory",
        "compact",
        "--branch",
        "feat/manual",
        "--part",
        "2",
        "--task-type",
        "refactor",
        "--outcome",
        "pass",
        "--file",
        "src/shop/cart.py",
        "--lesson",
        "Keep small",
        "--pr",
        "125",
        cwd=python_repo.root,
    )
    assert plain.code == 0, plain.err
    assert "feat/manual" in plain.out
    assert len(repo_memory.read_compacted(python_repo.root)) == 2


def test_s9_memory_check_and_validation_fail_closed(python_repo: Repo, run_cli: RunCli) -> None:
    root = python_repo.root
    _write_jsonl(root, [_ep().to_dict()])
    _write_lessons(root, "## [PITFALL]\n- Small lesson.\n")

    ok_json = run_cli("memory", "check", "--json", cwd=root)
    assert ok_json.code == 0, ok_json.err
    ok_data = json.loads(ok_json.out)
    assert ok_data["ok"] is True
    assert ok_data["episodesCount"] == 1
    assert ok_data["problems"] == []

    ok_text = run_cli("memory", "check", cwd=root)
    assert ok_text.code == 0
    assert "PASS" in ok_text.out

    _write_lessons(root, "a" * 6001)
    cap_fail = run_cli("memory", "check", "--json", cwd=root)
    assert cap_fail.code == 1
    cap_data = json.loads(cap_fail.out)
    assert cap_data["ok"] is False
    assert cap_data["problems"]

    cap_text = run_cli("memory", "check", cwd=root)
    assert cap_text.code == 1
    assert "FAIL" in cap_text.out

    _write_lessons(root, "small\n")
    _write_jsonl(root, ["{broken json"])
    bad_json = run_cli("memory", "check", "--json", cwd=root)
    assert bad_json.code == 1
    assert json.loads(bad_json.out)["ok"] is False

    for argv in (
        ("memory", "check", "--max-chars", "0"),
        ("memory", "check", "--max-chars", "-5"),
        ("memory", "compact", "--pr", "0"),
        ("memory", "compact", "--pr", "-1"),
        ("memory", "check", "--max", "100"),
        ("memory", "recall", "--rol", "coder"),
        ("memory", "compact", "--task", "bugfix"),
    ):
        assert run_cli(*argv, cwd=root).code == 2, argv

    assert callable(commands.run_memory)
    assert cli.build_parser().allow_abbrev is False
