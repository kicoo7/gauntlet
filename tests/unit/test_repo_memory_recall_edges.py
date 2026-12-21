import json
from collections.abc import Sequence
from pathlib import Path

import pytest

from gauntlet.core.errors import UsageError
from gauntlet.memory import commands, recall, repo_memory
from tests.conftest import Repo, RunCli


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


def test_parse_lessons_empty_and_unknown_sections() -> None:
    assert recall.parse_lessons("") == {}
    assert recall.parse_lessons("# Title\n\n## Custom\n- Ignored\n") == {}
    text = "# Header\nIgnored line\n## [PITFALL] Traps\n- Watch BOM\n## Other\n- Hidden\n"
    assert recall.parse_lessons(text) == {"[PITFALL]": "## [PITFALL] Traps\n- Watch BOM"}


def test_match_episodes_path_tiers_normalization_and_stems() -> None:
    items = [
        _ep(branch="b-unrelated", files=(), lessons=("nothing matches here",)),
        _ep(branch="b-dir-only", files=("src/alpha/",), lessons=("dir only",)),
        _ep(branch="b-init", files=("src/other/__init__.py",), lessons=("init file",)),
        _ep(branch="b-index", files=("src/other/index.ts",), lessons=("index file",)),
        _ep(branch="b-kw-1", files=(), lessons=("check bom handling",)),
        _ep(branch="b-kw-2", files=(), lessons=("check bom parser handling",)),
        _ep(branch="b-stem", files=("src/legacy/Bom_Parser.py",), lessons=("stem match",)),
        _ep(branch="b-prefix", files=("src/core",), lessons=("prefix match",)),
        _ep(branch="b-exact", files=(r"src\core\bom_parser.py",), lessons=("exact match",)),
    ]

    ranked = recall.match_episodes(items, ("./src/core/bom_parser.py",), limit=10)
    assert [ep.branch for ep in ranked] == [
        "b-exact",
        "b-prefix",
        "b-stem",
        "b-kw-2",
        "b-kw-1",
    ]

    dir_items = [
        _ep(branch="b-sibling", files=("src/cores/other.py",), lessons=("nope",)),
        _ep(branch="b-inside", files=("src/core/sub.py",), lessons=("yes",)),
        _ep(branch="b-root", files=("/",), lessons=("root",)),
    ]
    assert [ep.branch for ep in recall.match_episodes(dir_items, ("src/core/",))] == ["b-inside"]
    assert recall.match_episodes(dir_items[2:], ("src/other/file.py",)) == ()

    assert recall.match_episodes([items[1]], ("src/beta/",)) == ()
    assert recall.match_episodes([items[2]], ("src/z/__init__.py",)) == ()
    assert recall.match_episodes([items[3]], ("src/z/index.ts",)) == ()


def test_match_episodes_keyword_length_stopwords_empty_and_default_limit() -> None:
    short_ep = _ep(branch="b-short", files=(), lessons=("io go ok",))
    stop_ep = _ep(branch="b-stop", files=(), lessons=("src tests test unit init index json",))
    three_ep = _ep(branch="b-three", files=(), lessons=("bom check",))

    assert recall.match_episodes([short_ep], ("io",)) == ()
    assert recall.match_episodes([stop_ep], ("src/tests/json",)) == ()
    assert [ep.branch for ep in recall.match_episodes([three_ep], ("bom",))] == ["b-three"]

    five = [_ep(branch=f"b-{i}", files=("src/a.py",)) for i in range(5)]
    assert [ep.branch for ep in recall.match_episodes(five)] == ["b-4", "b-3", "b-2"]
    assert [ep.branch for ep in recall.match_episodes(five, ("   ",))] == ["b-4", "b-3", "b-2"]
    assert [ep.branch for ep in recall.match_episodes(five, ("src/a.py",))] == ["b-4", "b-3", "b-2"]


def test_recall_errors_cap_boundary_and_formatting(tmp_path: Path) -> None:
    with pytest.raises(UsageError, match="unknown recall role"):
        recall.recall(tmp_path, role="invalid-role")

    lessons_path = repo_memory.lessons_file(tmp_path)
    lessons_path.parent.mkdir(parents=True, exist_ok=True)
    lessons_path.write_bytes(b"\xff\xfe\x00")
    with pytest.raises(UsageError, match="cannot read"):
        recall.recall(tmp_path)

    exact_text = "## [PITFALL]\n" + ("a" * 37)
    assert len(exact_text) == 50
    lessons_path.write_text(exact_text, encoding="utf-8")
    at_cap = recall.recall(tmp_path, role="coder", max_chars=50)
    assert at_cap.over_cap is False
    assert at_cap.lessons_chars == 50
    assert at_cap.max_chars == 50
    assert at_cap.to_dict()["overCap"] is False

    over_cap = recall.recall(tmp_path, role="coder", max_chars=49)
    assert over_cap.over_cap is True
    assert over_cap.to_dict()["overCap"] is True

    empty_ep = _ep(branch="b-empty", files=(), lessons=())
    res = recall.RecallResult("coder", (), (empty_ep,), (), 0, 6000, False)
    formatted = recall.format_recall(res)
    assert "[-]: -" in formatted
    assert formatted.startswith("## Matching Episodes\n")

    empty_res = recall.RecallResult("planner", (), (), (), 0, 6000, False)
    assert recall.format_recall(empty_res) == ""


def test_memory_cli_positive_int_boundaries_and_empty_json(
    python_repo: Repo, run_cli: RunCli
) -> None:
    assert callable(commands.add_memory_arguments)
    missing = run_cli("memory", cwd=python_repo.root)
    assert missing.code == 2
    assert "internal error" not in missing.err

    for bad in ("0", "-1", "abc", "\u0662"):
        assert run_cli("memory", "check", "--max-chars", bad, cwd=python_repo.root).code == 2

    empty_json = run_cli("memory", "recall", "--json", cwd=python_repo.root)
    assert empty_json.code == 0
    assert json.loads(empty_json.out) == {
        "role": "planner",
        "sections": {},
        "episodes": [],
        "alerts": [],
        "lessonsChars": 0,
        "maxChars": 6000,
        "overCap": False,
    }

    lessons_path = repo_memory.lessons_file(python_repo.root)
    lessons_path.parent.mkdir(parents=True, exist_ok=True)
    lessons_path.write_text("x", encoding="utf-8")
    assert run_cli("memory", "check", "--max-chars", "1", cwd=python_repo.root).code == 0
    lessons_path.write_text("xy", encoding="utf-8")
    fail_out = run_cli("memory", "check", "--max-chars", "1", cwd=python_repo.root)
    assert fail_out.code == 1
    assert "  - " in fail_out.out
