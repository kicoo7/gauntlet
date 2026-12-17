---
name: gauntlet-plan
description: Plan one story as Gherkin scenarios and small tasks before any code is written. Use when the user asks to plan a story or a bug fix, and as the first step of gauntlet-run.
---

# Plan a story

You write one file, `.gauntlet/plan.md`. You change no other file.

## Steps

1. Read `.gauntlet/setup.md` if it exists, then every source file and test the story touches. Do not guess what code does.
2. List what you are not sure of: business rules, edge cases, error states, permissions, and what must stay unchanged.
3. If that list is not empty, ask the user those questions and stop. Never write a plan on an assumption.
4. When every answer is known, run `gauntlet-next exclude-local`, write `.gauntlet/plan.md` below, run `gauntlet-next receipt record --role planner --verdict done`, and ask the user to confirm.

## Rules for the plan

- A scenario states one behaviour a user can observe. Give each an id: `S1`, `S2`, and so on.
- Tag a scenario `@passes-on-base` only when it describes behaviour that exists today and must stay.
- `TASK-01` changes test files only; every later task names its scenarios, files read, and a single-line `Change` list of at most 4 files.
- End planning with `gauntlet-next receipt record --role planner --verdict done` (or `blocked`).
- A step is one instruction of 20 words or fewer. Start it with a verb.
- More than 6 tasks: split the plan into parts. Each part is one pull request that can ship alone.

## Format

````markdown
# Plan: <short story title>

- **Branch:** `<prefix>/<slug>` · **Base:** `origin/<default branch>`

## 1. Problem & Goal
<2 to 4 sentences: the problem, the change, and what stays untouched.>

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
````
