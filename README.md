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
| `gauntlet-next gate [--base <ref>] [--only <check>] [--json]` | Runs the checks described under [The gate](#the-gate) on a story branch and prints one line per check. |
| `gauntlet-next rule verify <id>` | Checks a custom lint rule: its reason, its replacement and its test cases. See [Custom rules](#custom-rules). |
| `gauntlet-next rule retire <id>` | Deletes a custom lint rule and its test file. |
| `gauntlet-next hook-api` | Prints the hook API version. |
| `gauntlet-next version` | Prints the version. |

The other commands (`sabotage`, `approve`, `attempt`, `clock`, `lock`, `init-scan`, `check-freshness`, `checks`, `guard`, `stats`, `models`) are routed and answer "not built yet".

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
| `commands` | `{}` | The shell command lines the gate runs: `lint`, `types`, `test`, `scenarioTest`. See [The gate](#the-gate) |
| `sourceExts` | `[".ts", ".tsx", ".js", ".jsx", ".mjs", ".cjs", ".py"]` | File extensions of source files, for the `{files}` placeholder |
| `testGlobs` | `["**/*.spec.*", "**/*.test.*", "**/test_*.py", "**/*_test.py"]` | Path patterns of test files, for the `{tests}` placeholder |
| `linters` | `{}` | The lint tools whose rules must not get new hits: `eslint`, `oxlint`, `ruff`, `ast-grep`. See [The rules check](#the-rules-check) |

Keys Gauntlet does not know are kept. A value of the wrong type stops the command with a message that names the key. A key named `model` or `models` is refused: a repository never pins a model.

Local state such as statistics lives in `<git-common-dir>/gauntlet/`, so every worktree of a clone shares it. The local files Gauntlet writes under `.gauntlet/` in a checkout are listed in `<git-common-dir>/info/exclude`, never in `.gitignore`.

Throwaway trees live outside the repository, in `<cache>/gauntlet/trees/<repo-key>/<name>`. `<cache>` is `$XDG_CACHE_HOME` when it is set to an absolute path, else `~/.cache`, and `<repo-key>` is the first 12 characters of the SHA-256 of the clone's git directory path. They are not kept inside `.git`, because test runners such as Jest skip every file below a `.git` folder. A tool that looks in the folders above its working folder (for a configuration file, or for a `node_modules` that `depDirs` does not name) does not find the repository's own from inside a tree.

## The gate

`gauntlet-next gate` checks the work on a story branch against its base commit: the commit where the branch left `origin/<defaultBranch>`, or where it left `<ref>` with `--base <ref>`. It refuses to run on the default branch. It runs these checks in this order:

| Check | Passes when |
|---|---|
| `clean-tree` | No tracked file has uncommitted changes and no untracked file exists that git does not ignore |
| `lint` | `commands.lint` exits with 0 |
| `rules` | No changed file has more hits of a lint rule than its content on the base commit has |
| `types` | `commands.types` exits with 0 |
| `test` | `commands.test` exits with 0 |
| `scenarios` | Every scenario of the story plan has a test that fails on the base commit and passes now |

Each check prints one line on stdout: `PASS <name>: <detail>`, `FAIL <name>: <detail>` or `SKIP <name>: <reason>`. A failed command is followed by the last 40 lines of what it printed. A check without a configured command is skipped. Later checks still run after a failure, except `scenarios`, which is skipped when `lint`, `rules`, `types` or `test` failed.

`--only <check>` runs one check. `--json` prints one JSON object instead of the lines:

```json
{"ok": false, "base": "<sha>", "checks": [{"name": "lint", "status": "fail", "detail": "...", "output": "..."}]}
```

`status` is `pass`, `fail` or `skip`, and `output` is there only for a check that has output to show.

Exit codes: `0` no check failed, `1` at least one check failed, `2` wrong usage or environment.

### Commands

The commands come from `.gauntlet.json`. Each one is a shell command line that runs in the root of the repository. For a project tested with Jest:

```json
{
  "commands": {
    "lint": "npx eslint {files}",
    "types": "npx tsc --noEmit",
    "test": "npx jest",
    "scenarioTest": "npx jest --json --outputFile={out} --runTestsByPath {tests}"
  }
}
```

With Vitest, `scenarioTest` is `npx vitest run --reporter=json --outputFile={out} {tests}`.

A command line may hold these placeholders:

| Placeholder | Stands for |
|---|---|
| `{files}` | The changed files that still exist and whose extension is in `sourceExts` |
| `{tests}` | The changed files that still exist and match one of `testGlobs` |
| `{out}` | The path of a temporary file for the command's JSON report |

Changed means different from the base commit, uncommitted and untracked work included. File names come shell-quoted and separated by spaces, so write `{files}` without quotes of your own. A command that names `{files}` or `{tests}` is skipped when that list is empty. In `testGlobs`, `*` and `?` match inside one folder, `**` matches across folders, and a pattern is matched against the whole path from the root of the repository.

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

A tool that is not installed is left out, and the line says so with its install command: `PASS rules: ...; ran without ruff, which is not installed ('ruff' was not found, install it with ...)`. The default `ruff` and `ast-grep` commands also look in `.venv/bin` and `node_modules/.bin` before falling back to `PATH`, and the default `npx` commands count as not installed when the tool is neither in `node_modules/.bin` nor on the `PATH`, so `npx` never downloads it. A tool that prints no JSON, on either side, fails the check and shows the last 40 lines it printed. The check is skipped when `linters` is empty, when no changed file belongs to a configured tool, or when none of the tools is installed.

Because both sides are measured with the rules of today, a story may add a rule, make one stricter or bring in a tool's configuration, and still touch files that break the rule already: only the hits the story adds count. The tree is made from `HEAD`, so commit a configuration change before you run the gate.

Each tool's own root-level configuration file is left out of the files that tool gets: `eslint.config.*` and `.eslintrc.*` for ESLint, and `oxlint.config.*` for oxlint. Nested config-named files are measured, and kept at `HEAD` while ordinary files are rewound on the base side so a nested config change applies to both sides. A file whose base content does not parse is counted like any other: the tool reports the parse failure as its hit there.

### The scenarios check

The check reads the story plan in `.gauntlet/plan.md`, a local file that is never committed. Scenarios are the `Scenario:` and `Scenario Outline:` lines inside its fenced `gherkin` blocks, and each title starts with an id such as `S1`:

````markdown
```gherkin
Scenario: S1 — a discount code lowers the total

@passes-on-base
Scenario: S2 — a cart without a code keeps its total
```
````

A test belongs to scenario `S1` when its full name holds `S1` as a whole word: `S1 applies the code` and `cart [S1]` do, `S10` and `XS1` do not.

The gate runs `commands.scenarioTest` twice: in the checkout, and in a throwaway tree of the base commit that got the present version of every changed test file. Both runs write a report to `{out}` in the JSON shape that Jest (`--json`) and Vitest (`--reporter=json`) share. Only the reports count, the command's exit code does not.

- Every test of a scenario must pass now and fail on the base commit. A test file that does not load on the base commit counts as failing there.
- Every test of a scenario tagged `@passes-on-base` on the line above it must pass now and on the base commit. Use the tag for behaviour that exists already and must stay.
- A scenario without a test fails, and so does a story that changed no test file.

The check is skipped when there is no `.gauntlet/plan.md` or no `commands.scenarioTest`.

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

`rule verify` needs the `ast-grep` program to run the test cases and to count the hits. An `sg` program is used instead only when `sg --version` says it is ast-grep. Without the program, `rule verify` still names the problems it finds in the two files, then exits with 2 and the install command: `npm install --global @ast-grep/cli`, or `brew install ast-grep`.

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

`gauntlet.ast_engine` reads source files for the checks of the gate. It parses them in-process with [tree-sitter](https://tree-sitter.github.io/tree-sitter/) and never starts `node` or any other program. The checks listed under [The gate](#the-gate) do not call it yet.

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
