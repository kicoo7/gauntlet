import json
from pathlib import Path

from gauntlet.core import approvals, config, git_ops
from gauntlet.gate import gate_checks, tiers
from gauntlet.gate.testing.anticheat import Scope
from gauntlet.memory import repo_memory, retro
from tests.conftest import JS_FILES, Repo, RunCli
from tests.stories import approve, only, publish, story, write_plan

LESSONS_PATH = ".gauntlet/memory/lessons.md"
EPISODES_PATH = ".gauntlet/memory/episodes.jsonl"

BASE_LESSONS = (
    "# Project Lessons\n\n"
    "## [ARCHITECTURE] Boundaries\n"
    "- Keep CI as the real boundary.\n"
    "- Keep local guardrails lightweight.\n\n"
    "## [PITFALL] Verified Traps\n"
    "- Always handle UTF-8 BOM in TOML.\n"
    "- Keep function complexity under CRAP 6.\n"
)


def _episode_line(
    branch: str,
    part: int = 1,
    *,
    task_type: str = "feature",
    files: list[str] | None = None,
    outcome: str = "pass",
    lessons: list[str] | None = None,
) -> str:
    payload = {
        "v": 1,
        "branch": branch,
        "part": part,
        "task_type": task_type,
        "files": files if files is not None else ["src/cart.ts"],
        "outcome": outcome,
        "episodes_raw": 2,
        "changes": 0,
        "lessons": lessons if lessons is not None else ["lesson-a"],
        "prs": [],
    }
    return json.dumps(payload, sort_keys=True)


BASE_EPISODES = (
    _episode_line("feat/prior-a", 1, lessons=["prior-a"])
    + "\n"
    + _episode_line("feat/prior-b", 1, lessons=["prior-b"])
    + "\n"
)

TWO_PART_PLAN = """\
# Story: Memory Guard

**Branch:** `feat/cart`

## 1. Problem & Goal

Guard repo memory cleanly.

## 2. Gherkin Scenarios

```gherkin
Feature: Memory guard

  Scenario: S1 — works
    Given a cart
    Then it totals

  Scenario: S2 — part two
    Given a cart
    Then it formats
```

## 3. Tasks

### Part 1 of 2 · Core · [S1]

<details>
<summary><strong>TASK-01</strong> · [S1] · Write scenario tests</summary>

- **Read:** `src/cart.ts`
- **Change:** `src/cart.test.ts`
- **Steps:**
  1. Write the failing tests.

</details>

<details>
<summary><strong>TASK-02</strong> · [S1] · Update cart</summary>

- **Read:** `src/cart.test.ts`
- **Change:** `src/cart.ts`
- **Steps:**
  1. Make the tests pass.

</details>

### Part 2 of 2 · Follow-up · [S2]

<details>
<summary><strong>TASK-03</strong> · [S2] · Write part 2 test</summary>

- **Read:** `src/cart.ts`
- **Change:** `src/cart.test.ts`
- **Steps:**
  1. Write part 2 test.

</details>

<details>
<summary><strong>TASK-04</strong> · [S2] · Follow-up edit</summary>

- **Read:** `src/cart.test.ts`
- **Change:** `src/cart.ts`
- **Steps:**
  1. Make part 2 pass.

</details>
"""


def _seed_memory(repo: Repo, lessons: str = BASE_LESSONS, episodes: str = BASE_EPISODES) -> None:
    publish(repo, {LESSONS_PATH: lessons, EPISODES_PATH: episodes})


def test_s606_memory_files_unblocked_across_gate_checks_retro_and_tiers(
    js_repo: Repo, run_cli: RunCli, tmp_path: Path
) -> None:
    _seed_memory(js_repo)
    js_repo.story_branch("feat/cart")
    base = git_ops.base_commit(js_repo.root, "main")

    # Commit plan + memory-only updates first: Tier 0!
    write_plan(js_repo, TWO_PART_PLAN)
    js_repo.write(LESSONS_PATH, BASE_LESSONS + "- New pitfall bullet.\n")
    js_repo.write(EPISODES_PATH, BASE_EPISODES + _episode_line("feat/cart", 1) + "\n")
    js_repo.commit("Update repo memory")

    settings = config.load(js_repo.root)
    ctx_mem = gate_checks.context(js_repo.root, settings, base, tmp_path / "scratch-s606")
    assert tiers.classify(Scope(ctx_mem)).level == 0
    assert git_ops.is_gauntlet_artifact(LESSONS_PATH)
    assert git_ops.is_gauntlet_artifact(EPISODES_PATH)
    assert not git_ops.is_gauntlet_artifact(".gauntlet/memory/evil.py")

    # checks-unchanged passes on both memory files without approvals.
    unchanged = only(run_cli, js_repo, "checks-unchanged")
    assert unchanged.code == 0, unchanged.out

    # Scenario test lock succeeds even though memory files were committed before scenario tests.
    js_repo.write("src/cart.test.ts", 'test("S1 — works", () => { expect(1).toBe(1); });\n')
    js_repo.commit("Lock scenario test")
    locked = run_cli("lock", "tests", cwd=js_repo.root)
    assert locked.code == 0, (locked.out, locked.err)

    # Add 1-line product change and re-check plan-drift, part-size, locks, and retro.
    js_repo.write("src/cart.ts", JS_FILES["src/cart.ts"] + "export const extra = 1;\n")
    js_repo.commit("Implement cart")

    assert only(run_cli, js_repo, "checks-unchanged").code == 0
    drift = only(run_cli, js_repo, "plan-drift")
    assert drift.code == 0, drift.out
    assert "2 changed files" in drift.out
    size = only(run_cli, js_repo, "part-size")
    assert size.code == 0, size.out
    assert "1 changed line in 1 non-test file" in size.out
    assert only(run_cli, js_repo, "scenario-tests-locked").code == 0

    report = retro.analyze(js_repo.root, settings, 1)
    assert report.facts["diff_lines"] == 1


def test_s607_repo_memory_enforces_allowlist_symlinks_schema_and_char_cap(
    js_repo: Repo, run_cli: RunCli, tmp_path: Path
) -> None:
    _seed_memory(js_repo)
    story(js_repo, {LESSONS_PATH: BASE_LESSONS + "- Extra valid bullet.\n"})

    # 1. Unexpected third file under .gauntlet/memory/ hard-fails and is NOT approvable or waivable.
    js_repo.write(".gauntlet/memory/evil.py", "print('evil')\n")
    approve(
        js_repo,
        items=[
            "memory-edit:.gauntlet/memory/evil.py",
            f"memory-edit:{LESSONS_PATH}",
            f"memory-edit:{EPISODES_PATH}",
        ],
    )
    evil = only(run_cli, js_repo, "repo-memory")
    assert evil.code == 1, evil.out
    assert "evil.py" in evil.out
    assert "[memory-edit:" not in evil.out

    from gauntlet.gate.protocol import memory_check

    settings = config.load(js_repo.root)
    base = git_ops.base_commit(js_repo.root, "main")
    ctx = gate_checks.context(js_repo.root, settings, base, tmp_path / "scratch-evil")
    waived_evil = memory_check.check(Scope(ctx), "feat/story", 1, waive_edits=True)
    assert waived_evil.status == "fail"
    assert "evil.py" in waived_evil.detail
    (js_repo.root / ".gauntlet/memory/evil.py").unlink()

    # 2. Symlink at lessons.md hard-fails (never approvable or waivable).
    outside = tmp_path / "outside-lessons.md"
    outside.write_text(BASE_LESSONS, encoding="utf-8")
    (js_repo.root / LESSONS_PATH).unlink()
    (js_repo.root / LESSONS_PATH).symlink_to(outside)
    sym_lessons = only(run_cli, js_repo, "repo-memory")
    assert sym_lessons.code == 1, sym_lessons.out
    assert "symlink" in sym_lessons.out.lower()
    assert "[memory-edit:" not in sym_lessons.out
    waived_sym = memory_check.check(Scope(ctx), "feat/story", 1, waive_edits=True)
    assert waived_sym.status == "fail"
    (js_repo.root / LESSONS_PATH).unlink()
    js_repo.write(LESSONS_PATH, BASE_LESSONS)

    # 3. Symlink at episodes.jsonl hard-fails.
    outside_ep = tmp_path / "outside-episodes.jsonl"
    outside_ep.write_text(BASE_EPISODES, encoding="utf-8")
    (js_repo.root / EPISODES_PATH).unlink()
    (js_repo.root / EPISODES_PATH).symlink_to(outside_ep)
    sym_ep = only(run_cli, js_repo, "repo-memory")
    assert sym_ep.code == 1, sym_ep.out
    assert "symlink" in sym_ep.out.lower()
    (js_repo.root / EPISODES_PATH).unlink()
    js_repo.write(EPISODES_PATH, BASE_EPISODES)

    # 4. Symlink at .gauntlet/memory directory hard-fails.
    outside_dir = tmp_path / "outside-mem"
    outside_dir.mkdir()
    (outside_dir / "lessons.md").write_text(BASE_LESSONS, encoding="utf-8")
    (outside_dir / "episodes.jsonl").write_text(BASE_EPISODES, encoding="utf-8")
    (js_repo.root / LESSONS_PATH).unlink()
    (js_repo.root / EPISODES_PATH).unlink()
    (js_repo.root / ".gauntlet/memory").rmdir()
    (js_repo.root / ".gauntlet/memory").symlink_to(outside_dir)
    sym_dir = only(run_cli, js_repo, "repo-memory")
    assert sym_dir.code == 1, sym_dir.out
    assert "symlink" in sym_dir.out.lower()
    (js_repo.root / ".gauntlet/memory").unlink()
    js_repo.write(LESSONS_PATH, BASE_LESSONS)
    js_repo.write(EPISODES_PATH, BASE_EPISODES)

    # 5. Exceeding lessons.md maxChars hard-fails (never approvable or waivable).
    js_repo.write(LESSONS_PATH, BASE_LESSONS + "- " + ("x" * repo_memory.DEFAULT_MAX_CHARS) + "\n")
    over_cap = only(run_cli, js_repo, "repo-memory")
    assert over_cap.code == 1, over_cap.out
    assert "max_chars" in over_cap.out or "6000" in over_cap.out
    assert "[memory-edit:" not in over_cap.out
    waived_cap = memory_check.check(Scope(ctx), "feat/story", 1, waive_edits=True)
    assert waived_cap.status == "fail"
    js_repo.write(LESSONS_PATH, BASE_LESSONS)

    # 6. Invalid JSONL schema in episodes.jsonl hard-fails (never approvable or waivable).
    js_repo.write(EPISODES_PATH, BASE_EPISODES + '{"v": 99, "bad": true}\n')
    bad_schema = only(run_cli, js_repo, "repo-memory")
    assert bad_schema.code == 1, bad_schema.out
    assert "[memory-edit:" not in bad_schema.out
    waived_schema = memory_check.check(Scope(ctx), "feat/story", 1, waive_edits=True)
    assert waived_schema.status == "fail"


def test_s608_repo_memory_allows_section_append_and_current_episode_upsert(
    js_repo: Repo, run_cli: RunCli
) -> None:
    seed_ep = (
        BASE_EPISODES
        + _episode_line("feat/cart", 1, lessons=["initial-note"])
        + "\n"
        + _episode_line("feat/prior-c", 1, lessons=["prior-c"])
        + "\n"
    )
    _seed_memory(js_repo, BASE_LESSONS, seed_ep)

    # Append a bullet inside an existing tagged section AND update current (feat/cart, 1) in place.
    updated_lessons = BASE_LESSONS.replace(
        "- Keep function complexity under CRAP 6.\n",
        "- Keep function complexity under CRAP 6.\n- Append-only memory preserves base bullets.\n",
    )
    updated_episodes = (
        BASE_EPISODES
        + _episode_line("feat/cart", 1, lessons=["updated-in-place"])
        + "\n"
        + _episode_line("feat/prior-c", 1, lessons=["prior-c"])
        + "\n"
    )
    story(js_repo, {LESSONS_PATH: updated_lessons, EPISODES_PATH: updated_episodes})
    write_plan(js_repo, TWO_PART_PLAN)

    res_inplace = only(run_cli, js_repo, "repo-memory")
    assert res_inplace.code == 0, res_inplace.out
    assert "PASS repo-memory:" in res_inplace.out

    # Appending a brand-new row for part 2 (valid in the 2-part plan) also passes.
    js_repo.write(EPISODES_PATH, seed_ep + _episode_line("feat/cart", 2) + "\n")
    res_append = only(run_cli, js_repo, "repo-memory", "--part", "2")
    assert res_append.code == 0, res_append.out
    assert "PASS repo-memory:" in res_append.out


def test_s609_repo_memory_blocks_deletes_reorders_heading_hijack_and_forged_episodes(
    js_repo: Repo, run_cli: RunCli
) -> None:
    _seed_memory(js_repo)
    story(js_repo, {"src/cart.ts": "export const x = 1;\n"})
    write_plan(js_repo, TWO_PART_PLAN)

    assert approvals.is_approvable(f"memory-edit:{LESSONS_PATH}")
    assert approvals.is_approvable(f"memory-edit:{EPISODES_PATH}")

    # 1. Deleting a base lesson line fails with [memory-edit:.gauntlet/memory/lessons.md].
    deleted_line = BASE_LESSONS.replace("- Keep function complexity under CRAP 6.\n", "")
    js_repo.write(LESSONS_PATH, deleted_line)
    res_del = only(run_cli, js_repo, "repo-memory")
    assert res_del.code == 1, res_del.out
    assert f"[memory-edit:{LESSONS_PATH}]" in res_del.out

    # 2. Reordering base lesson lines inside a tagged section fails.
    reordered = BASE_LESSONS.replace(
        "- Always handle UTF-8 BOM in TOML.\n- Keep function complexity under CRAP 6.\n",
        "- Keep function complexity under CRAP 6.\n- Always handle UTF-8 BOM in TOML.\n",
    )
    js_repo.write(LESSONS_PATH, reordered)
    res_reorder = only(run_cli, js_repo, "repo-memory")
    assert res_reorder.code == 1, res_reorder.out
    assert f"[memory-edit:{LESSONS_PATH}]" in res_reorder.out

    # 3. Heading-injection recall hijack (inserting untagged/different heading before a base bullet)
    # steals base lines from their original tagged section and fails.
    hijacked = BASE_LESSONS.replace(
        "- Keep function complexity under CRAP 6.\n",
        "## [GRADUATED] Hijack\n- Keep function complexity under CRAP 6.\n",
    )
    js_repo.write(LESSONS_PATH, hijacked)
    res_hijack = only(run_cli, js_repo, "repo-memory")
    assert res_hijack.code == 1, res_hijack.out
    assert f"[memory-edit:{LESSONS_PATH}]" in res_hijack.out

    # Approving memory-edit:.gauntlet/memory/lessons.md allows intentional graduation/pruning.
    approve(js_repo, items=[f"memory-edit:{LESSONS_PATH}"])
    res_approved = only(run_cli, js_repo, "repo-memory")
    assert res_approved.code == 0, res_approved.out
    assert "approved" in res_approved.out

    # Reset lessons and clear approvals for episode tests.
    js_repo.write(LESSONS_PATH, BASE_LESSONS)
    approve(js_repo, items=[])

    # 4. Deleting a prior story's episode row fails.
    js_repo.write(EPISODES_PATH, _episode_line("feat/prior-a", 1, lessons=["prior-a"]) + "\n")
    res_ep_del = only(run_cli, js_repo, "repo-memory")
    assert res_ep_del.code == 1, res_ep_del.out
    assert f"[memory-edit:{EPISODES_PATH}]" in res_ep_del.out

    # 5. Modifying a prior story's episode row fails.
    js_repo.write(
        EPISODES_PATH,
        _episode_line("feat/prior-a", 1, lessons=["tampered"])
        + "\n"
        + _episode_line("feat/prior-b", 1, lessons=["prior-b"])
        + "\n",
    )
    res_ep_mod = only(run_cli, js_repo, "repo-memory")
    assert res_ep_mod.code == 1, res_ep_mod.out
    assert f"[memory-edit:{EPISODES_PATH}]" in res_ep_mod.out

    # 6. Reordering prior story episode rows fails.
    js_repo.write(
        EPISODES_PATH,
        _episode_line("feat/prior-b", 1, lessons=["prior-b"])
        + "\n"
        + _episode_line("feat/prior-a", 1, lessons=["prior-a"])
        + "\n",
    )
    res_ep_order = only(run_cli, js_repo, "repo-memory")
    assert res_ep_order.code == 1, res_ep_order.out
    assert f"[memory-edit:{EPISODES_PATH}]" in res_ep_order.out

    # 7. Appending a row for another branch fails.
    js_repo.write(EPISODES_PATH, BASE_EPISODES + _episode_line("feat/other-branch", 1) + "\n")
    res_other = only(run_cli, js_repo, "repo-memory")
    assert res_other.code == 1, res_other.out
    assert f"[memory-edit:{EPISODES_PATH}]" in res_other.out

    # 8. Appending a row for a part number outside the plan (plan has parts 1, 2; part 3 invalid)
    # fails.
    js_repo.write(EPISODES_PATH, BASE_EPISODES + _episode_line("feat/cart", 3) + "\n")
    res_part = only(run_cli, js_repo, "repo-memory")
    assert res_part.code == 1, res_part.out
    assert f"[memory-edit:{EPISODES_PATH}]" in res_part.out

    # Approving memory-edit:.gauntlet/memory/episodes.jsonl lets intentional pruning pass.
    approve(js_repo, items=[f"memory-edit:{EPISODES_PATH}"])
    res_ep_ok = only(run_cli, js_repo, "repo-memory")
    assert res_ep_ok.code == 0, res_ep_ok.out
    assert "approved" in res_ep_ok.out
