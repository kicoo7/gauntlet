# Gauntlet

Gauntlet helps a coding agent deliver a story as a reviewed, tested pull request.

It has two parts:

- **Skills** that run inside your coding agent (Claude Code, Codex, Gemini CLI, Antigravity). They plan the story with you, write the code, review it and check it in a running app.
- **One command-line gate**, `gauntlet gate`, that uses no model. It checks what the agent produced: tests, lint, types, coverage of the changed lines, and a set of rules an agent cannot talk its way around.

This repository is under construction. Until the first release the command is installed as `gauntlet-next`.

## What works today

| Command | What it does |
|---|---|
| `gauntlet-next tree create [--ref <ref>] [--name <name>]` | Checks a commit out as a throwaway git worktree, links the checkout's dependency folders into it and prints its path. Without `--ref` it takes the commit where the branch left `origin/<defaultBranch>`. |
| `gauntlet-next tree remove <name>` | Deletes that tree and its git worktree record. Dependency links are unlinked first, so the folders they lead to are never touched. |
| `gauntlet-next gate` | Refuses to run on the default branch. The checks themselves are not built yet. |
| `gauntlet-next hook-api` | Prints the hook API version. |
| `gauntlet-next version` | Prints the version. |

The other commands (`sabotage`, `approve`, `attempt`, `clock`, `lock`, `rule`, `init-scan`, `check-freshness`, `checks`, `guard`, `stats`, `models`) are routed and answer "not built yet".

Every command ends with one line on stderr that starts with `next: ` and tells the agent what to do next. Exit codes: `0` success, `1` a check failed, `2` wrong usage or environment, `3` stop and ask the user.

## Configuration

Gauntlet reads `.gauntlet.json` from the root of the repository it runs in. Every key is optional, and a missing file means all defaults.

| Key | Default | Meaning |
|---|---|---|
| `defaultBranch` | the branch `origin/HEAD` points at, else `main` | The branch a story branch is compared with |
| `crapMax` | `6` | Highest CRAP score a changed function may have |
| `maxTasksPerPart` | `6` | Most tasks in one part of a plan |
| `maxDiffLines` | `400` | Most changed non-test lines in one part |
| `depDirs` | `["node_modules", ".venv"]` | Dependency folders linked into throwaway trees |

Keys Gauntlet does not know are kept. A value of the wrong type stops the command with a message that names the key. A key named `model` or `models` is refused: a repository never pins a model.

Local state (throwaway trees, statistics) lives in `<git-common-dir>/gauntlet/`, so every worktree of a clone shares it. The local files Gauntlet writes under `.gauntlet/` in a checkout are listed in `<git-common-dir>/info/exclude`, never in `.gitignore`.

## Development

Requires Python 3.12 or newer and [uv](https://docs.astral.sh/uv/).

```sh
uv sync
uv run pytest
uv run ruff check .
uv run ruff format --check .
uv run pyright
```
