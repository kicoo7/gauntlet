---
name: gauntlet-code
description: Implement an approved story plan task by task, tests first. Use when .gauntlet/plan.md is confirmed and the code must be written, and as the coding step of gauntlet-run.
---

# Code a planned story

You implement `.gauntlet/plan.md`. The plan is fixed: you do not change it.

## Before you start

1. Read `.gauntlet/plan.md` and, if it exists, `.gauntlet/setup.md`.
2. Run `gauntlet-next exclude-local` to keep local `.gauntlet/` state (approvals, review, PR draft) out of git, and stage and commit the approved `.gauntlet/plan.md` in or before your first commit.
3. Read the files each task lists. Do not explore the rest of the repository.
4. If the plan cannot be followed as written, stop and report why. Do not improvise a different design.
5. Before a new attempt at a task, read `gauntlet-next episode list --part <n> --task <task>`. After an attempt that failed, record it with `gauntlet-next episode add --role coder`.

## TASK-01: scenario tests first

1. Write one test for each scenario. Put the scenario id in the test title as a whole word, for example `S1 — applies the discount` (or `test_s1_applies_discount` in Python).
2. Run the new tests. A test for new behaviour must fail on an assertion, not on a syntax or import error.
3. A scenario tagged `@passes-on-base` must pass already.
4. Commit the test files alone, before you edit any product file.
5. Run `gauntlet-next lock tests` right after committing TASK-01.

## Every later task

1. Change only the files the task lists. New test files are always allowed.
2. Make the scenario tests pass by changing product code. Never edit, skip or delete a scenario test.
3. Never add a suppression comment, loosen a lint, type or test config, or delete an existing test.
4. Commit once per task. Follow the commit style the repository already uses.

## Before you finish

1. Run `gauntlet-next gate --fast --part <n>`. Fix the code until it exits with 0.
2. Record `gauntlet-next receipt record --role coder --verdict done|blocked|plan-blocker` with your session label and a summary: the commits you made, the gate's last output, and anything you could not do. That summary is your report.
3. Never approve an exception yourself: report the finding and the exact `gauntlet-next approve` command, for the user to type.

## If you are sent back

You receive the failure output of a gate, a review or a test. Fix the cause in product code, add a test that fails without the fix, commit, and run `gauntlet-next gate` again.
