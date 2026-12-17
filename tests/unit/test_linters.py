import json
import os
import shlex
import shutil
import sys
from collections.abc import Mapping
from pathlib import Path

import pytest

from gauntlet import config, gate, git_ops, linters
from gauntlet.linters import Hit
from tests.conftest import Repo, Result, RunCli, add_program, add_script, check_lines, trees
from tests.stories import caps_line, plan_text, write_plan

SAMPLES = Path(__file__).parents[1] / "samples" / "linters"
FAKE = Path(__file__).parents[1] / "fake_linter.py"
PROJECT = Path("/work/shop")

LOGS = 'console.log("one");\nconsole.log("two");\nconsole.log("three");\n'
PADDING = "export const cart = [];\nexport const prices = [];\nexport const total = 0;\n"
CONSOLE = "Unexpected console statement."
RUFF_INSTALL = "uv tool install ruff, or pip install ruff"
ESLINT_INSTALL = "npm install --save-dev eslint"
AST_GREP_INSTALL = "npm install --global @ast-grep/cli, or brew install ast-grep"


def fake(tool: str) -> str:
    return f"{shlex.quote(sys.executable)} {shlex.quote(str(FAKE))} {tool}"


def configure(repo: Repo, tools: Mapping[str, str | bool], **more: object) -> None:
    repo.write(".gauntlet.json", json.dumps({"linters": tools, **more}))


def publish(repo: Repo, files: dict[str, str]) -> None:
    """Put the files on main and on origin/main, so they are part of the base commit."""
    for name, text in files.items():
        repo.write(name, text)
    repo.commit("Add files to the base")
    repo.git("push", "origin", "main")


def story(
    repo: Repo, tools: Mapping[str, str | bool], files: dict[str, str], **more: object
) -> None:
    """A committed story branch with the lint tools configured and the files written."""
    repo.story_branch()
    configure(repo, tools, **more)
    for name, text in files.items():
        repo.write(name, text)
    repo.commit("Change the shop")


def configured(tool: str) -> str:
    """The stand-in tool with only the rules switched on that the file lint.rules lists."""
    return f"{fake(tool)} --config lint.rules"


def rules(run_cli: RunCli, repo: Repo) -> Result:
    return run_cli("gate", "--only", "rules", cwd=repo.root)


@pytest.fixture
def runs(tmp_path_factory: pytest.TempPathFactory, monkeypatch: pytest.MonkeyPatch) -> Path:
    """The file the stand-in lint tool lists its runs in."""
    log = tmp_path_factory.mktemp("log") / "runs.jsonl"
    monkeypatch.setenv("FAKE_LINTER_LOG", str(log))
    return log


def recorded(log: Path) -> list[tuple[str, list[str]]]:
    """(folder, arguments) of each run of the stand-in lint tool."""
    lines = log.read_text(encoding="utf-8").splitlines() if log.exists() else []
    return [(entry["cwd"], entry["arguments"]) for entry in map(json.loads, lines)]


def sample(tool: str) -> str:
    return (SAMPLES / f"{tool}.json").read_text(encoding="utf-8")


def test_the_gate_knows_the_tools_the_config_accepts_with_these_default_commands() -> None:
    assert tuple(tool.name for tool in linters.TOOLS) == config.LINTERS
    assert {tool.name: tool.command for tool in linters.TOOLS} == {
        "eslint": "npx eslint --format json",
        "oxlint": "npx oxlint --format json",
        "ruff": (
            "ruff check --no-fix --no-fix-only --force-exclude --output-format json --exit-zero"
        ),
        "ast-grep": "ast-grep scan --json",
    }
    assert gate.CHECKS.index("rules") == gate.CHECKS.index("lint") + 1


def test_eslint_json_gives_a_hit_per_message_with_a_rule_and_per_file_that_did_not_parse() -> None:
    assert linters.parse("eslint", sample("eslint"), PROJECT) == [
        Hit("src/b.js", "no-unused-vars", 1, "'unused' is assigned a value but never used."),
        Hit("src/b.js", "no-console", 2, CONSOLE),
        Hit("src/b.js", "no-debugger", 3, "Unexpected 'debugger' statement."),
        Hit("src/broken.js", "parse-error", 1, "Parsing error: Unexpected token ="),
    ]


def test_oxlint_json_gives_a_hit_per_diagnostic() -> None:
    unused = "is declared but never used. Unused variables should start with a '_'."

    assert linters.parse("oxlint", sample("oxlint"), PROJECT) == [
        Hit("src/broken.js", "parse-error", 1, "Unexpected token"),
        Hit("src/b.js", "eslint(no-unused-vars)", 1, f"Variable 'unused' {unused}"),
        Hit("src/b.js", "eslint(no-debugger)", 3, "`debugger` statement is not allowed"),
        Hit("src/a.ts", "eslint(no-unused-vars)", 1, f"Variable 'a' {unused}"),
        Hit("src/a.ts", "eslint(no-debugger)", 3, "`debugger` statement is not allowed"),
    ]


def test_ruff_json_gives_a_hit_per_violation() -> None:
    assert linters.parse("ruff", sample("ruff"), PROJECT) == [
        Hit("src/a.py", "I001", 1, "Import block is un-sorted or un-formatted"),
        Hit("src/a.py", "F401", 1, "`os` imported but unused"),
        Hit("src/a.py", "F401", 2, "`sys` imported but unused"),
        Hit(
            "src/broken.py",
            "invalid-syntax",
            4,
            "Expected a parameter or the end of the parameter list",
        ),
        Hit("src/broken.py", "invalid-syntax", 5, "unexpected EOF while parsing"),
    ]


def test_ast_grep_json_gives_a_hit_per_match_with_lines_counted_from_1() -> None:
    message = "console.log is banned.\nFix: use the logger from src/log.ts\n"

    assert linters.parse("ast-grep", sample("ast-grep"), PROJECT) == [
        Hit("src/a.ts", "no-console", 2, message),
        Hit("src/a.ts", "no-console", 4, message),
    ]


@pytest.mark.parametrize(
    ("tool", "text", "hits"),
    [
        ("eslint", "[]", []),
        ("ruff", "[]\n", []),
        ("ast-grep", "[]", []),
        ("oxlint", '{"diagnostics": []}', []),
        (
            "oxlint",
            'No files found to lint. Please check your paths.\n{ "diagnostics": [],\n "n": 0}\n',
            [],
        ),
        (
            "eslint",
            '[warn] deprecated\n{braces}\n[{"filePath": "/work/shop/a.js", "messages": '
            '[{"ruleId": "semi", "message": "Missing semicolon."}]}]\ndone\n',
            [Hit("a.js", "semi", 0, "Missing semicolon.")],
        ),
        (
            "ruff",
            '[{"filename": "/work/shop/a.py", "code": null, "message": "SyntaxError", '
            '"location": {"row": 7}}]',
            [Hit("a.py", "invalid-syntax", 7, "SyntaxError")],
        ),
        (
            "oxlint",
            '{"diagnostics": [{"filename": "./src/a.ts", "code": "x", "message": "m"}]}',
            [Hit("src/a.ts", "x", 0, "m")],
        ),
        (
            "ast-grep",
            '[{"file": "a.ts", "text": "fetch(url)", "range": {"start": {"line": 0}}}]',
            [Hit("a.ts", "ast-grep", 1, "fetch(url)")],
        ),
        (
            "eslint",
            '[{"filePath": "/elsewhere/a.js", "messages": [{"ruleId": "semi", "line": true}]}]',
            [Hit("/elsewhere/a.js", "semi", 0, "")],
        ),
    ],
)
def test_parse_reads_what_a_tool_really_prints(tool: str, text: str, hits: list[Hit]) -> None:
    assert linters.parse(tool, text, PROJECT) == hits


@pytest.mark.parametrize(
    ("tool", "text"),
    [
        ("eslint", ""),
        ("eslint", "Oops! Something went wrong! :(\n\nESLint couldn't find a config file.\n"),
        ("eslint", '{"error": "no config"}'),
        ("eslint", '[{"messages": []}]'),
        ("eslint", '[{"filePath": "/work/shop/a.js"}]'),
        ("eslint", '[{"filePath": "/work/shop/a.js", "messages": [1]}]'),
        ("eslint", '[{"filePath": "/work/shop/a.js", "messages": [{"ruleId": "semi"'),
        ("ruff", "[1, 2]"),
        ("ruff", '[{"code": "F401"}]'),
        ("ruff", '"F401"'),
        ("oxlint", "[]"),
        ("oxlint", '{"diagnostics": {}}'),
        ("oxlint", '{"diagnostics": [{"code": "x"}]}'),
        ("ast-grep", '{"file": "a.ts"}'),
        ("ast-grep", '[{"ruleId": "no-console"}]'),
        ("ast-grep", "[\n{\n"),
    ],
)
def test_parse_refuses_text_that_is_not_the_json_of_the_tool(tool: str, text: str) -> None:
    with pytest.raises(ValueError, match=r"expected|no JSON"):
        linters.parse(tool, text, PROJECT)


def test_a_path_is_made_relative_to_the_folder_the_tool_ran_in_through_a_link(
    tmp_path: Path,
) -> None:
    real = tmp_path.resolve() / "real"
    (real / "src").mkdir(parents=True)
    (real / "src" / "a.py").write_text("x = 1\n", encoding="utf-8")
    link = tmp_path.resolve() / "link"
    link.symlink_to(real)
    text = json.dumps([{"filename": str(real / "src" / "a.py"), "code": "F401", "message": "m"}])

    assert [hit.file for hit in linters.parse("ruff", text, link)] == ["src/a.py"]
    assert [hit.file for hit in linters.parse("ruff", text, real)] == ["src/a.py"]
    assert [hit.file for hit in linters.parse("ruff", text, real / "src")] == ["a.py"]


def test_existing_hits_in_a_changed_file_are_kept(js_repo: Repo, run_cli: RunCli) -> None:
    publish(js_repo, {"src/log.ts": LOGS})
    story(js_repo, {"eslint": fake("eslint")}, {"src/log.ts": LOGS + PADDING})

    result = rules(run_cli, js_repo)

    assert (result.code, result.out) == (0, "PASS rules: 1 files, 3 existing hits kept, 0 new\n")
    assert result.next_lines == [
        "next: run gauntlet-next gate without --only, the 'rules' check alone is not the whole gate"
    ]
    assert trees(js_repo) == []


def test_a_renamed_file_passes_with_its_3_hits_and_fails_with_a_4th_as_4_against_3(
    js_repo: Repo, run_cli: RunCli, runs: Path
) -> None:
    publish(js_repo, {"src/old_name.ts": PADDING + LOGS})
    story(js_repo, {"eslint": fake("eslint"), "ast-grep": fake("ast-grep")}, {})
    js_repo.git("mv", "src/old_name.ts", "src/new_name.ts")
    js_repo.commit("Rename the module")

    renamed = rules(run_cli, js_repo)

    assert (renamed.code, renamed.out) == (0, "PASS rules: 1 files, 6 existing hits kept, 0 new\n")
    tree_runs = [(cwd, arguments) for cwd, arguments in recorded(runs) if cwd != str(js_repo.root)]
    assert [arguments for _, arguments in tree_runs] == [
        ["eslint", "src/old_name.ts"],
        ["ast-grep", "src/old_name.ts"],
    ]
    assert {Path(cwd).parent for cwd, _ in tree_runs} == {git_ops.trees_dir(js_repo.root)}
    assert trees(js_repo) == []

    js_repo.write("src/new_name.ts", PADDING + LOGS + 'console.log("four");\n')
    js_repo.commit("Log once more")

    grown = rules(run_cli, js_repo)

    assert grown.code == 1
    assert grown.out.splitlines() == [
        "FAIL rules: 1 files, 6 existing hits kept, 2 new: "
        "src/new_name.ts: 4 hits of no-console (eslint), 3 on the base commit as src/old_name.ts; "
        "src/new_name.ts: 4 hits of no-console (ast-grep), 3 on the base commit as "
        "src/old_name.ts",
        *[f"src/new_name.ts:{line}: no-console (eslint): {CONSOLE}" for line in (4, 5, 6, 7)],
        *[f"src/new_name.ts:{line}: no-console (ast-grep): {CONSOLE}" for line in (4, 5, 6, 7)],
    ]
    assert grown.next_lines == [
        "next: fix the cause of the failing 'rules' check in product code, then run "
        "gauntlet-next gate again"
    ]
    assert trees(js_repo) == []


def test_a_rule_that_is_new_on_the_branch_keeps_the_3_hits_a_file_had_and_fails_on_a_4th(
    js_repo: Repo, run_cli: RunCli, runs: Path
) -> None:
    publish(js_repo, {"lint.rules": "no-debugger\n", "src/log.ts": PADDING + LOGS})
    files = {
        "lint.rules": "no-debugger\nno-console\n",
        "src/log.ts": PADDING + LOGS + "export {};\n",
    }
    story(js_repo, {"eslint": configured("eslint"), "ast-grep": configured("ast-grep")}, files)

    touched = rules(run_cli, js_repo)

    assert (touched.code, touched.out) == (0, "PASS rules: 1 files, 6 existing hits kept, 0 new\n")
    assert [arguments for _, arguments in recorded(runs)] == [
        [tool, "--config", "lint.rules", "src/log.ts"]
        for tool in ("eslint", "ast-grep", "eslint", "ast-grep")
    ]
    assert trees(js_repo) == []

    js_repo.write("src/log.ts", PADDING + LOGS + 'console.log("four");\n')
    js_repo.commit("Log once more")

    grown = rules(run_cli, js_repo)

    assert grown.code == 1
    assert grown.out.splitlines()[0] == (
        "FAIL rules: 1 files, 6 existing hits kept, 2 new: "
        "src/log.ts: 4 hits of no-console (eslint), 3 on the base commit; "
        "src/log.ts: 4 hits of no-console (ast-grep), 3 on the base commit"
    )
    assert trees(js_repo) == []


def test_a_story_that_brings_in_the_configuration_of_a_tool_keeps_the_hits_a_file_had(
    js_repo: Repo, run_cli: RunCli
) -> None:
    publish(js_repo, {"src/log.ts": PADDING + LOGS})
    files = {"lint.rules": "no-console\n", "src/log.ts": PADDING + LOGS + "export {};\n"}
    story(js_repo, {"eslint": configured("eslint")}, files)

    touched = rules(run_cli, js_repo)

    assert (touched.code, touched.out) == (0, "PASS rules: 1 files, 3 existing hits kept, 0 new\n")

    js_repo.write("src/log.ts", PADDING + LOGS + 'console.log("four");\n')

    grown = rules(run_cli, js_repo)

    assert grown.out.splitlines()[0] == (
        "FAIL rules: 1 files, 3 existing hits kept, 1 new: "
        "src/log.ts: 4 hits of no-console (eslint), 3 on the base commit"
    )


def test_a_configuration_that_is_not_committed_yet_is_not_the_one_the_base_content_gets(
    js_repo: Repo, run_cli: RunCli
) -> None:
    publish(js_repo, {"src/log.ts": PADDING + LOGS})
    story(
        js_repo, {"eslint": configured("eslint")}, {"src/log.ts": PADDING + LOGS + "export {};\n"}
    )
    js_repo.write("lint.rules", "no-console\n")

    result = rules(run_cli, js_repo)

    assert result.code == 1
    assert result.out.splitlines()[0] == (
        "FAIL rules: eslint printed no JSON diagnostics on the base content of the files (exit "
        f"code 2): {configured('eslint')}"
    )
    assert result.out.splitlines()[1].startswith("Error: no configuration file lint.rules in ")


def test_the_base_side_is_head_with_the_old_content_of_the_files_that_have_a_hit(
    js_repo: Repo, run_cli: RunCli, tmp_path_factory: pytest.TempPathFactory
) -> None:
    seen = tmp_path_factory.mktemp("seen") / "folders.txt"
    look = f"(ls src; cat src/keep.ts src/lost.ts) >> {shlex.quote(str(seen))} 2>&1"
    publish(
        js_repo,
        {
            "src/old_name.ts": PADDING + LOGS,
            "src/keep.ts": "export const kept = 0;\n",
            "src/lost.ts": 'console.log("lost");\n',
        },
    )
    story(
        js_repo,
        {"eslint": f"{look}; {fake('eslint')}"},
        {
            "src/tax.ts": 'console.log("tax");\n',
            "src/keep.ts": "export const kept = 1;\n",
            "src/lost.ts": "debugger;\n",
        },
    )
    js_repo.git("mv", "src/old_name.ts", "src/new_name.ts")
    js_repo.commit("Rename the module")

    result = rules(run_cli, js_repo)

    assert result.out.splitlines()[0] == (
        "FAIL rules: 4 files, 3 existing hits kept, 2 new: "
        "src/lost.ts: 1 hit of no-debugger (eslint), 0 on the base commit; "
        "src/tax.ts: 1 hit of no-console (eslint), 0 on the base commit"
    )
    assert seen.read_text(encoding="utf-8").splitlines() == [
        *["cart.test.ts", "cart.ts", "keep.ts", "lost.ts", "new_name.ts", "tax.ts"],
        *["export const kept = 1;", "debugger;"],
        *["cart.test.ts", "cart.ts", "keep.ts", "lost.ts", "old_name.ts"],
        *["export const kept = 1;", 'console.log("lost");'],
    ]


def test_the_tree_of_the_base_side_gets_the_local_paths_of_link_paths(
    js_repo: Repo, run_cli: RunCli, tmp_path_factory: pytest.TempPathFactory
) -> None:
    seen = tmp_path_factory.mktemp("seen") / "local.txt"
    look = f"cat .eslintcache >> {shlex.quote(str(seen))}"
    story(
        js_repo,
        {"eslint": f"{look}; {fake('eslint')}"},
        {"src/cart.ts": "debugger;\n"},
        linkPaths=[".eslintcache"],
    )
    js_repo.write(".eslintcache", "local cache\n")

    result = rules(run_cli, js_repo)

    assert result.code == 1
    assert seen.read_text(encoding="utf-8") == "local cache\nlocal cache\n"
    assert trees(js_repo) == []


def test_a_file_that_did_not_parse_on_the_base_commit_is_counted_and_never_a_crash(
    js_repo: Repo, run_cli: RunCli
) -> None:
    publish(js_repo, {"src/log.ts": 'SYNTAX (\nconsole.log("one");\n'})
    story(js_repo, {"eslint": fake("eslint")}, {"src/log.ts": 'SYNTAX ((\nconsole.log("one");\n'})

    still_broken = rules(run_cli, js_repo)
    js_repo.write("src/log.ts", 'console.log("one");\n')
    mended = rules(run_cli, js_repo)

    assert (still_broken.code, still_broken.out) == (
        0,
        "PASS rules: 1 files, 1 existing hits kept, 0 new\n",
    )
    assert mended.code == 1
    assert mended.out.splitlines() == [
        "FAIL rules: 1 files, 0 existing hits kept, 1 new: "
        "src/log.ts: 1 hit of no-console (eslint), 0 on the base commit",
        f"src/log.ts:1: no-console (eslint): {CONSOLE}",
    ]


def test_the_configuration_file_of_a_tool_is_not_measured_itself(
    js_repo: Repo, run_cli: RunCli, runs: Path
) -> None:
    files = {
        "eslint.config.mjs": "debugger;\n",
        "src/lib/oxlint.config.js": "debugger;\n",
        ".eslintrc.cjs": "debugger;\n",
        "oxlint.config.ts": "debugger;\n",
        "src/eslint.config.loader.ts": PADDING,
        "src/config.ts": PADDING,
    }
    story(js_repo, {"eslint": fake("eslint"), "oxlint": fake("oxlint")}, files)

    result = rules(run_cli, js_repo)

    assert result.code == 1
    assert [arguments for _, arguments in recorded(runs)] == [
        [
            "eslint",
            "oxlint.config.ts",
            "src/config.ts",
            "src/eslint.config.loader.ts",
            "src/lib/oxlint.config.js",
        ],
        [
            "oxlint",
            ".eslintrc.cjs",
            "eslint.config.mjs",
            "src/config.ts",
            "src/eslint.config.loader.ts",
            "src/lib/oxlint.config.js",
        ],
    ]


def test_a_nested_config_with_a_hit_is_not_rewound_while_measuring_ordinary_files(
    js_repo: Repo, run_cli: RunCli, runs: Path
) -> None:
    publish(
        js_repo,
        {"packages/app/eslint.config.mjs": "debugger;\n", "src/log.ts": PADDING + LOGS},
    )
    story(
        js_repo,
        {"eslint": fake("eslint")},
        {
            "packages/app/eslint.config.mjs": "// edited\ndebugger;\n",
            "src/log.ts": PADDING + LOGS + "export {};\n",
        },
    )

    kept = rules(run_cli, js_repo)

    assert (kept.code, kept.out) == (0, "PASS rules: 2 files, 4 existing hits kept, 0 new\n")
    assert [arguments for _, arguments in recorded(runs)] == [
        ["eslint", "packages/app/eslint.config.mjs", "src/log.ts"],
        ["eslint", "src/log.ts"],
        ["eslint", "packages/app/eslint.config.mjs"],
    ]

    js_repo.write("packages/app/eslint.config.mjs", "// edited\ndebugger;\ndebugger;\n")
    js_repo.commit("Add another hit in the nested config")
    grown = rules(run_cli, js_repo)

    assert grown.code == 1
    assert (
        "packages/app/eslint.config.mjs: 2 hits of no-debugger (eslint), 1 on the base commit"
        in grown.out
    )


def test_a_new_file_with_a_hit_fails_against_a_base_count_of_0(
    js_repo: Repo, run_cli: RunCli, runs: Path
) -> None:
    story(js_repo, {"eslint": fake("eslint")}, {"src/tax.ts": 'export {};\nconsole.log("x");\n'})

    result = rules(run_cli, js_repo)

    assert result.code == 1
    assert result.out.splitlines() == [
        "FAIL rules: 1 files, 0 existing hits kept, 1 new: "
        "src/tax.ts: 1 hit of no-console (eslint), 0 on the base commit",
        f"src/tax.ts:2: no-console (eslint): {CONSOLE}",
    ]
    assert recorded(runs) == [(str(js_repo.root), ["eslint", "src/tax.ts"])]
    assert trees(js_repo) == []


def test_an_untracked_file_with_a_hit_fails_too(js_repo: Repo, run_cli: RunCli) -> None:
    story(js_repo, {"oxlint": fake("oxlint")}, {})
    js_repo.write("src/tax.ts", "debugger;\n")

    result = rules(run_cli, js_repo)

    assert result.out.splitlines() == [
        "FAIL rules: 1 files, 0 existing hits kept, 1 new: "
        "src/tax.ts: 1 hit of eslint(no-debugger) (oxlint), 0 on the base commit",
        "src/tax.ts:1: eslint(no-debugger) (oxlint): Unexpected debugger.",
    ]


def test_a_removed_hit_passes_and_no_tree_is_made_for_a_file_without_a_hit(
    js_repo: Repo, run_cli: RunCli, runs: Path
) -> None:
    publish(js_repo, {"src/log.ts": LOGS, "src/clean.ts": LOGS})
    story(
        js_repo,
        {"eslint": fake("eslint")},
        {"src/log.ts": 'console.log("one");\nconsole.log("two");\n', "src/clean.ts": PADDING},
    )

    result = rules(run_cli, js_repo)

    assert result.out == "PASS rules: 2 files, 2 existing hits kept, 0 new\n"
    assert [arguments for _, arguments in recorded(runs)] == [
        ["eslint", "src/clean.ts", "src/log.ts"],
        ["eslint", "src/log.ts"],
    ]


def test_without_a_hit_now_the_base_commit_is_not_measured(
    js_repo: Repo, run_cli: RunCli, runs: Path
) -> None:
    publish(js_repo, {"src/log.ts": LOGS})
    story(js_repo, {"eslint": fake("eslint")}, {"src/log.ts": PADDING})

    result = rules(run_cli, js_repo)

    assert result.out == "PASS rules: 1 files, 0 existing hits kept, 0 new\n"
    assert recorded(runs) == [(str(js_repo.root), ["eslint", "src/log.ts"])]


def test_each_rule_is_counted_on_its_own(js_repo: Repo, run_cli: RunCli) -> None:
    publish(js_repo, {"src/log.ts": 'console.log("one");\nconsole.log("two");\n'})
    story(js_repo, {"eslint": fake("eslint")}, {"src/log.ts": 'console.log("one");\ndebugger;\n'})

    result = rules(run_cli, js_repo)

    assert result.out.splitlines() == [
        "FAIL rules: 1 files, 1 existing hits kept, 1 new: "
        "src/log.ts: 1 hit of no-debugger (eslint), 0 on the base commit",
        "src/log.ts:2: no-debugger (eslint): Unexpected debugger.",
    ]


def test_a_file_is_compared_with_itself_and_not_with_another_file(
    js_repo: Repo, run_cli: RunCli
) -> None:
    publish(js_repo, {"src/log.ts": LOGS, "src/tax.ts": PADDING})
    story(
        js_repo,
        {"eslint": fake("eslint")},
        {"src/log.ts": PADDING, "src/tax.ts": PADDING + 'console.log("tax");\n'},
    )

    result = rules(run_cli, js_repo)

    assert result.out.splitlines()[0] == (
        "FAIL rules: 2 files, 0 existing hits kept, 1 new: "
        "src/tax.ts: 1 hit of no-console (eslint), 0 on the base commit"
    )


def test_two_tools_each_get_the_files_they_handle(
    js_repo: Repo, run_cli: RunCli, runs: Path
) -> None:
    publish(js_repo, {"tools/build.py": 'print("build")\n'})
    files = {
        "src/cart.ts": PADDING,
        "src/view.tsx": PADDING,
        "src/a.mts": PADDING,
        "src/b.cts": PADDING,
        "src/c.jsx": PADDING,
        "src/d.js": PADDING,
        "src/e.mjs": PADDING,
        "src/f.cjs": PADDING,
        "tools/build.py": "# console.log is not Python\n",
        "docs/guide.md": "console.log\n",
        "src/styles.css": "debugger\n",
    }
    story(js_repo, {"ruff": fake("ruff"), "eslint": fake("eslint")}, files)

    result = rules(run_cli, js_repo)

    scripts = sorted(name for name in files if name.startswith("src/") and name != "src/styles.css")
    assert [arguments for _, arguments in recorded(runs)] == [
        ["eslint", *scripts],
        ["ruff", "tools/build.py"],
        ["ruff", "tools/build.py"],
    ]
    assert [cwd == str(js_repo.root) for cwd, _ in recorded(runs)] == [True, True, False]
    assert result.out.splitlines() == [
        "FAIL rules: 9 files, 0 existing hits kept, 1 new: "
        "tools/build.py: 1 hit of no-console (ruff), 0 on the base commit",
        f"tools/build.py:1: no-console (ruff): {CONSOLE}",
    ]


def test_ast_grep_gets_every_changed_source_file_and_no_other(
    js_repo: Repo, run_cli: RunCli, runs: Path
) -> None:
    files = {"src/cart.ts": PADDING, "tools/build.py": "x = 1\n", "docs/guide.md": "guide\n"}
    story(js_repo, {"ast-grep": fake("ast-grep")}, files)

    assert rules(run_cli, js_repo).out == "PASS rules: 2 files, 0 existing hits kept, 0 new\n"
    assert recorded(runs) == [(str(js_repo.root), ["ast-grep", "src/cart.ts", "tools/build.py"])]


def test_source_exts_decide_what_ast_grep_reads_and_not_what_eslint_reads(
    js_repo: Repo, run_cli: RunCli, runs: Path
) -> None:
    files = {"src/cart.ts": PADDING, "src/Cart.vue": "<template />\n"}
    tools = {"eslint": fake("eslint"), "ast-grep": fake("ast-grep")}
    story(js_repo, tools, files, sourceExts=[".vue"])

    assert rules(run_cli, js_repo).out == "PASS rules: 2 files, 0 existing hits kept, 0 new\n"
    assert [arguments for _, arguments in recorded(runs)] == [
        ["eslint", "src/cart.ts"],
        ["ast-grep", "src/Cart.vue"],
    ]


def test_only_changed_files_that_still_exist_are_linted(
    js_repo: Repo, run_cli: RunCli, runs: Path
) -> None:
    publish(js_repo, {"src/log.ts": LOGS, "src/old.ts": LOGS})
    story(js_repo, {"eslint": fake("eslint")}, {"src/tax.ts": PADDING})
    js_repo.git("rm", "--quiet", "src/old.ts")
    js_repo.commit("Delete a module")

    assert rules(run_cli, js_repo).out == "PASS rules: 1 files, 0 existing hits kept, 0 new\n"
    assert recorded(runs) == [(str(js_repo.root), ["eslint", "src/tax.ts"])]


def test_a_hit_in_a_file_the_gate_did_not_ask_about_is_left_out(
    js_repo: Repo, run_cli: RunCli
) -> None:
    publish(js_repo, {"src/log.ts": LOGS})
    story(js_repo, {"eslint": f"{fake('eslint')} src/log.ts"}, {"src/tax.ts": PADDING})

    result = rules(run_cli, js_repo)

    assert (result.code, result.out) == (0, "PASS rules: 1 files, 0 existing hits kept, 0 new\n")


def test_no_tree_is_made_when_no_file_has_a_hit_now(
    js_repo: Repo,
    run_cli: RunCli,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path_factory: pytest.TempPathFactory,
) -> None:
    publish(js_repo, {"src/log.ts": LOGS})
    story(js_repo, {"eslint": fake("eslint")}, {"src/log.ts": PADDING})
    blocker = tmp_path_factory.mktemp("blocker") / "file"
    blocker.write_text("not a folder\n", encoding="utf-8")
    monkeypatch.setenv("XDG_CACHE_HOME", str(blocker / "cache"))

    clean = rules(run_cli, js_repo)
    js_repo.write("src/log.ts", LOGS + PADDING)
    with_hits = rules(run_cli, js_repo)

    assert (clean.code, clean.out) == (0, "PASS rules: 1 files, 0 existing hits kept, 0 new\n")
    assert with_hits.code == 2
    assert "the folder for throwaway trees could not be created" in with_hits.err


def test_at_most_10_hits_of_a_file_are_shown(js_repo: Repo, run_cli: RunCli) -> None:
    twelve = "".join(f'console.log("{number}");\n' for number in range(12))
    story(js_repo, {"eslint": fake("eslint")}, {"src/tax.ts": twelve, "src/vat.ts": "debugger;\n"})

    result = rules(run_cli, js_repo)

    assert result.out.splitlines() == [
        "FAIL rules: 2 files, 0 existing hits kept, 13 new: "
        "src/tax.ts: 12 hits of no-console (eslint), 0 on the base commit; "
        "src/vat.ts: 1 hit of no-debugger (eslint), 0 on the base commit",
        *[f"src/tax.ts:{line}: no-console (eslint): {CONSOLE}" for line in range(1, 11)],
        "src/tax.ts: and 2 more",
        "src/vat.ts:1: no-debugger (eslint): Unexpected debugger.",
    ]


def test_exactly_10_hits_of_a_file_are_all_shown(js_repo: Repo, run_cli: RunCli) -> None:
    ten = "".join(f'console.log("{number}");\n' for number in range(10))
    story(js_repo, {"eslint": fake("eslint")}, {"src/tax.ts": ten})

    result = rules(run_cli, js_repo)

    assert result.out.splitlines()[1:] == [
        f"src/tax.ts:{line}: no-console (eslint): {CONSOLE}" for line in range(1, 11)
    ]


def test_a_file_name_that_starts_with_a_dash_is_not_read_as_an_option(
    js_repo: Repo, run_cli: RunCli, runs: Path
) -> None:
    story(js_repo, {"oxlint": fake("oxlint")}, {"--fix.js": "debugger;\n"})

    result = rules(run_cli, js_repo)

    assert recorded(runs) == [(str(js_repo.root), ["oxlint", "./--fix.js"])]
    assert result.out.splitlines()[1] == (
        "--fix.js:1: eslint(no-debugger) (oxlint): Unexpected debugger."
    )


@pytest.mark.parametrize(
    ("text", "detail", "shown"),
    [
        ("CRASH\n", "exit code 2", [f"error line {number}" for number in range(11, 51)]),
        ("GARBAGE\n", "exit code 0", ["3 problems found in [src]"]),
    ],
)
def test_a_tool_that_prints_no_json_fails_the_check_with_its_last_40_lines(
    js_repo: Repo, run_cli: RunCli, text: str, detail: str, shown: list[str]
) -> None:
    story(js_repo, {"eslint": fake("eslint")}, {"src/tax.ts": text})

    result = rules(run_cli, js_repo)

    assert result.code == 1
    assert result.out.splitlines() == [
        f"FAIL rules: eslint printed no JSON diagnostics on HEAD ({detail}): {fake('eslint')}",
        *shown,
    ]


def test_a_tool_that_crashes_on_the_base_content_fails_the_check_and_the_tree_is_removed(
    js_repo: Repo, run_cli: RunCli
) -> None:
    publish(js_repo, {"src/log.ts": "CRASH\n" + LOGS})
    story(js_repo, {"eslint": fake("eslint")}, {"src/log.ts": LOGS})

    result = rules(run_cli, js_repo)

    assert result.code == 1
    assert result.out.splitlines()[0] == (
        "FAIL rules: eslint printed no JSON diagnostics on the base content of the files (exit "
        "code 2): "
        f"{fake('eslint')}"
    )
    assert result.out.splitlines()[-1] == "error line 50"
    assert trees(js_repo) == []


def test_a_command_line_the_shell_cannot_read_fails_the_check(
    js_repo: Repo, run_cli: RunCli
) -> None:
    story(js_repo, {"eslint": "'unclosed"}, {"src/tax.ts": PADDING})

    result = rules(run_cli, js_repo)

    assert result.code == 1
    assert result.out.startswith("FAIL rules: eslint printed no JSON diagnostics on HEAD (exit ")


def test_a_command_line_may_set_a_variable_first(js_repo: Repo, run_cli: RunCli) -> None:
    story(js_repo, {"eslint": f"NO_COLOR=1 {fake('eslint')}"}, {"src/tax.ts": "debugger;\n"})

    assert rules(run_cli, js_repo).out.startswith("FAIL rules: 1 files, 0 existing hits kept, 1 ")


def test_a_tool_that_is_not_installed_fails_with_its_install_command(
    js_repo: Repo, run_cli: RunCli
) -> None:
    story(js_repo, {"ruff": "no-such-linter --json"}, {"tools/build.py": "x = 1\n"})

    result = rules(run_cli, js_repo)

    assert (result.code, result.out) == (
        1,
        "FAIL rules: configured linter not installed: ruff ('no-such-linter' was not found, "
        f"install it with {RUFF_INSTALL})\n",
    )


def test_a_missing_tool_fails_even_when_another_tool_passes_or_fails(
    js_repo: Repo, run_cli: RunCli
) -> None:
    tools = {"ruff": "no-such-linter", "eslint": fake("eslint"), "oxlint": "absent --json"}
    files = {"tools/build.py": "x = 1\n", "src/tax.ts": PADDING}
    story(js_repo, tools, files)
    without = (
        "; configured linter not installed: oxlint ('absent' was not found, install it with "
        "npm install --save-dev oxlint); ruff ('no-such-linter' was not found, install it with "
        f"{RUFF_INSTALL})"
    )

    clean_eslint = rules(run_cli, js_repo)
    js_repo.write("src/tax.ts", "debugger;\n")
    failed = rules(run_cli, js_repo)

    assert (clean_eslint.code, clean_eslint.out) == (
        1,
        f"FAIL rules: 1 files, 0 existing hits kept, 0 new{without}\n",
    )
    assert failed.code == 1
    assert failed.out.splitlines()[0] == (
        "FAIL rules: 1 files, 0 existing hits kept, 1 new: "
        f"src/tax.ts: 1 hit of no-debugger (eslint), 0 on the base commit{without}"
    )


def test_a_tool_without_a_changed_file_is_not_looked_for(js_repo: Repo, run_cli: RunCli) -> None:
    tools = {"ruff": "no-such-linter", "oxlint": "absent", "eslint": "missing --json"}
    story(js_repo, tools, {"tools/build.py": "x = 1\n", "docs/guide.md": "guide\n"})

    result = rules(run_cli, js_repo)

    assert (result.code, result.out) == (
        1,
        "FAIL rules: no changed file for eslint, oxlint; configured linter not installed: "
        f"ruff ('no-such-linter' was not found, install it with {RUFF_INSTALL})\n",
    )


def test_the_default_eslint_command_runs_through_npx_from_the_dependency_folder(
    js_repo: Repo, run_cli: RunCli, runs: Path, bin_dir: Path
) -> None:
    add_program(bin_dir, "npx", f"{shlex.quote(sys.executable)} {shlex.quote(str(FAKE))}")
    js_repo.write("node_modules/.bin/eslint", "")
    js_repo.write("node_modules/.bin/oxlint", "")
    story(js_repo, {"eslint": True, "oxlint": True}, {"src/tax.ts": "debugger;\n"})

    result = rules(run_cli, js_repo)

    assert result.out.splitlines()[0] == (
        "FAIL rules: 1 files, 0 existing hits kept, 2 new: "
        "src/tax.ts: 1 hit of no-debugger (eslint), 0 on the base commit; "
        "src/tax.ts: 1 hit of eslint(no-debugger) (oxlint), 0 on the base commit"
    )
    assert recorded(runs) == [
        (str(js_repo.root), ["eslint", "--format", "json", "src/tax.ts"]),
        (str(js_repo.root), ["oxlint", "--format", "json", "src/tax.ts"]),
    ]


def test_npx_never_fetches_a_tool_the_project_has_not_installed(
    js_repo: Repo, run_cli: RunCli, runs: Path, bin_dir: Path
) -> None:
    add_program(bin_dir, "npx", f"{shlex.quote(sys.executable)} {shlex.quote(str(FAKE))}")
    story(js_repo, {"eslint": True}, {"src/tax.ts": "debugger;\n"})

    result = rules(run_cli, js_repo)

    assert (result.code, result.out) == (
        1,
        "FAIL rules: configured linter not installed: eslint ('eslint' was not found, "
        f"install it with {ESLINT_INSTALL})\n",
    )
    assert recorded(runs) == []


def test_a_tool_on_the_path_runs_through_npx_without_a_dependency_folder(
    python_repo: Repo, run_cli: RunCli, bin_dir: Path
) -> None:
    add_program(bin_dir, "npx", f"{shlex.quote(sys.executable)} {shlex.quote(str(FAKE))}")
    add_program(bin_dir, "eslint", "true")
    story(python_repo, {"eslint": True}, {"web/tax.ts": "debugger;\n"})

    assert rules(run_cli, python_repo).out.startswith("FAIL rules: 1 files, 0 existing hits kept")


def test_without_npx_the_default_eslint_command_fails(
    js_repo: Repo, run_cli: RunCli, bin_dir: Path
) -> None:
    js_repo.write("node_modules/.bin/eslint", "")
    story(js_repo, {"eslint": True}, {"src/tax.ts": "debugger;\n"})

    result = rules(run_cli, js_repo)

    assert (result.code, result.out) == (
        1,
        "FAIL rules: configured linter not installed: eslint ('npx' was not found, "
        f"install it with {ESLINT_INSTALL})\n",
    )


def test_the_default_ast_grep_command_scans_the_changed_files(
    js_repo: Repo, run_cli: RunCli, runs: Path, bin_dir: Path
) -> None:
    add_program(bin_dir, "ast-grep", fake("ast-grep"))
    story(js_repo, {"ast-grep": True}, {"src/tax.ts": "debugger;\n"})

    result = rules(run_cli, js_repo)

    assert result.out.splitlines()[0] == (
        "FAIL rules: 1 files, 0 existing hits kept, 1 new: "
        "src/tax.ts: 1 hit of no-debugger (ast-grep), 0 on the base commit"
    )
    assert recorded(runs) == [(str(js_repo.root), ["ast-grep", "scan", "--json", "src/tax.ts"])]


def test_ast_grep_installed_as_sg_is_used_under_that_name(
    js_repo: Repo, run_cli: RunCli, runs: Path, bin_dir: Path
) -> None:
    version = 'if [ "$1" = --version ]; then echo "ast-grep 0.38.0"; exit 0; fi'
    add_script(bin_dir, "sg", f'{version}\nexec {fake("ast-grep")} sg "$@"')
    story(js_repo, {"ast-grep": True}, {"src/tax.ts": "debugger;\n"})

    result = rules(run_cli, js_repo)

    assert result.out.startswith("FAIL rules: 1 files, 0 existing hits kept, 1 new: ")
    assert [arguments for _, arguments in recorded(runs)] == [
        ["ast-grep", "sg", "scan", "--json", "src/tax.ts"]
    ]


def test_another_program_named_sg_is_not_taken_for_ast_grep(
    js_repo: Repo, run_cli: RunCli, bin_dir: Path
) -> None:
    add_script(bin_dir, "sg", "echo 'usage: sg group [[-c] command]'; exit 1")
    story(js_repo, {"ast-grep": True}, {"src/tax.ts": "debugger;\n"})

    result = rules(run_cli, js_repo)

    assert (result.code, result.out) == (
        1,
        "FAIL rules: configured linter not installed: ast-grep ('ast-grep' was not found, "
        f"install it with {AST_GREP_INSTALL})\n",
    )


@pytest.mark.parametrize(
    ("programs", "found"),
    [
        ({}, None),
        ({"ast-grep": "echo ast-grep 0.51.4; exit 0"}, "ast-grep"),
        ({"sg": "echo ast-grep 0.38.0; exit 0"}, "sg"),
        ({"sg": "echo warning; echo ast-grep 0.38.0; exit 0"}, "sg"),
        ({"sg": "echo ast-grep 0.38.0; exit 3"}, None),
        ({"sg": "echo 'sg (shadow-utils) is not ast-grep 1.0'; exit 0"}, None),
        ({"sg": "echo ast-grep 0.38.0 >&2; exit 0"}, None),
        ({"sg": "echo ast-grep 0.38.0; exit 0", "ast-grep": "false"}, "ast-grep"),
    ],
)
def test_ast_grep_is_found_under_its_own_name_or_as_an_sg_that_says_so(
    bin_dir: Path, programs: dict[str, str], found: str | None
) -> None:
    for name, body in programs.items():
        add_script(bin_dir, name, body)

    assert linters.ast_grep_binary() == found


def test_json_names_the_rules_check_with_its_hits_as_output(js_repo: Repo, run_cli: RunCli) -> None:
    story(js_repo, {"eslint": fake("eslint")}, {"src/tax.ts": "debugger;\n"})

    result = run_cli("gate", "--json", "--only", "rules", cwd=js_repo.root)

    assert result.code == 1
    assert json.loads(result.out) == {
        "ok": False,
        "base": js_repo.git("rev-parse", "origin/main"),
        "checks": [
            {
                "name": "rules",
                "status": "fail",
                "detail": "1 files, 0 existing hits kept, 1 new: "
                "src/tax.ts: 1 hit of no-debugger (eslint), 0 on the base commit",
                "output": "src/tax.ts:1: no-debugger (eslint): Unexpected debugger.",
            }
        ],
        "approvalsUsed": [],
        "caps": caps_line(js_repo),
        "envScrubbed": 0,
    }


def test_json_of_a_passing_rules_check_has_no_output(js_repo: Repo, run_cli: RunCli) -> None:
    story(js_repo, {"eslint": fake("eslint")}, {"src/tax.ts": PADDING})

    result = run_cli("gate", "--json", "--only", "rules", cwd=js_repo.root)

    assert json.loads(result.out)["checks"] == [
        {"name": "rules", "status": "pass", "detail": "1 files, 0 existing hits kept, 0 new"}
    ]


def test_rules_runs_right_after_lint_and_its_failure_skips_the_scenarios(
    js_repo: Repo, run_cli: RunCli
) -> None:
    configure(js_repo, {"eslint": fake("eslint")}, commands={})
    publish(js_repo, {})
    story(js_repo, {"eslint": fake("eslint")}, {"src/tax.ts": "debugger;\n"}, commands={})
    write_plan(js_repo, plan_text("Scenario: S1 — adds tax\n", ["src/tax.test.ts"], ["src/tax.ts"]))

    result = run_cli("gate", cwd=js_repo.root)

    assert result.code == 1
    assert [line for line in check_lines(result) if line.startswith("FAIL")] == [
        "FAIL rules: 1 files, 0 existing hits kept, 1 new: "
        "src/tax.ts: 1 hit of no-debugger (eslint), 0 on the base commit"
    ]
    assert [line.split(":")[0] for line in check_lines(result)[-13:]] == [
        "SKIP lint",
        "FAIL rules",
        "src/tax.ts",
        "SKIP types",
        "PASS deps",
        "PASS deps-audit",
        "SKIP test",
        "SKIP coverage",
        "SKIP crap",
        "SKIP scenarios",
        "SKIP mutation",
        "SKIP unit-repeat",
        "SKIP bench",
    ]
    assert result.out.splitlines()[-4] == "SKIP scenarios: earlier checks failed"
    assert result.out.splitlines()[-1] == "SKIP bench: earlier checks failed"


def test_a_story_without_a_file_for_any_tool_skips_the_check(
    js_repo: Repo, run_cli: RunCli
) -> None:
    story(js_repo, {"eslint": fake("eslint"), "ruff": fake("ruff")}, {"docs/guide.md": "guide\n"})

    result = rules(run_cli, js_repo)

    assert (result.code, result.out) == (0, "SKIP rules: no changed file for eslint, ruff\n")


@pytest.fixture
def ruff_on_path(monkeypatch: pytest.MonkeyPatch) -> None:
    ruff = shutil.which("ruff", path=str(Path(sys.executable).parent))
    assert ruff, "ruff is a development dependency of this project"
    monkeypatch.setenv("PATH", f"{Path(ruff).parent}{os.pathsep}{os.environ['PATH']}")


@pytest.mark.usefixtures("ruff_on_path")
def test_real_ruff_keeps_an_existing_hit_through_a_rename_and_fails_on_a_new_one(
    python_repo: Repo, run_cli: RunCli
) -> None:
    cart = "import os\n\n\ndef total(prices: list[float]) -> float:\n    return sum(prices)\n"
    publish(python_repo, {"src/shop/cart.py": cart})
    story(python_repo, {"ruff": True}, {})
    python_repo.git("mv", "src/shop/cart.py", "src/shop/basket.py")
    python_repo.commit("Rename the module")

    renamed = rules(run_cli, python_repo)

    assert (renamed.code, renamed.out) == (0, "PASS rules: 1 files, 1 existing hits kept, 0 new\n")

    python_repo.write("src/shop/basket.py", cart.replace("import os\n", "import os\nimport sys\n"))
    python_repo.commit("Import sys")

    grown = rules(run_cli, python_repo)

    assert grown.code == 1
    assert grown.out.splitlines() == [
        "FAIL rules: 1 files, 1 existing hits kept, 1 new: "
        "src/shop/basket.py: 2 hits of F401 (ruff), 1 on the base commit as src/shop/cart.py",
        "src/shop/basket.py:1: F401 (ruff): `os` imported but unused",
        "src/shop/basket.py:2: F401 (ruff): `sys` imported but unused",
    ]
    assert trees(python_repo) == []


@pytest.mark.usefixtures("ruff_on_path")
def test_real_ruff_passes_a_whole_gate_when_a_story_removes_a_hit(
    python_repo: Repo, run_cli: RunCli
) -> None:
    configure(python_repo, {"ruff": True})
    publish(python_repo, {"src/shop/cart.py": "import os\nimport sys\n\nTOTAL = 0\n"})
    story(python_repo, {"ruff": True}, {"src/shop/cart.py": "import os\n\nTOTAL = 0\n"})

    result = run_cli("gate", cwd=python_repo.root)

    assert result.code == 0
    assert check_lines(result)[-12:] == [
        "SKIP lint: no command configured",
        "PASS rules: 1 files, 1 existing hits kept, 0 new",
        "SKIP types: no command configured",
        "PASS deps: 1 import, no new cycle or forbidden import",
        "PASS deps-audit: no dependency changed",
        "SKIP test: no command configured",
        "SKIP coverage: no coverage command configured",
        "SKIP crap: no coverage command configured",
        "SKIP scenarios: no .gauntlet/plan.md",
        "SKIP mutation: no commands.scenarioTest with {tests} and {out} configured",
        "SKIP unit-repeat: no commands.scenarioTest with {tests} and {out} configured",
        "SKIP bench: no bench configured",
    ]


@pytest.mark.usefixtures("ruff_on_path")
def test_real_ruff_counts_a_file_that_stops_parsing_as_a_new_hit(
    python_repo: Repo, run_cli: RunCli
) -> None:
    story(python_repo, {"ruff": True}, {"src/shop/cart.py": "def total(:\n    return 0\n"})

    result = rules(run_cli, python_repo)

    assert result.code == 1
    assert "src/shop/cart.py: " in result.out.splitlines()[0]
    assert " of invalid-syntax (ruff), 0 on the base commit" in result.out.splitlines()[0]


@pytest.mark.usefixtures("ruff_on_path")
def test_real_ruff_with_a_rule_the_story_switches_on_keeps_3_hits_and_fails_on_a_4th(
    python_repo: Repo, run_cli: RunCli
) -> None:
    cart = 'print("one")\nprint("two")\nprint("three")\nTOTAL = 0\n'
    publish(python_repo, {"src/shop/cart.py": cart})
    files = {"ruff.toml": '[lint]\nselect = ["T20"]\n', "src/shop/cart.py": cart + "COUNT = 0\n"}
    story(python_repo, {"ruff": True}, files)

    touched = rules(run_cli, python_repo)

    assert (touched.code, touched.out) == (0, "PASS rules: 1 files, 3 existing hits kept, 0 new\n")

    python_repo.write("src/shop/cart.py", cart + 'print("four")\n')
    python_repo.commit("Print once more")

    grown = rules(run_cli, python_repo)

    assert grown.code == 1
    assert grown.out.splitlines() == [
        "FAIL rules: 1 files, 3 existing hits kept, 1 new: "
        "src/shop/cart.py: 4 hits of T201 (ruff), 3 on the base commit",
        *[f"src/shop/cart.py:{line}: T201 (ruff): `print` found" for line in (1, 2, 3, 5)],
    ]
    assert trees(python_repo) == []


@pytest.mark.usefixtures("ruff_on_path")
def test_real_ruff_gives_a_verdict_for_a_file_that_did_not_parse_on_the_base_commit(
    python_repo: Repo, run_cli: RunCli
) -> None:
    publish(python_repo, {"src/shop/cart.py": "import os\n\n\ndef total(:\n    return 0\n"})
    mended = "import os\n\n\ndef total() -> int:\n    return 0\n"
    story(python_repo, {"ruff": True}, {"src/shop/cart.py": mended})

    result = rules(run_cli, python_repo)

    assert result.code == 1
    assert result.out.splitlines() == [
        "FAIL rules: 1 files, 0 existing hits kept, 1 new: "
        "src/shop/cart.py: 1 hit of F401 (ruff), 0 on the base commit",
        "src/shop/cart.py:1: F401 (ruff): `os` imported but unused",
    ]


@pytest.mark.usefixtures("ruff_on_path")
def test_real_ruff_run_without_json_output_fails_the_check(
    python_repo: Repo, run_cli: RunCli
) -> None:
    story(python_repo, {"ruff": "ruff check"}, {"src/shop/cart.py": "import os\n"})

    result = rules(run_cli, python_repo)

    assert result.code == 1
    assert result.out.splitlines()[0] == (
        "FAIL rules: ruff printed no JSON diagnostics on HEAD (exit code 1): ruff check"
    )
    assert "F401" in result.out


@pytest.mark.usefixtures("ruff_on_path")
def test_real_ruff_does_not_rewrite_with_fix_true_and_honours_exclude(
    python_repo: Repo, run_cli: RunCli
) -> None:
    publish(
        python_repo, {"ruff.toml": 'fix = true\nfix-only = true\nexclude = ["migrations/**"]\n'}
    )
    story(
        python_repo,
        {"ruff": True},
        {
            "src/shop/cart.py": "import os\n\nTOTAL = 0\n",
            "migrations/0001_init.py": "import sys\n",
        },
    )

    result = rules(run_cli, python_repo)

    assert result.code == 1
    assert result.out.splitlines() == [
        "FAIL rules: 2 files, 0 existing hits kept, 1 new: "
        "src/shop/cart.py: 1 hit of F401 (ruff), 0 on the base commit",
        "src/shop/cart.py:1: F401 (ruff): `os` imported but unused",
    ]
    assert (
        (python_repo.root / "src/shop/cart.py")
        .read_text(encoding="utf-8")
        .startswith("import os\n")
    )


def test_project_local_ruff_and_ast_grep_binaries_are_found_without_path(
    js_repo: Repo, run_cli: RunCli, bin_dir: Path
) -> None:
    venv_ruff = js_repo.root / ".venv" / "bin" / "ruff"
    venv_ruff.parent.mkdir(parents=True, exist_ok=True)
    venv_ruff.write_text(f'#!/bin/sh\nexec {fake("ruff")} "$@"\n', encoding="utf-8")
    venv_ruff.chmod(0o755)
    local_sg = js_repo.root / "node_modules" / ".bin" / "ast-grep"
    local_sg.parent.mkdir(parents=True, exist_ok=True)
    local_sg.write_text(f'#!/bin/sh\nexec {fake("ast-grep")} "$@"\n', encoding="utf-8")
    local_sg.chmod(0o755)
    story(
        js_repo,
        {"ruff": True, "ast-grep": True},
        {"tools/build.py": 'console.log("x")\n'},
    )

    result = rules(run_cli, js_repo)

    assert result.code == 1
    assert "no-console (ruff)" in result.out
    assert "no-console (ast-grep)" in result.out
    assert linters.ast_grep_binary(js_repo.root) == str(local_sg)


AST_GREP_RULE = """\
id: no-console
language: TypeScript
severity: error
message: console.log is banned
note: Use the logger from src/log.ts.
metadata:
  why: Console output is lost in production.
rule:
  pattern: console.log($$$ARGS)
"""


def test_real_ast_grep_keeps_3_hits_through_a_rename_and_fails_on_a_4th(
    js_repo: Repo, run_cli: RunCli
) -> None:
    publish(
        js_repo,
        {
            "sgconfig.yml": "ruleDirs:\n  - rules\n",
            "rules/no-console.yml": AST_GREP_RULE,
            "src/old_name.ts": PADDING + LOGS,
        },
    )
    story(js_repo, {"ast-grep": True}, {})
    js_repo.git("mv", "src/old_name.ts", "src/new_name.ts")
    js_repo.commit("Rename the module")

    renamed = rules(run_cli, js_repo)

    assert (renamed.code, renamed.out) == (0, "PASS rules: 1 files, 3 existing hits kept, 0 new\n")

    js_repo.write("src/new_name.ts", PADDING + LOGS + 'console.log("four");\n')
    js_repo.commit("Log once more")

    grown = rules(run_cli, js_repo)

    assert grown.code == 1
    assert grown.out.splitlines() == [
        "FAIL rules: 1 files, 3 existing hits kept, 1 new: "
        "src/new_name.ts: 4 hits of no-console (ast-grep), 3 on the base commit as "
        "src/old_name.ts",
        *[
            f"src/new_name.ts:{line}: no-console (ast-grep): console.log is banned"
            for line in (4, 5, 6, 7)
        ],
    ]
    assert trees(js_repo) == []


def test_real_ast_grep_with_a_rule_the_story_adds_keeps_3_hits_and_fails_on_a_4th(
    js_repo: Repo, run_cli: RunCli
) -> None:
    publish(js_repo, {"src/log.ts": PADDING + LOGS})
    files = {
        "sgconfig.yml": "ruleDirs:\n  - rules\n",
        "rules/no-console.yml": AST_GREP_RULE,
        "src/log.ts": PADDING + LOGS + "export {};\n",
    }
    story(js_repo, {"ast-grep": True}, files)

    touched = rules(run_cli, js_repo)

    assert (touched.code, touched.out) == (0, "PASS rules: 1 files, 3 existing hits kept, 0 new\n")

    js_repo.write("src/log.ts", PADDING + LOGS + 'console.log("four");\n')
    js_repo.commit("Log once more")

    grown = rules(run_cli, js_repo)

    assert grown.code == 1
    assert grown.out.splitlines()[0] == (
        "FAIL rules: 1 files, 3 existing hits kept, 1 new: "
        "src/log.ts: 4 hits of no-console (ast-grep), 3 on the base commit"
    )
    assert trees(js_repo) == []


def test_real_ast_grep_without_a_project_config_fails_the_check(
    js_repo: Repo, run_cli: RunCli
) -> None:
    story(js_repo, {"ast-grep": True}, {"src/tax.ts": PADDING})

    result = rules(run_cli, js_repo)

    assert result.code == 1
    assert result.out.startswith("FAIL rules: ast-grep printed no JSON diagnostics on HEAD (exit ")


def test_rules_sets_uv_no_sync_only_on_the_base_side_when_venv_is_linked(
    python_repo: Repo, run_cli: RunCli, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("UV_NO_SYNC", raising=False)
    (python_repo.root / ".venv").mkdir(exist_ok=True)
    log = tmp_path / "uv_env.txt"
    wrapper = tmp_path / "record_ruff.py"
    wrapper.write_text(
        "import json, os, pathlib, sys\n"
        f"with pathlib.Path({str(log)!r}).open('a', encoding='utf-8') as f:\n"
        "    f.write(os.environ.get('UV_NO_SYNC', 'unset') + '\\n')\n"
        "print(json.dumps([{'filename': sys.argv[-1], 'code': 'F401', 'message': 'unused',\n"
        "                   'location': {'row': 1, 'column': 1}}]))\n",
        encoding="utf-8",
    )
    cmd = f"{shlex.quote(sys.executable)} {shlex.quote(str(wrapper))}"
    story(
        python_repo,
        {"ruff": cmd},
        {"src/shop/cart.py": "def total(x: int) -> int:\n    return x\n"},
    )

    result = rules(run_cli, python_repo)

    assert result.code == 0
    assert log.read_text(encoding="utf-8").splitlines() == ["unset", "1"]


def test_s1_missing_configured_linter_fails_rules_and_gate(js_repo: Repo, run_cli: RunCli) -> None:
    tools = {"ruff": "no-such-linter --json", "eslint": fake("eslint")}
    configure(js_repo, tools, commands={})
    publish(js_repo, {})
    story(js_repo, tools, {"tools/build.py": "x = 1\n", "src/tax.ts": PADDING}, commands={})

    only_rules = rules(run_cli, js_repo)
    full_gate = run_cli("gate", "--fast", cwd=js_repo.root)

    assert only_rules.code == 1
    assert only_rules.out == (
        "FAIL rules: 1 files, 0 existing hits kept, 0 new; "
        "configured linter not installed: ruff ('no-such-linter' was not found, "
        f"install it with {RUFF_INSTALL})\n"
    )
    assert full_gate.code == 1
    assert "the gate passed" not in full_gate.err
    assert full_gate.next_lines == [
        "next: install the missing configured linter the failing 'rules' check names, "
        "then run gauntlet-next gate again"
    ]


def test_s2_custom_linter_command_resolves_project_local_binary(
    js_repo: Repo, run_cli: RunCli, bin_dir: Path
) -> None:
    venv_ruff = js_repo.root / ".venv" / "bin" / "ruff"
    venv_ruff.parent.mkdir(parents=True, exist_ok=True)
    venv_ruff.write_text(f'#!/bin/sh\nexec {fake("ruff")} "$@"\n', encoding="utf-8")
    venv_ruff.chmod(0o755)
    local_eslint = js_repo.root / "node_modules" / ".bin" / "eslint"
    local_eslint.parent.mkdir(parents=True, exist_ok=True)
    local_eslint.write_text(f'#!/bin/sh\nexec {fake("eslint")} "$@"\n', encoding="utf-8")
    local_eslint.chmod(0o755)
    custom = {
        "ruff": "NO_COLOR=1 ruff check --output-format json",
        "eslint": "eslint --format json",
    }
    story(
        js_repo,
        custom,
        {"tools/build.py": 'console.log("x")\n', "src/tax.ts": "debugger;\n"},
    )
    settings = config.load(js_repo.root)

    assert linters.installed_tools(js_repo.root, settings) == {"ruff": None, "eslint": None}
    probed = linters.probe_hits(js_repo.root, settings, "ruff", "tools/build.py")
    assert probed is not None and any(hit.rule == "no-console" for hit in probed)
    result = rules(run_cli, js_repo)
    assert result.code == 1
    assert "no-console (ruff)" in result.out
    assert "no-debugger (eslint)" in result.out


def test_s3_idle_linters_skip_and_staged_missing_linter_fails(
    js_repo: Repo, run_cli: RunCli
) -> None:
    story(js_repo, {"ruff": "no-such-linter --json"}, {"docs/guide.md": "guide\n"})

    idle = rules(run_cli, js_repo)
    assert (idle.code, idle.out) == (0, "SKIP rules: no changed file for ruff\n")

    settings = config.load(js_repo.root)
    staged = linters.check_staged(
        js_repo.root,
        settings,
        ["tools/build.py"],
        {"tools/build.py": b"x = 1\n"},
        parents=[],
    )
    assert staged.status == "fail"
    assert staged.detail == (
        "configured linter not installed: ruff ('no-such-linter' was not found, "
        f"install it with {RUFF_INSTALL})"
    )

    mixed = config.Config(linters={"ruff": "no-such-linter", "eslint": fake("eslint")})
    staged_mixed = linters.check_staged(
        js_repo.root,
        mixed,
        ["tools/build.py", "src/tax.ts"],
        {"tools/build.py": b"x = 1\n", "src/tax.ts": PADDING.encode()},
        parents=[],
    )
    assert staged_mixed.status == "fail"
    assert "configured linter not installed: ruff" in staged_mixed.detail

    idle_staged = linters.check_staged(
        js_repo.root,
        settings,
        ["docs/guide.md"],
        {"docs/guide.md": b"guide\n"},
        parents=[],
    )
    assert (idle_staged.status, idle_staged.detail) == ("skip", "no changed file for ruff")


def test_check_staged_handles_non_stdin_eslint_alone_and_with_missing_linter(
    js_repo: Repo,
) -> None:
    staged = {"src/tax.ts": b"debugger;\n"}
    parents: list[tuple[dict[str, bytes], dict[str, str]]] = [
        ({"src/tax.ts": b"export const x = 1;\n"}, {})
    ]
    alone = linters.check_staged(
        js_repo.root,
        config.Config(linters={"eslint": fake("eslint")}),
        ["src/tax.ts"],
        staged,
        parents=parents,
    )
    assert alone.status == "pass"
    assert alone.detail == (
        "rules not checked by the hook: the eslint line does not read stdin; the gate checks them"
    )

    with_missing = linters.check_staged(
        js_repo.root,
        config.Config(linters={"eslint": fake("eslint"), "ruff": "no-such-linter"}),
        ["src/tax.ts", "tools/build.py"],
        {**staged, "tools/build.py": b"x = 1\n"},
        parents=parents,
    )
    assert with_missing.status == "fail"
    assert with_missing.detail == (
        "configured linter not installed: ruff ('no-such-linter' was not found, "
        f"install it with {RUFF_INSTALL})"
    )
