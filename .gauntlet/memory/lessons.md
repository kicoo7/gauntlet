# Gauntlet-Next Living Observational Memory (`main@c37d915`)

> Compacted from 218 raw episodes (`240 KB`) + 14 retros + 25 merged commits using the PDF's **Hermes Episodic Compaction + Mastra Observational Memory + OpenClaw Living Summary** pattern (hard cap: ≤ 1,500 tokens).

## [CHURN-ALERT] Cross-PR Oscillation Patterns (Read Before Prioritizing!)
- **`locks.py` / `scenarios.py` / `gate_checks.py` (8+ PRs since PR #7; 4× in last 25 commits):** Repeatedly patching import-graph rewind exemptions (`#51` → `#81` → `#91` → `#105` → `#114`) creates edge cases that trigger the next PR. Prefer **structural simplification/deletion** over adding another exemption heuristic.
- **`guard.py` / `commands.py` (3 plan rounds on `#89`, hit `STOP: 3 plan rounds` on `#99`):** Local bash-wrapper denylisting has steep diminishing returns. A same-UID agent can always wrap commands (`python -c`, PTYs, env manipulation); **never** build a substring keyword allowlist that bricks `gauntlet-next`'s own `git commit`/`pytest` commands.
- **`isolation_scan.py` (44 episodes, 9 change rounds in `fix/trust-gaps`):** AST source-read scanning is a low-FP guardrail, NOT a security sandbox. Fail-closed on unresolved paths empirically breaks **33/128 (25.8%)** of `gauntlet-next`'s own tests while remaining trivially bypassed (`tmp_root()`, `__code__.co_consts`, `toString()`).
- **Meta-pattern (Red-Team Loop):** Cross-model adversarial audits of same-UID local heuristics generate infinite P0/P1 tickets that starve product milestones (`refactor/src-layout`, `#110` UX, `T-17` `gauntlet-setup`, `T-12` CI Reader, `T-23` PyPI).

## [ARCHITECTURE] Honest Threat Model & Boundaries
- **Local guardrails (`guard.py`, `isolation_scan.py`, `approve`)** exist to prevent *accidental agent shortcuts and drift*, not to defeat a hostile same-UID root shell.
- **GitHub Actions CI (PR `#123`, Closes `#120`) + human PR review** is LIVE on `main` (runs `ruff check`, `ruff format --check`, `pyright`, and `pytest -q -n auto` in ~6 min on `ubuntu-latest`) and is the ONLY true out-of-process, non-agent-writable security boundary.
- **Clean-runner git tests:** Every test creating its own `git init` repo without the `repo` fixture must explicitly configure `user.name` and `user.email` (caught by PR `#123`'s very first CI run at `test_freshness.py:1320`).
- **Zero-change product/refactor PRs** (`feat/model-presets`, `feat/gauntlet-ux-branding`, `refactor/agent-tools-colocation`, `fix/hook-rules-staged`) averaged **4–7 episodes and 0 review bugs** — ~10× cheaper than adversarial heuristic patches.
- **Never hardcode multi-provider requirements** into Gauntlet presets; cross-model review stays strictly optional.

## [CONSTRAINT] Gate & Workflow Invariants
- **Tier-2 protected paths** (`checks-unchanged` requires explicit user `gauntlet-next approve protected-path:<path>` + 2 independent code reviewers + push confirmation): `ruff.toml`, `rules/**`, `.github/workflows/**`, `tests/conftest.py`.
- **`testGlobs` (`**/test_*.py`)** matches `src/gauntlet/test_runs.py`, causing `scenarios` to rewind it during gate runs. `#97` stays parked until `refactor/src-layout` renames it to `suite_runs.py`.
- **Single-part plan lock ordering:** If a story tightens a repo-wide linter (`ruff.toml`) AND fixes existing test files, fix test files *before* locking a repo-wide lint scenario (or expect `unlock-test:<id>`).

## [PITFALL] Verified Technical Traps
- **Mutation staging:** `related.staged_specs` selects tests by import graph — tests that only invoke CLI subprocesses without importing the mutated module won't stage unless matched/imported.
- **Nested `pytest` env leakage:** `child_env` passes `PYTEST_ADDOPTS` into nested `pytest` runs inside `scenarios` base tests; clear it with `monkeypatch.delenv` in tests.
- **TOML parsing:** Always handle UTF-8 BOM (`utf-8-sig`) and catch `RecursionError` alongside `tomllib.TOMLDecodeError`.
- **CRAP ≤ 6:** Functions already > 6 (`locks.resolve` 11, `scenarios._prove` 13, `contracts.pushed_part` 6) fail gate if complexity grows by even +1 — extract helpers up front.
- **Structural hash injectivity (Issue #157):** Never hash only a subset of parsed fields — pair whole-file normalized lines with parsed fields and test metamorphic injectivity across indented headings, fences, and whitespace.
- **Git rename (`-M`) bypass in deletion guards:** `scope.changes` (`git diff -M`) lists renames only under the new path; deletion/protected-folder guards must inspect `scope.base_files` or `scope.old`, never only `scope.changes`.
- **Heavy-module unit-test isolation (`test_mutation.py:1185`):** Never import `sabotage`/`linters`/`mutation_check` in `tests/unit/`; keep `tests/integration/test_sabotage_and_hook.py` first and put `sabotage` tests in `tests/integration/`.
- **Equivalent-return mutants (`False -> None`, `[] -> None`):** Avoid helpers returning `False` or `[]` only checked in truthy `if helper():` branches — raise directly or guard at the call site to avoid equivalent mutants.
- **Verify scenario fixtures before `lock tests`:** Parse plans with `plan.parse` (`<details>` blocks) and match `tests.stories.BRANCH` (`feat/cart`) before locking to avoid preventable `unlock-test` churn.

## [GRADUATED] Mechanical Ratchets (Removed from prose reminders once enforced)
- `rules/gauntlet-no-argparse-abbrev.yml` (enforces `allow_abbrev=False` — closed `#89` Part 2)
- `rules/gauntlet-no-unchecked-run-shell.yml` (enforces checking `run_shell()` return value)
- `rules/gauntlet-no-raw-toml-parse.yml` + `ruff.toml` expanded selectors (`A, PIE, RET, DTZ, ERA, RUF, PERF, C4, FURB, S`) — shipping in `feat/ruff-rules-hardening`
- External Boundary & Polarity Checklist in `plan_reviewer` / `code_reviewer` prompts (drove PRs `#107`–`#111` to `0` escaped bugs).
