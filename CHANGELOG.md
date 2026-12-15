# Changelog & Runtime Decisions

This document tracks what has been implemented in `gauntlet-next`, what changed during real-project and real-tool verification, and **why** those changes were made.

## Implemented on `main`

| Ticket / Issue | PR | Summary |
|---|---|---|
| **T-01** | `#1` | CLI scaffold (`gauntlet-next`), `.gauntlet.json` config loader, and throwaway git worktree layer (`tree create` / `tree remove`). |
| **T-02** | `#2` | First gate (`clean-tree`, `lint`, `types`, `test`, `scenarios`), first-draft skills (`gauntlet-plan`, `gauntlet-code`, `gauntlet-run`), and [Proof Story 01](docs/proof/story-01.md). |
| **T-03** | `#3` | In-process tree-sitter syntax engine (`gauntlet.ast_engine`) for Python, JavaScript, and TypeScript (`functions`, `imports`, `resolve_imports`, `tests`, `scenario_tests`, `body_hash`, `mutants`). |
| **T-04** | `#4` | Custom ast-grep rule verification/retirement (`rule verify`, `rule retire`) and new-hits-only `rules` check (`eslint`, `oxlint`, `ruff`, `ast-grep`). |
| **T-05** | `#5` | Base-commit measurement and caching (`<git-common-dir>/gauntlet/cache/baseline-*.json` with `.sha256` seal) for `tests`, `types`, and `imports`. |
| **T-06** | `#6` | Anti-cheat gate checks: `secrets`, `no-skip-only`, `no-suppressions`, `checks-unchanged`, `protected-files`, `test-count`, and `assertions-kept`, plus command credential scrubbing (`envKeep`). |
| **T-07** | `#7` | Plan checks (`plan`, `plan-unchanged`, `plan-drift`, `part-size`), locked scenario tests (`lock tests`, `scenario-tests-locked`), risk tiers (`0`/`1`/`2`), and `gate --only review-quotes`. |
| **T-08** | `#8` | Quality checks: `types` against base fingerprints, `deps` (cycles + `layers`), `deps-audit` (new deps + high/critical advisories), flaky test re-runs, changed-line `coverage`, and `crap`. |
| **Issue `#11`** | `#40` | Added `gauntlet-next exclude-local` (writes `.git/info/exclude`), updated `gauntlet-plan` & `gauntlet-code` skills, and made `clean-tree` fail if any local `.gauntlet/` path is tracked. |
| **Issue `#10`** | `#39` | Hardened `scenarios` base-commit failure detection so base load errors only count as failing when they name a changed/added product module, and copied test helpers into base trees. |
| **Issue `#9`** | `#38` | Added `SIGHUP`/`SIGINT`/`SIGTERM` cleanup for throwaway trees, worktree records, and child process groups (exit codes `129`/`130`/`143`), plus automatic sweep of orphaned `gate-`/`baseline-` trees on startup. |
| **Issue `#12`** | `#41` | Added shared `git_ops.tree_env()` setting `UV_NO_SYNC=1` and a `sitecustomize.py` isolation shim so throwaway-tree Python runs import the tree's code without re-syncing or corrupting the checkout's `.venv`. |

### In Progress (Not Yet Merged)

- **T-09 (PR `#42`):** Mutation testing, repeat runs, optional benchmarks, and `--fast` (fixing last two false alarms before final merge).
- **T-10 (`t-10-approvals`):** `approve`, `attempt`, `clock`, and token/time caps (stacked on T-09).
- **T-11 (`t-11-sabotage-hook`):** `sabotage` self-proof (with caching) and `<2s` staged pre-commit `gate --hook`.
- **T-12 – T-24:** Setup scan/freshness (`T-15`), model roles (`T-16`), and remaining CLI/skill tickets (queued/in-progress).

---

## What Changed During Runtime & Verification (and Why)

### 1. Proof Story 01 — Real Next.js + Jest Run (`PR #2`)
- **Throwaway trees moved out of `.git/` into `$XDG_CACHE_HOME/gauntlet/trees/<repo-key>/<name>`.**
  - *Why:* Unit tests with fake runners passed when trees lived under `.git/`, but Jest ignores every path below `.git`, so real base-commit runs found zero tests.
- **Verifier must leave no files in the checkout, and rates confirmed bugs (`common`, `rare`, `contrived`).**
  - *Why:* Leftover verifier proof tests were picked up by the next gate run and failed against the fix. Rating confirmed bugs lets the user make an informed stop-cap decision (fix, ship without, or restart with a fresh Coder).
- **Flaky test isolation and `linkPaths` became explicit requirements** (both subsequently implemented in `PR #7` and `PR #8`).
  - *Why:* Three of six real gate runs failed on unrelated flaky tests that passed alone, and type-checking needed gitignored generated files (`next-env.d.ts`).

### 2. Locked Scenario Tests Pivoted from AST Hashing to Commit-SHA Dynamic Locking (`PR #7`)
- **Replaced AST `body_hash` lock comparisons with commit-SHA rewind proofs.**
  - *Why:* Hashing individual test bodies or setup ASTs either caused false failures on benign later edits (adding unit tests, helpers, hooks, or running Prettier/Black) or left loopholes via helper files. Rewinding all test and test-support files to the lock commit inside throwaway trees proves the original tests fail on base and pass on `HEAD` while leaving later non-scenario test edits free.
- **Promoted product-imported test-support files to product code (excluding `*.stories.*`/`*.story.*`, never promoting `testGlobs`).**
  - *Why:* If product code imports a file inside a support directory, rewinding it to the lock commit would break legitimate product changes or hide them.
- **Added branch-rename, re-head, and squash-merged stale-record guards.**
  - *Why:* Verification found that deleting/re-heading `.gauntlet/plan.md` or renaming a branch could otherwise bypass lock records or collide with stale records from previously squash-merged branches.

### 3. Quality Checks Edge-Case Hardening (`PR #8`)
- **Ignored type-only import cycles, blocked non-test imports of test files, and fixed `testGlobs` rename bypass, `.d.ts` parsing, `conftest.py` flaky reachability, and line-mapped CRAP.**
  - *Why:* Review rounds (`Z1`–`Z9`, `AA1`–`AA5`) against real TypeScript and Python projects caught false positives on `import type` cycles, false negatives when renaming files out of `testGlobs`, and workspace member resolution gaps.

### 4. Local `.gauntlet/` Paths Leaking into Commits (`Issue #11` → `PR #40`)
- **Added `gauntlet-next exclude-local` and made `clean-tree` reject tracked `.gauntlet/` local files.**
  - *Why:* Before the first gate run, agents could accidentally `git add` `.gauntlet/plan.md` (since it is intentionally excluded via `.git/info/exclude`, never `.gitignore`). Wiring `exclude-local` into `gauntlet-plan` and `gauntlet-code` prevents tracking from the start, and `clean-tree` catches any slip.

### 5. False Green `scenarios` on Base Load Errors (`Issue #10` → `PR #39`)
- **Required base-commit load errors to reference a changed/added product module, and copied test helpers into base trees.**
  - *Why:* Previously, a scenario test that failed to import on the base commit for an unrelated reason (e.g. missing generated file or helper) counted as "failing on base", producing a false pass. Unrelated load errors now fail loudly and suggest `linkPaths`. Follow-up alias matching is tracked in `#43`.

### 6. Orphaned Throwaway Trees & Child Processes on Interrupt (`Issue #9` → `PR #38`)
- **Added process-group termination on `SIGHUP`/`SIGINT`/`SIGTERM`, guaranteed worktree cleanup, and startup sweeping of dead `gate-`/`baseline-` trees.**
  - *Why:* Killing a running gate left behind detached test/linter subprocesses, throwaway directories in `~/.cache/gauntlet/trees/`, and stale `git worktree` entries.

### 7. `uv run` Corrupting `.venv` Editable Installs from Throwaway Trees (`Issue #12` → `PR #41`)
- **Added `git_ops.tree_env()` setting `UV_NO_SYNC=1` plus a `sitecustomize.py` isolation shim on `PYTHONPATH`; refused setuptools `editable_mode=strict`.**
  - *Why:* Throwaway trees symlink `.venv` from the main checkout. Running `uv run pytest` inside a throwaway tree triggered `uv` to re-sync `.venv` and repoint editable installs to the temporary tree, breaking the checkout after tree deletion — and without the shim, Python imported the checkout's code instead of the throwaway tree's code. Verified across 99 real-`uv` combinations (setuptools flat/src, hatchling `dev-mode-exact` `_redirections`, namespace packages). Follow-up message clarity for moved packages is tracked in `#44`.

### 8. Known Deferred Limits & Follow-Up Issues
- **Accepted mutation-testing limit (`#45`):** A test that reads product source directly (e.g. hashing the file) makes every mutant appear killed; tracked as a separate rule rather than blocking `T-09`.
- **Tracked follow-ups:** Syntax engine edge cases (`#19`–`#27`), `rules` edge cases (`#28`–`#33`), baseline cache hardening (`#34`), anti-cheat/plan/quality follow-ups (`#35`–`#37`), and smaller CLI/scenarios items (`#13`–`#18`, `#43`–`#44`).
