# Gauntlet

Gauntlet helps a coding agent deliver a story as a reviewed, tested pull request.

It has two parts:

- **Skills** that run inside your coding agent (Claude Code, Codex, Gemini CLI, Antigravity). They plan the story with you, write the code, review it and check it in a running app.
- **One command-line gate**, `gauntlet gate`, that uses no model. It checks what the agent produced: tests, lint, types, coverage of the changed lines, and a set of rules an agent cannot talk its way around.

This repository is under construction. The `gauntlet-loop` package installs both `gauntlet` and `gauntlet-next` console scripts (same CLI). See [CHANGELOG.md](CHANGELOG.md) for what is implemented on `main` and what changed during runtime verification (and why).

## What works today

| Command | What it does |
|---|---|
| `gauntlet-next tree create [--ref <ref>] [--name <name>]` | Checks a commit out as a throwaway git worktree, links the checkout's dependency folders into it, copies the checkout's `linkPaths` into it and prints its path (plus an `export` line on stderr when a Python virtual environment is linked, to isolate `uv` and editable imports). Without `--ref` it takes the commit where the branch left `origin/<defaultBranch>`. The `gate-` and `baseline-` prefixes are reserved for the gate's own managed trees (swept automatically on startup when their owning process has died). |
| `gauntlet-next tree remove <name>` | Deletes that tree and its git worktree record. Dependency links are unlinked first, so the folders they lead to are never touched. |
| `gauntlet-next spike start\|status\|finish ...` | Runs a time- and turn-budgeted discovery spike in a throwaway worktree (`spike/<slug>`) on the riskiest part of your plan before finalizing it, inspects budget status, and tears it down while logging a `kind: "spike"` episode (`--summary`, `--summary-file`, or `--abort`). |
| `gauntlet-next gate [--base <ref>] [--only <check>] [--part <n>] [--fast] [--json] [--no-baseline-cache] [--hook]` | Runs the checks described under [The gate](#the-gate) on a story branch and prints one line per check. With `--hook`, runs a fast staged-file pre-commit check against `HEAD`. |
| `gauntlet-next sabotage [--json] [--force]` | Plants controlled violations in a throwaway worktree and verifies that each covered gate check catches its defect, caching the proof per `(version, configHash)`. |
| `gauntlet-next lock tests [--base <ref>]` | Records the scenario tests as they are now, before any product code is written. See [Locked scenario tests](#locked-scenario-tests). |
| `gauntlet-next approve <id>`, `approve plan`, `approve extend-caps [--part <n>]` | Records an approval of the user for the branch, with the commit HEAD is on. See [Approvals](#approvals). |
| `gauntlet-next attempt <step> [--part <n>]` | Records a return to the Coder from `gate`, `review`, `qa` or `ci`, and stops the story at its cap. See [Caps on the Coder](#caps-on-the-coder). |
| `gauntlet-next clock resume\|pause [--tokens <n>]\|status [--part <n>]` | Counts the Coder's working time and tokens, and stops the story at their caps. See [Caps on the Coder](#caps-on-the-coder). |
| `gauntlet-next episode add\|list ...`, `receipt record ...`, `receipt plan-status` | Records capped episodic memory and handoff receipts per story, stops repeated loops, and proves the plan loop before the user approves the plan. See [Episodes and receipts](#episodes-and-receipts). |
| `gauntlet-next memory compact\|recall\|check ...` | Compacts episodes into git-tracked `.gauntlet/memory/lessons.md` (6,000-char cap), recalls relevant lessons by keyword, or checks repo memory health. See [Episodes and receipts](#episodes-and-receipts). |
| `gauntlet-next retro [--part <n>] [--json]` | Audits Metrics 1–11 for a part, appends to `<git-common-dir>/gauntlet/retro.jsonl`, flags `[CHURN-ALERT]` anomalies and Metric 11 lint-rule candidates, and is required after code review before push. See [Episodes and receipts](#episodes-and-receipts). |
| `gauntlet-next exclude-local` | Adds Gauntlet's local `.gauntlet/` paths to the clone's `.git/info/exclude` so git keeps them untracked. |
| `gauntlet-next guard` | The hook Claude Code runs: reads one hook payload on stdin, records which role subagents ran and made each commit, and refuses tool calls that touch Gauntlet's own state. See [Role subagents and the guard](#role-subagents-and-the-guard). |
| `gauntlet-next rule verify <id>` | Checks a custom lint rule: its reason, its replacement and its test cases. See [Custom rules](#custom-rules). |
| `gauntlet-next rule retire <id>` | Deletes a custom lint rule and its test file. |
| `gauntlet-next models (--model <id> \| --family <name>) [--host <host>] [--json]` | Prints the model and the effort each role (`plan`, `plan_review`, `code`, `review`) runs on, for the model family of the session. See [Models for each role](#models-for-each-role). |
| `gauntlet-next models --check [--host <host>]` | Looks every role's model up in the model list a host prints, and exits with 1 when one is missing. |
| `gauntlet-next init-scan [--json] [--probe-timeout <seconds>]` | Lists the facts of the repository that setup starts from. It changes no file of the checkout. See [The repository scan](#the-repository-scan). |
| `gauntlet-next check-freshness [--json]` | Says whether the setup of the repository still describes its code, and lists the files that changed since setup. It writes no file. See [The freshness check](#the-freshness-check). |
| `gauntlet-next record-scan [--json]` | Atomically records `HEAD` and the current UTC timestamp in `<git-common-dir>/gauntlet/last_scan` after a clean setup refresh. See [The freshness check](#the-freshness-check). |
| `gauntlet-next install-agents (--model <id> \| --family <name>) [--host <host>] [--dry-run] [--force]` | Installs the four role subagents and the guard's hooks for Claude Code only in this checkout (`--host` defaults to `claude-code` and refuses non-Claude families/models; other hosts use `agent`-mode receipts via `gauntlet-next receipt record`). See [Role subagents and the guard](#role-subagents-and-the-guard). |
| `gauntlet-next prompt <role>` | Prints the raw packaged system prompt markdown for `planner`, `plan-reviewer`, `coder`, or `code-reviewer` to stdout with zero ANSI escapes (works inside or outside a git repository; also available as `gauntlet prompt <role>`). |
| `gauntlet-next hook-api` | Prints the hook API version. |
| `gauntlet-next version` | Prints the version. |

The other commands (`checks`, `stats`) are routed and answer "not built yet".

Every option is taken by its full name only: a shortened option, such as `--rol` for `--role`, exits with 2.

Every command ends with one line on stderr that starts with `next: ` and tells the agent what to do next. Exit codes: `0` success, `1` a check failed, `2` wrong usage or environment, `3` stop and ask the user, `129`/`130`/`143` interrupted by `SIGHUP`/`SIGINT`/`SIGTERM` (after cleaning up throwaway trees and child process groups).

**Prerequisites:** Python >= 3.12, [uv](https://docs.astral.sh/uv/), and `git`, with `gauntlet` and `gauntlet-next` on `PATH` (installed by `gauntlet-loop`, for example `uv tool install -e .` or `uv run gauntlet-next`). Five skills ship under `skills/`:

| Skill | Path | Role |
|---|---|---|
| `gauntlet-run` | `skills/gauntlet-run/SKILL.md` | Orchestrates a story end-to-end across planning, coding, gate, review, QA, retro, and PR |
| `gauntlet-plan` | `skills/gauntlet-plan/SKILL.md` | Plans a story, runs discovery spikes on the riskiest part when blocked, and reviews plans |
| `gauntlet-code` | `skills/gauntlet-code/SKILL.md` | Drives strict TDD: locked scenario tests first, then implementation until the gate passes |
| `gauntlet-retro` | `skills/gauntlet-retro/SKILL.md` | Runs post-review `gauntlet-next retro`, drafts anomaly issues, and proposes Metric 11 lint rules |
| `gauntlet-setup` | `skills/gauntlet-setup/SKILL.md` | Onboards a repository or refreshes stale setup using `init-scan`, `check-freshness`, and `record-scan` |

## Configuration

Gauntlet reads `.gauntlet.json` from the root of the repository it runs in. Every key is optional, and a missing file means all defaults.

| Key | Default | Meaning |
|---|---|---|
| `defaultBranch` | the branch `origin/HEAD` points at, else `main` | The branch a story branch is compared with |
| `crapMax` | `6` | Highest CRAP score a changed function may have |
| `maxTasksPerPart` | `6` | Most tasks in one part of a plan |
| `maxDiffLines` | `400` | Most changed non-test lines in one part |
| `depDirs` | `["node_modules", ".venv"]` | Dependency folders linked into throwaway trees |
| `linkPaths` | `[]` | Files and folders that git ignores and tools need, such as `next-env.d.ts`: copied from the checkout into throwaway trees |
| `commands` | `{}` | The shell command lines the gate runs: `lint`, `types`, `test`, `coverage`, `scenarioTest`, `audit`. See [Commands](#commands) |
| `sourceExts` | `[".ts", ".tsx", ".mts", ".cts", ".js", ".jsx", ".mjs", ".cjs", ".py"]` | File extensions of source files, for the `{files}` placeholder |
| `testGlobs` | `["**/*.spec.*", "**/*.test.*", "**/test_*.py", "**/*_test.py"]` | Path patterns of test files, for the `{tests}` placeholder |
| `linters` | `{}` | The lint tools whose rules must not get new hits: `eslint`, `oxlint`, `ruff`, `ast-grep`. See [The rules check](#the-rules-check) |
| `protectedLocalGlobs` | `[".env*"]` | Path patterns of the untracked local files that must stay as they were when the plan was approved. See [Anti-cheat checks](#anti-cheat-checks) |
| `riskGlobs` | `[]` | Path patterns of the files whose change needs the most review, such as `db/migrations/**`. See [Risk tiers](#risk-tiers) |
| `lowRiskGlobs` | `["**/*.md", "docs/**"]` | Path patterns of the files whose change needs hardly any review. See [Risk tiers](#risk-tiers) |
| `coverageReport` | none | Path of the coverage report that `commands.coverage` writes, from the root of the repository. See [The coverage check](#the-coverage-check) |
| `layers` | `[]` | Rules about which files must not import which. See [The deps check](#the-deps-check) |
| `envKeep` | `[]` | Names of environment variables that hold a credential and that the commands get all the same. See [The environment of the commands](#the-environment-of-the-commands) |
| `mutation` | `{"workers": 4, "timeoutSec": 1800}` | How many throwaway trees the mutation check runs side by side, and how many seconds it may take in all. See [The mutation check](#the-mutation-check) |
| `repeatCount` | `3` | How many times the unit-repeat check runs the tests, at least 2. See [The unit-repeat check](#the-unit-repeat-check) |
| `bench` | none | The benchmark command and the budget of each metric it prints. See [The bench check](#the-bench-check) |
| `agents` | `{"maxTurns": {"planner": 60, "plan-reviewer": 40, "coder": 150, "code-reviewer": 60}}` | The turn cap of each role subagent, written into its `maxTurns` by `install-agents` |
| `maxStepReturns` | `3` | Returns to the Coder from one step of a part at which the story stops. See [Caps on the Coder](#caps-on-the-coder) |
| `maxTotalReturns` | `6` | Returns to the Coder in one part at which the story stops |
| `coderTimeboxMin` | `60` | Working minutes of the Coder in one part beyond which the story stops |
| `coderTokenCap` | `1000000` | Tokens of the Coder in one part beyond which the story stops |
| `memory` | `{"maxRepeats": 2, "maxPlanRounds": 10, "digestChars": 3200, "handoffChars": 3200}` | Loop, plan-round, digest, and handoff-summary caps read from the base commit. See [Episodes and receipts](#episodes-and-receipts) |
| `retro` | `{"maxCheckSec": 300, "maxAttempts": 1, "maxPlanRounds": 10, "maxTokensPerLine": 5000, "maxRepeats": 2, "maxGuardDenials": 2, "sizeRatioMax": 1.5, "maxToolFailures": 5, "maxSubagentSec": 1800, "maxRoleRespawns": 3}` | Thresholds for `gauntlet-next retro` Metrics 1–10 (read from the base commit). See [Episodes and receipts](#episodes-and-receipts) |
| `setupMaxAgeDays` | `3` | Days since setup ran after which changed source files make setup stale. See [The freshness check](#the-freshness-check) |
| `protocol` | `{"receipts": "agent"}` | Role-receipt mode (`agent` or `hooks`) read from the base commit; an install record always activates `hooks`. See [The role checks](#the-role-checks) |
| `spikeMaxMinutes` | `10` | Time budget in minutes for one discovery spike worktree |
| `spikeMaxTurns` | `15` | Turn cap for one discovery spike subagent |
| `spikeMaxProbes` | `3` | Maximum probe iterations in one discovery spike |

Keys Gauntlet does not know are kept. A value of the wrong type stops the command with a message that names the key. A key named `model` or `models` is refused: a repository never pins a model.

Local state such as statistics, the cached [baseline](#the-baseline), the [locks of the scenario tests](#locked-scenario-tests) and the [returns and clock of the Coder](#caps-on-the-coder) lives in `<git-common-dir>/gauntlet/`, so every worktree of a clone shares it and nothing is written into the checkout. The local files Gauntlet reads under `.gauntlet/` in a checkout, such as `.gauntlet/approvals.json`, `.gauntlet/review.json` and `.gauntlet/pr.md`, are listed in `<git-common-dir>/info/exclude`, never in `.gitignore`, so `git status` does not show them (while `.gauntlet/plan.md` is committed with the story branch).

Throwaway trees live outside the repository, in `<cache>/gauntlet/trees/<repo-key>/<name>`. `<cache>` is `$XDG_CACHE_HOME` when it is set to an absolute path, else `~/.cache`, and `<repo-key>` is the first 12 characters of the SHA-256 of the clone's git directory path. They are not kept inside `.git`, because test runners such as Jest skip every file below a `.git` folder. A tool that looks in the folders above its working folder (for a configuration file, or for a `node_modules` that `depDirs` does not name) does not find the repository's own from inside a tree.

A tree holds the files of its commit, so a file that git ignores is missing there. Name the ones a tool needs in `linkPaths`, as paths from the root of the repository: a generated type file such as `next-env.d.ts`, or a folder of generated code. Each one that the checkout has is copied into every tree, a folder with everything in it. A path the commit tracks keeps the content of the commit, a path the checkout lacks is left out, and nothing is copied into a linked dependency folder. Like `depDirs`, a path must lie inside the checkout and outside `.git`.

## The gate

`gauntlet-next gate` checks the work on a story branch against its base commit: the commit where the branch left `origin/<defaultBranch>`, or where it left `<ref>` with `--base <ref>`. It refuses to run on the default branch. It first loads [the baseline](#the-baseline) of the base commit and names the [risk tier](#risk-tiers) of the change, then runs these checks in this order:

| Check | Passes when |
|---|---|
| `clean-tree` | No tracked file has uncommitted changes, no untracked file exists that git does not ignore, none of Gauntlet's local `.gauntlet/` paths are tracked by git, and no discovery spike is open for the current branch |
| `secrets` | No added line holds a credential |
| `no-skip-only` | No changed test file has a newly focused or skipped test |
| `no-suppressions` | No changed source file has more of a suppression marker than on the base commit |
| `checks-unchanged` | The branch changes no file that decides how the checks run |
| `protected-files` | The local secret files are as they were when the plan was approved |
| `test-count` | The checkout has at least as many tests that run as the base commit |
| `assertions-kept` | No test file has fewer assertions than on the base commit |
| `test-isolation` | No changed test file or helper adds a call that reads product source text or runs `git` |
| `plan` | The story plan is well formed |
| `plan-unchanged` | The scenarios and tasks of the plan are the ones the user approved |
| `plan-drift` | Every changed file is listed by a task of the plan, or is a new test file |
| `part-size` | The changed lines outside test, test-support and lock files are no more than `maxDiffLines` |
| `scenario-tests-locked` | Every scenario test is as it was written before the product code |
| `repo-memory` | `.gauntlet/memory/` holds only valid regular `lessons.md` (within char cap, append-only per tagged section) and `episodes.jsonl` (append-only base prefix, valid current-branch/plan rows); intentional edits need `memory-edit:<path>` |
| `role-receipts` | The planner, two distinct plan reviewers on the approved plan hash, and coder commit attributions are on record (non-blocking) |
| `branch-name` | The branch has a prefix the repository's branch names use, when most of them have one |
| `commit-format` | The commit subjects of the branch follow Conventional Commits, when the repository does |
| `pr-template` | The pull request body in `.gauntlet/pr.md` has every heading of the repository's pull request template |
| `lint` | `commands.lint` exits with 0 |
| `rules` | No changed file has more hits of a lint rule than its content on the base commit has |
| `types` | `commands.types` reports no type error that the base commit does not have |
| `deps` | No new import closes an import cycle or breaks a rule of `layers` |
| `deps-audit` | No dependency is new without an approval, and no package the branch added or changed has a high or critical security advisory |
| `test` | The tests pass, or every test file that failed passes when it runs alone |
| `coverage` | A test runs every changed line that can run |
| `crap` | No changed function has a CRAP score above `crapMax` |
| `scenarios` | Every scenario of the story plan has a test that fails on the base commit and passes now |
| `mutation` | Every small change to a changed line of product code makes a test fail |
| `unit-repeat` | The changed tests give the same outcome on every one of `repeatCount` runs |
| `bench` | Every metric the benchmark command prints is within its budget |

The first line on stdout is about the baseline: `baseline <sha>: measured in <seconds>s` or `baseline <sha>: cached`, with the first 12 characters of the base commit. The second line names the risk tier. Then each check prints one line: `PASS <name>: <detail>`, `FAIL <name>: <detail>` or `SKIP <name>: <reason>`. A failed command is followed by the last 40 lines of what it printed. A check without a configured command is skipped. Later checks still run after a failure, except `scenarios`, which is skipped when any check from `secrets` to `crap` failed, and the three [slow checks](#the-slow-checks) at the end, which are skipped when any check before them failed, with `--fast` and on a change of tier 0. A failure of `branch-name`, `commit-format`, `pr-template` or `role-receipts` skips no check (the four non-blocking checks). The 8 checks from `secrets` to `test-isolation` are described under [Anti-cheat checks](#anti-cheat-checks), the four from `plan` to `part-size` under [The plan checks](#the-plan-checks), `scenario-tests-locked` under [Locked scenario tests](#locked-scenario-tests), `role-receipts` under [The role checks](#the-role-checks), the three from `branch-name` to `pr-template` under [Git and pull request conventions](#git-and-pull-request-conventions) and the six from `types` to `crap` under [The quality checks](#the-quality-checks). When a check let an approved exception through, the lines end with a section `Approvals used:` that lists each approval id with the commit it was given at, see [Approvals](#approvals). The extensions of the [caps](#caps-on-the-coder) in force for the part are listed there too.

```
Approvals used:
  protected-path:package.json (given at 3f2a9c81d4e7)
  extend-caps:1 (given at 9b1e04c27a3d)
```

More lines can appear, all described under [Caps on the Coder](#caps-on-the-coder): `note: the Coder token cap is not enforced on this story: ...` after the line about the risk tier, once per branch, and at the end `STOP: ...` when a check failed and the Coder spent more than its caps, or `note: ..., but every check passed` when no check failed. After the tier (and optional token-cap note), a full gate run prints a `sabotage: ...` summary line naming proved, unproved, and not-covered checks; if any sabotage probe fails, the gate stops before running the branch's checks, prints `FAIL sabotage: planted violations were not caught: ...` (or with `--json`, a reduced object `{"ok": false, "sabotage": {"failed": [...]}}`), and exits `1`.

`--only <check>` runs one check. It loads the baseline and prints the line about it only for the checks that read it: `test-count`, `assertions-kept`, `deps`, and `types` when `commands.types` is configured. It never prints the line about the risk tier. `test`, `coverage` and `crap` each run the test command themselves when they run alone. A slow check run alone runs whatever the tier, unless `--fast` is given too. Two checks run only this way: [`review-quotes`](#the-review-quotes-check) and [`review-receipt`](#the-role-checks). `--part <n>` names the part of the plan to check, see [The plan checks](#the-plan-checks). `--fast` leaves out the slow checks: `mutation`, `unit-repeat` and `bench`. `--no-baseline-cache` measures the base commit again instead of reading its cached baseline. `--json` prints one JSON object instead of the lines:

```json
{"ok": false, "base": "<sha>", "baseline": {"sha": "<sha>", "cached": true}, "tier": {"level": 1, "files": []}, "checks": [{"name": "lint", "status": "fail", "detail": "...", "output": "..."}], "approvalsUsed": [{"id": "part-size", "commit": "<sha>"}], "envScrubbed": 3}
```

`status` is `pass`, `fail` or `skip`, and `output` is there only for a check that has output to show. `baseline` is there only when a baseline was loaded (with optional nested `baseline.unmeasured` listing any part that could not be measured), and `tier`, `sabotage`, and `caps` are top-level keys included on a run of all checks. `approvalsUsed` lists the approvals that let an exception through and the extensions of the caps in force, each with the commit it was given at (and optional nested `approvalsUsed[].correction` for an unlocked scenario test). `notes` holds the note that the token cap is not enforced and the note on a cap a passing run went beyond, and `stop` why a failing run stops, each only when there is one. `envScrubbed` is the number of environment variables the gate kept from the commands it ran, see [The environment of the commands](#the-environment-of-the-commands). Six checks add keys of their own to their entry: `test` adds `flaky`, `coverage` adds `uncovered` and `notInReport`, `crap` adds `functions` and `alreadyOver`, `mutation` adds `total`, `killed`, `timedOut`, `untested`, `unconfirmed` and `mutants`, `unit-repeat` adds `differ` and `files`, and `bench` adds `metrics`. Each is described with its check.

Exit codes: `0` no check failed, `1` at least one check failed, `2` wrong usage or environment, `3` at least one check failed and the Coder spent more than its [caps](#caps-on-the-coder): stop and ask the user.

### The baseline

A check that compares a branch with its base commit has to know what the base commit holds: its tests, its type errors, its imports. Finding that out takes a checkout of the base commit and a run of the type checker there, and the answer is the same for every gate run until the base commit changes. So the gate measures the base commit once and keeps the result. That result is the baseline.

```
baseline 3f2a9c81d4e7: measured in 12.4s
baseline 3f2a9c81d4e7: cached
```

The `test-count` and `assertions-kept` checks read its `tests` part, the `types` check its `types` part and the `deps` check its `imports` part.

A baseline has three parts:

| Part | Holds | Measured |
|---|---|---|
| `tests` | For every file of the base commit that matches `testGlobs`: the full name of each test, the names of the skipped ones, the number of tests and the number of assertions. Then the totals over all files | From the content the files have in git, read with the [syntax engine](#syntax-engine) |
| `types` | One fingerprint for each error `commands.types` reports, and their number | By running `commands.types` in a throwaway tree of the base commit |
| `imports` | The imports that lead from one source file to another, as sorted pairs of importing and imported file. Source files are the files with an extension in `sourceExts` | In the same tree, with the syntax engine |

A test file that does not parse, or whose extension has no grammar, is not dropped: it is listed with that error instead of its tests. A source file that does not parse is listed apart from the imports.

The fingerprint of a type error is `<file>: <code>`, such as `src/cart.ts: TS2322`. It leaves out the line and the message, so an error that moves inside its file or gets reworded by a new version of the type checker keeps its fingerprint. The gate reads the errors that `tsc` (plain and `--pretty`), `mypy` and `pyright` print. An error printed without a code gets the code `error`. That includes an error pyright spreads over several lines, because its rule stands on the last of them.

One throwaway tree serves `types` and `imports`. It is removed afterwards, also when measuring breaks off.

A part that cannot be measured never fails the gate. The baseline records the reason for that part and measures the others. This happens when:

- `commands.types` is not configured;
- `commands.types` names `{files}` or `{tests}`: those are the changed files, and a base commit has none;
- `commands.types` prints no error the gate can read and exits with a code other than 0, for example because the type checker is not installed. The baseline keeps the last 20 lines it printed;
- the throwaway tree cannot be created;
- a file the imports depend on cannot be read at the base commit, such as a `tsconfig.json` that is not JSON.

The baseline is cached outside the checkout in `<git-common-dir>/gauntlet/cache/baseline-<base-sha>-<config-hash>.json`, alongside a `.sha256` digest seal for accident detection, so linters and formatters never see it and linked worktrees share it. A gate run reuses it when all of these still hold, and creates no tree then:

- the base commit is the same;
- the settings the measurement reads are the same: `commands`, `sourceExts`, `testGlobs`, `depDirs`, `linkPaths` and `envKeep`;
- the version of Gauntlet is the same;
- the dependency state (`depDigest`, hashed from lock files and `depDirs` markers) is the same, so installing or changing dependencies automatically invalidates the cache.

Otherwise the gate measures again and replaces the file. It does the same with a cache file that is damaged or was written only in part. A new cache file is written under another name first and then moved into place, so a run that is stopped halfway never leaves half a baseline under that name. The folder keeps `5 + max(worktrees - 1, 0)` baselines used last (5 plus one extra per linked worktree) and deletes older ones.

The cache does not notice an external tool upgrade or environment change outside the base commit, those settings, and `depDigest`. After such a change, run `gauntlet-next gate --no-baseline-cache` once.

### Anti-cheat checks

Eight checks catch what makes the other checks pass without the work being done. Each compares the base commit with the checkout, uncommitted and untracked work included, and looks only at what the branch changed. A renamed file is compared with itself under its old name.

| Check | Fails when | Approval id |
|---|---|---|
| `secrets` | An added line holds a credential: a known format (AWS, Google, GitHub, GitLab `gitlab-token`, npm, Slack, Stripe, OpenAI, SendGrid `sendgrid-key`, Hugging Face `huggingface-token`, a JWT, `bearer-token`), a private key header with body, or a heuristic `url-credentials` password or `assigned-secret` assigned to a name matching `pass`/`password`/`passwd`/`pwd`, `secret`/`secret_key`, `access_key`/`access_key_id`, `private_key`, `api_key`, `token`, or `credential`/`credentials` | `secret:<file>:<kind>` for `assigned-secret` and `url-credentials` (none for hard token formats) |
| `no-skip-only` | A changed test file has a focused or skipped test that its content on the base commit did not have under the same full name | none |
| `no-suppressions` | A changed source file has more of one of these markers than its content on the base commit: `eslint-disable` in every form, `/* eslint rule: off */` comments, `oxlint-disable`, `ast-grep-ignore`, `biome-ignore`, `@ts-ignore`, `@ts-expect-error`, `@ts-nocheck`, `# noqa`, `# ruff: noqa`, `# flake8: noqa`, `# type: ignore`, `# pyright: ignore`, `# mypy:`, `# pylint: disable`, `# pylint: skip-file`, `istanbul ignore`, `c8 ignore`, `v8 ignore`, `# pragma: no cover`, `# pragma: no branch`, a read of the `CI` or `GITHUB_ACTIONS` environment variable, an import of `is-ci` or `ci-info` | none |
| `checks-unchanged` | The branch adds, changes, deletes or renames a file that decides how the checks run | `protected-path:<path>` |
| `protected-files` | An untracked local file that matches `protectedLocalGlobs` has another SHA-256 than the one recorded when the plan was approved, is gone, or is new | none |
| `test-count` | The checkout has fewer tests that run than the base commit. It then names every test that is gone or skipped now | `test-removed:<file>::<full name>`, or `test-file-removed:<file>` for a test file that is gone |
| `assertions-kept` | A test file of the base commit has fewer assertions now, or had assertions and is gone | `assertions:<file>`, or `test-file-removed:<file>` for a test file that is gone |
| `test-isolation` | A changed test file or test helper adds a call that reads product source text or runs `git` (which makes mutants look killed without running code) | `test-reads-source:<file>`, `test-runs-git:<file>` |

What the checks read:

- `secrets` reads the added lines of every changed text file, and no binary file and no lock file of a package manager. A value that says it is no secret passes: a placeholder such as `<your-token>`, `xxxx`, `changeme` or `example`, and a reference to an environment variable such as `${API_TOKEN}`, `process.env.API_TOKEN` or `os.environ["API_TOKEN"]`. In a source file only a quoted value counts as assigned, in any other file, such as a YAML or an env file, an unquoted one counts too. The failure names file, line and kind and shows the line with every secret replaced by `[redacted]`.
- `checks-unchanged` protects `.gauntlet.json`, `.gauntlet/setup.md`, `sgconfig.yml` and the rule folders it names, the configuration files of lint, format, type, test and coverage tools (such as `eslint.config.*`, `tsconfig*.json`, `ruff.toml`, `jest.config.*`, `vitest.config.*`, `pytest.ini`, `**/conftest.py` at any depth), CI and build files (such as `.github/workflows/`, `.github/actions/`, `Makefile`) and git hooks (`.husky/`, `lefthook.*`, `.pre-commit-config.yaml`). Of a `package.json` only `scripts` and the settings of check tools count (`jest`, `eslintConfig`, `prettier` and the like), and of a `pyproject.toml` only the tables of check tools (`[tool.pytest]`, `[tool.ruff]`, `[tool.mypy]`, `[tool.pyright]`, `[tool.coverage]` and the like), so a dependency bump passes. A new snapshot and a new entry in a `.snap` file pass. A changed or removed entry fails. A story that is meant to change such a file, for example one that adds a [custom rule](#custom-rules), passes once the user approved each path.
- `protected-files` is skipped until a plan approval is recorded. It reads only the SHA-256 of a file and never shows its content.
- `test-count` and `assertions-kept` compare with the `tests` part of [the baseline](#the-baseline). A test that is skipped now counts as removed, and one that was skipped on the base commit never counted. Assertions are counted per file, in skipped tests too.
- A changed test file that does not parse fails `no-skip-only`, `test-count` and `assertions-kept`, each naming the file.

A failure that the user may approve ends with its approval id in square brackets:

```
FAIL checks-unchanged: files that decide how the checks run changed: package.json: check settings, scripts changed [protected-path:package.json]
```

The user approves such an id with `gauntlet-next approve <id>`, see [Approvals](#approvals). An approved id lets its finding through, the check passes when no other finding is left, and the gate lists the id under `Approvals used:`.

### Approvals

Some findings are exceptions the user may allow: a protected file the story must change, a new dependency, a mutant no test can tell from the code. A failure the user may approve ends with its approval id in square brackets, and only the user decides. The agent stops, shows the finding and asks the user to type the command in their own terminal:

```sh
gauntlet-next approve protected-path:package.json
gauntlet-next approve "mutant:src/discount.ts:24:total >= 100#1:>=->>"
gauntlet-next approve unlock-test S1
gauntlet-next approve plan
gauntlet-next approve no-spike:<slug>
gauntlet-next approve extend-caps [--part <n>]
```

`approve <id>` takes an id of the form a check prints, quoted as one word when it holds spaces, and refuses any other text with exit code 2. It checks the form only, not that a check printed that id: what keeps an approval in view is that the gate lists every approval it used under `Approvals used:`. `approve plan` records the plan the user confirmed, see below, `approve no-spike:<slug>` lets the plan loop pass without the spike a boundary row names, and `approve extend-caps` extends the [caps](#caps-on-the-coder) of a part. Approvals belong to the branch HEAD is on and are refused on the default branch and on a detached HEAD. Valid approval prefixes are `protected-path:`, `test-file-removed:`, `test-removed:`, `assertions:`, `new-dep:`, `advisory:`, `plan-drift:`, `mutant:`, `secret:`, `test-reads-source:`, `test-runs-git:`, `unlock-test:`, `no-spike:`, `memory-edit:`, and `unattributed-commit:`, plus flag-only `part-size` and `branch-name`.

The approvals are kept in `.gauntlet/approvals.json`, a local file that is never committed, with one record for each branch:

```json
{"feat/cart": {"planHash": "<sha256>", "localFiles": {".env": "<sha256>"}, "commit": "<sha>",
               "items": [{"id": "protected-path:package.json", "commit": "<sha>"},
                         {"id": "extend-caps:1", "commit": "<sha>"}]}}
```

Every approval records the commit HEAD was on when it was given: `commit` for the plan, and one for each item. Approving an id again moves it to the new commit. `approve plan` writes `planHash`, the hash of the plan the [`plan-unchanged`](#the-plan-checks) check compares, `localFiles`, the SHA-256 of each untracked file that matches `protectedLocalGlobs` for the `protected-files` check, and `commit`. It refuses a plan that is missing, that the `plan` check would fail, or whose [plan loop](#episodes-and-receipts) is not proven, prints the Plan Loop Proof Summary when it records one, and keeps the items of the branch. Each `extend-caps` is an item of its own, `extend-caps:<part>`.

The agent can write this file as well as the user. Nothing in it is a secret or a signature the agent could not recompute, so what makes an approval visible is the output: the gate names every approval it used with the commit it was given at, and the failure names the exact id. Where Claude Code runs [the guard](#role-subagents-and-the-guard) as a hook, it refuses an agent's edit of the file and an agent's `gauntlet-next approve`; elsewhere nothing keeps the agent from writing the file. A file that cannot be read as such a record stops the command with exit code 2 and tells the agent to stop and ask the user, because only the user corrects it. Approvals written by an earlier development version as plain ids, without their commits, are refused the same way: the user approves each again.

### Caps on the Coder

An agent that cannot make a check pass can keep trying for ever. Two commands count what the Coder, the subagent that writes the code, spends on one part of the story, and stop the story when it spends more than its caps, so the user decides what happens next: go on, ship what there is, or restart the part with a fresh Coder.

```sh
gauntlet-next attempt gate          # the gate failed: the Coder gets the work back
gauntlet-next clock resume          # a turn of the Coder starts
gauntlet-next clock pause --tokens 41250   # it ended, and used 41250 tokens
gauntlet-next clock status
```

| Cap | Default | The story stops when |
|---|---|---|
| `maxStepReturns` | `3` | One step returned the work to the Coder this many times |
| `maxTotalReturns` | `6` | All steps together returned the work this many times |
| `coderTimeboxMin` | `60` | The Coder worked more minutes than this |
| `coderTokenCap` | `1000000` | The Coder used more tokens than this |

- **Returns.** The agent runs `attempt <step>` each time it hands work back to the Coder because `gate`, `review`, `qa` or `ci` found something. Each call adds one return and prints the counts; the call that reaches a cap exits with code 3. Neither a passing gate nor a new commit resets the counts, nor does renaming the branch (see Parts).
- **Working time.** Only the Coder's turns count, not planning, review, CI or the user's replies: the agent runs `clock resume` when a turn of the Coder starts and `clock pause` when it ends. `resume` on a running clock keeps its start, and `pause` on a paused clock only adds the tokens it is given. `clock` exits with code 3 when the working time or the tokens are beyond their caps, both for `pause` and for `resume`, and a `resume` beyond them leaves the clock paused. The clock counts wall time from `resume` to `pause`: a clock left running, because the agent crashed or never paused it, counts the whole gap, and `approve extend-caps` is the way on when that took the story over its cap.
- **Tokens.** `clock pause --tokens <n>` adds the tokens of the turn that ended, when the host reports them. The token cap holds only once a count was passed: until then `clock` says that the token cap is not enforced, and the gate says so once per branch, on the line `note: the Coder token cap is not enforced on this story: ...`.
- **The gate.** When a check failed and the Coder's time or tokens of the part the gate checks are beyond their caps, the gate ends with a line `STOP: ...` that names the cap and exits with code 3. When every check passed, it goes on with exit code 0 and only notes the cap, `note: ..., but every check passed`: the caps are there to stop an agent that keeps going around, and a passing gate ends that loop. The returns stop the story at `attempt`, so the gate does not count them.
- **Parts.** The counts are kept for each branch and part: `--part <n>` names the part, and without it the command counts for the first part of the plan, as the gate checks it. A plan without parts is part 1, and a story without a plan has only part 1: any other `--part` is refused with exit code 2. When the plan names another branch whose plan approval or lock record holds a commit HEAD continues, HEAD's branch comes from it. If that branch still exists, HEAD's branch is a copy, and `attempt`, `clock` and `approve extend-caps` refuse it with exit code 2, as the gate's plan checks do. If it no longer exists and HEAD's branch has no counts or lock record of its own, HEAD's branch is that branch renamed, and the counts stay with it. A branch with counts or a lock record of its own keeps them whatever the plan names, and a missing branch alone proves nothing, so editing the branch line of the plan does not move the counts. Without a plan, or before the plan is approved and a scenario test locked, a renamed branch starts its counts again. The same gap holds for the plan checks: with no plan approval, and only `--only` runs since the rename, a renamed branch skips the plan and scenario checks.
- **Settings.** The four caps are read from `.gauntlet.json` as it is where HEAD left the default branch, so an edit of the file on the branch or in the working tree does not change them. The default branch here is the one `origin/HEAD` names, else `main`, never `defaultBranch` of the working tree. Without `origin/HEAD` the caps come from `main`, or from the built-in caps, even in a repository whose default branch has another name. Without `origin/<default>` the local `<default>` branch stands in, and without either the built-in caps hold. `attempt`, `clock`, `approve extend-caps` and a full gate run print where the caps came from, such as `caps from .gauntlet.json at 3f2a9c81d4e7 (origin/main)`, and the gate's JSON holds the same line as `caps`, so a ref someone moved shows. The line adds `the branch origin/HEAD names instead of main or master` when that is so.
- **Extending.** Only the user extends the caps, with `gauntlet-next approve extend-caps [--part <n>]`. Each extension adds one more of every cap to that part: after one, 6 returns per step, 12 in all, 120 minutes and 2000000 tokens with the defaults. The commands print the extended cap with how often it was extended, such as `6 (maxStepReturns, extended once)`, and list every extension under `Approvals used:` with the commit it was given at. After an extension the agent goes on where it stopped and does not record the stopped return again.

The counts and caps are a visible limit, not a lock. They live in `caps.json` in `<git-common-dir>/gauntlet/`, shared by every worktree of the clone. A file that cannot be read stops the command with exit code 2 and the advice to ask the user, because deleting it resets the counts of every branch. Deleting the file resets them without a trace, and the gate cannot see that: the defence against an agent deleting local state is [the guard](#role-subagents-and-the-guard), which refuses tool calls that name `<git-common-dir>/gauntlet/` where Claude Code runs it as a hook. Other ways to reset local state, such as branch tricks, are not caught: the commands report what they can see.

### Episodes and receipts

`gauntlet-next episode add|list` and `gauntlet-next receipt record` append structured attempts, `kind: "spike"` discovery episodes, and handoff receipts to `<git-common-dir>/gauntlet/episodes.jsonl`, keyed by the story branch and part (following honest renames like `caps`). Repeated identical failed attempts past `memory.maxRepeats` exit 3 without appending; a Plan Reviewer `changes` verdict that leaves `memory.maxPlanRounds` (`10`) or more rounds appends and exits 3, where all reviews of one plan hash are one round. Passing full `gauntlet-next gate` runs also record their commit, part, and timestamp in `<git-common-dir>/gauntlet/gate-runs.json`.

**The plan loop.** Every round, two fresh Plan Reviewers read the plan. Each passes the hash it read as `--plan-hash <sha256>` to `receipt record`; without the option the receipt takes the plan's current hash, and a hash that is no longer the plan's is refused, so no review counts for a text its reviewer did not see. `gauntlet-next receipt plan-status` writes nothing, prints `PASS plan-loop` or `FAIL plan-loop: <problems>` with the Plan Loop Proof Summary, and exits 0 only when:

- the plan has both [loop sections](#the-plan-checks) and they are well formed;
- a planner `done` receipt names the current hash, within 1 to `memory.maxPlanRounds` rounds;
- two distinct reviewers approved the current hash, and nobody recorded `changes` on it. Such a receipt is never outvoted or withdrawn: only an edit of the plan, and a new round, clears it;
- every earlier round with a `changes` receipt has a ledger row;
- no spike is still running, and every spike a boundary row names is verified or let off by the user with `gauntlet-next approve no-spike:<slug>`.

**Tech discovery spikes.** Before finalizing a plan, the planner runs a time- and turn-budgeted discovery spike in a throwaway worktree on the riskiest part of your plan. Because the Planner stays read-only, when it hits an unverified runtime, tool, or OS assumption it stops with `--verdict blocked`, and the orchestrator runs `gauntlet-next spike start` / `gauntlet-next spike finish` with a fresh Spike subagent capped by `spikeMaxMinutes` (`10`), `spikeMaxTurns` (`15`), and `spikeMaxProbes` (`3`). Finishing tears down the worktree and logs a `<= 500`-token summary as a `kind: "spike"` episode.

**Git-tracked repo memory.** `gauntlet-next memory compact`, `recall`, and `check` maintain curated project lessons in `.gauntlet/memory/lessons.md` (6,000-char cap) so future stories recall past fixes without bloating prompts. `gauntlet-next memory recall --role <role> --context` prints the text a role starts with, whole lines up to 8,000 characters: its lessons, churn alerts and matching episodes, and the story's own episodes (lessons only for the Code Reviewer). [The guard](#role-subagents-and-the-guard) injects the same text at `SubagentStart`.

**Retrospective (`gauntlet-next retro`).** Audits Metrics 1–11 for the part, appends each run to `<git-common-dir>/gauntlet/retro.jsonl`, flags `[CHURN-ALERT]` anomalies and Metric 11 lint-rule candidates, and is required after code review before push (`gauntlet-next retro --part <n>`).

### Risk tiers

The risk tier says how much review by people a change needs. The gate works it out from the changed files, where changed means added, modified, deleted or renamed since the base commit, uncommitted and untracked work included:

| Tier | When | Review |
|---|---|---|
| 2 | A changed file matches one of `riskGlobs`, or is a file that decides how the checks run, as the `checks-unchanged` check reads them | Two reviewers, and the user confirms before the push |
| 0 | Files changed, and every one of them matches one of `lowRiskGlobs` | No review needed beyond a glance |
| 1 | Every other change | One owner reviews scenarios and proof |

Tier 2 wins: a change to a document and to a migration is tier 2. An approved change to a check file stays tier 2. The line names the first 3 risky files:

```
tier 2: risky files changed (db/migrations/004_init.sql, package.json, src/auth/token.ts, and 2 more): two reviewers, and the user confirms before the push
tier 1: one owner reviews scenarios and proof
tier 0: docs only, no review needed beyond a glance
```

In `--json`, `tier.files` lists every risky file, and is empty below tier 2. The tier is information for the people who review and never fails the gate.

### The plan checks

A story is planned in `.gauntlet/plan.md`, which stays untracked during planning and is committed to the story branch once approved. Next to its problem, scenarios and tasks, the plan holds two loop sections, the record of how it was checked: `External Boundaries & Spike Check` is the one line `None — internal repo only` or names the spike that proved each boundary, and `Plan Review Ledger` answers every reviewer finding. The whole-file Hash v3 the user approves covers the entire plan (title, branch header, Problem, Scenarios, Tasks, loop sections and any extra headings). Earlier versions hashed only parts of the plan, so a plan approved before this version must be approved again, with a proven [plan loop](#episodes-and-receipts). The plan checks hold the branch to that plan:

````markdown
# Plan: Discount codes

- **Branch:** `feat/cart` · **Base:** `origin/main`

## 1. Problem & Goal
A cart has no discount. Add a discount code. The sum of the prices stays as it is.

## External Boundaries & Spike Check
None — internal repo only

## 2. Gherkin Scenarios
```gherkin
Scenario: S1 — a discount code lowers the total
```

## 3. Tasks

### Part 1 of 1 · Discount codes on the cart · [S1]

<details>
<summary><strong>TASK-01</strong> · [S1] · Commit failing scenario tests</summary>

- **Read:** `src/cart.ts`
- **Change:** `tests/discount.test.ts`

</details>

<details>
<summary><strong>TASK-02</strong> · [S1] · Apply the discount</summary>

- **Read:** `src/cart.ts`
- **Change:** `src/discount.ts` (new), `src/cart.ts`

</details>

## Plan Review Ledger
| ID | Reviewer | Issue | Status | Resolution |
|---|---|---|---|---|
| R1-1 | reviewer-2 | S1 names no code that is refused | ADDRESSED | S1 states the refused code |
````

What the gate reads of it:

- The branch is the first `**Branch:**` followed by a name in backticks. A plan that names another branch than the one HEAD is on counts as absent when that branch has no approval or lock record; when a lock record (or an approval carrying a `commit` SHA) exists for a branch that HEAD continues, `plan-unchanged` and `scenario-tests-locked` fail even if the plan is deleted or re-headed and edited (`approve plan` writes `commit`, the commit HEAD was on; a plan approved on the base commit, where a branch starts, names no commit of its story, so for it the lock record or the branch's own ref stands in, as for an approval without `commit`). A plan that names no branch counts for every branch.
- The three sections every plan needs start at second-level headings whose text, after a number, starts with `Problem`, with `Scenarios` or `Gherkin`, and with `Tasks`.
- The two loop sections start with `External Boundaries` and `Plan Review Ledger`. The `plan` check refuses a malformed one but lets a plan without them pass; `approve plan` needs both. Boundaries stand in a table `| Trigger | Boundary | Spike |`, the last cell the slug of a spike. The triggers are 1 host or agent hook or JSON schema, 2 third-party CLI flags, stdout or exit codes, 3 OS or git plumbing, 4 external API or packaging build, and 5 performance or concurrency claim. The ledger is a table with one row per finding: an ID `R<round>-<n>`, `reviewer-1` or `reviewer-2`, the issue, `ADDRESSED` or `CLOSED`, and the resolution. An `OPEN` row, or any other line in either section, is refused.
- A part starts at a heading of the third level or deeper that reads `Part <n>`, and the square brackets at its end hold the ids of its scenarios. A plan without such a heading is one part.
- A task is a `<summary>` with `<strong>TASK-<n></strong>`, the ids of the scenarios it serves in square brackets, and a title. Up to its `</details>`, a line with `**Change:**` or `**Modify / Create Files:**` lists the files it changes and a line with `**Read:**` or `**Read Directories / Reference Files:**` the files it reads, each path in backticks. A path that ends with `/` stands for every file below that folder, and one with `*` is a pattern like those of `testGlobs`.
- Tasks and parts are read in the Tasks section only, and outside fenced code blocks.

`--part <n>` names the part the run checks. Without it the gate takes the only part, or the first one of several and says so: `(part 1 of 2, pass --part <n> for another)`. A part the plan does not have stops the gate with exit code 2.

| Check | Fails when | Approval id |
|---|---|---|
| `plan` | `.gauntlet/plan.md` is a symlink or git-ignored while untracked. A section is missing. A scenario has no id, or two share one. A task stands above the first part header, names no scenario id, names a scenario id the plan does not have, or names no file to change. Two tasks share an id or two parts a number. A part has no task or more tasks than `maxTasksPerPart`. The first task of a part changes a file that is no test file. A scenario is served by no task. A loop section is malformed | none |
| `plan-unchanged` | The plan is not approved yet, or its whole-file Hash v3 differs from the plan the user approved | none |
| `plan-drift` | The branch changes a file that is no test file and that no task of the part lists, or a test file of the base commit that no task of the part lists | `plan-drift:<path>` |
| `part-size` | The lines added and removed in the changed files that are no test, test-support or lock files are more than `maxDiffLines` | `part-size` |

What the checks read:

- `plan` checks every part, whatever part the run names. The first task of a part writes the scenario tests, so every file it lists must match `testGlobs`. A plan whose tasks change nothing but files that match `lowRiskGlobs` has no test to write and is let off that rule.
- `plan-unchanged` compares the whole-file Hash v3 of `.gauntlet/plan.md` with `planHash` in the approvals file. The hash covers every non-empty line in `.gauntlet/plan.md` (with UTF-8 BOM stripped and each run of whitespace normalized to one space, blank lines left out) plus the parsed branch, scenarios, parts, tasks, sections and loop sections. So only blank lines and intra-line spacing may change without re-approval; any semantic edit to the title, branch, Problem prose, extra headings, scenarios, tasks or loop sections fails `plan-unchanged`. The check fails with `plan not approved yet` until the record of the branch holds a `planHash`, which `gauntlet-next approve plan` writes.
- `plan-drift` looks at the tasks of one part, and at every task of a plan with one part. A test file that is new on the branch is always allowed, so tests can be added freely. A deleted file and the old name of a renamed file count as changed. It is skipped on a branch that changes no file.
- `part-size` counts the whole change of the branch against its base commit, uncommitted and untracked work included. A renamed file counts with the lines that differ, a deleted file with every line it had, a binary file with none.

```
PASS plan: 2 scenarios, 5 tasks in 2 parts (part 1 of 2, pass --part <n> for another)
FAIL plan-unchanged: plan not approved yet
FAIL plan-drift: files changed that no task of part 1 lists (part 1 of 2, pass --part <n> for another): src/tax.ts [plan-drift:src/tax.ts]
FAIL part-size: the part is too large: 512 changed lines in 9 non-test files, 400 allowed (maxDiffLines): split the part [part-size]
```

An approval id among the `items` of the branch lets its finding through, as described under [Anti-cheat checks](#anti-cheat-checks).

### Locked scenario tests

A scenario test is a test whose name carries a scenario id of the plan as a whole word, such as `S1 — applies discount`, or `test_s1_applies_discount` in Python. It is written before the product code and locked at a **commit SHA** (a dynamic lock): the code is made to fit the locked test, never the test to fit the code.

A lock point comes from one of two places:

1. **A lock record.** `gauntlet-next lock tests` records every scenario test in the changed test files — scenario, file, full name, the current `HEAD` commit SHA and the plan hash — in `<git-common-dir>/gauntlet/locks.json`, outside every checkout. It exits with 1 when any non-test/non-support file differs from the base commit, when any commit from the base to `HEAD` touched product code, or when uncommitted files exist. Running it again only adds scenarios that have no active record; changing a recorded test requires `unlock-test:<scenario>`.
2. **The first commit.** A scenario test without a record is locked at the first commit of the branch that adds it, which must change test and test-support files only. The first time `gauntlet-next gate` sees such a test-only commit, it also records that commit SHA in `locks.json`.

```
locked 2 scenario tests of the branch 'feat/cart':
  S1 tests/discount.test.ts "S1 — applies discount"
  S2 tests/discount.test.ts "S2 — refuses an unknown code"
```

**How the proof works.** Rather than comparing AST hashes of setup, hooks or imports, the `scenarios` check runs the locked scenario tests from the lock commit itself. For each lock commit, it restores every test file and test-support file (files matching `testGlobs`, `conftest.py`, `__tests__`/`__mocks__`/`__fixtures__` at any depth, and top-level or workspace `test`/`tests`/`spec`/`specs`/`e2e`/`cypress`/`fixtures` directories — excluding any support file imported by a changed non-test file other than `*.stories.*`/`*.story.*`, which counts as product code; files matching `testGlobs` are never promoted) to their exact state at the lock commit and removes any test or support files added later:

- in a throwaway tree of the base commit, each locked scenario test must fail (or pass when tagged `@passes-on-base`);
- in a throwaway tree of `HEAD` (today's product code and protected configuration, with test and support files rewound to the lock commit), each locked scenario test must pass. If a test fails to load there because it needs gitignored generated files, add those paths to `linkPaths` in `.gauntlet.json`.

Later edits to test files — new unit tests, new `describe` blocks with hooks, new helpers, import changes, or running Prettier/Black — are free, because they cannot weaken the locked proof.

The `scenario-tests-locked` check fails when:

- the first commit that holds a scenario test also changes a product file (commit the tests alone, or run `gauntlet-next lock tests` before any product edit);
- a recorded lock commit is no longer in the history of `HEAD`, is an ancestor of the base commit, or has a product-changing commit between the base and the lock commit.

```
FAIL scenario-tests-locked: scenario test S1 "S1 — applies discount" in tests/discount.test.ts was locked at 3f2a9c81d4e7, which is not in the history of HEAD [unlock-test:S1]
FAIL scenario-tests-locked: scenario test S1 "S1 — applies discount" in tests/discount.test.ts was first committed together with product code (src/discount.ts in 3f2a9c81d4e7): commit the tests alone, or run gauntlet-next lock tests before any product edit
```

A locked test that is wrong, for example one that imports a module the plan never creates, is corrected with the approval of the user. The `scenarios` check names the id `unlock-test:<scenario>` beside a locked scenario it cannot prove, and `scenario-tests-locked` beside a lock point it cannot use. The approval allows one correction:

1. `gauntlet-next approve unlock-test:S1`, or `approve unlock-test S1`, records the commit HEAD is on. Call it A.
2. The scenario is locked again at the first commit after A that changes one of the scenario's test files: the correction. A commit that only changes another test or a test helper is not it. It must change no product file, as for a first lock, or `scenario-tests-locked` fails and names it. Until there is such a commit the scenario is locked at A itself, so a correction committed before the approval counts as well.
3. The first gate run that sees the correction records it on the approval itself in `.gauntlet/approvals.json`, with the SHA-256 of every test and test-support file that differs between A and the correction: `{"id": "unlock-test:S1", "commit": "<A>", "correction": "<sha>", "tests": "<sha256>"}`. The gate lists the correction next to the approval under `Approvals used:`, so a record stripped of it shows. Undoing that record means editing the user's approval, as forging one would. From then on the correction holds like any lock: the proof runs the test as that commit holds it, and an edit after it is not part of the proof, so a second correction needs a second approval, given after the first correction.
4. A history rewritten without the recorded correction fails with `[unlock-test:<scenario>]` until the user approves again, unless the first commit after A that changes the scenario's test files leaves every test and test-support file as the recorded correction did, as a reworded correction or one moved past product commits does. A correction amended to change something else fails, and so does the same correction on top of a changed test helper.
5. After a rebase onto a newer base, an `unlock-test` approval survives when a commit in `HEAD`'s history matches A's `git patch-id` (or, for an empty approval commit, the same recorded correction after it) with the same test and test-support delta since the base. Otherwise an approval commit outside the base..HEAD history does not count, and `scenario-tests-locked` says so.

The line of `scenario-tests-locked` names the new lock point, and the gate lists the approval with A:

```
PASS scenario-tests-locked: 1 scenario test as locked, 1 approved; S1 locked again at 7c41d09e2b5a by unlock-test:S1
Approvals used:
  unlock-test:S1 (given at 3f2a9c81d4e7)
```

A first commit that mixes tests with product code cannot be approved: split it.

What the check leaves alone:

- a test of the base commit, in its file or moved to another, also when its name carries a scenario id;
- a scenario test that is not committed and not recorded yet;
- a scenario without any test, which the `scenarios` check reports;
- a test without a scenario id in its name. A test that is added later and carries one is a scenario test and needs a first commit of test/support files only.

The check is skipped when no scenario test is committed or recorded yet.

### Git and pull request conventions

Three checks hold the branch to the conventions of the repository. Each reads the convention from the repository and enforces it only where the repository shows it clearly, because a check that fails on a convention the team does not follow costs the agent an attempt for nothing. A check that finds no clear convention is skipped and says why. None of them skips a later check when it fails.

| Check | The convention, when | Fails when | Approval id |
|---|---|---|---|
| `branch-name` | At least 10 other branch names are known, from `origin` and from the merge commits of the base branch (`Merge pull request #12 from <owner>/<branch>`, `Merge branch '<branch>'`), and at least 80% of them have a `<prefix>/`. Branches of bots (`dependabot/`, `renovate/`, `release-please--`, `snyk-`, `greenkeeper/`, `imgbot/`) are not counted, but the branch HEAD is on is checked whatever its name | The branch has no prefix that one of those names has | `branch-name` |
| `commit-format` | The checkout has a commitlint config whose `extends` names `@commitlint/config-conventional` or `config-angular` (`commitlint.config.*`, `.commitlintrc*` or the `commitlint` key of `package.json`), or at least 80% of the last 50 commits of the base branch follow Conventional Commits and at least 10 count | A commit of the branch has a subject that is not `<type>(<scope>): <subject>` or `<type>: <subject>`, with `!` allowed before the colon | none |
| `pr-template` | The repository has a default pull request template: `pull_request_template.md` in `.github/`, in the root or in `docs/`, in any letter case | `.gauntlet/pr.md` lacks a heading of the template | none |

What the checks read:

- Merge commits are left out on both sides. So are subjects git or a tool writes itself: `Revert "..."`, `fixup! `, `squash! `, `amend! ` and `Initial commit`.
- When at least 80% of the commits of the base branch end with a pull request number such as `(#42)`, the team squash-merges and the subjects of the branch are not kept, so `commit-format` is skipped. The title of the pull request is not checked: the gate does not know it.
- The plan does not say where the body of the pull request is written before the pull request is opened. `pr-template` reads it from `.gauntlet/pr.md`, a local file that is never committed, and is skipped while that file does not exist. Write the body there, run `gauntlet-next gate --only pr-template`, and open the pull request with `gh pr create --body-file .gauntlet/pr.md`.
- A commitlint config that sets `parserPreset`, `type-case` or `headerPattern` outside a comment changes the format, so the check is skipped and leaves the subjects to commitlint.
- Headings are compared by their text, in any letter case and with any level, so `### How to test` in the template is met by `## How to test`. Headings inside code blocks and HTML comments do not count; a code block closes only with a fence of its own character, at least as long as the one that opened it. With only several templates in `.github/PULL_REQUEST_TEMPLATE/` and no default one, the check cannot tell which one the pull request uses and is skipped.
- A branch whose name breaks the convention is better renamed before the plan is approved, because approvals and locks belong to the branch name. Later, the user may approve the name as it is.

```
PASS branch-name: 'feat/cart' has a prefix the repository uses (chore/, feat/, fix/)
FAIL commit-format: 1 commit subject of 3 not in the Conventional Commits form, which 46 of 50 commits on the base branch follow: expected '<type>(<scope>): <subject>' or '<type>: <subject>', such as 'feat(cart): add codes': 3f2a9c81d4e7 Fix the total
SKIP pr-template: no .gauntlet/pr.md, the pull request body is checked there
```

### The review-quotes check

A reviewer that reports a bug has to quote the line the bug is in. `gauntlet-next gate --only review-quotes` checks those quotes, so that nobody works on a bug in a line that does not exist. It is not one of the checks a plain `gauntlet-next gate` runs.

The review is read from `.gauntlet/review.json`, a local file that is never committed:

```json
{"missingScenarios": ["S2"], "bugs": [{"file": "src/cart.ts", "line": 12, "quote": "return total - total * rate;"}]}
```

The check fails when the file is missing or is no such object, and for each bug whose `file` is not a changed file that still exists, or whose `quote` is not a line the branch added to that file. A quote matches a whole added line, both without the space around them, or at least 20 characters in a row of one added line. Added means different from the base commit, uncommitted and untracked work included. `line` is shown in the failure and not compared.

```
PASS review-quotes: 3 bugs, all quote a changed line
FAIL review-quotes: 1 of 3 bugs without a quote of a changed line: src/cart.ts:12: "return total * rate;" is not a line the branch added to src/cart.ts
```

A bug may carry the optional key `"ratchet"`, which names the lint rule that would have caught it: `ruff:<code>` (such as `ruff:E722`), `oxlint:<plugin>/<rule>` as the key stands in `.oxlintrc.json` (such as `oxlint:eslint/no-console`), or `ast-grep:gauntlet-<slug>` (such as `ast-grep:gauntlet-no-raw-fetch`). The check ignores the key. The `gauntlet-retro` skill says when the Code Reviewer adds it.

### The role checks

`role-receipts` runs on every full gate pass after the plan checks (skipping while the plan is unapproved, and never skipping `scenarios` or slow checks). In `hooks` mode (whenever `install-agents` recorded an install or `protocol.receipts` is `"hooks"` on the base commit), it verifies the installed hook/agent digests, `disableAllHooks`, a `gauntlet-planner` stop for the approved plan hash, two distinct plan reviewers after it (each a `gauntlet-plan-reviewer` stop + host-recorded `approved` receipt on that hash), and every non-merge commit attributed to `gauntlet-coder` by SHA or patch-id (approvable via `unattributed-commit:<sha12>`). In `agent` mode it checks distinct-session agent receipts, a planner `done` and two plan-reviewer `approved` on the approved plan hash among them, and notes they are not host-verified. In both modes a `changes` receipt on the approved plan hash fails the check until the plan is edited and approved again.

`gauntlet-next gate --only review-receipt` runs after a full (non-`--fast`) gate pass on `HEAD` (pinned to the default base — runs with a non-default `--base` are rejected for push/review) and verifies a fresh `gauntlet-code-reviewer` (or distinct-session receipt in `agent` mode) started after that pass, stopped on `HEAD`, and recorded `approved`, with all `role-receipts` rules and no open `plan-blocker` receipt. Before `git push` and `gh pr create|ready` on active stories, the guard enforces both `review-receipt` and a post-review `gauntlet-next retro --part <n>` run on `HEAD`, and blocks `SendMessage` resumes of recorded reviewers. Stacked multi-part branches are unsupported: merge Part 1 into the default branch before starting Part 2.

### Commands

The commands come from `.gauntlet.json`. Each one is a shell command line that runs in the root of the repository. For a project tested with Jest:

```json
{
  "commands": {
    "lint": "npx eslint {files}",
    "types": "npx tsc --noEmit",
    "test": "npx jest --json --outputFile={out}",
    "coverage": "npx jest --coverage --coverageReporters=json --json --outputFile={out}",
    "scenarioTest": "npx jest --json --outputFile={out} --runTestsByPath {tests}",
    "audit": "npm audit --json"
  },
  "coverageReport": "coverage/coverage-final.json"
}
```

With Vitest, `coverage` is `npx vitest run --coverage --coverage.reporter=json --coverage.include='src/**' --reporter=json --outputFile={out}` and `scenarioTest` is `npx vitest run --reporter=json --outputFile={out} {tests}`. With pnpm, `audit` is `pnpm audit --json`.

For a project tested with pytest:

```json
{
  "commands": {
    "lint": "ruff check {files}",
    "types": "mypy src",
    "test": "pytest --junitxml={out}",
    "coverage": "pytest --cov=src --cov-report=json:coverage.json --junitxml={out}",
    "scenarioTest": "pytest --junitxml={out} {tests}",
    "audit": "pip-audit --format json"
  },
  "coverageReport": "coverage.json"
}
```

| Command | What the gate does with it |
|---|---|
| `lint` | The `lint` check passes when it exits with 0 |
| `types` | [The types check](#the-types-check) reads the errors it prints, in the checkout and once on the base commit for [the baseline](#the-baseline) |
| `test` | Runs the tests. [The test check](#the-test-check-and-flaky-tests) runs it when there is no `coverage` command |
| `coverage` | Runs the tests with coverage on and writes its report to the path in `coverageReport`. The `test` check runs it in place of `test`, so the tests run once, and [the coverage check](#the-coverage-check) and [the crap check](#the-crap-check) read the report |
| `scenarioTest` | Runs the test files in `{tests}` and writes a test report to `{out}`. [The scenarios check](#the-scenarios-check) runs it, the `test` check runs it for each failed test file, and the [mutation](#the-mutation-check) and [unit-repeat](#the-unit-repeat-check) checks run it on the tests they pick. All of them read Jest/Vitest JSON and pytest JUnit XML reports |
| `audit` | Prints the security advisories of the installed packages as JSON. [The deps-audit check](#the-deps-audit-check) runs it |

Every command is optional, and a check without its command is skipped. Add the path in `coverageReport` to `.gitignore`: the report is still there after the gate has run, and an untracked file fails `clean-tree`.

A command line may hold these placeholders:

| Placeholder | Stands for |
|---|---|
| `{files}` | The changed files that still exist and whose extension is in `sourceExts` |
| `{tests}` | The changed files that still exist and match one of `testGlobs` |
| `{out}` | The path of a temporary file for the command's JSON or JUnit XML report |

Changed means different from the base commit, uncommitted and untracked work included. File names come shell-quoted and separated by spaces, so write `{files}` without quotes of your own. A command that names `{files}` or `{tests}` is skipped when that list is empty. In `testGlobs`, `*` and `?` match inside one folder, `**` matches across folders, and a pattern is matched against the whole path from the root of the repository.

### The environment of the commands

A test, a linter or a type checker has no use for a deploy token, and a package it loads could send one away. So every command the gate runs gets the environment of the gate without the variables that hold credentials: `lint`, the tools of `linters`, `types`, `test`, `coverage`, `scenarioTest`, `audit` and `bench.command`, in the checkout and in throwaway trees. A variable is left out when its name matches one of these patterns, where `*` stands for any text and letter case counts:

```
AWS_*  AZURE_*  GCP_*  GOOGLE_APPLICATION_CREDENTIALS
NPM_TOKEN  NODE_AUTH_TOKEN  GITHUB_TOKEN  GH_TOKEN  GITLAB_TOKEN
VERCEL_TOKEN  NETLIFY_AUTH_TOKEN  SSH_AUTH_SOCK  DATABASE_URL
*_API_KEY  *_SECRET  *_SECRET_KEY  *_TOKEN  *_PASSWORD
```

Every other variable is passed on, `PATH` and `HOME` among them. A command that needs one of the variables above gets it when `envKeep` names it, for example the token of a private registry for the audit:

```json
{"envKeep": ["NPM_TOKEN"]}
```

`envKeep` holds whole names, no patterns. The gate prints nothing about the variables it left out. With `--json`, `envScrubbed` is their number.

When a command runs in a throwaway tree that has a linked Python virtual environment (any configured `depDirs` folder holding `pyvenv.cfg`), the gate also sets `UV_NO_SYNC=1` (so `uv` does not sync through the link and repoint editable installs at the temporary tree) and puts a tree-isolation shim and the tree's copies of editable install paths first on `PYTHONPATH` so Python imports load the tree's code instead of the checkout's. Setuptools `editable_mode=strict` installs (linking into `build/__editable__.*`) are refused because they cannot be isolated in a throwaway tree; commands that pass `python -E` or `python -I` ignore `PYTHONPATH` and bypass the shim.

### The rules check

A project with a history has lint findings it cannot fix in one story. The `rules` check lets them stay and refuses new ones: a file fails for a rule only when it has more hits of that rule now than its content on the base commit has, both counted with the rules of today.

Switch the tools on in `.gauntlet.json`. `true` runs the tool's default command, and a string is your own command line:

```json
{
  "linters": {
    "eslint": "pnpm exec eslint --format json",
    "ruff": true,
    "ast-grep": true
  }
}
```

| Tool | Default command | Files it gets | Install |
|---|---|---|---|
| `eslint` | `npx eslint --format json` | `.js`, `.jsx`, `.ts`, `.tsx`, `.mjs`, `.cjs`, `.mts`, `.cts` | `npm install --save-dev eslint` |
| `oxlint` | `npx oxlint --format json` | the same | `npm install --save-dev oxlint` |
| `ruff` | `ruff check --no-fix --no-fix-only --force-exclude --output-format json --exit-zero` | `.py` | `uv tool install ruff`, or `pip install ruff` |
| `ast-grep` | `ast-grep scan --json` | every extension in `sourceExts` | `npm install --global @ast-grep/cli`, or `brew install ast-grep` |

The gate adds the file names to the end of the command line, shell-quoted. A command line of your own must print the tool's JSON on stdout, so keep the format option. Its exit code does not count: ESLint exits with 1 when it finds something.

How the check counts:

1. It runs each tool in the checkout on the changed files that still exist and that the tool handles.
2. For the files that have a hit, it measures the content they had on the base commit with the rules of today. It checks `HEAD` out as a throwaway tree, gives those files their base content back, runs the same command lines there and removes the tree. Every other file in the tree stays as it is on `HEAD`: the configuration of each tool, the `rules/` folder, the files without a hit.
3. A renamed file is measured at the path it had on the base commit, so a rename alone never adds a hit. A file that is new on the branch is not in that tree and has a base count of 0.
4. Each rule of each tool is counted on its own, per file. Every diagnostic counts, warnings too: to leave them out, write a command line that does, such as `npx eslint --quiet --format json`. A file that does not parse counts as a hit of `parse-error` (`invalid-syntax` for ruff).

```
PASS rules: 3 files, 12 existing hits kept, 0 new
FAIL rules: 1 files, 3 existing hits kept, 1 new: src/new_name.ts: 4 hits of no-console (eslint), 3 on the base commit as src/old_name.ts
src/new_name.ts:4: no-console (eslint): Unexpected console statement.
```

A failure lists the hits of the rule in the file, at most 10 per file. The check cannot say which of them is the new one, only that there is one more than before.

A configured tool that is not installed **fails** the check (`FAIL rules: ... configured linter not installed: <tool> ('<bin>' was not found, install it with ...)`). The default `ruff` and `ast-grep` commands check `PATH` first and fall back to `.venv/bin` and `node_modules/.bin`, and the default `npx` commands count as not installed when the tool is neither in `node_modules/.bin` nor on `PATH`, so `npx` never downloads it. A tool that prints no JSON, on either side, fails the check and shows the last 40 lines it printed. The check is skipped when `linters` is empty or when no changed file belongs to any configured tool.

Because both sides are measured with the rules of today, a story may add a rule, make one stricter or bring in a tool's configuration, and still touch files that break the rule already: only the hits the story adds count. The tree is made from `HEAD`, so commit a configuration change before you run the gate.

Each tool's own root-level configuration file is left out of the files that tool gets: `eslint.config.*` and `.eslintrc.*` for ESLint, `oxlint.config.*` and `.oxlintrc.json*` for oxlint, and `ruff.toml` / `pyproject.toml` for ruff. Nested config-named files are measured, and kept at `HEAD` while ordinary files are rewound on the base side so a nested config change applies to both sides. A file whose base content does not parse is counted like any other: the tool reports the parse failure as its hit there.

### The quality checks

Six checks look at the quality of the change itself. Like the rules check, each compares with the base commit where it can, so a project with a history can adopt them and no story makes things worse.

#### The types check

The check runs `commands.types` in the checkout and reads the errors it prints the way [the baseline](#the-baseline) reads them on the base commit. It fails only when a file has more errors of one code than it had on the base commit, that is when a fingerprint `<file>: <code>` occurs more often. The exit code of the command does not count then. A renamed file is compared with itself under its old name.

```
PASS types: no errors
PASS types: 14 errors, none new
FAIL types: 15 errors, 1 new: src/cart.ts: 2 of TS2322, 1 on the base commit
src/cart.ts:12: TS2322: Type 'string' is not assignable to type 'number'.
src/cart.ts:40: TS2322: Type 'string' is not assignable to type 'number'.
```

A failure lists the errors of each fingerprint that occurs more often, at most 20 lines. As in the rules check, the gate cannot say which of them is the new one, only that there is one more than before.

Without errors to compare, the exit code of the command decides and the line says why:

- the baseline could not measure the type errors of the base commit, for one of the reasons listed under [The baseline](#the-baseline);
- the command exits with another code than 0 and prints no error the gate can read.

```
FAIL types: exit code 2: npx tsc --noEmit (judged by its exit code: its output holds no error the gate can read)
```

#### The deps check

The check reads the imports of every source file in the checkout with the [syntax engine](#syntax-engine): the files that git tracks or does not ignore, with an extension of `sourceExts`, outside the folders of `depDirs`. It compares them with the `imports` part of the baseline and judges the imports that the base commit does not have and that start or end in a changed file.

**Cycles.** A cycle is a group of two or more files that all reach each other through imports, or one file that imports itself. A new import that is part of a cycle fails when it makes a cycle the base commit did not have:

| The new import | Result |
|---|---|
| Is part of a cycle of which no file was in a cycle on the base commit | Fails as `a new cycle` |
| Leads from a file to itself | Fails as `a self-import` |
| Is part of a cycle that joins two or more cycles of the base commit | Fails as `joins 2 cycles of the base commit` |
| Leads between two changed files of a cycle that now import each other | Fails as `both files changed and import each other` |
| Only wires a file into one cycle the base commit had | Passes and is counted: `+2 grow an existing cycle` |

The last row keeps a repository that already has one large cycle usable: without it, every story that touches the cycle would fail.

**Layers.** `layers` lists which files must not import which, each rule with the reason for it:

```json
{
  "layers": [
    {"from": ["src/ui/**"], "notTo": ["src/db/**"], "why": "The UI reads the database through src/api only."}
  ]
}
```

A new import from a changed file that matches one of `from` to a file that matches one of `notTo` fails, and the line shows the `why` of the rule. An import the base commit has already passes, also in a changed file. The patterns are written like those of `testGlobs`, and each rule needs all three keys.

```
PASS deps: 214 imports, no new cycle or forbidden import, +2 grow an existing cycle
FAIL deps: 1 new import not allowed: src/ui/list.ts:2 imports src/db/client.ts: The UI reads the database through src/api only.
```

What else the check does:

- A source file that does not parse fails the check with the file and the line of the first syntax error. A file that did not parse on the base commit either and that the branch did not touch is left out, as the baseline left it out.
- An import that leads to a file through `paths` of a `tsconfig.json` or through the name of a workspace package counts like a relative one.
- A renamed file is compared under its old name, so a rename alone adds no import.
- When the baseline could not measure the imports of the base commit, the check compares with an empty base and the line says so. Every cycle that touches a changed file counts as new then.
- The check is skipped when the branch changed no source file.

#### The deps-audit check

The check runs when the branch changes a manifest or a lock file outside the folders of `depDirs`. Otherwise it passes with `no dependency changed` and runs nothing.

**New dependencies.** The names that the manifests of the checkout declare are compared with the names that the manifests of the base commit declare:

| Manifest, in any folder | What is read |
|---|---|
| `package.json` | `dependencies`, `devDependencies`, `peerDependencies`, `optionalDependencies` |
| `pyproject.toml` | `project.dependencies`, `project.optional-dependencies`, `dependency-groups`, `tool.uv.dev-dependencies`, and of `tool.poetry` the tables `dependencies`, `dev-dependencies` and `group.*.dependencies` |
| `requirements*.txt` | Every requirement that starts with a name |

A name that no manifest of the base commit declares fails until the user approves it with the approval id `new-dep:<name>`, as described under [Anti-cheat checks](#anti-cheat-checks). A Python name is compared and written the way the package index writes it, in lower case with `-` for `_` and `.`: `Flask_Login` is approved as `new-dep:flask-login`. Another version of a dependency, a dependency that moves to another table or manifest, and a removed dependency all pass.

**Advisories.** With `commands.audit` configured, the gate runs it and reads the JSON it prints on stdout: the report of `npm audit --json`, of `pnpm audit --json` or of `pip-audit --format json`. pip-audit serves a project managed with uv or Poetry too. An advisory fails the check when both hold:

- it is on a package the branch added or moved to another version, in a manifest or in a lock file (`package-lock.json`, `npm-shrinkwrap.json`, `pnpm-lock.yaml`, `yarn.lock`, `uv.lock`, `poetry.lock`);
- it is graded `high` or `critical`. pip-audit does not grade its findings, so each of them counts.

An advisory on a package the branch left alone was there before the story and never fails. The exit code of the command does not count once its JSON was read, because the audit tools exit with 1 when they find anything. Output that is none of the three reports fails the check and shows its last 40 lines. The command does not run when the branch only removes dependencies, and without `commands.audit` the line says that the advisories were not checked. A high or critical advisory carries `[advisory:<id-or-package>]`, which the user may approve with `gauntlet-next approve advisory:<id-or-package>` when no safe upgrade exists yet.

```
PASS deps-audit: no dependency changed
FAIL deps-audit: left-pad is a new dependency in package.json [new-dep:left-pad]
PASS deps-audit: no unapproved new dependency, 1 approved, no high or critical advisory on 1 added or changed package
FAIL deps-audit: advisory on lodash: high: Prototype Pollution in lodash
```

#### The test check and flaky tests

The check runs `commands.coverage` when it is configured, else `commands.test`. A run that exits with 0 passes.

A test that fails only beside other tests says nothing about the change. So when the run fails, the gate runs each test file that failed once more, alone, and a file that passes alone is flaky: it does not fail the check. This takes two things:

1. The run wrote a test report to `{out}` that names the files that failed: the JSON of Jest (`--json --outputFile={out}`) and Vitest (`--reporter=json --outputFile={out}`), or the JUnit XML of pytest (`--junitxml={out}`). The gate tells the two apart by their content. A file that did not load counts as failed.
2. `commands.scenarioTest` is configured with `{tests}` and `{out}`. It runs once for each failed file, with that file as `{tests}`. The file passes alone when the report of that run holds a passed test and no failed one.

| After the runs alone | Result |
|---|---|
| Every failed file passes alone | The check passes and names the files as flaky |
| A file fails again | The check fails and names it, and the flaky ones beside it |
| More than 10 files failed | No file is run again: the check fails |
| No readable report, a report without a failed file, or no such `scenarioTest` | The exit code decides, so the check fails |

```
PASS test: passed; flaky when run together: src/other/modal.spec.tsx
FAIL test: exit code 1: npx jest --json --outputFile={out}; failed again when run alone: src/cart.spec.ts; flaky when run together: src/other/modal.spec.tsx
```

With `--json`, the entry of the check lists the flaky files under `flaky`.

#### The coverage check

The check needs `commands.coverage` and `coverageReport`, and is skipped with `no coverage command configured` when either is missing. Before the command runs, the gate deletes the report an earlier run left at `coverageReport`, so an old report never stands for a new run. It reads three formats and tells them apart by their content:

| Format | Written by |
|---|---|
| Istanbul, `coverage-final.json` | Jest with `--coverageReporters=json`, Vitest with `--coverage.reporter=json`, nyc and c8 with `--reporter=json` |
| coverage.py JSON | `coverage json`, pytest with `--cov-report=json:<file>` |
| LCOV, `lcov.info` | The `lcov` reporter of the same tools |

The check fails when a line that the branch added to a changed source file can run and no test ran it. Test files do not count. A line can run when the report has an entry for it, which in an Istanbul report is a line a statement starts on. A line the report does not know, such as a comment or a type, is ignored. Changed means different from the base commit, uncommitted and untracked work included.

```
PASS coverage: 12 executable changed lines, all covered
FAIL coverage: 4 changed lines not covered: src/discount.ts:42, src/discount.ts:50-52
```

A failure lists at most 20 places, with neighbouring lines as one range. With `--json`, `uncovered` holds every line of every file: `[{"file": "src/discount.ts", "lines": [42, 50, 51, 52]}]`.

The gate measures the changed lines itself. It writes no coverage threshold and no other setting into the repository: `jest.config.*`, `vitest.config.*`, `pytest.ini`, `.coveragerc` and `pyproject.toml` stay as they are.

A changed source file that the report does not hold at all is one of two things:

- A file no test loaded. It fails the check as `not in the report`, because a new file without any test must not pass unseen.
- A file the coverage run does not measure, such as a build script outside the source folder. The gate takes it for that only when the report shows that it lists untested files. A coverage.py report counts as such, so run it with a source, as in `--cov=src`. An Istanbul or LCOV report counts when it holds a file of which no line ran, which only a run over all files reports: `collectCoverageFrom` in Jest, `coverage.include` in Vitest, `--all` in nyc and c8. The file then passes and the line names it as `not measured by the coverage run`.

With `--json`, `notInReport` lists these files in both cases.

The check also fails when the command wrote no report, when the report is none of the three formats, and when the command did not run because it names `{files}` or `{tests}` and that list is empty. It is skipped when the branch added no line to a source file.

#### The crap check

The CRAP score of a function joins how complex it is with how much of it the tests run:

```
CRAP = complexity² × (1 − coverage)³ + complexity
```

`complexity` is the McCabe complexity the [syntax engine](#syntax-engine) counts. `coverage` is the share, from 0 to 1, of the executable lines inside the function that ran, read from the same report as the coverage check. A function without an executable line in the report has a coverage of 0.

| Complexity | Coverage | CRAP |
|---|---|---|
| 8 | 0% | 72.0 |
| 8 | 50% | 16.0 |
| 8 | 100% | 8.0 |
| 2 | 0% | 6.0 |

The check scores every function that a changed line touches, in the changed source files that are no test files, and fails when a score is above `crapMax`. A simple function passes without a test, and a complex one needs tests or a rewrite.

No test brings the score below the complexity. So a function whose complexity alone was above `crapMax` on the base commit cannot be tested under the limit, only rewritten, and that is not the work of every story that touches it. Such a function passes as long as its complexity has not grown, and the line names it. The gate finds it by its name in the content the file had on the base commit, under the old name of a renamed file. When several functions there share the name, the simplest of them counts.

```
FAIL crap: 1 changed function above CRAP 6: src/discount.ts: applyDiscount (line 3): complexity 8, coverage 50%, CRAP 16.0
PASS crap: 3 changed functions, none above CRAP 6; already over the limit and not grown: src/cart.ts: total (line 9): complexity 9, coverage 80%, CRAP 9.6
```

With `--json`, `functions` holds the functions that fail and `alreadyOver` the ones let off, each as `{"file": "src/discount.ts", "name": "applyDiscount", "line": 3, "complexity": 8, "coverage": 50, "crap": 16.0}`.

A changed source file that does not parse fails the check. The check is skipped without a coverage command, when no changed line touches a function, and when there is no report to read, which the coverage check reports as a failure.

### The scenarios check

The check reads the story plan in `.gauntlet/plan.md`, described under [The plan checks](#the-plan-checks). Scenarios are the `Scenario:` and `Scenario Outline:` lines inside its fenced `gherkin` blocks, and each title starts with an id such as `S1`:

````markdown
```gherkin
Scenario: S1 — a discount code lowers the total

@passes-on-base
Scenario: S2 — a cart without a code keeps its total
```
````

A test belongs to scenario `S1` when its full name holds `S1` as a whole word: `S1 applies the code` and `cart [S1]` do, `S10` and `XS1` do not. In Python (`.py`) files, matching is case-insensitive with underscores treated as separators after stripping the module prefix, so `test_s1_applies_discount` matches `S1` while `test_s10_other` does not.

The gate runs `commands.scenarioTest` twice: for locked scenario tests, in two throwaway trees (base commit and `HEAD`, each with test and test-support files rewound to the lock commit); for unlocked scenario tests, in the checkout and a throwaway tree of the base commit that got the present version of every changed test file. Both runs write a report to `{out}` as Jest/Vitest JSON (`--json` / `--reporter=json`) or pytest JUnit XML (`--junitxml={out}`). Only the reports count, the command's exit code does not.

- Every test of a scenario must pass now and fail on the base commit. A test file that does not load on the base commit counts as failing there only when the load error is a missing or newly exported product module added by the branch (and the error is printed); an unrelated base load error fails the check and suggests adding gitignored generated files to `linkPaths`.
- Every test of a scenario tagged `@passes-on-base` on the line above it must pass now and on the base commit. Use the tag for behaviour that exists already and must stay.
- A scenario without a test fails, and so does a story that changed no test file.

With `--part <n>` only the scenarios of that part count: the ones its header names, or the ones its tasks name when the header names none. Without `--part`, a multi-part plan checks Part 1 only (matching `plan` and `plan-drift`).

The check is skipped when the plan is absent or there is no `commands.scenarioTest`.

### The slow checks

Three checks run after all the others, because they take minutes where the others take seconds: `mutation`, `unit-repeat` and `bench`. Each is skipped, with the reason, when:

| Reason | When |
|---|---|
| `skipped by --fast` | The gate runs with `--fast` |
| `earlier checks failed` | A check from `clean-tree` to `scenarios` failed. A slow check that fails does not skip the other two |
| `tier 0: docs only` | The change is of [risk tier](#risk-tiers) 0 |

```
SKIP mutation: earlier checks failed
SKIP unit-repeat: earlier checks failed
SKIP bench: earlier checks failed
```

The commands they run get the environment described under [The environment of the commands](#the-environment-of-the-commands), and none of them writes a setting into the repository. The settings for a project tested with Jest:

```json
{
  "commands": {
    "scenarioTest": "npx jest --json --outputFile={out} --runTestsByPath {tests}"
  },
  "mutation": {"workers": 4, "timeoutSec": 1800},
  "repeatCount": 3,
  "bench": {
    "command": "npm run --silent bench",
    "metrics": {
      "bundle": {"max": 200, "unit": "kB"},
      "startup": {"max": 1.5, "unit": "s"}
    }
  }
}
```

For a project tested with pytest:

```json
{
  "commands": {
    "scenarioTest": "pytest -p no:cacheprovider --junitxml={out} {tests}"
  },
  "mutation": {"workers": 2, "timeoutSec": 900},
  "repeatCount": 5,
  "bench": {
    "command": "python scripts/bench.py",
    "metrics": {"import_ms": {"max": 300, "unit": "ms"}}
  }
}
```

`mutation` and `unit-repeat` run `commands.scenarioTest`, which must name `{tests}` and `{out}`, and read the report it writes: the JSON of Jest and Vitest or the JUnit XML of pytest, told apart by their content. Without such a command both are skipped with `no commands.scenarioTest with {tests} and {out} configured`.

#### The mutation check

A test that passes whatever the code does proves nothing. The `mutation` check makes small changes, called mutants, to the lines the branch added, one at a time, and runs the tests on each: a mutant that no test notices is a line no test really checks.

The mutants are made by the [syntax engine](#syntax-engine) on the changed lines of the files the [coverage check](#the-coverage-check) reads, the changed source files that are product code: `>=` into `>`, `&&` into `||`, `+` into `-`, `true` into `false`, `!x` into `x`, a returned value into `null` or `None`. Nothing in comments, text, types or assertions is changed.

1. For each file with mutants the check picks the tests about it: the test files that import it, or import a file that imports it, as the syntax engine resolves the imports; the test files named after it that stand beside it, in its `__tests__` folder or in a folder of tests (`cart.spec.ts` and `__tests__/cart.test.ts` for `src/cart.ts`, `tests/test_cart.py` for `src/shop/cart.py`); and the test files whose import lines name it, for imports the syntax engine cannot resolve. When no test file is about it, the check takes every changed test file.
2. It checks `HEAD` out as throwaway trees: at most `mutation.workers` of them, no more than the CPUs the gate may use (its CPU affinity and its cgroup quota count) and no more than there are mutants. Each tree gets the dependency folders and the `linkPaths` of the checkout, like the trees of [the scenarios check](#the-scenarios-check), and the checkout's text of the files to mutate. A `node_modules` folder is not one link to the checkout's folder but a folder of the tree's own that links to each entry of it, and so are its scopes such as `@shop` and its `.bin`, so caches tools write there, such as Vitest's results, stay in the tree. An entry that links to a workspace package of the checkout, as npm, Yarn and pnpm workspaces make them, leads to the tree's copy of that package instead, and so does the command of such a package in `.bin`, so tests that import the package or run its command get the mutant.
3. A file whose tests would still import the checkout's copy of it is not tested: one a `node_modules` entry of the tree leads to in the checkout, or one of a package whose command in `.bin` leads to a file of the checkout that git tracks. The check fails for it and names the link, as no mutant there could ever be killed. A command of a file git does not track, such as a build output in an ignored `dist/`, does not count, as no mutant can change that file. Nor do the links pnpm keeps in `node_modules/.pnpm/node_modules`: a test reaches a workspace package through the `node_modules` of its own package, whose link leads to the tree's copy of the package once `depDirs` lists that folder. A Python file needs no such check: every test run in a tree gets the environment described under [The environment of the commands](#the-environment-of-the-commands), so an editable install of a linked virtual environment imports the tree's copy.
4. The tests about each file first run once without a mutant. They must pass: when they fail, write no readable report or run no test, the mutants of that file are not tested and the check fails with the last 40 lines of the failures the run's report holds and the last 40 lines the run printed. A tree holds what `HEAD` tracks, the `linkPaths` and the `depDirs`, so a test that needs a file git ignores, such as generated code, fails there until `linkPaths` lists that file, and one that needs a dependency folder of its own package, such as the `node_modules` pnpm gives each workspace package, fails until `depDirs` lists that folder. The check names the dependency folders the checkout has beside the tests that `depDirs` does not list, and otherwise points to `linkPaths`.
5. Then each mutant is written into a free tree and the same tests run. git in the tree takes the mutated file as unchanged, so a test cannot learn of the mutant from `git diff` or `git status`. The mutant is killed when the report holds a failed test or a test file that did not load, or when the run goes on past its time limit: the change made the code hang. A run that ends without a readable report or cannot start does not kill it. Afterwards the file gets its text back, every file git does not track that the run made is deleted, ignored files too but not the dependency folders and `linkPaths`, and the tree serves the next mutant.
6. Last, the tests of each file run once more without a mutant in every tree where one of its mutants was killed. When they no longer pass there, something an earlier run left behind made them fail, so the kills of that file in that tree do not count: those mutants are not tested and the check fails.
7. Every tree is removed at the end. When the check breaks off with an error or an interruption, such as Ctrl-C, it first stops every test run going on, then removes the trees without waiting for anything else. A gate that is killed outright cannot do this, and leaves its trees for `gauntlet-next tree remove`.

A run on a mutant may take three times as long as the run without a mutant, and at least 30 seconds. The whole check may take `mutation.timeoutSec` seconds. The mutants left when that time is up are not tested, nor is a mutant whose run that time cut short, and the check fails with their number.

So that the trees side by side do not overload the machine, each test run gets the usable CPUs divided by the number of trees: Jest and Vitest get `--maxWorkers=<n>` and Vitest the `VITEST_MAX_THREADS` and `VITEST_MAX_FORKS` variables as well, and pytest with pytest-xdist gets `-n <n>`. The flag goes at the end of the command line, after a `--` when the line runs an npm script without one. A command that runs its tests in one process (`--runInBand`, `--no-file-parallelism`, pytest without xdist) or sets a lower number keeps it, and so does a command line the gate cannot read: one without a `jest`, `vitest` or `pytest` word, or one that joins several commands. Python writes no bytecode files during these runs. A test run's output goes to a file, and whatever the run leaves in its process group is stopped when it ends, so a server a test setup starts in the background cannot hold the check. A process that leaves the group, such as a server a test setup starts with `detached: true`, cannot hold the check either, but the gate does not stop it: it keeps running after the gate ends.

```
PASS mutation: 12 mutants in 3 files: 12 killed
PASS mutation: 12 mutants in 3 files: 12 killed (1 by running past their time limit)
FAIL mutation: 1 of 12 mutants not killed: src/discount.ts:24: >= -> > [mutant:src/discount.ts:24:total >= 100#1:>=->>]
FAIL mutation: 3 mutants of src/tax.ts not tested: its tests fail without a mutant in a throwaway tree of HEAD (src/tax.spec.ts); a throwaway tree holds what HEAD tracks and the linkPaths of .gauntlet.json, so a file the tests need that git ignores, such as generated code, is missing there unless linkPaths lists it
FAIL mutation: 2 mutants of src/shop/cart.py not tested: its tests would import the checkout's copy of it through .venv/lib/python3.12/site-packages/_shop.pth, not the one in a throwaway tree of HEAD (tests/test_cart.py)
FAIL mutation: 4 mutants of src/cart.ts not tested: its tests fail without a mutant in a throwaway tree of HEAD once its mutants ran there, so their kills do not count (src/cart.spec.ts)
FAIL mutation: 40 mutants not tested: mutation.timeoutSec (1800s) ran out
```

A failure lists at most 20 mutants. With `--json`, `total`, `killed`, `timedOut` (the kills by running past the time limit), `untested` and `unconfirmed` (the kills a tree's last run did not confirm) count the mutants, and `mutants` lists every mutant that was tested and not killed: `{"file": "src/discount.ts", "line": 24, "kind": "comparison", "original": ">=", "replacement": ">", "status": "survived", "approval": "mutant:src/discount.ts:24:total >= 100#1:>=->>", "approved": false}`. `status` is `survived`, `no report` or `not started`.

Some mutants change nothing a test could see, such as `total * 1` turned into `total / 1`. The user approves such a mutant with its id, `mutant:<file>:<line>:<code>#<n>:<original>-><replacement>`: `<code>` is the code the change is made in, the whole comparison, sum or condition for an operator, `<n>` counts the same change in the same code on that line from 1, each run of whitespace is one space, and a secret the `secrets` check of the [anti-cheat checks](#anti-cheat-checks) would find shows as `[redacted]`, in the id as in the rest of the output. Two mutants never share an id, so approving `len >= 0` on a line never approves `total >= 100` on the same line. An id names a place in the file, so it needs approving again when a line above it moves. An approved mutant that is not killed passes and is listed under `Approvals used:`.

The check passes when the changed lines hold no code to mutate, and is skipped when the branch added no line to a source file. A changed file that does not parse fails it.

#### The unit-repeat check

A test that passes by chance proves nothing. The `unit-repeat` check runs the changed test files, together with the test files about the changed product files as the mutation check picks them, `repeatCount` times in a row in the checkout, and compares the outcome of every test between the runs: `passed`, `failed`, `skipped`, `does not load` for a test file that did not load, and `absent` for a test missing from a run.

```
PASS unit-repeat: 3 runs of 2 test files gave the same outcome for 14 tests
FAIL unit-repeat: 1 test did not give the same outcome in 3 runs of 2 test files: src/cart.spec.ts: "adds the prices": passed, failed, passed
```

A failure names at most 10 tests. With `--json`, `differ` lists every test whose outcome changed and `files` the test files that ran. A test that fails on every run gives the same outcome each time: the [test check](#the-test-check-and-flaky-tests) reports it. A run that writes no readable report fails the check. The check is skipped when the branch changed no test file.

#### The bench check

The `bench` check holds measurements such as the size of a bundle or the time to start to a budget. `bench.command` runs in the checkout and prints one JSON object of numbers on stdout, such as `{"bundle": 230, "startup": 0.8}`. The gate reads all of stdout, or else its last line that is not empty, so a package manager may print lines of its own first. Each metric in `bench.metrics` has a `max` and an optional `unit`, which is only shown. A metric the command prints and `bench.metrics` does not name is ignored.

| Fails when | Line |
|---|---|
| A metric is above its `max` | `FAIL bench: bundle: 230 kB, budget 200 kB (+30 kB, +15%)` |
| A metric is missing or no number | `FAIL bench: startup: missing from the output` |
| The output holds no JSON object | `FAIL bench: npm run --silent bench printed no JSON object of metric values on stdout` |
| The command exits with another code than 0 | `FAIL bench: exit code 1: npm run --silent bench` |

The last two show the last 40 lines the command printed.

```
PASS bench: 2 metrics within budget: bundle 180 kB of 200 kB, startup 0.8 s of 1.5 s
```

With `--json`, `metrics` lists each metric as `{"name": "bundle", "max": 200.0, "unit": "kB", "value": 230, "delta": 30.0}`. The budgets live in `.gauntlet.json` alone and the gate never writes one. The check is skipped when `bench` is not configured.

## Custom rules

A custom rule is an [ast-grep](https://ast-grep.github.io/) rule that bans a pattern in this repository and names what to use instead. It lives in two files:

| File | Holds |
|---|---|
| `rules/<id>.yml` | The rule |
| `rules/__tests__/<id>-test.yml` | Code the rule must leave alone (`valid`) and code it must report (`invalid`) |

```yaml
# rules/no-raw-fetch.yml
id: no-raw-fetch
language: TypeScript
severity: error
message: Raw fetch is banned
note: Call request() from src/http.ts instead.
metadata:
  why: Raw fetch skips the retry and the auth header every call needs.
rule:
  pattern: fetch($$$ARGS)
```

```yaml
# rules/__tests__/no-raw-fetch-test.yml
id: no-raw-fetch
valid:
  - request("/cart")
invalid:
  - fetch("/cart")
```

The folders come from `sgconfig.yml` in the root of the repository: `ruleDirs` for the rules and `testDir` of `testConfigs` for the tests (both must stay inside the repository root). Without them the folders are the two above. ast-grep reads every YAML file below a rule folder as a rule, so a test folder inside one must be hidden from it with a line in `rules/.ignore`:

```
__tests__/
```

`gauntlet-next rule verify <id>` exits with 1 and prints one line per problem when:

- the rule file or the test file is missing or is not valid YAML, or its `id` is not `<id>`;
- the rule has no `message`, or no `metadata.why` that says why the pattern is banned;
- the rule names no replacement: it needs a `note`, a `fix`, or a line in `message` that starts with `Fix:`;
- the test file has no `valid` case or no `invalid` case;
- the test folder lies inside a rule folder and the `.ignore` file there does not name it;
- `ast-grep test` fails for the rule. Snapshots are not compared, only the `valid` and `invalid` cases.

A rule that holds gets scanned over the repository, and the command prints how many hits each file has already, most first and at most 20 files. Those hits never fail the command. With `"ast-grep": true` in `linters`, the gate keeps them and refuses new ones, also in the story that adds the rule, see [The rules check](#the-rules-check).

```
PASS no-raw-fetch: rules/no-raw-fetch.yml gives a reason and a replacement, its test cases pass
5 existing hits in 3 files, the gate fails only on a new one:
     3 src/api.ts
     1 src/cart.ts
     1 src/orders.ts
```

`gauntlet-next rule retire <id>` deletes the rule file, its test file and the snapshot of its test, and exits with 2 when the rule does not exist. Commit the change afterwards.

A rule may start from a review. The Verifier ends the receipt summary line of each confirmed bug that carries a `"ratchet"` key with `ratchet: <tool>:<rule>`, and Metric 11 of `gauntlet-next retro` reads that tag for every valid `ruff` code, `oxlint` rule id and `ast-grep` id `gauntlet-<slug>`, next to the codes and patterns it already finds. A rule named by 2 or more receipts and episodes combined (`MIN_EVIDENCE = 2`), and listed in no tool config yet, is ranked as a candidate. The orchestrator shows the candidates and asks the user which to adopt, as the `gauntlet-retro` skill says. An adopted rule reaches `ruff.toml`, `.oxlintrc.json` or `rules/<id>.yml` only through a follow-up story whose plan names that file, and the `checks-unchanged` check stops on it until the user approves the path. No agent edits a linter config or rule file on its own.

`rule verify` needs the `ast-grep` program to run the test cases and to count the hits. An `sg` program is used instead only when `sg --version` says it is ast-grep. Without the program, `rule verify` still names the problems it finds in the two files, then exits with 2 and the install command: `npm install --global @ast-grep/cli`, or `brew install ast-grep`.

## Role subagents and the guard

Gauntlet's roles run as Claude Code subagents named `gauntlet-planner`, `gauntlet-plan-reviewer`, `gauntlet-coder` and `gauntlet-code-reviewer`. `gauntlet-next guard` is the hook that watches them. Claude Code runs it for each hook event with the event's JSON on stdin, and the input of an event inside a subagent names that subagent's type, so the host, not the agent, says which role acted. The guard:

- gives each role subagent its repo memory at `SubagentStart`, the text `gauntlet-next memory recall --role <role> --context` prints;
- records the start and stop of each role subagent (a stop and a receipt with the hash of the plan), and every new commit of the branch with its `git patch-id --stable` under the agent type whose Bash call or stop showed it (none for the main agent). It writes to `~/.gauntlet/records/<repo-key>/`, outside the checkout and its git folder;
- refuses, for every agent and the main session alike, Edit, Write and NotebookEdit of `.gauntlet/approvals.json`, `<git-common-dir>/gauntlet/`, `~/.gauntlet/records/`, the user, project and local `.claude` settings files (the main checkout's local file in a linked worktree) and `.claude/agents/gauntlet-*.md`; a Read of the records; and a Bash command that names any of them. Paths are resolved first, so `..` and links do not get around it;
- refuses `gauntlet-next approve` from any agent (the agent shows the finding and the user types the command in their own terminal), `gauntlet-next guard` run by hand, and `gh pr merge`;
- refuses common honest-path shortcuts to skip git hooks: `--no-verify` or a prefix of it down to `--no-v`, an `-n` in a flag group of `git commit` before any of `m F C c t S u` (such as `-nm`), `-c core.hooksPath=...` or `--config-env=core.hooksPath=...` before the git subcommand, and `git config core.hooksPath`, even to read or unset it;
- refuses a Bash line it cannot read, such as one with `$(...)`, a backtick, `$'...'`, `$((...))` or an open quote, or with more than four nested wrappers. This holds for every agent and the main session, with or without an active story, so `gauntlet-next approve plan $(true)` is refused like its plain form. Run the inner command first and write its output as plain words; a heredoc that writes a file passes only when its body reads as plain words;
- refuses to reload a settings file that sets `"disableAllHooks": true`, or the installed settings file once Gauntlet's hook entries in it changed.

To find the commands of a Bash line, the guard reads through `sh -c`, `bash -c`, `zsh -c` and `dash -c`, through `env`, `command`, `exec`, `nice`, `nohup`, `time`, `xargs` and `sudo`, and through `eval`, which runs its arguments joined by one space. The one substitution it reads is a word written exactly as `"$(cat <<'TAG'`, a newline, the text, a newline, `TAG` alone on its line, and `)"`. A quoted tag expands nothing, so the guard puts the text in the word's place as one quoted word and reads the line as plain words: a hook skip, `gh pr merge` or `approve` around or inside the word is still refused. No line of the text may start with the tag; pick another tag then. For example:

```sh
git commit -m "$(cat <<'EOF'
fix: don't skip `hooks`
EOF
)"
```

A refusal exits with 2 and one line, `gauntlet-next guard: <who> may not <what>: <instead>`. The guard's own failure, such as a payload that is not JSON or a home folder it cannot write, never blocks a tool call: it exits with 0 and a warning, and the record it could not write is missing later. It is a guard against shortcuts, not a sandbox: a process of the same user can write any file, and a Bash command that builds a path at run time is not recognised. Nor are script files, text a shell reads from stdin or a pipe (`... | xargs gauntlet-next`, `bash <<EOF`), variables the shell expands (`git commit $FLAGS`), `GIT_CONFIG_*` variables, or git aliases of `commit`. The guard is an honest-path guardrail against accidental shortcuts, not an adversarial sandbox: CI and human PR review remain the security boundary.

The guard also holds each role to its tools. The Planner edits only `.gauntlet/plan.md`, the Code Reviewer only `.gauntlet/review.json`, the Plan Reviewer nothing, and the three of them run one listed read-only command per call (`git diff`, `log`, `show`, `status`, `rev-parse`, `merge-base`, `gauntlet-next episode`, `gauntlet-next memory recall`, `gauntlet-next receipt plan-status`, a receipt for their own role, the gate checks of their role, and for the Planner `exclude-local`, `init-scan`, and `check-freshness`), with no shell operator, no git option before the subcommand and no git option that writes or runs a program. The Coder edits anything but the plan, the review and the PR text, and may not push, run `gh` or record a receipt for another role. On a story whose plan the user approved, the main agent edits only `.gauntlet/pr.md` and `.gauntlet/review.json` and records no receipt.

`gauntlet-next install-agents (--model <id> | --family <name>) [--host <host>] [--dry-run] [--force]` sets a checkout up for Claude Code only. It writes `.claude/agents/gauntlet-*.md`, each with the role's `tools:`, `disallowedTools:`, preloaded `skills:`, its model and effort from `gauntlet-next models` (`inherit` by default unless overridden in `~/.gauntlet/models.toml`), its `maxTurns` from `agents.maxTurns` and its prompt, and adds the guard's six hook entries to the local settings file Claude Code reads (the main checkout's in a linked worktree), with the absolute path of `gauntlet-next`. Other keys and hooks stay. It lists the written paths in `info/exclude` and keeps a record of what it wrote under `~/.gauntlet/records/<repo-key>/installed.json`. An agent file edited since the last install stops it with exit code 3 unless `--force` is given; `--dry-run` prints the files and writes nothing. Non-Claude families/models (`--family gemini`, `--family gpt`, or matching `--model` prefixes) and other hosts (`--host codex` and the like) exit with 2 without writing local files: Gemini CLI, Antigravity, and Codex skip `install-agents`, load role prompts with `gauntlet prompt <role>` (or `gauntlet-next prompt <role>`), and run on `agent`-mode receipts via `gauntlet-next receipt record`.

After an update of Gauntlet, run `gauntlet-next install-agents` again with the same options in every clone and worktree, and restart the session: the agent files hold a copy of the role prompts, so until then the subagents run on the old ones.

## Models for each role

No skill names a model. A skill names a role, and `gauntlet-next models` says which model and which effort that role runs on. The answer depends on the model family of the session, so a session on one vendor's model gets that vendor's models for its subagents.

| Role | Runs |
|---|---|
| `plan` | The Planner |
| `plan_review` | The Plan Reviewer |
| `code` | The Coder and QA |
| `review` | The Code Reviewer and the Verifier |

The Verifier has no role of its own: it uses `review`. QA uses `code`.

```
gauntlet-next models (--model <id> | --family <name>) [--host <host>] [--json]
gauntlet-next models --check [--host <host>]
```

| Option | Meaning |
|---|---|
| `--model <id>` | The model ID of the session. The family is the one whose prefix starts the ID (`claude-`, `gpt-`, `gemini-`), the longest prefix when several do |
| `--family <name>` | The family by its name, for a session whose model ID does not start with the prefix. Together with `--model` it is taken as long as the ID does not start with the prefix of another family: then the two disagree and the command exits with 2 |
| `--host <host>` | Add each role in the form that host takes it. See [Hosts](#hosts) |
| `--json` | Print one JSON object instead of one line per role |
| `--check` | Compare the models with the list each host prints. See [Checking the models against a host](#checking-the-models-against-a-host) |

Without `--model` and `--family` the command exits with 2 and asks for the model ID of the session.

The case of a family's name and of a prefix does not count, on the command line and in both files: `--family Acme`, `--model ACME-small-2` and a table `[families.Acme]` all mean the family `acme`, and the output names it in lower case.

The examples below show an invented family `acme` in place of a real one, because this page names no model.

```
$ gauntlet-next models --model acme-small-2
plan: model=acme-large effort=high source=default
plan_review: model=acme-large effort=high source=default
code: model=acme-small effort=medium source=default
review: model=acme-large effort=high source=default
next: give each subagent the model and the effort of its role; where the host cannot set them, keep the session model and say so
```

With `--json`:

```json
{"family": "acme", "roles": {"plan": {"model": "acme-large", "effort": "high", "source": "default"}, "plan_review": {"model": "acme-large", "effort": "high", "source": "default"}, "code": {"model": "acme-small", "effort": "medium", "source": "default"}, "review": {"model": "acme-large", "effort": "high", "source": "default"}}, "notes": []}
```

`source` says where the role's values came from: `default` for the built-in file, `user` when the developer's file set the model or the effort, and `inherit` when the role has no model. `notes` holds what the agent has to know about the host, and is empty without `--host`.

### Defaults and the developer's own values

The built-in configuration lives in `src/gauntlet/core/models.toml`, which ships inside the package. Built-in families (`claude`, `gpt`, `gemini`) register their model-ID prefixes and default every role to `inherit` (keeping the session model) with per-role efforts from `[inherit]` (`medium` for `plan` and `plan_review`, `high` for `code` and `review`), so built-in defaults never go stale as vendors release new models. A reviewer may run on the model its family codes on: its independence comes from its fresh context. Adding a family or host is a change to that file and to no code.

A developer pins or overrides any role's model or effort in `~/.gauntlet/models.toml`, which has the same shape. Each value is replaced on its own: the file below pins the model `review` runs on (keeping its effort), lowers the effort of `code` (keeping `inherit` or its configured model), and leaves `plan` alone. `plan_review` follows `review` here, as described below.

```toml
[families.acme.review]
model = "acme-next"

[families.acme.code]
effort = "low"
```

| Key | Value |
|---|---|
| `families.<family>.prefix` | What the model IDs of the family start with |
| `families.<family>.<role>.model` | The model ID of the role |
| `families.<family>.<role>.effort` | `low`, `medium` or `high` |
| `inherit.<role>` | The effort of a role that has no model: `low`, `medium` or `high` |
| `hosts.<host>.*` | The form of a host. See [Hosts](#hosts) |

`<role>` is `plan`, `plan_review`, `code` or `review`. As a key of this file `qa` is another name of `code`, and `verifier` of `review`. A repository cannot set any of this: `.gauntlet.json` refuses a key named `model` or `models`.

`plan_review` is newer than the other roles, and a file written before it sets `review` for both reviewers. So where the developer's file sets the `model` or the `effort` of `review` in a family and neither value of `plan_review` in that family, `plan_review` takes the whole `review` cell of that family, model and effort, and its `source` is `user`. As soon as the file sets any `plan_review` value of the family, `plan_review` stands alone and its values replace the built-in ones one at a time, like those of every other role. With the file below both reviewers of `acme` run on `acme-next`; adding `[families.acme.plan_review]` with `effort = "medium"` would give the Plan Reviewer its built-in model at medium effort and leave the Code Reviewer on `acme-next`.

```toml
[families.acme.review]
model = "acme-next"
```

The developer's file is never ignored in part. The command exits with 2 and names the file, the key and the correction when the file is not TOML or cannot be read, when a key is none of the above or names no role, when an effort is none of the three, when a model or prefix is not a name of at most 200 letters, digits and `. _ : / @ + - [ ]`, when a value looks like a credential, and when a value is set twice: under both names of a role, or for one family in two cases. A text of more than 500 characters is never shown in a message, `[<number> characters, not shown]` stands in its place.

```
gauntlet-next: ~/.gauntlet/models.toml: "families.acme.review.effort" must be one of low, medium, high, not "max"
next: correct "families.acme.review.effort" in ~/.gauntlet/models.toml, then run the same command again
```

### A session without defaults

When the prefix of `--model` names no family, or the family has no model for a role, the role's model is `inherit`: its subagent keeps the model of the session. The effort is the one under `[inherit]`: medium for `plan` and `plan_review`, high for `code` and `review`. `plan_review` takes the effort of `inherit.review` by the same rule as in a family: when the developer's file sets `inherit.review` and not `inherit.plan_review`. A `review` set under `[inherit]` never replaces a value that a family sets for `plan_review`. The command exits with 0, because a story never stops for a model name, and the `next:` line says to keep the session model.

```
$ gauntlet-next models --model other-9
plan: model=inherit effort=medium source=inherit
plan_review: model=inherit effort=medium source=inherit
code: model=inherit effort=high source=inherit
review: model=inherit effort=high source=inherit
next: keep the session model for every subagent and say so: the prefix of the model "other-9" names no family with defaults (the families with defaults are claude, gpt, gemini)
```

With `--json`, `family` is `null` when no prefix matched.

### Hosts

Each host takes the model and the effort of a subagent in its own way. `--host <host>` adds that form to every role: as `host` in the JSON object, and after a `|` in the line of the role.

| Host | `host` holds |
|---|---|
| `claude-code` | `model` and `effort` |
| `codex` | `model` and `model_reasoning_effort` |
| `gemini-cli` | `model` only. The host has no effort setting, and `notes` says so |
| `antigravity` | `model`: the model ID with the effort as its suffix, `<model>-<effort>` |

```
$ gauntlet-next models --family acme --host codex
plan: model=acme-large effort=high source=default | codex: model=acme-large model_reasoning_effort=high
plan_review: model=acme-large effort=high source=default | codex: model=acme-large model_reasoning_effort=high
code: model=acme-small effort=medium source=default | codex: model=acme-small model_reasoning_effort=medium
review: model=acme-large effort=high source=default | codex: model=acme-large model_reasoning_effort=high
```

With `--json` the same form is the `host` of each role, such as `"host": {"model": "acme-small", "model_reasoning_effort": "medium"}` for `code`. Without `--host` a role has no `host`.

A role that keeps the session model sets no model on the host: its `host` holds the effort alone, or is the empty object `{}`. A host the files do not name exits with 2 and lists the ones they do.

A host can name the families it runs: of the built-in hosts, `claude-code` runs `claude` only and `antigravity` runs `claude` and `gemini`. For a family that is not among them the roles get no form of the host: with `--json` the `host` of each role is `null`, `notes` says so (a `note:` line without `--json`), and the `next:` line says to keep the session model:

```
$ gauntlet-next models --family acme --host antigravity
plan: model=acme-large effort=high source=default
plan_review: model=acme-large effort=high source=default
code: model=acme-small effort=medium source=default
review: model=acme-large effort=high source=default
note: antigravity does not run the models of the family acme (it runs claude, gemini): its subagents keep the session model
next: keep the session model for every subagent and say so: antigravity does not run the models of the family acme
```

Hosts are data in the same two files:

| Key | Value |
|---|---|
| `hosts.<host>.model` | The name of the setting a subagent's model goes into |
| `hosts.<host>.effort` | The name of the setting its effort goes into. A host without it and without `effort_suffix` has no effort setting |
| `hosts.<host>.effort_suffix` | One of `. _ : / @ -`: the effort is joined to the model ID with it |
| `hosts.<host>.models_command` | The command that prints the models the host offers, as a list of words of at most 200 characters. Its output holds one model per line, the ID first |
| `hosts.<host>.families` | The families the host runs. `--host` gives a form for these only, and `--check` compares only these. A host without it runs every family |

### Checking the models against a host

A default goes stale when a host stops offering the model. `gauntlet-next models --check` runs the `models_command` of every host, or of the one named with `--host`, and looks up the model of every role, in the form the host lists it, the developer's own values included. It prints one line per host, or one per missing model:

```
SKIP claude-code: it has no command that prints its models, so nothing was compared
SKIP codex: it has no command that prints its models, so nothing was compared
SKIP gemini-cli: it has no command that prints its models, so nothing was compared
FAIL antigravity: acme code: 'acme-small-medium' (acme-small at medium, source default) is not in the list 'agy models' printed; set another model for the role in ~/.gauntlet/models.toml
next: tell the user which models antigravity no longer offers, and put a model it does offer into ~/.gauntlet/models.toml for each role named above; then run gauntlet-next models --check again (hosts checked: 1 of 4, skipped: 3)
```

| Line | When |
|---|---|
| `PASS` | The list of the host holds the model of every role of the families it runs |
| `FAIL` | A model is missing from the list. Or the list could not be read: the command exited with another code than 0, printed no model, printed more than 1 MiB, could not start, or did not answer within 60 seconds. A command that is too slow or prints too much is stopped with everything it started |
| `SKIP` | The host has no `models_command`, its program is not installed, or no role has a model in the families it runs. A skipped host is not confirmed |

A host may not offer every built-in model of a family it runs: then `--check` fails for the roles whose model it does not list, and the remedy is the one the `FAIL` line names, a model the host does offer for each of those roles in `~/.gauntlet/models.toml`. A session on that host gets the built-in model until then.

Of the built-in hosts only `antigravity` has such a command, `agy models`. What a host prints is shown with credentials replaced by `[redacted]`. A list is complete once its command has exited: a process the command left behind is not waited for, even when it still holds the output open. `--check` takes no other option than `--host`.

Not every built-in value is confirmed against its host yet. `agy models` confirms the model IDs of the two families Antigravity runs. These are still open and are checked before the first release:

- the model IDs of the GPT family;
- the form Codex and Gemini CLI take the model of a subagent in;
- how a subagent of Antigravity takes its effort. The `agy` command has an `--effort` flag of its own, so the model ID with the effort as its suffix is confirmed as an ID of the list and not yet as what a subagent reads.

Exit codes of `gauntlet-next models`: `0` when the roles were printed, also when every role keeps the session model, and for `--check` when no checked host lacks a model, also when every host was skipped; `1` for `--check` when a model is missing or a list could not be read; `2` for a wrong command line, an unknown host and a wrong `~/.gauntlet/models.toml`. The `next:` line of `--check` counts the hosts that were checked and the ones that were skipped.

## The repository scan

`gauntlet-next init-scan` lists what a repository holds, so that the setup skill starts from facts and not from guesses. It reads the files git tracks, without the ones inside a `node_modules` or `.venv` folder, runs two lint tools over them to count what a recommended rule set would find, and changes no file of the checkout.

```sh
gauntlet-next init-scan --json
```

| Option | Meaning |
|---|---|
| `--json` | Print one JSON object instead of a line per fact |
| `--probe-timeout <seconds>` | The time each [lint probe](#lint-probes) gets, a whole number of seconds (default: 60) |

With `--json` the command prints one object with these keys. Without it, it prints one line for each value and for each entry of a list, with the keys that lead to it joined by dots in front, as in `git.defaultBranch: main`.

| Key | What it holds |
|---|---|
| `head` | The commit `HEAD` is on, `null` in a repository without a commit |
| `languages` | One entry for each language with tracked files, the one with the most files first: `language`, `files`, and the count for each of its `extensions` |
| `packageManagers` | One entry for each package manager the repository shows signs of, with the `evidence`: its lock file, or the `packageManager` field of a `package.json`. Two managers are both listed |
| `manifests` | Every `package.json`, `pyproject.toml` and `requirements*.txt` with its `path`, the `name` it gives the package and the names of the `dependencies` it declares (`null` when the file does not parse) |
| `workspaces` | For each file that declares workspaces (`workspaces` in a `package.json`, a `pnpm-workspace.yaml`, `[tool.uv.workspace]` in a `pyproject.toml`): its `path`, the `globs` as written, and the manifests of the `members` they match |
| `scripts` | For each of `test`, `lint`, `types`, `coverage` and `bench`, the commands of the repository that may be that check, and under `start` the ones that may start its app. See [Script candidates](#script-candidates) |
| `promptFiles` | Every tracked `CLAUDE.md`, `AGENTS.md` and `GEMINI.md`, in any folder, with its number of `lines`. A file that is a link has `linkTo` |
| `git` | How the repository uses git and pull requests. See [Git facts](#git-facts) |
| `hooks` | One entry for each pre-commit hook the repository has, and whether it runs tests or type checks. See [Pre-commit hooks](#pre-commit-hooks) |
| `linters` | The lint tools the repository already has (ESLint, oxlint, ruff, ast-grep, Biome, flake8, pylint): the `configs` found for each, and the manifests it is `declaredIn` |
| `probes` | What a short, recommended rule set of oxlint and of ruff finds in the code today. See [Lint probes](#lint-probes) |
| `unread` | The files a fact needed and that could not be read or parsed, each with the `reason` |

Every text the scan repeats from a file or from git has its secrets replaced by `[redacted]` and is otherwise shown as it is written, so `NODE_ENV=test jest` stays that command. These count as a secret:

- a credential of a known format, such as a GitHub token or a private key;
- the password in a URL, of any length and also after an empty user name, as in `redis://:pw@cache`;
- the value after a name that says secret, set with `=` or with a colon and a space: a name that holds `password`, `passwd`, `pwd`, `secret`, `token`, `credential`, `api_key`, `private_key` or `access_key`, and one that ends in the word `pass` and is set with `=`, such as `DB_PASS=`;
- the word after an option whose name ends that way, as in `--password hunter2`;
- what follows `Bearer`, and `Basic` in an `Authorization` header;
- the password that `curl` gets with `-u user:password`;
- the value of an environment variable that looks random: 20 or more letters and digits.

A placeholder and a reference such as `TOKEN=$TOKEN` are no secrets, and neither is a URL without a password, such as `https://user@host/x` or `git@github.com:org/repo.git`. What a lint tool printed when it failed is a log: there the value of every environment variable is hidden as well. A password that a command takes in a form of its own, such as `mysql -phunter2`, is not found.

The exit code is `0` when the scan ran, also when a file could not be read, a lint probe could not run or no test command was found: the `next:` line then says so, and a repository without a test suite is something to tell the user, never a failure. It is `2` for a wrong option and outside a git checkout.

### Script candidates

The scan looks for the commands a repository already has in four kinds of place, and reports each one with its `name`, its `command` line, the `path` of the file and the `source`:

| Source | What is read |
|---|---|
| `package.json scripts` | Each script of every `package.json` |
| `pyproject.toml [tool.<table>]` | The tasks of `[tool.poe.tasks]`, `[tool.pdm.scripts]`, `[tool.taskipy.tasks]` and `[tool.hatch.envs.<env>.scripts]`. A `[tool.pytest]`, `[tool.ruff]`, `[tool.mypy]`, `[tool.pyright]` or `[tool.coverage]` table also gives the plain command of its tool, such as `pytest`, or `uv run pytest` when a `uv.lock` lies beside the `pyproject.toml` or in a folder above it |
| `Makefile target`, `justfile recipe` | Each target with the lines of its recipe |
| `CI step` | Each command line of a `run`, `script` or `command` step in the files of GitHub Actions, GitLab CI, CircleCI, Azure Pipelines, Bitbucket Pipelines and Buildkite. The `name` says where the step is, as in `jobs.test.steps[2]: Unit tests`. A step that YAML aliases repeat is read once, where it stands first |

A command is a candidate for a kind when its name or its command line holds a word of that kind: a script named `test:unit`, a line that runs `vitest`, `tsc` or `ruff check`. A command that fits two kinds, such as `vitest run --coverage`, is listed under both. A script that only prints, a command that installs packages and a formatter are no candidates.

The kind `start` holds the commands that may start the app, which a check of the user interface needs: a script named `start`, `dev`, `serve` or `preview`, or a line that runs one of those or `nodemon`, `uvicorn`, `gunicorn` or `runserver`.

A script that watches for changes never ends, so it is no candidate for a check. It can still be a `start` candidate. Whether a script watches is read from its command line, never from a path among its arguments:

- `--watch` or `--watchAll`, unless set to `false`;
- `-w` after `tsc`, `vue-tsc`, `vitest`, `mocha`, `ava`, `webpack` or `rollup`. For jest `-w` is the number of workers, and for npm and pnpm it names a workspace, so `jest -w 4` and `npm test -w web` do not watch;
- the subcommands `vitest watch`, `vitest dev`, `tsx watch`, `turbo watch` and `nx watch`;
- a program that only watches: `nodemon`, `chokidar`, `onchange`, `watchexec`, `tsc-watch` or `npm-watch`.

The name of a script decides in one case only: a name with the part `watch` between colons, such as `test:watch`, is a watch script whatever its command is. `test:watch-service` is not.

`vitest` is a special case: it runs once when no terminal is attached and watches when one is. So a script that runs it without `run`, `--run`, `--no-watch` or a `CI` variable set in the command stays a test candidate and carries a `note` that says to add `--run`.

The scan never chooses. When a repository has two test scripts, both are listed, the ones of the files nearest the root first and the CI steps last. A kind lists its first 20 candidates, and `scripts.leftOut` counts the others by kind, as in `{"test": 4}`. The setup skill runs each candidate once before it writes one into `.gauntlet.json`.

### Git facts

| Key of `git` | What it holds |
|---|---|
| `hooksPath` | What git's `core.hooksPath` setting holds, `null` when it is not set |
| `defaultBranch` | The branch `origin/HEAD` names, `null` when the clone does not have it set (`git remote set-head origin --auto` sets it) |
| `currentBranch` | The branch `HEAD` is on, `null` when it is on none |
| `branches` | The `prefixes` in use, each with the number of `branches` that start with it, as in `feat/cart`. The names come from the local branches, the branches of `origin` and the branches that merge commits name, without the default branch. `read` is how many names there were and `unprefixed` how many have no `/` |
| `commitSubjects` | How the last 100 commits that are no merges write their subject. `read` is how many there were, and each of `styles` has the `style`, the number of `commits`, the `share` of them from 0 to 1 and one `example`. The styles are `conventional` (`fix(cart): round the total`), `ticket` (`SHOP-12 Add refunds`) and `sentence` (anything else) |
| `prTemplates` | Each pull-request template (`pull_request_template.md` in the root, in `docs/` or in `.github/`, and the files of a `PULL_REQUEST_TEMPLATE/` folder) with its `path` and its Markdown `headings` as written |

### Pre-commit hooks

The scan reads the repository's own pre-commit hook in each form it knows, and lists one entry for each that is there:

| `kind` | What is read |
|---|---|
| `husky` | The lines of `.husky/pre-commit`, and the `husky.hooks.pre-commit` command of the root `package.json` that husky 4 reads |
| `pre-commit` | The hooks of `.pre-commit-config.yaml` that run at commit: their `id`, `entry` and `args` |
| `lefthook` | The `run` lines of the `pre-commit` part of `lefthook.yml`, `lefthook.yaml` or `lefthook.toml`, each once however often YAML aliases repeat it |
| `core.hooksPath` | The `pre-commit` file in the folder that git's `core.hooksPath` setting names, when that folder lies inside the checkout. `git.hooksPath` holds the setting |

```json
{
  "kind": "husky",
  "path": ".husky/pre-commit",
  "runsTests": true,
  "runsTypes": false,
  "evidence": [
    {"runs": "tests", "line": "pnpm run verify", "lineNumber": 3, "via": "package.json script verify: vitest run"}
  ]
}
```

`runsTests` and `runsTypes` are `true` with the lines that show it in `evidence`, or `false`. A hook line that starts a script of the root `package.json`, or lint-staged, is judged by what that runs, and `via` names it. When a hook cannot be judged, the entry has `unknown` with the reason and the answers it could not give are `null`: the hook file or the lint-staged configuration could not be read, the lint-staged configuration is a script, or `core.hooksPath` leads out of the checkout. A repository without a pre-commit hook has an empty `hooks` list.

### Lint probes

Setup proposes a dozen oxlint rules and a dozen ruff rules that catch real defects, not style: a duplicate key, a comparison with `NaN`, a mutable default argument, an undefined name. The probe counts how many hits each of them has today, so that the user sees the cost of a rule before confirming it. The two sets are the constants `OXLINT_RULES` and `RUFF_RULES` in `src/gauntlet/setup/scan_probe.py`.

Each tool runs once over the tracked files of its languages with exactly those rules switched on. The repository's own lint configuration cannot change the result: ruff runs with `--isolated`, and oxlint with an empty configuration file from a temporary folder, without nested configurations and ignore files. No file is fixed and no cache is written. oxlint is taken from `node_modules/.bin` and then from `PATH`, ruff from `PATH` and then from `.venv/bin`. Neither is downloaded.

```json
"probes": {
  "oxlint": {
    "status": "ok",
    "program": "/repo/node_modules/.bin/oxlint",
    "files": 212,
    "rules": [
      {"rule": "eslint/no-debugger", "hits": 3, "files": 2},
      {"rule": "eslint/use-isnan", "hits": 0, "files": 0}
    ],
    "notParsed": {"files": 1, "first": ["src/broken.ts"]},
    "recommended": ["eslint/no-debugger", "eslint/use-isnan"]
  },
  "ruff": {
    "status": "unavailable",
    "reason": "ruff is not installed (install it with uv tool install ruff, or pip install ruff)",
    "recommended": ["B006", "B012"]
  }
}
```

| `status` | Meaning |
|---|---|
| `ok` | The tool ran. `rules` has one entry for each recommended rule, also the ones without a hit: `hits`, and the number of `files` that have one. `files` is how many files the tool was given, and `notParsed` counts the files it could not parse or could not read, such as a file that is not UTF-8, and names the first ten |
| `skipped` | The repository tracks no file for the tool, and `reason` says so |
| `unavailable` | There are no counts, and `reason` says why: the tool is not installed, it printed no diagnostics, it does not know one of the rules, or it did not finish within the time limit. `output` holds the start and the end of what it printed |

A tool that could not answer is never shown as a tool without hits: an `unavailable` entry has no `rules`. Every entry names the `recommended` rules, so they can be proposed without counts.

## The freshness check

Setup describes a repository at one commit: its commands, its rules and the notes in `.gauntlet/setup.md`. `gauntlet-next check-freshness` tells the agent that plans a story whether that description is still good, and which files changed since. It only reads: it writes no file in the checkout or in the git folder, so `git status` is the same before and after.

```sh
gauntlet-next check-freshness --json
```

**The scanned commit and the setup commit.** Setup scans the code at one commit and names it on line 1 of `.gauntlet/setup.md`, with its full SHA (40 characters, or 64 in a SHA-256 repository), either inside a comment or as the first word of the line:

```markdown
<!-- scanned: 3f2c9a1b6d4e8f70a1b2c3d4e5f60718293a4b5c -->
```

Setup then commits that file together with whatever else it wrote. The commit that brought the SHA into `.gauntlet/setup.md` is the setup commit, and the check counts from it: the changed files are the ones that differ between the setup commit and `HEAD`, and the age of setup is the time since the setup commit was made. So what setup itself committed is no change, and setup that ran today on old code is not old. A later edit of the notes that keeps line 1 does not move the setup commit. While `.gauntlet/setup.md` is new or changed and not committed yet, setup has no commit: the check then counts the files from the scanned commit and the age from the time the file was written.

Setup should therefore commit `.gauntlet/setup.md` last, or in one commit with everything else it writes. A lint configuration that setup commits after the setup commit reads as a change a developer made.

A setup run that changed no tracked file runs `gauntlet-next record-scan` (or `gauntlet-next record-scan --json`) to atomically record itself in `<git-common-dir>/gauntlet/last_scan` instead: the SHA of the commit it scanned as the first word and, after it, the time it ran as an ISO 8601 time such as `2026-12-15T09:30:00Z` (UTC when it names no zone). Without a time, the time the file was written counts. That commit is used in place of the setup commit when it is the setup commit or comes after it in history and leads to `HEAD`, and the age is then the time since that scan. A record that names anything else is left unused, and `lastScan.reason` says why. So is a record whose time lies in the future, because it would make setup look younger than it can be.

When the time setup itself ran lies in the future, as after a commit made with a wrong clock, its age cannot be known: `ageDays` is `null`, and changed source files make setup stale as they do for an old setup (rule `setup-age-unknown`).

**The state** is one of three:

| State | When |
|---|---|
| `missing` | The checkout has no `.gauntlet/setup.md` |
| `stale` | A manifest or a tool configuration changed since the setup commit (rule `config-changed`). Or source files changed and setup ran more than `setupMaxAgeDays` days ago (rule `sources-changed-past-max-age`), or at a time that lies in the future (rule `setup-age-unknown`). Or the scanned commit does not lead to `HEAD` (rule `history-rewritten`) or is not in the repository (rule `setup-commit-unknown`), as after a rebase or in a shallow clone |
| `fresh` | Anything else |

A manifest or tool configuration is a `package.json`, a `pyproject.toml`, a `requirements*.txt`, the lock file of a package manager, a git hook file (`.husky/`, `lefthook.*`, `.pre-commit-config.yaml`, `.lintstagedrc*`), or one of the lint, format, type, test, coverage and CI files that [`checks-unchanged`](#anti-cheat-checks) protects, such as `eslint.config.*`, `ruff.toml`, `tsconfig*.json`, `vitest.config.*`, `pytest.ini` and `.github/workflows/`. A source file is a file with an extension in `sourceExts`. Any other file, such as a document, never makes setup stale.

**The changed files** are every file that differs between the setup commit and `HEAD`, a renamed file once under its new name.

What only the `gauntlet-setup` and `gauntlet-retro` skills write is always left out and never makes setup stale, also when it changes after the setup commit: `.gauntlet.json`, everything in `.gauntlet/`, `sgconfig.yml` and the rule folders it names.

What setup writes among the files a developer keeps on changing is setup's own only in the commits setup made. Those commits lie before the setup commit, so they are not compared at all. After the setup commit, a new or edited `eslint.config.*`, `.oxlintrc*`, `ruff.toml` or hook file is a changed tool configuration, and so is a `package.json` or `pyproject.toml` with another `eslintConfig`, `lint-staged`, `husky` key, `prepare` script or `[tool.ruff]` table.

While `.gauntlet/setup.md` is not committed yet, the commits after the scanned commit may be the ones setup made. Only then these are left out as well:

- the configuration files of oxlint, ruff and ESLint, and the git hook files;
- a `package.json` that both commits hold and that differs only in its `eslintConfig`, `lint-staged` or `husky` key or in its `prepare` script;
- a `pyproject.toml` that both commits hold and that differs only in its `[tool.ruff]` tables.

Any other change to a manifest counts there too, such as a new dependency or another test script, and so does a manifest that is new, removed, renamed or does not parse.

With `--json` the command prints one object:

```json
{
  "state": "stale",
  "head": "9d0c…",
  "scannedCommit": "3f2c…",
  "setupCommit": "71ab…",
  "setupSource": ".gauntlet/setup.md",
  "setupCommitDate": "2026-12-10",
  "ageDays": 5.0,
  "setupMaxAgeDays": 3,
  "stale": [
    {
      "rule": "sources-changed-past-max-age",
      "detail": "2 source files changed and setup is 5.0 days old, more than setupMaxAgeDays (3)",
      "files": ["src/basket.ts", "src/orders.ts"]
    }
  ],
  "changed": [
    {"path": "docs/orders.md", "status": "added", "kind": "other"},
    {"path": "src/basket.ts", "status": "renamed", "kind": "source", "from": "src/cart.ts"},
    {"path": "src/orders.ts", "status": "modified", "kind": "source"}
  ],
  "lastScan": null
}
```

| Key | Meaning |
|---|---|
| `state` | `fresh`, `stale` or `missing` |
| `head` | The commit `HEAD` is on |
| `scannedCommit` | The commit that setup scanned last: the one on line 1 of `.gauntlet/setup.md`, or the one of `last_scan` when that record is used |
| `setupCommit` | The commit the changed files are counted from: the setup commit, the scanned commit while `.gauntlet/setup.md` is not committed, or the commit of `last_scan`. `null` when setup is stale because the scanned commit cannot be compared with `HEAD` |
| `setupSource` | The file that decided it: `.gauntlet/setup.md` or `last_scan` |
| `setupCommitDate` | The day setup ran, in UTC: the day the setup commit was made, the file was written or the recorded scan ran |
| `ageDays` | Days since then, to one decimal. `null` when that day lies in the future |
| `setupMaxAgeDays` | The age limit in use, from `.gauntlet.json` or the default |
| `stale` | One entry for each rule that makes setup stale, with the files behind it. Empty when setup is fresh |
| `changed` | The changed files, sorted by path. `status` is `added`, `modified`, `deleted` or `renamed` (then `from` holds the old path), and `kind` is `config`, `source` or `other`. `null` when the setup commit could not be compared with `HEAD`. A secret in a file name is shown as `[redacted]`, as in [the scan](#the-repository-scan) |
| `lastScan` | `null` without a `last_scan` file, else its `sha`, whether it was `used`, and the `reason` when it was not |

When setup is `missing`, every key but `state` and `setupMaxAgeDays` is `null` or empty. Without `--json` the command prints the state on the first line, then one line for each rule and for each changed file.

The exit code is `0` for all three states: a story goes on with stale setup after the user was told, and the `next:` line says what to do for each state. The exit code is `2` when line 1 of `.gauntlet/setup.md` names no full commit SHA or the file cannot be read, when `.gauntlet.json` is wrong, in a repository without a commit, or outside a git checkout.

## Onboarding with gauntlet-setup

Use the `gauntlet-setup` skill (`skills/gauntlet-setup/SKILL.md`) to onboard a repository for the first time or to refresh a stale setup without guesswork:

- **First-time setup (`missing`):** Run `gauntlet-next check-freshness --json`, then `gauntlet-next init-scan --json` to gather tracked languages, manifests, scripts, hooks, linters, and lint probes. Prove each candidate command live (`pytest` with `--junitxml={out}` and `--continue-on-collection-errors`, or Vitest/Jest JSON output to `{out}`), review zero-hit lint probes with user confirmation before risky edits, write `.gauntlet.json` and `.gauntlet/setup.md` (with `<!-- scanned: <HEAD> -->` on line 1), run `gauntlet-next exclude-local`, on Claude Code only run `gauntlet-next install-agents --model <id>` (or `--family <name>`) while Gemini CLI, Antigravity, and Codex skip `install-agents` and use `agent`-mode receipts via `gauntlet-next receipt record`, commit `.gauntlet/setup.md` last, and verify with `gauntlet-next check-freshness --json` and `gauntlet-next gate --fast` on a story branch.
- **Stale refresh (`stale`):** When `gauntlet-next check-freshness --json` reports `stale`, inspect `stale` and `changed`. If `.gauntlet.json`, linters, and `.gauntlet/setup.md` still match the repository, run `gauntlet-next record-scan` (or `--json`) to atomically update `<git-common-dir>/gauntlet/last_scan` across main checkouts and linked worktrees while keeping `git status` clean; otherwise update the affected setup files and commit `.gauntlet/setup.md` last.

## Console UX & styling

On an interactive coloured terminal, `gauntlet-next` renders a compact Armored Cat-Knight on horseback speech card on `stderr` so `stdout` stays clean and parseable:

- **Live progress & morph:** Long-running commands (`gate`, `init-scan`, `sabotage`) animate one width-clamped galloping Cat-Knight card in place on `stderr` (pausing cleanly around `stdout` check lines and scan output) and morph it into the final standing-horse verdict card on completion. Fast branded commands (`retro`, `approve`, `lock`, `episode`, `attempt`, `clock`, `spike`, `check-freshness`, `record-scan`) render one closing card.
- **3-tier visual hierarchy:** Bold Vermilion (`#EE5A36` on `COLORTERM=truecolor|24bit`, else bold bright red) top header showing only the active phase and verdict (omitting non-verdict `OK` while showing `PASS`, `FAIL`, `ASK`, and `ERROR`); bold bright cyan `WORKING:` status while running and bold bright white `👉 NEXT:` (or bold bright yellow `👉 YOUR ACTION:` on `ASK`); and dim rail borders and secondary stats (`✓ N passed · M failed`).
- **Setup phase branding:** `init-scan`, `check-freshness`, and `record-scan` render under the `🛠️` Setup phase on interactive TTYs while keeping `stdout` pure plain facts, freshness lines, or scan records.
- **`GAUNTLET_STYLE` modes:**
  - `hybrid` (default): live galloping Cat-Knight card on `gate`, `init-scan`, and `sabotage`; static Cat-Knight card on fast branded commands.
  - `box`: live or static open-right rail ending in `╰───`, omitting the Cat-Knight horse mascot.
  - `mascot`: keeps live animation inactive, printing a single-line opening banner plus the static closing Cat-Knight card.
  - `plain`: single-line `[GAUNTLET | CLI | ...]` strips plus `next:` with zero ANSI, emojis, or live redraws.
- **Automatic fallbacks:** Non-TTY pipes, `--json`, `gate --hook`, `NO_COLOR`, `TERM=dumb`, and `receipt record` disable ANSI and live redraws automatically. Non-UTF-8 / ASCII terminals degrade rails and emojis to pure ASCII (`U+FE0F`-safe) with zero encoding errors.

## Reporting issues & diagnostics

Found a bug in `gauntlet-next`, a false positive in a gate check, or a recurring pattern surfaced by `gauntlet-next retro`? Open a structured report on GitHub via [the issue template chooser](https://github.com/kicoo7/gauntlet-next/issues/new/choose) using one of two forms:

- **Bug Report** (`.github/ISSUE_TEMPLATE/bug_report.yml`) — CLI crashes, gate check bugs, hook/guard issues, or skill failures.
- **Gauntlet Retro Finding / Lint-Rule Candidate** (`.github/ISSUE_TEMPLATE/gauntlet_retro_finding.yml`) — `gauntlet-next retro` Metric 1–10 anomalies, Metric 11 lint-rule candidates (`ruff:`, `oxlint:`, `ast-grep:`), or harness bugs.

**For humans and Gauntlet agents:** When a check or tool fails unexpectedly, or after `gauntlet-next retro` drafts an anomaly for user review, gather sanitized diagnostics with these exact commands (note: use `gauntlet-next version`, not a version flag):

| Diagnostic | Command or path |
|---|---|
| Gauntlet version | `gauntlet-next version` |
| Machine-readable gate run | `gauntlet-next gate --json` (or `--fast --json`) |
| Retro report & Metric 11 candidates | `gauntlet-next retro --json` |
| Setup freshness snapshot | `gauntlet-next check-freshness --json` |
| Repo configuration | `.gauntlet.json` |
| Story & gate logs | `<git-common-dir>/gauntlet/episodes.jsonl`, `<git-common-dir>/gauntlet/retro.jsonl`, `<git-common-dir>/gauntlet/gate-runs.json` (`.git/gauntlet/` in a normal clone) |
| Host hook & role records | `~/.gauntlet/records/<repo-key>/` |

**Secret redaction:** Never paste API keys, tokens, passwords, private keys, `.env*` files, or unredacted URLs into an issue. Replace sensitive values with `<redacted>` before submitting.

## Development

Requires Python 3.12 or newer and [uv](https://docs.astral.sh/uv/).

```sh
uv sync
uv run pytest
uv run ruff check .
uv run ruff format --check .
uv run pyright
```

### Syntax engine

`gauntlet.gate.ast_engine` reads source files for the checks of the gate. It parses them in-process with [tree-sitter](https://tree-sitter.github.io/tree-sitter/) and never starts `node` or any other program. [The baseline](#the-baseline) reads the tests and the imports of the base commit with it, the `no-skip-only`, `test-count` and `assertions-kept` checks read the changed test files with it, the `scenario-tests-locked` check finds the scenario tests with it (and locks them at their commit SHA), the `deps` check reads the imports of the checkout with it, the `crap` check the functions of the changed files and the `mutation` check makes its mutants with it.

| Extension | Grammar |
|---|---|
| `.py` | Python |
| `.js`, `.mjs`, `.cjs` | JavaScript, JSX included |
| `.ts`, `.mts`, `.cts` | TypeScript |
| `.tsx`, `.jsx` | TSX |

| Function | Gives |
|---|---|
| `functions(path, source)` | Every function, method, arrow function and lambda with its lines and McCabe complexity. The same rules count Python and TypeScript, so equivalent code scores the same |
| `imports(path, source)` | The module specifiers the file imports, with their lines |
| `resolve_imports(root, files)` | The imports that lead to a file inside `root`: relative paths, `paths` and `baseUrl` of the nearest `tsconfig.json` or `jsconfig.json`, workspace package names, and Python modules under the root or a `src` folder |
| `tests(path, source)` | The tests of a Jest, Vitest, pytest or unittest file: full name, lines, number of assertions, and whether the test is focused or skipped |
| `scenario_tests(path, source, scenario_id)` | The tests whose name holds the scenario id as a whole word |
| `body_hash(path, source, test)` | A hash of the test's syntax tree that whitespace, line breaks and comments do not change |
| `mutants(path, source, lines)` | One-place changes to the code on the given lines, never inside comments, text, types, decorators or assertions |

The caller passes the source text. Only `resolve_imports` reads files.

A file is never skipped. When a source does not parse cleanly, every function raises `ParseError`, which names the file and the line of the first syntax error. For an extension without a grammar they raise `UnsupportedFileError`. A check catches their base class and fails:

```python
try:
    found = ast_engine.functions(path, source)
except ast_engine.SyntaxEngineError as error:
    return ast_engine.failed_check("my-check", error)
```

## Sabotage proofs and pre-commit hook

`gauntlet-next sabotage` plants controlled violations in the repository's own tracked language and layout inside a throwaway worktree of `HEAD` and verifies that each covered gate check catches its defect without touching the checkout.

- **Covered checks:** `clean-tree`, `secrets`, `no-skip-only`, `no-suppressions`, `checks-unchanged`, `plan`, `plan-drift`, `part-size`, `test-count`, `assertions-kept`, configured `rules:<tool>` linters, `mutation`, and `unit-repeat`.
- **Unproved checks:** checks whose tool, enabled rule, base test file, or command is absent on this clone (or slow checks skipped on automatic gate runs) are named under `unproved` rather than counted as proved.
- **Not covered by sabotage:** `protected-files`, `plan-unchanged`, `scenario-tests-locked`, `branch-name`, `commit-format`, `pr-template`, `lint`, `types`, `test`, `coverage`, `crap`, `deps`, `deps-audit`, `scenarios`, and `bench` are listed explicitly under `notCovered` (and on the gate's `sabotage:` line). The `--only` checks `review-quotes` and `review-receipt`, as well as `test-isolation` and `role-receipts`, are neither probed by sabotage nor listed under `notCovered`.

The fast probes run automatically on a clone's first full `gauntlet-next gate` run (adding ~5–7 s on a ~5,300-file repository on the first run; cached thereafter) and are stored atomically by `(version, configHash)` under `<git-common-dir>/gauntlet/sabotage.json` with a SHA-256 corruption-check digest. Any change to `.gauntlet.json`, `sgconfig.yml`, custom rules, configured linter config files (such as `eslint.config.*`, `.eslintrc.*`, `oxlint.config.*`, `.oxlintrc.json`, `ruff.toml`, `pyproject.toml`), or the Gauntlet version re-proves the clone.

For a fast pre-commit check of staged blobs against `HEAD` (and `MERGE_HEAD` during merge commits), append this line to `.git/hooks/pre-commit` or `.husky/pre-commit`:

```sh
if [ "$(gauntlet-next hook-api 2>/dev/null)" -ge 2 ] 2>/dev/null; then gauntlet-next gate --hook; fi
```

`gauntlet-next hook-api` prints `2`, so teammates without `gauntlet-next` on `PATH` (or with an older binary that prints `1` and lacks `gate --hook`) pass the line silently while existing pre-commit hooks still run. `gauntlet-next gate --hook` preserves `GIT_INDEX_FILE` (so `git commit -a` and `git commit <path>` are checked accurately), rejects partially staged files, net-new suppressions, net-new focused tests, and net-new linter or `ast-grep` hits compared against `HEAD` (or merge-base plus each side's additions during merge commits) across renames. Note that when linting parent blobs from the repository root (for type-aware ESLint and `ruff` first-party imports), imports resolve against the current working tree rather than `HEAD`. If `.gauntlet.json` is invalid, `--hook` prints a warning to stderr and exits `0` rather than blocking the commit.
