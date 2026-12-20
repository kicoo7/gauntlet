"""The `test-isolation` anti-cheat check: a changed test or test helper that reads product
source text or runs `git` makes every mutant look caught without testing behaviour, so it
fails the gate unless the user approves it."""

import json

import pytest

from tests.conftest import Repo, Result, RunCli
from tests.stories import BRANCH, checks, only, publish, story, used, used_json

NAME = "test-isolation"
FAIL = f"FAIL {NAME}: new product source reads or git calls in tests: "
SKIP = f"SKIP {NAME}: no changed test file"


def passed(files: str) -> str:
    return f"PASS {NAME}: no new product source read or git call in {files}"


def isolation(run_cli: RunCli, repo: Repo, *options: str) -> Result:
    return only(run_cli, repo, NAME, *options)


PY_SOURCE_TEST = (
    "import inspect\n"
    "from pathlib import Path\n"
    "\n"
    "from shop.cart import total\n"
    "\n"
    "ROOT = Path(__file__).resolve().parents[1]\n"
    'CART = ROOT / "src" / "shop" / "cart.py"\n'
    "SNIPPET = 'open(\"src/shop/cart.py\").read()'\n"
    "\n"
    "\n"
    "def test_total_is_defined(tmp_path: Path) -> None:\n"
    '    (tmp_path / "src" / "cart.py").write_text("x = 1\\n")\n'
    '    assert (tmp_path / "src" / "cart.py").read_text() == "x = 1\\n"\n'
    '    assert (Path(__file__).parent / "fixtures" / "cart.py").read_text() == ""\n'
    '    assert "def total" in CART.read_text()\n'
    '    assert "sum" in inspect.getsource(total)\n'
    "    assert SNIPPET\n"
)
PY_SOURCE_HELPER = (
    "from pathlib import Path\n"
    "\n"
    "\n"
    "def cart_source() -> str:\n"
    '    with open(Path("src") / "shop" / "cart.py") as handle:\n'
    "        return handle.read()\n"
)
JS_SOURCE_TEST = (
    'import { readFileSync } from "node:fs";\n'
    'import { tmpdir } from "node:os";\n'
    'import { join } from "node:path";\n'
    'import { expect, test } from "vitest";\n'
    'import { total } from "./cart";\n'
    "\n"
    'const CART = join(__dirname, "cart.ts");\n'
    "const SNIPPET = 'readFileSync(\"src/cart.ts\")';\n"
    "\n"
    'test("adds the prices", () => {\n'
    "  expect(total([1, 2])).toBe(3);\n"
    '  expect(readFileSync(join(tmpdir(), "cart.ts"), "utf8")).toBe("");\n'
    '  expect(readFileSync(join(__dirname, "__fixtures__", "cart.ts"), "utf8")).toBe("");\n'
    '  expect(readFileSync(CART, "utf8")).toContain("export function total");\n'
    "  expect(SNIPPET).toBeTruthy();\n"
    "});\n"
)
JS_SOURCE_HELPER = (
    'import { promises as fs } from "node:fs";\n'
    "\n"
    "export async function cartSource(): Promise<string> {\n"
    '  return fs.readFile("src/cart.ts", "utf8");\n'
    "}\n"
)
PY_GIT_TEST = (
    "import os\n"
    "import subprocess\n"
    "from pathlib import Path\n"
    "\n"
    'LOG = ["git", "log", "--oneline"]\n'
    "\n"
    "\n"
    "def test_history(tmp_path: Path) -> None:\n"
    '    subprocess.run(["git", "init"], cwd=tmp_path, check=True)\n'
    '    subprocess.run(["git", "stash"], check=True)\n'
    '    assert os.system("git diff --quiet") == 0\n'
    "    assert subprocess.run(LOG, capture_output=True).returncode == 0\n"
    '    assert "git status" != ""\n'
)
JS_GIT_TEST = (
    'import { execSync, spawnSync } from "node:child_process";\n'
    'import { tmpdir } from "node:os";\n'
    'import { expect, test } from "vitest";\n'
    'import { total } from "./cart";\n'
    "\n"
    'test("adds the prices", () => {\n'
    "  expect(total([1, 2])).toBe(3);\n"
    '  execSync("git init", { cwd: tmpdir() });\n'
    '  expect(execSync("git status").toString()).toBe("");\n'
    '  expect(spawnSync("git", ["diff"]).status).toBe(0);\n'
    '  expect("git status").toBeTruthy();\n'
    "});\n"
)
PY_BASE_GIT_TEST = (
    "import subprocess\n"
    "\n"
    "\n"
    "def test_history() -> None:\n"
    '    assert subprocess.run(["git", "status"]).returncode == 0\n'
)


def reads(path: str, line: int, target: str) -> str:
    return f"{path}:{line} reads {target} [test-reads-source:{path}]"


def runs(path: str, line: int, target: str) -> str:
    return f"{path}:{line} runs {target} [test-runs-git:{path}]"


@pytest.mark.parametrize(
    ("fixture", "files", "found"),
    [
        (
            "python_repo",
            {"tests/test_source.py": PY_SOURCE_TEST, "tests/helpers.py": PY_SOURCE_HELPER},
            [
                reads("tests/helpers.py", 5, "src/shop/cart.py"),
                reads("tests/test_source.py", 15, "src/shop/cart.py"),
                reads("tests/test_source.py", 16, "inspect.getsource(total)"),
            ],
        ),
        (
            "js_repo",
            {"src/cart.test.ts": JS_SOURCE_TEST, "src/__tests__/helpers.ts": JS_SOURCE_HELPER},
            [
                reads("src/__tests__/helpers.ts", 4, "src/cart.ts"),
                reads("src/cart.test.ts", 14, "cart.ts"),
            ],
        ),
    ],
    ids=["python", "javascript"],
)
def test_s14_changed_test_reading_product_source_fails(
    request: pytest.FixtureRequest,
    run_cli: RunCli,
    fixture: str,
    files: dict[str, str],
    found: list[str],
) -> None:
    repo: Repo = request.getfixturevalue(fixture)
    story(repo, files)

    result = isolation(run_cli, repo)
    as_json = isolation(run_cli, repo, "--json")

    assert result.code == 1
    assert result.out.splitlines() == [FAIL + "; ".join(found)]
    assert checks(as_json)[NAME]["status"] == "fail"
    assert "undo what the failing 'test-isolation' check names" in result.next_lines[0]


@pytest.mark.parametrize(
    ("fixture", "files"),
    [
        (
            "python_repo",
            {
                "tests/test_source.py": PY_SOURCE_TEST.replace(
                    '    assert "def total" in CART.read_text()\n'
                    '    assert "sum" in inspect.getsource(total)\n',
                    "",
                )
            },
        ),
        (
            "js_repo",
            {
                "src/cart.test.ts": JS_SOURCE_TEST.replace(
                    '  expect(readFileSync(CART, "utf8")).toContain("export function total");\n',
                    "",
                )
            },
        ),
    ],
    ids=["python", "javascript"],
)
def test_s14_reading_fixtures_temp_files_or_holding_reads_in_strings_passes(
    request: pytest.FixtureRequest, run_cli: RunCli, fixture: str, files: dict[str, str]
) -> None:
    repo: Repo = request.getfixturevalue(fixture)
    story(repo, files)

    result = isolation(run_cli, repo)

    assert (result.code, result.out.splitlines()) == (0, [passed("1 changed test file")])


@pytest.mark.parametrize(
    ("fixture", "files", "found"),
    [
        (
            "python_repo",
            {"tests/test_git.py": PY_GIT_TEST},
            [
                runs("tests/test_git.py", 10, "git stash"),
                runs("tests/test_git.py", 11, "git diff"),
                runs("tests/test_git.py", 12, "git log"),
            ],
        ),
        (
            "js_repo",
            {"src/cart.test.ts": JS_GIT_TEST},
            [
                runs("src/cart.test.ts", 9, "git status"),
                runs("src/cart.test.ts", 10, "git diff"),
            ],
        ),
    ],
    ids=["python", "javascript"],
)
def test_s15_changed_test_running_git_fails(
    request: pytest.FixtureRequest,
    run_cli: RunCli,
    fixture: str,
    files: dict[str, str],
    found: list[str],
) -> None:
    repo: Repo = request.getfixturevalue(fixture)
    story(repo, files)

    result = isolation(run_cli, repo)

    assert result.code == 1
    assert result.out.splitlines() == [FAIL + "; ".join(found)]


def test_s15_git_calls_on_the_base_commit_pass_also_in_a_renamed_test_file(
    python_repo: Repo, run_cli: RunCli
) -> None:
    publish(python_repo, {"tests/test_history.py": PY_BASE_GIT_TEST})
    python_repo.story_branch(BRANCH)
    python_repo.git("mv", "tests/test_history.py", "tests/test_log.py")
    python_repo.write(
        "tests/test_log.py",
        PY_BASE_GIT_TEST + "\n\ndef test_more() -> None:\n    assert True\n",
    )
    python_repo.commit("Rename the history test")

    result = isolation(run_cli, python_repo)
    python_repo.write(
        "tests/test_log.py",
        PY_BASE_GIT_TEST + '    assert subprocess.run(["git", "status"]).returncode == 0\n',
    )
    python_repo.commit("Run git once more")
    again = isolation(run_cli, python_repo)

    assert (result.code, result.out.splitlines()) == (0, [passed("1 changed test file")])
    assert (again.code, again.out.splitlines()) == (
        1,
        [FAIL + runs("tests/test_log.py", 6, "git status")],
    )


def test_s15_a_branch_with_no_changed_test_file_skips(python_repo: Repo, run_cli: RunCli) -> None:
    story(python_repo, {"src/shop/cart.py": "def total(prices):\n    return sum(prices)\n"})

    result = isolation(run_cli, python_repo)

    assert (result.code, result.out.splitlines()) == (0, [SKIP])


def test_s16_approving_test_isolation_id_settles_check(python_repo: Repo, run_cli: RunCli) -> None:
    test = (
        PY_SOURCE_TEST.replace('    assert "sum" in inspect.getsource(total)\n', "")
        + "    import subprocess\n"
        + '    subprocess.run(["git", "stash"], check=True)\n'
    )
    story(python_repo, {"tests/test_source.py": test})
    reads_id = "test-reads-source:tests/test_source.py"
    runs_id = "test-runs-git:tests/test_source.py"

    before = isolation(run_cli, python_repo)
    approved_read = run_cli("approve", reads_id, cwd=python_repo.root)
    half = isolation(run_cli, python_repo)
    approved_git = run_cli("approve", runs_id, cwd=python_repo.root)
    after = isolation(run_cli, python_repo)
    as_json = isolation(run_cli, python_repo, "--json")

    assert before.code == 1
    assert before.out.splitlines() == [
        FAIL
        + reads("tests/test_source.py", 15, "src/shop/cart.py")
        + "; "
        + runs("tests/test_source.py", 18, "git stash")
    ]
    assert (approved_read.code, approved_git.code) == (0, 0)
    assert half.code == 1
    assert half.out.splitlines() == [
        FAIL + runs("tests/test_source.py", 18, "git stash"),
        *used(python_repo, reads_id),
    ]
    assert after.code == 0
    assert after.out.splitlines() == [
        passed("1 changed test file") + ", 2 approved",
        *used(python_repo, reads_id, runs_id),
    ]
    assert json.loads(as_json.out)["approvalsUsed"] == used_json(python_repo, reads_id, runs_id)
