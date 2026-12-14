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
| `commands` | `{}` | The shell command lines the gate runs: `lint`, `types`, `test`, `scenarioTest`. See [The gate](#the-gate) |
| `sourceExts` | `[".ts", ".tsx", ".js", ".jsx", ".mjs", ".cjs", ".py"]` | File extensions of source files, for the `{files}` placeholder |
| `testGlobs` | `["**/*.spec.*", "**/*.test.*", "**/test_*.py", "**/*_test.py"]` | Path patterns of test files, for the `{tests}` placeholder |

Keys Gauntlet does not know are kept. A value of the wrong type stops the command with a message that names the key. A key named `model` or `models` is refused: a repository never pins a model.

Local state such as statistics lives in `<git-common-dir>/gauntlet/`, so every worktree of a clone shares it. The local files Gauntlet writes under `.gauntlet/` in a checkout are listed in `<git-common-dir>/info/exclude`, never in `.gitignore`.

Throwaway trees live outside the repository, in `<cache>/gauntlet/trees/<repo-key>/<name>`. `<cache>` is `$XDG_CACHE_HOME` when it is set to an absolute path, else `~/.cache`, and `<repo-key>` is the first 12 characters of the SHA-256 of the clone's git directory path. They are not kept inside `.git`, because test runners such as Jest skip every file below a `.git` folder. A tool that looks in the folders above its working folder (for a configuration file, or for a `node_modules` that `depDirs` does not name) does not find the repository's own from inside a tree.

## The gate

`gauntlet-next gate` checks the work on a story branch against its base commit: the commit where the branch left `origin/<defaultBranch>`, or where it left `<ref>` with `--base <ref>`. It refuses to run on the default branch. It runs these checks in this order:

| Check | Passes when |
|---|---|
| `clean-tree` | No tracked file has uncommitted changes and no untracked file exists that git does not ignore |
| `lint` | `commands.lint` exits with 0 |
| `types` | `commands.types` exits with 0 |
| `test` | `commands.test` exits with 0 |
| `scenarios` | Every scenario of the story plan has a test that fails on the base commit and passes now |

Each check prints one line on stdout: `PASS <name>: <detail>`, `FAIL <name>: <detail>` or `SKIP <name>: <reason>`. A failed command is followed by the last 40 lines of what it printed. A check without a configured command is skipped. Later checks still run after a failure, except `scenarios`, which is skipped when `lint`, `types` or `test` failed.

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
