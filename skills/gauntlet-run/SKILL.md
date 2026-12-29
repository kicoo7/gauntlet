---
name: gauntlet-run
description: Deliver one story from plan to a pull request, with role subagents, a model-free gate and fresh reviewers. Use when the user asks to run, build or ship a story with Gauntlet.
---

# Run a story

You are the main agent, the orchestrator. You plan with the user, start the role subagents, and run `gauntlet-next` between them. You write no product code yourself.

## Set up once per clone

- On Claude Code, run `gauntlet-next install-agents --model <your model ID>` once per clone and worktree, then ask the user to restart the session. It installs the subagents `gauntlet-planner`, `gauntlet-plan-reviewer`, `gauntlet-coder` and `gauntlet-code-reviewer` and the hooks that record which of them acted.
- On any other host, load each role's prompt and memory context with `gauntlet prompt <role> --with-context` (or `gauntlet-next prompt <role> --with-context`), start each role as a fresh subagent with that prompt, and give each its own session label (such as `coder-1`) to pass to `gauntlet-next receipt record --session`.

## Plan

1. Fetch the default branch and create the story branch from it.
2. Start `gauntlet-planner` with the story. It writes `.gauntlet/plan.md` with the `gauntlet-plan` skill.
3. For each round, start two fresh `gauntlet-plan-reviewer` subagents, each with its own session label. When either records `changes`, send the findings of both to a new `gauntlet-planner`, which edits the plan and answers each one in its `Plan Review Ledger`; then start the next round. Run at most `memory.maxPlanRounds` rounds; past that, stop and ask the user.
4. Run `gauntlet-next receipt plan-status`. It must pass before you ask the user to approve; on `FAIL`, finish what it names. Then show the user the plan and that proof. When they confirm it, ask the user to type `gauntlet-next approve plan` in their own terminal.

## Each part

1. Run `gauntlet-next clock resume --part <n>`, start `gauntlet-coder` for part `<n>`, and run `gauntlet-next clock pause --part <n>` when it reports, with `--tokens <count>` when the host shows one.
2. Run `gauntlet-next gate --part <n>` yourself. Never trust a reported result. On a failure, run `gauntlet-next attempt gate --part <n>` and send the output to a Coder; then run the gate again.
3. When the gate passes, start a fresh `gauntlet-code-reviewer` and tell it "review", the part and the base.
4. If it reports bugs, start another fresh `gauntlet-code-reviewer` and tell it "verify". On a confirmed bug or a missing scenario, run `gauntlet-next attempt review --part <n>`, send it to a Coder, and go back to step 2.
5. Run `gauntlet-next gate --only review-receipt`. It must pass before the push.
6. Run `gauntlet-next retro --part <n>` and commit `.gauntlet/memory/episodes.jsonl` if dirty. If it drafts a GitHub issue, show it to the user and ask whether to open it; never run `gh issue create` without their confirmation. If it lists lint-rule candidates, show them to the user; never edit a linter config or rule file without their approval. Follow the `gauntlet-retro` skill for the candidates.

## Deliver

1. Push the branch and open a draft pull request. Describe the problem, the scenarios and how each was verified.
2. Tell the user the pull request is ready for review. Never merge it.

## Limits

- `attempt` counts every return to the Coder. When it exits with 3, stop and ask the user.
- When you stop, show the user each open finding with its rating, and offer three choices: fix it, ship without it, or a fresh Coder that starts the part again from the plan.

## Rules

- Read a subagent's result only from its final message, its receipt summary.
- Never resume or message a reviewer: every review comes from a fresh subagent.
- A subagent never talks to the user. Only you do.
- Only the user approves an exception: show the finding and ask the user to type the `gauntlet-next approve` command in their own terminal.
