---
name: gauntlet-setup
description: Onboard a repository to Gauntlet or refresh a stale setup from verified facts. Use when check-freshness reports missing or stale, or when configuring Gauntlet in a repository.
---

# Set up or refresh Gauntlet

Configure `.gauntlet.json` and `.gauntlet/setup.md` from live facts, never guesses.

## 1. Check freshness first

Run `gauntlet-next check-freshness --json`:

- `fresh`: stop and report that setup is current.
- `missing`: follow the first-time onboarding steps below.
- `stale`: inspect `stale` and `changed`. Re-check affected commands, configs, and notes. If no tracked setup file needs editing, run `gauntlet-next record-scan` to record HEAD and the UTC timestamp in `last_scan` without dirtying git, then re-verify with `gauntlet-next check-freshness --json`. If tracked files change, update them and commit `.gauntlet/setup.md` last.

## 2. Scan and prove commands live

1. Run `gauntlet-next init-scan --json` and inspect `languages`, `packageManagers`, `scripts`, `linters`, `hooks`, `probes`, and `unread`.
2. Prove every candidate command live before writing `.gauntlet.json`:
   - Python (`pytest`): include `--junitxml={out}` and `--continue-on-collection-errors` for `test` and `scenarioTest`, plus JSON coverage (`coverageReport`) when supported.
   - JS/TS (`Vitest` or `Jest`): pass `{out}` to the JSON reporter (`--reporter=json --outputFile={out}` for Vitest, `--json --outputFile={out}` for Jest).
   - Missing tests: if no test script or suite exists, tell the user and configure the remaining checks without a test command.
3. Review zero-hit lint probes (`probes.<tool>`). Ask the user to confirm before adopting new lint configs, modifying hooks, or making risky repository edits.

## 3. Write setup files and local tooling

1. Write `.gauntlet.json` with proven `commands`, `linters`, and `coverageReport` (never pin a model in `.gauntlet.json`).
2. Write `.gauntlet/setup.md` with line 1 set to `<!-- scanned: <full HEAD SHA> -->` followed by concise repo conventions and verified commands.
3. Run `gauntlet-next exclude-local` so local `.gauntlet/` files stay untracked.
4. **Claude Code only:** run `gauntlet-next install-agents` (with `--model` or `--family` for the session) to install role subagents and hooks. On Gemini CLI, Antigravity, or Codex, skip `install-agents` and use agent-mode receipts via `gauntlet-next receipt record`.

## 4. Commit and verify

1. Commit `.gauntlet/setup.md` last (or in one commit with all setup files) so later changes are measured cleanly from the setup commit.
2. Run `gauntlet-next check-freshness --json` and confirm `state` is `fresh`.
3. On a story branch (not the default branch), run `gauntlet-next gate --fast` to verify the configured commands and checks pass.

## Rules

- Never guess unverified commands or edit `<git-common-dir>/gauntlet/last_scan` by hand; use `gauntlet-next record-scan`.
- Never run `gauntlet-next approve` yourself; only the user runs approval commands in their own terminal.
