---
name: gauntlet-plan
description: Plan one story as Gherkin scenarios and small tasks before any code is written. Use when the user asks to plan a story or a bug fix, and as the first step of gauntlet-run.
---

# Plan a story
You write one file, `.gauntlet/plan.md`. You change no other file.

## Stage 0 — Context Ladder
1. Run `gauntlet-next memory recall --role planner <files>` and `gauntlet-next episode list` (on non-Claude hosts, the orchestrator injects this via `gauntlet prompt <role> --with-context`).
2. Read `.gauntlet/setup.md` (if present), `.gauntlet.json`, and every source file and unit test the story touches. Do not guess what code does.
3. List remaining unknowns: business rules, edge cases, error states, permissions, runtime/tool/OS assumptions, and what must stay unchanged. If 0 unknowns remain, skip Stage 1.

## Stage 1 — Risk-Gated Discovery Spike (orchestrator-run)
- Business or product unknowns: ask the user and stop. Never write a plan on an assumption.
- Unverified runtime, tool, or OS unknowns after Stage 0, and any of the 5 spike triggers the plan hits without proof (host or agent hook or JSON schema; third-party CLI flags, stdout or exit codes; OS or git plumbing; external API or packaging build; performance or concurrency claim): `gauntlet-planner` stops and records `gauntlet-next receipt record --role planner --verdict blocked` naming those unknowns.
- The orchestrator runs `gauntlet-next spike start <slug>`, spawns a fresh short-lived Spike subagent in that throwaway worktree to probe the unknowns, and runs `gauntlet-next spike finish <slug> --summary "<findings>"` (or `--abort`) with a `<= 500` token summary before resuming planning.

## Rules for the plan
- When every answer is known, run `gauntlet-next exclude-local`, write `.gauntlet/plan.md` below, run `gauntlet-next receipt record --role planner --verdict done`, and ask the user to confirm once `gauntlet-next receipt plan-status` passes.
- A scenario states one behaviour a user can observe. Give each an id: `S1`, `S2`, and so on.
- Tag a scenario `@passes-on-base` only when it describes behaviour that exists today and must stay.
- `TASK-01` changes test files only; every later task names its scenarios, files read, and a single-line `Change` list of at most 4 files.
- End planning with `gauntlet-next receipt record --role planner --verdict done` (or `blocked`).
- A step is one instruction of 20 words or fewer. Start it with a verb.
- More than 6 tasks: split the plan into parts. Each part is one pull request that can ship alone.
- Loop sections: the spike check is the `None` line, or a `| Trigger | Boundary | Spike |` table with a row per trigger (1 to 5) and its spike slug; the ledger gets a row `R<round>-<n>` per finding of `reviewer-1` or `reviewer-2`, `ADDRESSED` or `CLOSED`, never `OPEN`.

## Format
````markdown
# Plan: <short story title>
- **Branch:** `<prefix>/<slug>` · **Base:** `origin/<default branch>`
## 1. Problem & Goal
<2 to 4 sentences: the problem, the change, and what stays untouched.>
## External Boundaries & Spike Check
None — internal repo only
## 2. Gherkin Scenarios
```gherkin
Feature: <feature name>
  Scenario: S1 — <happy path>
    Given <precondition>
    When <action>
    Then <observable outcome>
```
## 3. Tasks
### Part 1 of 1 · <what this pull request delivers> · [S1]
<details>
<summary><strong>TASK-01</strong> · [S1] · Commit failing scenario tests</summary>

- **Read:** `<files>`
- **Change:** `<test files only>`
- **Steps:**
  1. Write failing test `S1 — <title>` in `<test file>`.
  2. Commit the test file alone.
</details>
## Plan Review Ledger
| ID | Reviewer | Issue | Status | Resolution |
|---|---|---|---|---|
````
