# Plan: Whole-File Committed Plans, Append-Only Memory, Auto-Logged Failures & Server-Side CI Gate

**Branch:** `feat/ci-gate-plan-memory`
**Base:** `main @ f524e44`

## 1. Problem & Goal

Four concrete gaps were verified across our Phase 1 live logs and independent audits:

1. **Approved plans are partially hashed and never committed:** `plan._hash` currently skips `# Title`, `**Branch:**`, `## Problem`, and unknown `##` headings, and `.gauntlet/plan.md` is git-excluded (`LOCAL_PATHS`) and rejected if tracked, leaving zero permanent git history of the approved plan on each PR.
2. **Committed repo memory is blocked and unguarded:** `.gauntlet/memory/**` is listed inside `check_files.GAUNTLET`, blocking PRs from growing memory; `retro` never compacts `(branch, part)` into `.gauntlet/memory/episodes.jsonl` or surfaces an explicit commit step; and there is no structural append-only guard preventing silent deletion, heading-injection recall hijacking, or episode churn flooding.
3. **Local episode recall misses real gate failures & non-Claude hosts:** Failed `gate` runs are not auto-logged to `.git/gauntlet/episodes.jsonl` (leaving `## Story Episodes` blind to coder struggles), `retro` prints misleading `0` for unmeasured hook/clock columns, and non-Claude hosts (Gemini/Codex/Antigravity) without `SubagentStart` must manually stitch `memory recall --context` into `gauntlet prompt <role>`.
4. **GitHub CI never runs `gauntlet gate`:** `.github/workflows/ci.yml` only runs `ruff`, `pyright`, `vulture`, `deptry`, and `pytest` — never `plan`, `plan-drift`, `part-size`, `repo-memory`, `coverage`, `crap`, `scenarios`, `mutation`, `unit-repeat`, or anti-cheat checks — and `main` branch protection still allows stale merges (`strict: false`).

**Goal:** Close all four gaps cleanly in 6 small, strictly sequential pure-Python parts (zero local daemons, zero containers), making GitHub CI + committed whole-hashed plans + human PR review of `.gauntlet/plan.md`, `.github/workflows/ci.yml`, `.github/workflows/gauntlet-gate.yml`, and `src/gauntlet/gate/**` the real merge boundary while keeping local planning and coding fast.

## 2. External Boundaries & Spike Check

| Trigger | Boundary | Spike |
|---|---|---|
| 1 | Claude hooks mode `contracts._commit_items` plan-only attribution and GitHub Actions `pull_request` event payload (`GITHUB_HEAD_REF`, actor login, labels) | `ci-event-and-hooks` |
| 2 | `ast-grep-cli` Linux wheel resolution via `uv run` and `gauntlet gate --ci` exit codes in clean checkout | `ci-gate-runner` |
| 3 | Git detached-HEAD PR head checkout vs merge commit (`refs/pull/<n>/merge`) and legacy `.git/info/exclude` pruning | `ci-detached-merge` |
| 4 | GitHub Actions `ubuntu-latest` workflow + `main` branch protection API (`strict: true`) and `pip-audit` network behavior | `ci-workflow-api` |
| 5 | Cold 2-vCPU `gate --ci` runtime vs GitHub job timeout budget and byte-idempotent `retro` compaction across repeated runs | `ci-runtime-budget` |

## 3. Gherkin Scenarios

```gherkin
Feature: Whole-file committed plans, append-only repo memory, auto-logged failures, and server-side CI gate

  # --- Part 1: Committed .gauntlet/plan.md ---

  Scenario: S602 Committed .gauntlet/plan.md passes plan check, prunes legacy info/exclude, and stays enforced by clean-tree
    Given a story branch with a valid .gauntlet/plan.md
    When .gauntlet/plan.md is committed to git
    Then plan passes, git_ops.LOCAL_PATHS no longer lists /.gauntlet/plan.md, and exclude_local_paths prunes legacy /.gauntlet/plan.md entries from .git/info/exclude
    And during planning before commit, gate --only plan still validates plan structure without failing on untracked status, while clean-tree fails closed until .gauntlet/plan.md is committed

  Scenario: S603 Committed .gauntlet/plan.md is exempt from locks, plan-drift, part-size, hooks attribution, retro diff_lines, repo_memory files, and tiers
    Given an approved story branch that commits .gauntlet/plan.md before or alongside its scenario tests and product code
    When lock tests, scenario-tests-locked, plan-drift, part-size, role-receipts (hooks mode plan-only commit), retro, repo_memory.compact, and tiers.classify run
    Then none of them treat .gauntlet/plan.md as product code, unplanned drift, unattributed commit, diff lines, churn files, or tier elevation (and an artifacts-only diff classifies as Tier 0)

  Scenario: S605 Stale committed .gauntlet/plan.md from an earlier merged story is ignored by caps and retro
    Given main contains a previously merged .gauntlet/plan.md naming branch "feat/old-story"
    When a new branch "feat/new-story" runs caps.kept_for or retro without its own plan
    Then neither reads part numbers or diff estimates from the mismatched branch's .gauntlet/plan.md

  # --- Part 2: Whole-File Plan Hash v3 ---

  Scenario: S600 Whole-file plan hash v3 changes on any semantic edit including Problem and unknown headings
    Given a valid story plan in .gauntlet/plan.md (including UTF-8 BOM handling)
    When the title, branch header, Problem prose, or an added heading outside Scenarios/Tasks is edited
    Then plan.parse produces a different content_hash (v3) while pure intra-line whitespace normalization keeps the same hash

  Scenario: S601 Metamorphic injectivity property for plan hashing (Issue #157)
    Given adversarial plan mutations altering heading indentation, code fences, sections, boundaries, ledger, tasks, scenarios, or prose
    When two plan texts produce different Plan structures or different normalized non-empty lines
    Then their content_hash digests are never equal

  Scenario: S604 Post-approval edit to Problem prose or extra headings fails plan-unchanged
    Given an approved plan recorded in .gauntlet/approvals.json with its v3 content_hash
    When Problem text is rewritten or a new heading such as "## Safety Requirements" is appended
    Then gauntlet-next gate --only plan-unchanged fails

  # --- Part 3: Unblock .gauntlet/memory/ & Strict Append-Only repo-memory Guard ---

  Scenario: S606 Exactly .gauntlet/memory/episodes.jsonl and .gauntlet/memory/lessons.md are unblocked in checks-unchanged, plan-drift, part-size, locks, retro, and tiers
    Given a story branch updating .gauntlet/memory/episodes.jsonl and .gauntlet/memory/lessons.md
    When checks-unchanged, plan-drift, part-size, scenario-tests-locked, retro, and tiers.classify run
    Then none of them fail or count those two memory files as protected config, unplanned drift, product diff lines, or tier elevation

  Scenario: S607 repo-memory validates schema, char cap, exact 2-file allowlist, and rejects symlinks or arbitrary files
    Given a story branch touching files under .gauntlet/memory/
    When the branch adds a third file such as .gauntlet/memory/evil.py, replaces a memory file with a symlink, or exceeds lessons.md maxChars
    Then gauntlet-next gate --only repo-memory fails closed (and unexpected files, symlinks, schema errors, and char-cap breaches are never approvable via memory-edit or CI --waive)

  Scenario: S608 repo-memory enforces per-section ordered append-only on lessons.md and in-order base prefix on episodes.jsonl
    Given a base commit with existing tagged sections in .gauntlet/memory/lessons.md and existing rows in .gauntlet/memory/episodes.jsonl
    When a branch appends a new bullet inside an existing tagged section and appends or updates in place its own current (branch, part) row in episodes.jsonl
    Then gauntlet-next gate --only repo-memory passes

  Scenario: S609 Deleting, reordering, heading-hijacking lessons, or forging/deleting other branches' or out-of-plan-part episodes fails repo-memory without explicit approval
    Given a base commit with existing lessons.md sections and episodes.jsonl rows
    When a branch deletes/reorders a base lesson line, injects a heading that removes base lines from their original tagged section, deletes/modifies/reorders a prior story's episode row, or appends rows for another branch or a part number outside the plan
    Then gauntlet-next gate --only repo-memory fails with [memory-edit:<path>]
    And approving memory-edit:<path> lets an intentional lesson graduation/pruning pass

  # --- Part 4: Byte-Idempotent Retro Compaction, Episodes-Only Tail Commit & n/a Display ---

  Scenario: S610 retro compacts the current (branch, part) byte-idempotently while preserving curated fields and inferring task_type
    Given a story branch (e.g. fix/auth-bug) with episodes and an optional prior curated row (lessons, prs) in .gauntlet/memory/episodes.jsonl
    When gauntlet-next retro --part 1 runs twice in a row after _dedup_and_log
    Then .gauntlet/memory/episodes.jsonl contains the merged (branch, 1) row with task_type derived from branch prefix ("bugfix") and existing curated lessons/prs preserved
    And the second run leaves .gauntlet/memory/episodes.jsonl byte-identical
    And retro prints an explicit next step to commit .gauntlet/memory/episodes.jsonl when dirty

  Scenario: S611 Verified episodes.jsonl-only tail commit preserves pushed_part, review-receipt, before_push, and hooks attribution even if gate is re-run at H2
    Given a branch at H1 with a full gate pass, approved code-reviewer receipt, and retro entry
    When a follow-up commit H2 touches ONLY .gauntlet/memory/episodes.jsonl (regular file, no renames), passes repo-memory and secrets, and leaves .gauntlet/memory/ clean
    Then gate_runs.record_pass preserves H1's full pass if gate (full or --fast) is re-run at H2, and pushed_part, review-receipt, before_push, and hooks-mode coder attribution walk back cleanly to H1
    And if H2 touches .gauntlet/memory/lessons.md or any other file, or fails repo-memory or secrets, all checks fail closed

  Scenario: S612 retro displays n/a for unmeasured columns and excludes them from trend means without crashing when all prior rows are unmeasured
    Given a story run in agent mode where clock (duration_s), token_counts (tokens), and hook events (denials, failures) were unmeasured while attempts is 0
    When gauntlet-next retro --part 1 runs and prints its trend table (including when every prior row in retro.jsonl also left those columns unmeasured)
    Then RetroEntry records unmeasured column names backward-compatibly, retro_ledger.trend uses optional floats and never raises StatisticsError, unmeasured columns print n/a, and attempts prints 0

  Scenario: S613 Promote Issue #157 structural-hash injectivity lesson into .gauntlet/memory/lessons.md
    Given .gauntlet/memory/lessons.md unblocked by Part 3
    When the verified [PITFALL] lesson for structural-hash injectivity is appended under ## [PITFALL] before code review
    Then repo-memory passes within 6,000 chars and recall.for_role injects it for all four roles

  # --- Part 5: Auto-Log Failed Gate Runs & Prompt Context Injection ---

  Scenario: S614 Failed gate runs auto-log deduped failure episodes without poisoning retro anomalies or crashing on corrupt/detached state
    Given a story branch where gauntlet-next gate (full or --fast, never --only or --ci) fails on one or more checks
    When the gate finishes and returns EXIT_CHECK_FAILED
    Then a failure Episode (role="coder", task="gate", outcome="fail") naming the failing checks and first failure detail is appended to .git/gauntlet/episodes.jsonl
    And repeated failures on the same (head, failing_checks) are deduped, never raise StopAsk, and never crash when story.key fails or episodes.jsonl is corrupt
    And task=="gate" episodes are excluded from retro repetition anomalies, lint_candidates, and episodes_raw churn counts

  Scenario: S615 Auto-logged gate failure episodes appear in recall.for_role Story Episodes for non-reviewer roles
    Given a story branch with an auto-logged gate failure episode in .git/gauntlet/episodes.jsonl
    When recall.for_role runs for planner, plan-reviewer, or coder
    Then the failure episode appears under "## Story Episodes"
    And code-reviewer recall still excludes Story Episodes for reviewer independence

  Scenario: S616 gauntlet prompt <role> --with-context stitches recall.for_role into the prompt cleanly across Python 3.12+
    Given a checkout with .gauntlet/memory/lessons.md and branch episodes
    When gauntlet-next prompt coder --with-context --path src/app.py runs
    Then stdout contains the packaged coder system prompt followed by "\n\n---\n\n" and the exact output of recall.for_role(root, "coder", ["src/app.py"])
    And omitting --with-context works outside a git repo and stays byte-identical to roles.read_prompt(role)
    And passing --path without --with-context raises UsageError

  Scenario: S617 Skills document --with-context for non-Claude hosts and memory commit within 60-line caps
    Given skills/gauntlet-run/SKILL.md and skills/gauntlet-plan/SKILL.md
    When checked against skill budgets and test_retro.py step-order tests
    Then both stay <= 60 lines, preserve step-order invariants, document `gauntlet prompt <role> --with-context`, and direct committing `.gauntlet/memory/episodes.jsonl` inside step 6 after `retro`

  # --- Part 6: Read-Only Server-Side `gauntlet gate --ci` & `.github/workflows/gauntlet-gate.yml` (Tier 2) ---

  Scenario: S618 gauntlet gate --ci runs all git-verifiable model-free checks read-only without creating or writing .git/gauntlet/ or .git/info/exclude
    Given a clean clone of a story branch with committed .gauntlet/plan.md and no .git/gauntlet/ directory
    When gauntlet-next gate --ci --base <base-sha> runs with GITHUB_HEAD_REF set to the branch name
    Then it runs clean-tree, anticheat checks, repo-memory, plan, plan-drift, part-size, commit-format, lint, rules, types, deps, deps-audit, test, coverage, crap, scenarios, mutation, and unit-repeat
    And it skips only local-only checks (plan-unchanged, locks, role-receipts, branch-name, pr-template) with "ci mode (local-only check)"
    And .git/gauntlet/ is never created and .git/info/exclude is never modified

  Scenario: S619 gauntlet gate --ci resolves detached HEAD via GITHUB_HEAD_REF, derives part from net-new scenario tests (or --part), and fails closed on missing plan for non-bot Tier >= 1 PRs
    Given a detached HEAD PR checkout with GITHUB_HEAD_REF set
    When a multi-part committed plan exists and the PR modifies a shared test file holding Part 1 tests while adding net-new scenario tests for Part 2 only
    Then gate --ci automatically selects Part 2 (and fails closed if 0 or >1 parts match unless --part is passed explicitly)
    And if a Tier >= 1 PR has no matching committed .gauntlet/plan.md and GAUNTLET_CI_ACTOR is not dependabot[bot] or renovate[bot], plan fails closed instead of skipping

  Scenario: S620 gauntlet gate --ci fails closed on incompatible flags and missing base commit
    Given a checkout invoking gauntlet-next gate --ci
    When --ci is combined with --hook, --fast, or --only, or when --base points to a missing/unresolvable commit
    Then the CLI raises UsageError and exits EXIT_USAGE without running checks

  Scenario: S621 gauntlet gate --ci supports repeatable --waive for approvable checks only while keeping non-approvable invariants active
    Given a clean CI clone where a PR intentionally modifies a protected path such as .github/workflows/ci.yml or prunes lessons.md
    When gauntlet-next gate --ci --base <base-sha> --waive checks-unchanged or --waive repo-memory runs
    Then checks-unchanged passes with a visible CI waiver and --waive repo-memory waives only [memory-edit:*] while still failing on symlinks, extra files, or schema/cap errors
    And passing --waive secrets (or any non-approvable check) raises UsageError

  Scenario: S622 GitHub Actions workflow runs gauntlet gate --ci with isolated concurrency and zero script injection
    Given .github/workflows/gauntlet-gate.yml (Tier-2 protected path) alongside existing .github/workflows/ci.yml
    When a pull_request event (opened, synchronize, reopened, labeled, unlabeled) triggers CI
    Then existing .github/workflows/ci.yml continues running ruff check, ruff format --check, pyright, vulture, deptry, and pytest without being canceled by label events
    And .github/workflows/gauntlet-gate.yml checks out PR head with fetch-depth: 0 under its own concurrency group, passes BASE_SHA, PR_LABELS, and GAUNTLET_CI_ACTOR strictly via env (zero `${{ ... }}` in `run:`), maps `gauntlet:waive-<check>` and `gauntlet:part-<n>` labels to CLI args, and runs `uv run --no-sync gauntlet-next gate --ci --base "$BASE_SHA" ...` with timeout >= 50 minutes (calibrated by spike `ci-runtime-budget`)
```

## 4. Tasks

> **Design constraints (D0):**
> - **Single head branch:** All 6 sequential PRs use the head branch `feat/ci-gate-plan-memory` (matching `**Branch:**` under Hash v3) and merge strictly in order `Part 1 -> Part 2 -> Part 3 -> Part 4 -> Part 5 -> Part 6`.
> - **Complexity (`CRAP <= 6`):** Never add branches to already-over-6 functions (`plan_checks._unplanned` CC=17, `plan_checks._part_size` CC=11, `cli._gate` CC=8, `plan.parse` CC=7, `locks.resolve` CC=11, `contracts.*` CC=5). Extract small pure helpers (`CC <= 4`) in every task.
> - **Task hygiene:** Every task modifies `<= 4` files and every part has `<= 6` tasks. Task 1 of every part changes test files only (`**/test_*.py`).
> - **Who commits `.gauntlet/plan.md` & when:** During planning and plan review, `.gauntlet/plan.md` stays untracked while `gate --only plan` validates its structure. Once the user approves the plan, the Coder stages and commits `.gauntlet/plan.md` in or before its first commit (or once `TASK-05` has pruned legacy `info/exclude` during Part 1's own bootstrap; pre-Coder plan-only commits are exempted by `contracts._commit_items`).
> - **Self-hosting Hash v2 → v3 boundary (Part 1 → Part 2):** Part 1 ships committed `.gauntlet/plan.md` under existing Hash v2 cleanly. Part 2 then upgrades `plan._hash` to whole-file Hash v3 (`TASK-08`), followed by the one-time fresh v3 planner `done` + 2× plan-reviewer `approved` receipts and user re-approval on the v3 hash before `TASK-09`'s `gate --fast` and Part 2's final gate.
> - **Tier-2 notice (Part 6):** Creates `.github/workflows/gauntlet-gate.yml` — requires explicit user `approve protected-path:.github/workflows/gauntlet-gate.yml` (and maintainer labels `gauntlet:waive-checks-unchanged` + `gauntlet:part-6` on Part 6's PR), 2 independent code reviewers, and explicit push confirmation. After Part 6 merges, enable `required_status_checks.strict: true` and require `ci` + `gauntlet-gate` on `kicoo7/gauntlet` `main`.

### Part 1 · Committed `.gauntlet/plan.md` [S602, S603, S605]

<details>
<summary><strong>TASK-01</strong> [S602, S603, S605] — Write scenario tests for committed `.gauntlet/plan.md`, legacy exclude pruning, locks, and stale-plan isolation</summary>

- **Change:** `tests/unit/test_plan_checks.py`, `tests/unit/test_git_ops.py`, `tests/unit/test_locks.py`, `tests/unit/test_gate.py`
- **Read:** `src/gauntlet/core/git_ops.py`, `src/gauntlet/gate/protocol/plan_checks.py`, `src/gauntlet/gate/protocol/locks.py`, `src/gauntlet/gate/tiers.py`
- **Notes:**
  - S602/S603 scenario tests explicitly stage & commit `.gauntlet/plan.md` themselves (never relying on `tests/stories.py` before lock rewind).
  - Update pinned old assertions in `test_plan_checks.py:221, 237`, `test_git_ops.py:55`, and `test_gate.py:244-250, 556-585, 607-613`.
</details>

<details>
<summary><strong>TASK-02</strong> [S602, S603] — Update `tests/stories.py` (`write_plan` default `commit=True`) and affected scenario/CLI tests</summary>

- **Change:** `tests/stories.py`, `tests/unit/test_scenarios.py`, `tests/integration/test_scenarios_integration.py`, `tests/unit/test_cli_scaffold.py`
- **Read:** `tests/stories.py`, `tests/unit/test_scenarios.py`, `tests/integration/test_scenarios_integration.py`, `tests/unit/test_cli_scaffold.py`
- **Notes:**
  - Update `tests/stories.py:write_plan(..., commit: bool = True)` to stage & commit ONLY `.gauntlet/plan.md` (`git add -- .gauntlet/plan.md && git commit --only -- .gauntlet/plan.md`, NEVER `git add --all`), and update `test_scenarios.py` (where `repo.write` writes `.gauntlet/plan.md` directly), `test_scenarios_integration.py`, and `test_cli_scaffold.py`.
</details>

<details>
<summary><strong>TASK-03</strong> [S602, S603] — Update remaining local-plan assertions in `spike`, `repo_memory`, `contracts`, and `push_rule` tests</summary>

- **Change:** `tests/unit/test_spike_gate_edges.py`, `tests/unit/test_repo_memory_roles.py`, `tests/unit/test_contracts.py`, `tests/unit/test_push_rule.py`
- **Read:** `tests/unit/test_spike_gate_edges.py`, `tests/unit/test_repo_memory_roles.py`, `tests/unit/test_contracts.py`, `tests/unit/test_push_rule.py`
- **Notes:**
  - Update `test_spike_gate_edges.py:52-53`, `test_repo_memory_roles.py:165-171` (remove `git check-ignore .gauntlet/plan.md`), and update `test_contracts.py` / `test_push_rule.py` (passing `commit=False` where HEAD must not advance past recorded shas + adding hooks-mode plan-only commit tests).
</details>

<details>
<summary><strong>TASK-04</strong> [S602, S603] — Update the remaining 4 test suites sensitive to committed `.gauntlet/plan.md`</summary>

- **Change:** `tests/unit/test_approvals_and_caps.py`, `tests/unit/test_multipart_locks.py`, `tests/unit/test_honest_path_fixes.py`, `tests/unit/test_lock_records_soundness.py`
- **Read:** `tests/unit/test_approvals_and_caps.py`, `tests/unit/test_multipart_locks.py`, `tests/unit/test_honest_path_fixes.py`, `tests/unit/test_lock_records_soundness.py`
- **Notes:**
  - Update `proven_story` and branch-switch/reset fixtures in these 4 test files for committed `.gauntlet/plan.md` (`write_plan(commit=True)` default, using `commit=False` where tests intentionally check untracked/branch-switch edge cases).
</details>

<details>
<summary><strong>TASK-05</strong> [S602, S603] — Remove `.gauntlet/plan.md` from `LOCAL_PATHS`, prune legacy `info/exclude`, and exempt `is_gauntlet_artifact` in `plan_checks`, `locks`, and `contracts`</summary>

- **Change:** `src/gauntlet/core/git_ops.py`, `src/gauntlet/gate/protocol/plan_checks.py`, `src/gauntlet/gate/protocol/locks.py`, `src/gauntlet/agents/shared/contracts.py`
- **Read:** `src/gauntlet/core/git_ops.py`, `src/gauntlet/gate/protocol/plan_checks.py`, `src/gauntlet/gate/protocol/locks.py`, `src/gauntlet/agents/shared/contracts.py`
- **Notes:**
  - Remove `"/.gauntlet/plan.md"` from `git_ops.LOCAL_PATHS`; add `RETIRED_LOCAL_PATHS = ("/.gauntlet/plan.md",)` and prune retired lines in `exclude_local_paths`; add `is_gauntlet_artifact(path: str) -> bool` (matching `".gauntlet/plan.md"`).
  - Delete `if git_ops.tracked(context.root, [PLAN_FILE]):` in `plan_checks._plan` (do NOT fail on untracked `.gauntlet/plan.md` — `clean-tree` enforces commit before full gate!).
  - Extract `CC <= 4` helpers in `plan_checks.py` and `locks.py` (keeping `_unplanned`, `_part_size`, and `locks.resolve` complexity flat) so `is_gauntlet_artifact` paths are filtered from drift, diff lines, and lock product-code checks.
  - Exempt commits whose `--no-renames` diff touches ONLY regular file `.gauntlet/plan.md` in `contracts._commit_items`.
</details>

<details>
<summary><strong>TASK-06</strong> [S603, S605] — Exempt committed `.gauntlet/plan.md` in `retro`, `repo_memory`, `caps`, and `tiers`</summary>

- **Change:** `src/gauntlet/memory/retro.py`, `src/gauntlet/memory/repo_memory.py`, `src/gauntlet/core/caps.py`, `src/gauntlet/gate/tiers.py`
- **Read:** `src/gauntlet/memory/retro.py`, `src/gauntlet/memory/repo_memory.py`, `src/gauntlet/core/caps.py`, `src/gauntlet/gate/tiers.py`
- **Notes:**
  - Exempt `git_ops.is_gauntlet_artifact(path)` in `retro._counted`, `repo_memory._changed_files`, and `tiers.classify` (returning Tier 0 when all changed files are exempt artifacts or low-risk files!).
  - Fix `caps.kept_for` and `retro._plan_text` to ignore `.gauntlet/plan.md` when `plan.branch` does not match the target branch (S605).
</details>

### Part 2 · Whole-File Plan Hash v3 & Committed-Plan Docs [S600, S601, S604]

<details>
<summary><strong>TASK-07</strong> [S600, S601, S604] — Write scenario tests and metamorphic injectivity suite for whole-file plan Hash v3</summary>

- **Change:** `tests/unit/test_plan.py`, `tests/unit/test_plan_checks.py`, `tests/unit/test_plan_loop_sections.py`
- **Read:** `src/gauntlet/gate/protocol/plan.py`, `src/gauntlet/gate/protocol/plan_checks.py`, `tests/unit/test_plan.py`, `tests/unit/test_plan_loop_sections.py`
- **Notes:**
  - Add S600 (Title/Branch/Problem/unknown heading edits change Hash v3, UTF-8 BOM safe, intra-line whitespace stable), S601 (Issue #157 metamorphic injectivity suite across indented headings, fences, prose, sections, boundaries, ledger), S604 (post-approval Problem/heading mutation fails `plan-unchanged`).
  - Update old Problem-unhashed / Hash v2 assertions in `test_plan.py:466-476, 648-684`, `test_plan_checks.py:466-483, 513-532`, and `test_plan_loop_sections.py:132-145`.
</details>

<details>
<summary><strong>TASK-08</strong> [S600, S601, S604] — Upgrade `plan._hash` to whole-file structural Hash v3 with UTF-8 BOM support</summary>

- **Change:** `src/gauntlet/gate/protocol/plan.py`
- **Read:** `src/gauntlet/gate/protocol/plan.py`, `src/gauntlet/gate/protocol/plan_sections.py`
- **Notes:**
  - Read `.gauntlet/plan.md` with `utf-8-sig`. Extract `_whole_lines(text)` (`CC <= 3`, keeping `parse` CC unchanged) normalizing EVERY non-empty line in the plan file, and include `branch` alongside `scenarios`, `parts`, `tasks`, `sections`, `boundaries`, `ledger` in payload `"v": 3`.
  - After committing TASK-08, complete the one-time v3 planner `done` + 2× plan-reviewer `approved` receipts and user re-approval before Part 2's final gate.
</details>

<details>
<summary><strong>TASK-09</strong> [S600, S604] — Update docs, skills, and planner prompt for committed whole-file-hashed `.gauntlet/plan.md`</summary>

- **Change:** `README.md`, `skills/gauntlet-run/SKILL.md`, `skills/gauntlet-code/SKILL.md`, `src/gauntlet/agents/planner/prompt.md`
- **Read:** `README.md`, `skills/gauntlet-run/SKILL.md`, `skills/gauntlet-code/SKILL.md`, `src/gauntlet/agents/planner/prompt.md`
- **Notes:**
  - Update stale "never committed" lines in `README.md:98, 331, 388, 396`.
  - Remove `"Keep .gauntlet/plan.md out of every commit."` in `skills/gauntlet-run/SKILL.md:47`.
  - Instruct the Coder in `skills/gauntlet-code/SKILL.md:13` to stage and commit `.gauntlet/plan.md` in or before its first commit.
  - Reword `src/gauntlet/agents/planner/prompt.md:27` while preserving the `exclude-local` anchor required by `test_prompt_anatomy.py:74` (staying `<= 240` lines).
</details>

### Part 3 · Unblock `.gauntlet/memory/` & Strict Append-Only `repo-memory` Guard [S606, S607, S608, S609]

<details>
<summary><strong>TASK-10</strong> [S606, S607, S608, S609] — Write scenario tests for strict append-only `repo-memory` and update check-registry tests</summary>

- **Change:** `tests/unit/test_repo_memory_gate.py` (new), `tests/unit/test_check_files.py`, `tests/unit/test_anticheat_files.py`, `tests/unit/test_anticheat.py`
- **Read:** `src/gauntlet/gate/check_files.py`, `src/gauntlet/memory/repo_memory.py`, `src/gauntlet/gate/gate.py`
- **Notes:**
  - Cover S606–S609: exact 2-file allowlist (`.gauntlet/memory/evil.py` and symlinks hard-fail, never approvable); per-tagged-section ordered `Counter` + subsequence check on `lessons.md` (catches heading-injection recall hijack, reordering, line deletion); `episodes.jsonl` base-prefix check (after stripping current `(branch, part)`) + current-branch and valid-plan-part restriction on new rows; `[memory-edit:<path>]` approval flow.
  - Update `test_check_files.py`, `test_anticheat_files.py`, and `test_anticheat.py` (`gate.CHECKS` list).
</details>

<details>
<summary><strong>TASK-11</strong> [S606, S607] — Update remaining check-count, README, and seeded-count tests for `repo-memory`</summary>

- **Change:** `tests/unit/test_readme_and_issue_templates.py`, `tests/unit/test_plan_checks.py`, `tests/unit/test_gate.py`, `tests/unit/test_repo_memory_roles.py`
- **Read:** `tests/unit/test_readme_and_issue_templates.py`, `tests/unit/test_plan_checks.py`, `tests/unit/test_gate.py`, `tests/unit/test_repo_memory_roles.py`
- **Notes:**
  - Update `len(gate.CHECKS)` (`30 -> 31`), `test_plan_checks.py:169` and `test_gate.py:42, 394` check lists (`test_conventions.py`, `test_quality_and_crap.py`, `test_harden.py` stay untouched thanks to placing `repo-memory` between `locks.NAME` and `contracts.ROLE_RECEIPTS`!), and relax `test_repo_memory_roles.py:143, 149` from `== 23` to `>= 23`.
</details>

<details>
<summary><strong>TASK-12</strong> [S606, S607, S608, S609] — Implement strict append-only `memory_check.py` and register `memory-edit` approval</summary>

- **Change:** `src/gauntlet/gate/protocol/memory_check.py` (new), `src/gauntlet/core/approvals.py`, `src/gauntlet/core/git_ops.py`, `src/gauntlet/gate/check_files.py`
- **Read:** `src/gauntlet/memory/repo_memory.py`, `src/gauntlet/memory/recall.py`, `src/gauntlet/gate/testing/anticheat.py`
- **Notes:**
  - Remove `".gauntlet/memory/**"` from `check_files.GAUNTLET`; extend `git_ops.is_gauntlet_artifact(path)` to match ONLY `".gauntlet/plan.md"`, `".gauntlet/memory/episodes.jsonl"`, and `".gauntlet/memory/lessons.md"`.
  - Add `memory-edit:\S.*` to `approvals._APPROVABLE`.
  - Implement `memory_check.check(scope, branch, part, valid_parts=None, *, waive_edits=False)` (`NAME = "repo-memory"`, all functions `CC <= 5`):
    1. Hard-fail (non-approvable, never waived) on any path under `.gauntlet/memory/` outside the 2 exact files, any symlink among those 2 files, or any `repo_memory.check_memory(root)` schema/char-cap violation.
    2. For `lessons.md`: parse tagged sections via `recall.parse_lessons`; verify every base tagged section still contains all its base non-empty lines in order (`Counter` + subsequence check) — catches deletion, reordering, and heading-injection hijack!
    3. For `episodes.jsonl`: verify unique `(branch, part)` keys; strip `(branch, part)` from both base and head before verifying remaining head rows begin with remaining base rows as an exact in-order prefix; verify every newly added row has `ep.branch == branch` and `ep.part` in `valid_parts` (plan's part numbers, or `{part}`).
    4. Settle section/episode/deletion violations via `anticheat.settled` with `Item(f"memory-edit:{path}", ...)` (respecting `waive_edits=True` for `--waive repo-memory` in CI).
</details>

<details>
<summary><strong>TASK-13</strong> [S606, S607] — Wire `repo-memory` into `gate.py`, add sabotage probe, and update `README.md`</summary>

- **Change:** `src/gauntlet/gate/gate.py`, `src/gauntlet/gate/sabotage.py`, `README.md`
- **Read:** `src/gauntlet/gate/gate.py`, `src/gauntlet/gate/sabotage.py`, `README.md`
- **Notes:**
  - Place `memory_check.NAME` between `locks.NAME` and `contracts.ROLE_RECEIPTS` in `gate.CHECKS` (keeping `plan_checks` `[9:14]` AND `conventions` slices intact!) and add `_FIXES[memory_check.NAME]`.
  - Add a deterministic sabotage probe for `repo-memory` in `sabotage.py` that plants an unexpected file `.gauntlet/memory/_gauntlet_sabotage_invalid.py` (works even in fixture repos with no committed `lessons.md`!).
  - Add the `| \`repo-memory\` |` row to `README.md`'s check table.
</details>

### Part 4 · Byte-Idempotent `retro`, Episodes-Only Tail Commit & `n/a` Display [S610, S611, S612, S613]

<details>
<summary><strong>TASK-14</strong> [S610, S611, S612, S613] — Write scenario tests for byte-idempotent `retro`, episodes-only tail commit (including H2 gate re-run), and `unmeasured` `n/a` display</summary>

- **Change:** `tests/unit/test_retro.py`, `tests/unit/test_retro_ledger.py`, `tests/unit/test_contracts.py`, `tests/unit/test_gate_runs.py`
- **Read:** `src/gauntlet/memory/retro.py`, `src/gauntlet/memory/retro_ledger.py`, `src/gauntlet/memory/gate_runs.py`, `src/gauntlet/agents/shared/contracts.py`
- **Notes:**
  - Cover S610 (double `retro` run byte-identical even with anomalies; preserves curated `lessons`/`prs`; infers `bugfix` from `fix/` prefix; updates `next_lines` when `.gauntlet/memory/episodes.jsonl` is dirty), S611 (`gate_runs.record_pass` preserves H1 full pass on H2 re-run; episodes-only tail H2 passes `pushed_part`, `review-receipt`, `before_push`, and hooks attribution; H2 touching `lessons.md` or leaking a secret fails closed; H1 with dirty `episodes.jsonl` still passes existing `test_retro_required.py` flow), S612 (all-unmeasured prior rows never raise `StatisticsError`; unmeasured columns print `n/a`; `attempts == 0` prints `0`).
</details>

<details>
<summary><strong>TASK-15</strong> [S610, S612, S613] — Byte-idempotent `retro` compaction, optional `TrendLine` `n/a` display, and Issue #157 lesson promotion</summary>

- **Change:** `src/gauntlet/memory/repo_memory.py`, `src/gauntlet/memory/retro.py`, `src/gauntlet/memory/retro_ledger.py`, `.gauntlet/memory/lessons.md`
- **Read:** `src/gauntlet/memory/repo_memory.py`, `src/gauntlet/memory/retro.py`, `src/gauntlet/memory/retro_ledger.py`
- **Notes:**
  - In `repo_memory.py`: infer default `task_type` from branch prefix (`fix/`/`bugfix/` -> `"bugfix"`, `refactor/` -> `"refactor"`, `docs/`/`chore/` -> `"chore"`, else `"feature"`); preserve existing `at` in `upsert_compacted` when non-`at` fields match; add `merge_existing: bool = False` in `compact()` so `retro` preserves existing curated `task_type`, `lessons`, and `prs`.
  - In `retro.run()`: compact **after** `_dedup_and_log` (excluding `role=="orchestrator", task=="retro"` proposal episodes from `_raw_stats`); append commit-memory guidance to `_next` when `.gauntlet/memory/episodes.jsonl` has uncommitted changes.
  - In `retro_ledger.py` & `retro.py`: add optional `unmeasured: tuple[str, ...] = ()` to `RetroEntry` (`duration_s` unmeasured when clock never ran; `tokens` when `token_counts == 0`; `denials`/`failures` when `agent` mode & 0 hook events; `attempts` always measured); make `TrendLine` fields `float | None` (returning `None` instead of calling `fmean([])`) and render `None` as `n/a` in `retro_ledger.lines`.
  - Append the Issue #157 `[PITFALL]` lesson (*Structural hash injectivity*) under `## [PITFALL]` in `.gauntlet/memory/lessons.md` (committed BEFORE `H1` so Code Review audits it!).
</details>

<details>
<summary><strong>TASK-16</strong> [S610, S611] — Preserve H1 gate pass on episodes-only tail H2, wire part-free `_tail_base` walk-back, and update `test_lint_candidates.py`</summary>

- **Change:** `src/gauntlet/memory/gate_runs.py`, `src/gauntlet/agents/shared/contracts.py`, `tests/unit/test_lint_candidates.py`
- **Read:** `src/gauntlet/memory/gate_runs.py`, `src/gauntlet/agents/shared/contracts.py`, `src/gauntlet/gate/protocol/memory_check.py`, `tests/unit/test_lint_candidates.py`
- **Notes:**
  - In `gate_runs.record_pass`: if `prev` is already a full pass on `(branch, part, base)` and `prev.head` is an ancestor of `run.head` whose `--no-renames` diff touches **ONLY** `.gauntlet/memory/episodes.jsonl` (pure `git_ops` check — zero import cycles!), preserve `prev` so re-running `gate` (full or `--fast`) at `H2` never overwrites `H1`'s pass.
  - In `contracts.py`: split into part-free `_tail_base(root, base, head) -> str` (walking back over linear non-merge commits touching ONLY regular file `.gauntlet/memory/episodes.jsonl` with `--no-renames`, used by `pushed_part` before `part` is known, with `_is_pushable` accepting a full pass at `head` OR `code_head`!) and `_valid_episodes_tail(root, base, head, code_head, branch, part) -> str | None` (only run when `code_head != head`: verifies clean `.gauntlet/memory/episodes.jsonl` in working tree, `memory_check`, and `anticheat.check("secrets", ...)` on `head`). Keep all `contracts.py` function CCs `<= 6`.
  - Update `tests/unit/test_lint_candidates.py:340, 367, 386` for the new `next:` line when `retro` auto-compacts `.gauntlet/memory/episodes.jsonl`.
</details>

### Part 5 · Auto-Log Failed Gate Runs & Prompt Context Injection [S614, S615, S616, S617]

<details>
<summary><strong>TASK-17</strong> [S614, S615, S616, S617] — Write scenario tests for auto-logged gate failures, `prompt --with-context`, and skill updates</summary>

- **Change:** `tests/unit/test_gate_failure_episodes.py` (new), `tests/unit/test_cli_prompt_context.py` (new), `tests/unit/test_plan_loop_docs.py`, `tests/unit/test_prompt_command.py`
- **Read:** `src/gauntlet/memory/episodes.py`, `src/gauntlet/memory/gate_runs.py`, `src/gauntlet/memory/recall.py`, `src/gauntlet/cli.py`, `skills/gauntlet-run/SKILL.md`, `skills/gauntlet-plan/SKILL.md`
- **Notes:**
  - Cover S614 (auto-logs on full and `--fast` failures; skips `--only` and `--ci`; dedupes `(head, failing_checks)`; catches `story.key` and corrupt `episodes.jsonl` errors; never raises `StopAsk`; excluded from `retro` repetition, `lint_candidates`, and `episodes_raw` churn), S615 (`recall.for_role` visibility), S616 (`prompt <role> --with-context [--path P ...]`, Python 3.12+ safe option form, outside-git error when `--with-context` passed, outside-git pass when omitted), S617 (skill line caps and `test_retro.py:396` step-order intact).
</details>

<details>
<summary><strong>TASK-18</strong> [S614, S615] — Auto-log deduped gate failure episodes and exclude them from retro repetition</summary>

- **Change:** `src/gauntlet/memory/episodes.py`, `src/gauntlet/memory/gate_runs.py`, `src/gauntlet/gate/gate.py`, `src/gauntlet/memory/retro.py`
- **Read:** `src/gauntlet/memory/episodes.py`, `src/gauntlet/memory/gate_runs.py`, `src/gauntlet/memory/lint_candidates.py`, `src/gauntlet/memory/repo_memory.py`
- **Notes:**
  - Add `episodes.is_gate_failure(entry)` and `episodes.log_gate_failure(root, branch, part, head, failed_names, reason)` wrapped in `suppress(UsageError, OSError)` (deduped against existing `(branch, part, head, tried)` rows, never raising `StopAsk`).
  - Call from `gate_runs.maybe_record_failure` inside `gate.run` when `not v.ok and not options.only and not options.ci`.
  - Exclude `episodes.is_gate_failure(x)` from `retro._failed` / repetition anomalies while keeping them in `episodes.digest` for `recall.for_role` `## Story Episodes`.
</details>

<details>
<summary><strong>TASK-19</strong> [S614, S616, S617] — Exclude gate-failure episodes in `lint_candidates`/`repo_memory`, add `prompt --with-context`, and update `skills/gauntlet-run/SKILL.md`</summary>

- **Change:** `src/gauntlet/memory/lint_candidates.py`, `src/gauntlet/memory/repo_memory.py`, `src/gauntlet/cli.py`, `skills/gauntlet-run/SKILL.md`
- **Read:** `src/gauntlet/cli.py`, `src/gauntlet/memory/recall.py`, `skills/gauntlet-run/SKILL.md`
- **Notes:**
  - Filter `not episodes.is_gate_failure(x)` in `lint_candidates` evidence selection and `repo_memory._raw_stats`.
  - Extend `_add_prompt` in `cli.py` with `--with-context` (`action="store_true"`) and repeatable `--path` (`action="append"`, `default=[]`); refuse `--path` without `--with-context`; stitch `"\n\n---\n\n" + ctx` when `recall.for_role(...)` is non-empty.
  - Update `skills/gauntlet-run/SKILL.md` (`<= 60` lines): document `gauntlet prompt <role> --with-context` and fold committing `.gauntlet/memory/episodes.jsonl` into step 6 so `test_retro.py:396` stays green.
</details>

<details>
<summary><strong>TASK-20</strong> [S617] — Update `skills/gauntlet-plan/SKILL.md` with `--with-context` guidance within 60 lines</summary>

- **Change:** `skills/gauntlet-plan/SKILL.md`
- **Read:** `skills/gauntlet-plan/SKILL.md`, `tests/unit/test_plan_loop_docs.py`
- **Notes:**
  - Reference `gauntlet prompt <role> --with-context` for non-Claude hosts (do NOT instruct Planner to commit — Coder commits `.gauntlet/plan.md` per Part 2's `skills/gauntlet-code/SKILL.md`), staying strictly `<= 60` lines and passing `test_plan_loop_docs.py`.
</details>

### Part 6 · Read-Only Server-Side `gauntlet gate --ci` & `.github/workflows/gauntlet-gate.yml` [S618, S619, S620, S621, S622] *(Tier 2)*

<details>
<summary><strong>TASK-21</strong> [S618, S619, S620, S621, S622] — Write scenario tests for read-only `gate --ci`, net-new `_ci_part`, `--waive`, bot-actor check, and `.github/workflows/gauntlet-gate.yml`</summary>

- **Change:** `tests/unit/test_gate_ci_mode.py` (new), `tests/unit/test_ci_workflow.py`
- **Read:** `src/gauntlet/gate/gate.py`, `src/gauntlet/cli.py`, `.github/workflows/ci.yml`, `tests/unit/test_ci_workflow.py`
- **Notes:**
  - Cover S618 (read-only: `.git/gauntlet/` never created, `.git/info/exclude` untouched, local-only checks skipped), S619 (detached HEAD `GITHUB_HEAD_REF`, multi-part net-new scenario test derivation with shared Part 1 test file, explicit `--part`, fail-closed missing plan for non-bot Tier >= 1, bot allowlist strictly via `GAUNTLET_CI_ACTOR` = `dependabot[bot]`/`renovate[bot]`, never branch name!), S620 (incompatible flags and missing `--base` raise `UsageError`), S621 (repeatable `--waive` including granular `repo-memory` waiver keeping non-approvable hard-fails active), S622 (`.github/workflows/ci.yml` untouched and `.github/workflows/gauntlet-gate.yml` runs on PR events with its own concurrency group, `fetch-depth: 0`, PR head checkout, `env:`-passed `BASE_SHA`/`PR_LABELS`/`GAUNTLET_CI_ACTOR` with zero `${{ }}` in `run:`, and timeout >= 50m).
</details>

<details>
<summary><strong>TASK-22</strong> [S618] — Add zero-write read-only mode to `git_ops.state_dir`, `caps`, `baseline`, and `sabotage`</summary>

- **Change:** `src/gauntlet/core/git_ops.py`, `src/gauntlet/core/caps.py`, `src/gauntlet/gate/baseline.py`, `src/gauntlet/gate/sabotage.py`
- **Read:** `src/gauntlet/core/git_ops.py`, `src/gauntlet/core/caps.py`, `src/gauntlet/gate/baseline.py`, `src/gauntlet/gate/sabotage.py`
- **Notes:**
  - Add `create: bool = True` to `git_ops.state_dir(root, *, create=True)`.
  - Pass `create=save` in `baseline.cache_dir` (and skip writing cache/seal when `save=False`), skip cache writes in `sabotage.prove(..., save=True)`, and make `caps.for_gate(..., read_only=False)` skip clock/state dir creation when `read_only=True`.
</details>

<details>
<summary><strong>TASK-23</strong> [S618, S619, S620, S621] — Implement read-only `gauntlet gate --ci`, net-new `_ci_part`, fail-closed CI plan check, and granular `--waive`</summary>

- **Change:** `src/gauntlet/cli.py`, `src/gauntlet/gate/gate.py`, `src/gauntlet/gate/protocol/plan_checks.py`, `src/gauntlet/gate/protocol/locks.py`
- **Read:** `src/gauntlet/cli.py`, `src/gauntlet/gate/gate.py`, `src/gauntlet/gate/protocol/plan_checks.py`, `src/gauntlet/gate/protocol/locks.py`
- **Notes:**
  - Add `--ci` (`action="store_true"`) and repeatable `--waive` (`action="append"`, `default=[]`) to `gate` parser; validate via extracted `_validate_gate_args` (`CC <= 4`, keeping `cli._gate` CC flat). Refuse `--ci` with `--hook`/`--fast`/`--only`, refuse `--waive` without `--ci`, refuse any `--waive` outside `CI_WAIVABLE = frozenset({"checks-unchanged", "repo-memory", "plan-drift", "part-size", "deps-audit", "mutation", "test-count", "assertions-kept", "test-isolation", "scenarios-lock"})`, and validate `--base` resolves cleanly.
  - In `gate.py`: guard `exclude_local_paths` and `gate_runs.maybe_record` with `if not options.ci:`; resolve branch via `_ci_branch(root)` (`current_branch or GITHUB_HEAD_REF`); compute `tier` BEFORE constructing `Story` and pass resolved `part`, `ci`, `tier_level`, and `waived` into `Story`; derive `_ci_part` from **net-new** scenario tests added since `base` (when `options.part is None` on multi-part plan, failing closed on 0 or >1 parts); skip `CI_LOCAL_ONLY = (plan_checks.PLAN_UNCHANGED, locks.NAME, contracts.ROLE_RECEIPTS, conventions.BRANCH_NAME, conventions.PR_TEMPLATE)`; pass `waive_edits=("repo-memory" in story.waived)` to `memory_check.check` while waiving other `CI_WAIVABLE` checks visibly in `gate`.
  - In `plan_checks.py`: pass `create=False` in `_lock_branch_commits`, and extract `_ci_absent(story)` (`CC <= 4`, keeping `_plan` CC flat) that fails closed when `story.ci and story.tier_level >= 1` and `os.environ.get("GAUNTLET_CI_ACTOR")` is not in `("dependabot[bot]", "renovate[bot]")`.
  - In `locks.py`: pass `create=False` in `locks_file` / `_mirror_file` on reads so `scenarios` never creates `.git/gauntlet/` in `--ci`, and when `"scenarios-lock" in story.waived`, run HEAD's tests against base without rewinding.
</details>

<details>
<summary><strong>TASK-24</strong> [S622] — Add dedicated `.github/workflows/gauntlet-gate.yml` workflow *(Tier-2 protected path)*</summary>

- **Change:** `.github/workflows/gauntlet-gate.yml` (new)
- **Read:** `.github/workflows/ci.yml`, `.gauntlet.json`
- **Notes:**
  - **Tier-2 protected path:** requires explicit user `approve protected-path:.github/workflows/gauntlet-gate.yml`, maintainer labels `gauntlet:waive-checks-unchanged` + `gauntlet:part-6` on Part 6's PR, 2 independent code reviewers, and push confirmation.
  - Leave `.github/workflows/ci.yml` 100% untouched so label events NEVER cancel or shadow the fast `ci` job (`ruff check`, `ruff format --check`, `pyright`, `vulture`, `deptry`, `pytest`).
  - Create `.github/workflows/gauntlet-gate.yml` with job id `gauntlet-gate`, `on: pull_request: types: [opened, synchronize, reopened, labeled, unlabeled]`, its own concurrency group `gauntlet-gate-${{ github.ref }}`, `timeout-minutes: 50` (calibrated by spike `ci-runtime-budget`), `actions/checkout@v7` (`ref: ${{ github.event.pull_request.head.sha }}`, `fetch-depth: 0`), `BASE_SHA`, `PR_LABELS`, and `GAUNTLET_CI_ACTOR` (`github.event.pull_request.user.login`) passed strictly via `env:` (ZERO `${{ ... }}` interpolation in `run:`), mapping `gauntlet:waive-<check>` and `gauntlet:part-<n>` labels into CLI args and running `uv run --no-sync gauntlet-next gate --ci --base "$BASE_SHA" "${EXTRA_ARGS[@]}"`.
  - Post-merge step (outside PR diff, with user confirmation): enable `required_status_checks.strict: true` and require `ci` + `gauntlet-gate` on `kicoo7/gauntlet` `main`.
</details>

## 5. Plan Review Ledger

| ID | Reviewer | Issue | Status | Resolution |
|---|---|---|---|---|
| R1-1 | reviewer-1 | Section 2 & 5 violated `plan_sections.py` grammar (4-col boundaries, OPEN ledger rows, mislabelled triggers) | ADDRESSED | Rewrote Section 2 to exact 3-col Trigger/Boundary/Spike table with all 5 real triggers & slugs, and Section 5 to exact 5-col ID/Reviewer/Issue/Status/Resolution table |
| R1-2 | reviewer-1 | `gate --ci` always checked Part 1 on multi-part plans and skipped missing/mismatched plans (F2, F4) | ADDRESSED | Added `_ci_part` auto-derivation from net-new scenario tests (plus `--part` override) and fail-closed `plan` on non-bot Tier >= 1 PRs (S619, TASK-22) |
| R1-3 | reviewer-1 | Clean CI runner has no `approvals.json`, deadlocking Part 6's own Tier-2 PR and future approved PRs (F3) | ADDRESSED | Added repeatable `--waive <check>` restricted to approvable checks only, driven in `ci.yml` solely from maintainer PR labels via `env:` (S621, S622, TASK-22, TASK-23) |
| R1-4 | reviewer-1 | `locks.py` treated `.gauntlet/plan.md` as product code, `.git/info/exclude` kept stale ignore, and `stories.py`/docs/retro/repo_memory/caps/tiers missed plan updates (F5, F6, F8) | ADDRESSED | Added `is_gauntlet_artifact`, pruned retired `/.gauntlet/plan.md` from `info/exclude`, updated `locks.py`, `retro.py`, `repo_memory.py`, `caps.py`, `tiers.py`, `tests/stories.py`, and stale docs (S602–S605, TASK-01–TASK-06) |
| R1-5 | reviewer-1 | Adding `repo-memory` broke pinned check counts/slices/README and `episodesCount == 23` (F9) | ADDRESSED | Placed `repo-memory` between `locks.NAME` and `contracts.ROLE_RECEIPTS`, added `README.md`, real sabotage probe, and all pinned test files to Part 3 (TASK-09–TASK-12) |
| R1-6 | reviewer-1 | Append-only guard could be bypassed via heading-injection recall hijack, other-branch episode flooding, or arbitrary files under `.gauntlet/memory/` (F10) | ADDRESSED | Restricted exemptions to exact 2 files (hard-fail others/symlinks), checked per-tagged-section line order on `lessons.md`, and enforced in-order base prefix + current-branch/valid-part rows on `episodes.jsonl` (S606–S609, TASK-11) |
| R1-7 | reviewer-1 | `retro` auto-compaction clobbered curated fields, broke `_is_fix` churn, and was non-idempotent before `_dedup_and_log` (F11) | ADDRESSED | Compact after `_dedup_and_log`, infer `task_type` from branch prefix, preserve curated `lessons`/`prs` and existing `at` (S610, TASK-14) |
| R1-8 | reviewer-1 | `_effective_head` was order-fragile on H2 gate re-run and allowed unreviewed `lessons.md` in tail commit (F12) | ADDRESSED | Replaced with part-free `_tail_base` walk-back restricted strictly to `.gauntlet/memory/episodes.jsonl` + `secrets` check and `gate_runs.record_pass` H1 preservation (S611, TASK-15) |
| R1-9 | reviewer-1 | `retro` `n/a` misclassified `attempts == 0` and left `fmean` averaging fake zeros (F13) | ADDRESSED | Added optional `unmeasured` field to `RetroEntry`, optional `TrendLine` floats excluding unmeasured rows from `fmean`, kept `attempts` numeric (S612, TASK-14) |
| R1-10 | reviewer-1 | Auto-logged `gate` failures poisoned `retro` repetition, `lint_candidates`, and churn alerts (F14) | ADDRESSED | Deduped per `(head, failing_checks)` and excluded `task == "gate"` from repetition, `lint_candidates`, and `episodes_raw` churn while keeping `## Story Episodes` recall (S614, TASK-17, TASK-18) |
| R1-11 | reviewer-1 | `gate --ci` wrote caches via `baseline`/`sabotage`/`state_dir`, had `${{ github.head_ref }}` script injection, dropped format/vulture/deptry on PRs, and risked 20m timeout (F15, F16) | ADDRESSED | Added zero-write read-only flags across `baseline`/`sabotage`/`state_dir`/`caps`/`locks`/`plan_checks`/`gate`, removed all `${{ ... }}` from `run:`, kept existing `ci` job intact, added separate 50m `gauntlet-gate` job on PR head checkout (S618, S622, TASK-21–TASK-23) |
| R1-12 | reviewer-2 | Part 2 approached `maxDiffLines = 400`, tasks exceeded 4 files, and existing `CC >= 6` functions risked CRAP regression (N1–N13) | ADDRESSED | Split cleanly into 6 small parts with every task <= 4 files, explicit helper extractions in D0, and folded skill memory commit into step 6 for `test_retro.py:396` |
| R1-13 | reviewer-2 | Self-hosting Hash v2 to v3 transition and Python 3.12 `nargs="*"` positional compatibility (F7, N13) | ADDRESSED | Split Part 1 (committed plan under v2) and Part 2 (Hash v3) with explicit re-approval after TASK-08, and changed `prompt --with-context` paths to repeatable `--path` option (S616, TASK-18) |
| R2-1 | reviewer-1 | Failing `plan` on untracked `.gauntlet/plan.md` broke `gauntlet-planner` and `sabotage._probe_plan`; Coder/hooks commit ownership was unstated (F5, F2-3, N2-1, N2-2) | ADDRESSED | Kept `plan` validating untracked plans during planning while `clean-tree` enforces commit; documented Coder commit in `skills/gauntlet-code/SKILL.md` + exempted plan-only commits in `contracts._commit_items`; removed commit directive from `skills/gauntlet-plan/SKILL.md` (TASK-04, TASK-06, TASK-19) |
| R2-2 | reviewer-1 | D0 cited wrong tasks for v2 to v3, Part 1 missed 11 test files, and `repo-memory` placement broke `test_conventions.py` (F7, F8, F9, N2-2, N2-3) | ADDRESSED | Split Part 1 (committed plan, listing all affected test suites + safe `commit_plan` helper) and Part 2 (Hash v3 + `test_plan_loop_sections.py`); moved `repo-memory` between `locks.NAME` and `contracts.ROLE_RECEIPTS` (TASK-01–TASK-12) |
| R2-3 | reviewer-1 | `episodes.jsonl` base-prefix conflicted with in-place upsert, `gate_runs.record_pass` overwrote H1 on H2 re-run, and `retro_ledger.trend` crashed on empty `fmean` (F12, N2-4, N2-5, N2-6) | ADDRESSED | Stripped `(branch, part)` before prefix comparison + restricted new rows to valid plan parts; preserved H1 pass in `gate_runs.record_pass` + split part-free `_tail_base`; made `TrendLine` fields optional floats (TASK-11, TASK-14, TASK-15) |
| R2-4 | reviewer-2 | `_ci_part` scanning all IDs in shared test files failed multi-part PRs, bot check trusted attacker branch names, `Story` lacked CI fields, and 4 `.git/` writes remained in `--ci` (F2-1, F2-2, N2-7, N2-8) | ADDRESSED | Derived `_ci_part` from net-new scenario tests + explicit `--part` label; keyed bot allowlist strictly on `GAUNTLET_CI_ACTOR` (`dependabot[bot]`/`renovate[bot]`); wired `tier`/`ci`/`waived`/`part` into `Story`; guarded `exclude_local_paths`, `maybe_record`, `baseline.cache_dir`, `locks`, and `_lock_branch_commits` with zero writes (TASK-21–TASK-24) |
| R3-1 | reviewer-1 | Part 1 missed 4 test files under `write_plan(commit=True)` and Part 4 missed `tests/unit/test_lint_candidates.py` for updated `retro` `next:` line (F8, N3-1) | ADDRESSED | Switched `write_plan` default to `commit=True` (committing ONLY `.gauntlet/plan.md`), added `TASK-04` covering the 4 remaining test files, moved docs task to Part 2 (`TASK-09`), and added `test_lint_candidates.py` to Part 4 (`TASK-16`) |
| R3-2 | reviewer-1 | Non-blocking polish: label events cancelling `ci.yml`, `repo-memory` sabotage probe on repos without base `lessons.md`, `_is_pushable` at `head` or `code_head`, Part 1 bootstrap order, v3 planner receipt | ADDRESSED | Split `gauntlet-gate` into separate `.github/workflows/gauntlet-gate.yml` (isolated concurrency, `ci.yml` untouched), planted unexpected `.gauntlet/memory/_gauntlet_sabotage_invalid.py` in sabotage probe, accepted full pass at `head` or `code_head`, and clarified D0 bootstrap + v3 planner receipt |
| R4-1 | reviewer-1 | D0 bullet 4 cited stale `TASK-04` after Part 1 renumbering plus minor `gauntlet-gate.yml` naming/job-id notes | ADDRESSED | Updated D0 bullet 4 to "once `TASK-05` has pruned legacy `info/exclude`", aligned Goal/Gherkin comment to `gauntlet-gate.yml`, named job id `gauntlet-gate` in `TASK-24`, and placed v3 re-approval before `TASK-09`'s `gate --fast` |
