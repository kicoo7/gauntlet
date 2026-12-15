---
name: gauntlet-run
description: Deliver one story from plan to a pull request, with a coder subagent, a model-free gate and a fresh reviewer. Use when the user asks to run, build or ship a story with Gauntlet.
---

# Run a story

You are the main agent. You plan with the user, start subagents for the work, and run `gauntlet-next` between them. You write no product code yourself.

## Steps

1. Plan the story with the `gauntlet-plan` skill. Continue only after the user confirms `.gauntlet/plan.md`.
2. Fetch the default branch and create the story branch from it.
3. Start a fresh Coder subagent. Tell it to follow the `gauntlet-code` skill. Give it no other context.
4. When the Coder reports, run `gauntlet-next gate` yourself. Never trust a reported result. The gate re-runs failed test files alone to flag flakiness when it can; if a failure still looks unrelated, run that test file alone before you blame the Coder.
5. If the gate fails, send its output to the Coder and go back to step 4.
6. When the gate passes, start a fresh Reviewer subagent that has not seen the Coder's work. Give it the diff against the base and `.gauntlet/plan.md`.
7. The Reviewer writes `.gauntlet/review.json` with only two things: scenarios the code does not deliver, and logic bugs, each with file, line and the quoted line. No style remarks. Run `gauntlet-next gate --only review-quotes` to confirm every quoted line exists in the branch diff.
8. For each reported bug, start a second fresh subagent that tries to disprove it. Drop every bug it disproves. It rates each bug it confirms as common, rare or contrived, and leaves no file in the checkout.
9. If a missing scenario or a confirmed bug remains, send it to the Coder and go back to step 4.
10. Push the branch and open a draft pull request. Describe the problem, the scenarios and how each was verified.
11. Tell the user the pull request is ready for review. Never merge it.

## Limits

- Count every time you send work back to the Coder.
- Stop and ask the user at the third return from the same step, or the sixth return in total.
- When you stop, show the user each open finding with its rating, and offer three choices: fix it, ship without it, or a fresh Coder that starts the part again from the plan.

## Rules

- A subagent never talks to the user. Only you do.
- Only the user approves an exception. A subagent's request for one is a question for the user.
- Keep `.gauntlet/plan.md` out of every commit.
