from collections.abc import Callable
from pathlib import Path
from typing import cast

import pytest

from gauntlet.core.errors import UsageError
from gauntlet.gate import sabotage
from gauntlet.memory import gate_runs
from tests.conftest import Repo, RunCli

STALE_TWO_PART_PLAN = """\
# Story: Old Merged Story

**Branch:** `feat/old-story`

## 1. Problem & Goal

Shipped in an earlier PR.

## 2. Gherkin Scenarios

```gherkin
Feature: Old story

  Scenario: S1 — part one
    Given old state
    Then part one works

  Scenario: S2 — part two
    Given old state
    Then part two works
```

## 3. Tasks

### Part 1 of 2 · First · [S1]

<details>
<summary><strong>TASK-01</strong> · [S1] · Old test 1</summary>

- **Read:** `src/cart.ts`
- **Change:** `src/cart.test.ts`
- **Steps:**
  1. Old test 1.

</details>

### Part 2 of 2 · Second · [S2]

<details>
<summary><strong>TASK-02</strong> · [S2] · Old test 2</summary>

- **Read:** `src/cart.ts`
- **Change:** `src/cart.test.ts`
- **Steps:**
  1. Old test 2.

</details>
"""


def test_full_gate_part_2_falls_back_to_part_1_when_plan_is_missing(
    js_repo: Repo, run_cli: RunCli
) -> None:
    js_repo.story_branch("feat/no-plan-part2")
    js_repo.write(js_repo.source, "export const x = 1;\n")
    js_repo.commit("Change source without plan")

    res = run_cli("gate", "--part", "2", cwd=js_repo.root)

    assert res.code == 0, (res.out, res.err)
    recorded_p1 = gate_runs.last_pass(js_repo.root, "feat/no-plan-part2", 1)
    assert recorded_p1 is not None
    assert recorded_p1.head == js_repo.head()
    assert gate_runs.last_pass(js_repo.root, "feat/no-plan-part2", 2) is None


def test_full_gate_part_2_falls_back_to_part_1_when_plan_is_stale_merged_plan(
    js_repo: Repo, run_cli: RunCli
) -> None:
    js_repo.write(".gauntlet/plan.md", STALE_TWO_PART_PLAN)
    js_repo.git("add", "--", ".gauntlet/plan.md")
    js_repo.git("commit", "--only", "-m", "Merge stale 2-part plan", "--", ".gauntlet/plan.md")
    js_repo.git("push", "origin", "main")

    js_repo.story_branch("feat/new-story-part2")
    js_repo.write(js_repo.source, "export const y = 2;\n")
    js_repo.commit("Change source on new branch")

    res = run_cli("gate", "--part", "2", cwd=js_repo.root)

    assert res.code == 0, (res.out, res.err)
    assert "SKIP plan: .gauntlet/plan.md is the plan of the branch 'feat/old-story'" in res.out
    recorded_p1 = gate_runs.last_pass(js_repo.root, "feat/new-story-part2", 1)
    assert recorded_p1 is not None
    assert recorded_p1.head == js_repo.head()
    assert gate_runs.last_pass(js_repo.root, "feat/new-story-part2", 2) is None


def test_sabotage_write_in_refuses_symlinked_target_and_parent(tmp_path: Path) -> None:
    write_in = cast(Callable[[Path, str, str], None], sabotage.__dict__["_write_in"])
    tree = tmp_path / "tree"
    tree.mkdir()
    outside = tmp_path / "outside.txt"
    outside.write_text("original\n", encoding="utf-8")

    # Symlinked target file
    (tree / "linked.txt").symlink_to(outside)
    with pytest.raises(UsageError, match="symlink"):
        write_in(tree, "linked.txt", "overwrite\n")
    assert outside.read_text(encoding="utf-8") == "original\n"

    # Symlinked parent directory
    outside_dir = tmp_path / "outside-dir"
    outside_dir.mkdir()
    (tree / ".gauntlet").symlink_to(outside_dir)
    with pytest.raises(UsageError, match="symlink"):
        write_in(tree, ".gauntlet/plan.md", "# hijack\n")
    assert not (outside_dir / "plan.md").exists()
