import json
import os
import shutil
import sys
from collections.abc import Mapping
from pathlib import Path

import pytest
from tests.conftest import Repo, Result, RunCli, check_lines, trees

LOGS = 'console.log("one");\nconsole.log("two");\nconsole.log("three");\n'
PADDING = "export const cart = [];\nexport const prices = [];\nexport const total = 0;\n"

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

RULE_FILE = "rules/no-raw-fetch.yml"
TEST_FILE = "rules/__tests__/no-raw-fetch-test.yml"
WHY = "Raw fetch skips the retry and the auth header every call needs."
NOTE = "Call request() from src/http.ts instead."
RULE = f"""\
id: no-raw-fetch
language: TypeScript
severity: error
message: Raw fetch is banned
note: {NOTE}
metadata:
  why: {WHY}
rule:
  pattern: fetch($$$ARGS)
"""
TEST = """\
id: no-raw-fetch
valid:
  - request("/cart")
invalid:
  - fetch("/cart")
"""
CONFIG = "ruleDirs:\n  - rules\ntestConfigs:\n  - testDir: rules/__tests__\n"
NO_IGNORE = (
    "rules/.ignore must hold the line __tests__/ so that ast-grep does not read the test files "
    "in rules/__tests__ as rules"
)


def configure(repo: Repo, tools: Mapping[str, str | bool], **more: object) -> None:
    repo.write(".gauntlet.json", json.dumps({"linters": tools, **more}))


def publish(repo: Repo, files: dict[str, str]) -> None:
    for name, text in files.items():
        repo.write(name, text)
    repo.commit("Add files to the base")
    repo.git("push", "origin", "main")


def story(
    repo: Repo, tools: Mapping[str, str | bool], files: dict[str, str], **more: object
) -> None:
    repo.story_branch()
    configure(repo, tools, **more)
    for name, text in files.items():
        repo.write(name, text)
    repo.commit("Change the shop")


def rules(run_cli: RunCli, repo: Repo) -> Result:
    return run_cli("gate", "--only", "rules", cwd=repo.root)


def write_rule(
    repo: Repo, rule: str | None = RULE, test: str | None = TEST, ignore: str | None = "__tests__/"
) -> None:
    files = {RULE_FILE: rule, TEST_FILE: test, "rules/.ignore": ignore}
    for name, text in files.items():
        if text is not None:
            repo.write(name, text)


def without(text: str, *starts: str) -> str:
    lines = text.splitlines(keepends=True)
    return "".join(line for line in lines if not line.lstrip().startswith(starts))


def problems(out: str) -> list[str]:
    prefix = "FAIL no-raw-fetch: "
    return [line.removeprefix(prefix) for line in out.splitlines() if line.startswith(prefix)]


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


def test_real_ast_grep_fails_a_rule_whose_cases_do_not_hold(js_repo: Repo, run_cli: RunCli) -> None:
    js_repo.write("sgconfig.yml", CONFIG)
    write_rule(js_repo, test=TEST.replace('fetch("/cart")', 'post("/cart")'))

    result = run_cli("rule", "verify", "no-raw-fetch", cwd=js_repo.root)

    assert result.code == 1
    assert result.out.splitlines()[0].startswith(
        "FAIL no-raw-fetch: ast-grep test fails for the rule (exit code "
    )
    assert 'post("/cart")' in result.out


def test_real_ast_grep_fails_a_rule_it_cannot_read(js_repo: Repo, run_cli: RunCli) -> None:
    js_repo.write("sgconfig.yml", CONFIG)
    write_rule(js_repo, without(RULE, "language:"))

    result = run_cli("rule", "verify", "no-raw-fetch", cwd=js_repo.root)

    assert result.code == 1
    assert result.out.startswith("FAIL no-raw-fetch: ast-grep test fails for the rule (exit code ")


def test_real_ast_grep_reads_the_test_files_as_rules_without_the_ignore_file(
    js_repo: Repo, run_cli: RunCli
) -> None:
    js_repo.write("sgconfig.yml", CONFIG)
    write_rule(js_repo, ignore=None)

    flagged = run_cli("rule", "verify", "no-raw-fetch", cwd=js_repo.root)
    js_repo.write("rules/.ignore", "\n")
    js_repo.write(".gauntlet.json", json.dumps({"linters": {"ast-grep": True}}))
    js_repo.story_branch()
    js_repo.write("src/api.ts", 'fetch("/a");\n')
    broken = run_cli("gate", "--only", "rules", cwd=js_repo.root)
    js_repo.write("rules/.ignore", "__tests__/\n")
    sound = run_cli("gate", "--only", "rules", cwd=js_repo.root)

    assert problems(flagged.out) == [NO_IGNORE]
    assert broken.out.startswith("FAIL rules: ast-grep printed no JSON diagnostics on HEAD (exit ")
    assert "no-raw-fetch-test.yml" in broken.out
    assert sound.out.splitlines()[0] == (
        "FAIL rules: 1 files, 0 existing hits kept, 1 new: "
        "src/api.ts: 1 hit of no-raw-fetch (ast-grep), 0 on the base commit"
    )
