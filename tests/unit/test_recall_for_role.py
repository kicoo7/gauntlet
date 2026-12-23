"""Unit tests for `recall.for_role` packing, ordering, defaults, and role isolation."""

import json
from pathlib import Path

import pytest

from gauntlet.core.errors import UsageError
from gauntlet.memory import episodes, recall, repo_memory, story
from gauntlet.memory.episodes import Episode
from gauntlet.memory.repo_memory import CompactedEpisode
from tests.conftest import Repo
from tests.stories import plan_text, write_plan

_SCENARIO = "  Scenario: S1 — adds discount\n    Given a cart\n    When total runs\n    Then 2\n"

_LESSONS = (
    "## [CHURN-ALERT] Churn\n- churn line\n\n"
    "## [ARCHITECTURE] Arch\n- arch line\n\n"
    "## [CONSTRAINT] Cons\n- cons line\n\n"
    "## [PITFALL] Pit\n- pit line\n"
)


def _write_lessons(root: Path, text: str) -> None:
    path = repo_memory.lessons_file(root)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def _write_compacted(root: Path, items: tuple[CompactedEpisode, ...]) -> None:
    path = repo_memory.episodes_file(root)
    path.parent.mkdir(parents=True, exist_ok=True)
    text = "".join(json.dumps(ep.to_dict(), sort_keys=True) + "\n" for ep in items)
    path.write_text(text, encoding="utf-8")


def _ep(
    branch: str,
    files: tuple[str, ...],
    lesson: str,
    *,
    task_type: str = "fix",
    episodes_raw: int = 2,
) -> CompactedEpisode:
    return CompactedEpisode(
        branch=branch,
        part=1,
        task_type=task_type,
        files=files,
        outcome="pass",
        episodes_raw=episodes_raw,
        changes=0,
        lessons=(lesson,),
    )


def _add_try(root: Path, branch: str, tried: str, head: str, *, at: float = 1.0) -> None:
    episodes.add_episode(
        root,
        Episode(at, branch, 1, "coder", "TASK-01", tried, "fail", "", head),
        max_repeats=5,
    )


def test_context_cap_constant_and_empty_repo(js_repo: Repo) -> None:
    assert recall.CONTEXT_CAP == 8000
    js_repo.story_branch()
    assert recall.for_role(js_repo.root, "planner") == ""
    assert recall.for_role(js_repo.root, "code-reviewer") == ""


def test_unknown_role_raises_usage_error(tmp_path: Path) -> None:
    with pytest.raises(UsageError, match="unknown recall role"):
        recall.for_role(tmp_path, "unknown-role")


def test_unit_ordering_separators_and_newest_first_story_episodes(js_repo: Repo) -> None:
    js_repo.story_branch()
    write_plan(js_repo, plan_text(_SCENARIO, ["src/cart.test.ts"], ["src/cart.ts"]))
    _write_lessons(js_repo.root, _LESSONS)
    _write_compacted(
        js_repo.root,
        (
            _ep("fix/cart-1", ("src/cart.ts",), "cart-lesson-1"),
            _ep("fix/cart-2", ("src/cart.ts",), "cart-lesson-2"),
            _ep("fix/cart-3", ("src/cart.ts",), "cart-lesson-3"),
            _ep("fix/heavy", ("src/other.ts",), "heavy-lesson", episodes_raw=20),
        ),
    )
    _add_try(js_repo.root, "feat/cart", "older-attempt", js_repo.head(), at=1.0)
    _add_try(js_repo.root, "feat/cart", "newer-attempt", js_repo.head(), at=2.0)
    _add_try(js_repo.root, "feat/other", "other-branch-attempt", js_repo.head(), at=3.0)

    ctx = recall.for_role(js_repo.root, "planner")
    sec_pos = ctx.index("## [PITFALL] Pit")
    alert_pos = ctx.index("[CHURN-ALERT] src/cart.ts touched in 3")
    branch_alert_pos = ctx.index("[CHURN-ALERT] fix/heavy part 1 had 20")
    match_pos = ctx.index("## Matching Episodes\n")
    story_pos = ctx.index("## Story Episodes\n")
    assert sec_pos < alert_pos < branch_alert_pos < match_pos < story_pos
    two_alerts = (
        "[CHURN-ALERT] src/cart.ts touched in 3 fix/hardening episodes (last 15)\n"
        "[CHURN-ALERT] fix/heavy part 1"
    )
    assert two_alerts in ctx
    assert ctx.index("newer-attempt") < ctx.index("older-attempt")
    assert "other-branch-attempt" not in ctx
    assert "heavy-lesson" not in ctx
    assert "(more:" not in ctx


def test_explicit_paths_override_plan_change_files_and_missing_plan_falls_back(
    js_repo: Repo,
) -> None:
    js_repo.story_branch()
    write_plan(js_repo, plan_text(_SCENARIO, ["src/cart.test.ts"], ["src/cart.ts"]))
    _write_compacted(
        js_repo.root,
        (
            _ep("feat/cart-ep", ("src/cart.ts",), "cart-only", task_type="feature"),
            _ep("feat/tax-ep", ("src/tax.ts",), "tax-only", task_type="feature"),
        ),
    )

    defaulted = recall.for_role(js_repo.root, "coder")
    assert "cart-only" in defaulted
    assert "tax-only" not in defaulted

    whitespace = recall.for_role(js_repo.root, "coder", ("   ",))
    assert "cart-only" in whitespace
    assert "tax-only" not in whitespace

    explicit = recall.for_role(js_repo.root, "coder", ("src/tax.ts",))
    assert "tax-only" in explicit
    assert "cart-only" not in explicit

    (js_repo.root / ".gauntlet/plan.md").unlink()
    no_plan = recall.for_role(js_repo.root, "coder")
    assert "tax-only" in no_plan
    assert "cart-only" in no_plan


def test_code_reviewer_gets_lessons_only_even_with_explicit_paths(js_repo: Repo) -> None:
    js_repo.story_branch()
    write_plan(js_repo, plan_text(_SCENARIO, ["src/cart.test.ts"], ["src/cart.ts"]))
    _write_lessons(js_repo.root, _LESSONS)
    _write_compacted(
        js_repo.root,
        (
            _ep("fix/cart-1", ("src/cart.ts",), "cart-lesson-1"),
            _ep("fix/cart-2", ("src/cart.ts",), "cart-lesson-2"),
            _ep("fix/cart-3", ("src/cart.ts",), "cart-lesson-3"),
        ),
    )
    _add_try(js_repo.root, "feat/cart", "secret-branch-try", js_repo.head())

    ctx = recall.for_role(js_repo.root, "code-reviewer", ("src/cart.ts",))
    assert ctx == "## [PITFALL] Pit\n- pit line\n\n## [CONSTRAINT] Cons\n- cons line"


def test_non_git_directory_detached_head_and_story_key_fallback(
    js_repo: Repo, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _write_lessons(tmp_path, "## [PITFALL] Pit\n- non-git pitfall\n")
    _write_compacted(tmp_path, (_ep("feat/x", ("src/a.py",), "non-git-ep", task_type="feature"),))
    out = recall.for_role(tmp_path, "coder")
    assert "non-git pitfall" in out
    assert "non-git-ep" in out
    assert "## Story Episodes" not in out

    js_repo.story_branch()
    _write_lessons(js_repo.root, "## [CONSTRAINT] Cons\n- branch constraint\n")
    _add_try(js_repo.root, "feat/cart", "branch-only-try", js_repo.head())

    def _boom(*_args: object, **_kwargs: object) -> tuple[str, int]:
        raise UsageError("broken")

    monkeypatch.setattr(story, "key", _boom)
    fallback = recall.for_role(js_repo.root, "planner")
    assert "branch-only-try" in fallback

    js_repo.git("switch", "--detach")
    detached = recall.for_role(js_repo.root, "planner")
    assert "branch constraint" in detached
    assert "branch-only-try" not in detached


def test_packing_boundaries_first_unit_overflow_and_no_orphan_heading(tmp_path: Path) -> None:
    sec1 = "## [PITFALL] Pit\n- " + ("p" * 40)
    sec2 = "## [CONSTRAINT] Cons\n- " + ("c" * 40)
    _write_lessons(tmp_path, f"{sec1}\n\n{sec2}\n")
    more = "(more: gauntlet-next memory recall --role code-reviewer --context)"
    whole = f"{sec1}\n\n{sec2}"

    # Exact fit of all units: no closing line.
    assert recall.for_role(tmp_path, "code-reviewer", limit=len(whole)) == whole

    # One char over whole: sec2 drops and closing line appears.
    packed = recall.for_role(tmp_path, "code-reviewer", limit=len(whole) - 1)
    assert len(packed) <= len(whole) - 1
    assert packed.endswith(more)

    # First unit fits with exact room for closing line.
    sec1_big = "## [PITFALL] Pit\n- " + ("p" * 120)
    sec2_big = "## [CONSTRAINT] Cons\n- " + ("c" * 120)
    _write_lessons(tmp_path, f"{sec1_big}\n\n{sec2_big}\n")
    fit_one = len(sec1_big) + 2 + len(more)
    assert recall.for_role(tmp_path, "code-reviewer", limit=fit_one) == f"{sec1_big}\n\n{more}"

    # First unit does not fit with room for closing line: emits closing line alone.
    assert recall.for_role(tmp_path, "code-reviewer", limit=fit_one - 1) == more
    assert recall.for_role(tmp_path, "code-reviewer", limit=len(more)) == more

    # Even the closing line exceeds limit: returns empty string without cutting.
    assert recall.for_role(tmp_path, "code-reviewer", limit=len(more) - 1) == ""

    # Heading travels with first line of block so no orphan heading is ever emitted.
    _write_lessons(tmp_path, "## [PITFALL] Pit\n- short\n")
    _write_compacted(tmp_path, (_ep("feat/big", ("src/a.py",), "l" * 200, task_type="feature"),))
    more_coder = "(more: gauntlet-next memory recall --role coder --context)"
    tight = len("## [PITFALL] Pit\n- short") + 2 + len(more_coder) + 10
    ctx = recall.for_role(tmp_path, "coder", limit=tight)
    assert "## Matching Episodes" not in ctx
    assert ctx == f"## [PITFALL] Pit\n- short\n\n{more_coder}"
