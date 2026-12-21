"""The scanner behind the `test-isolation` check: which calls of a test file read product
source text or run git."""

import pytest

from gauntlet.core.config import Config
from gauntlet.gate.ast_engine import ParseError
from gauntlet.gate.testing.isolation_scan import READS_SOURCE, RUNS_GIT, Finding, scan


def found(path: str, source: str) -> list[tuple[str, int, str]]:
    return [(item.kind, item.line, item.target) for item in scan(path, source, Config())]


def reads(target: str, line: int = 1) -> tuple[str, int, str]:
    return (READS_SOURCE, line, target)


def runs(target: str, line: int = 1) -> tuple[str, int, str]:
    return (RUNS_GIT, line, target)


@pytest.mark.parametrize(
    ("source", "expected"),
    [
        ('open("src/shop/cart.py")\n', [reads("src/shop/cart.py")]),
        ("open()\n", []),
        ("open(3)\n", []),
        ('Path("src/a.py").read_text()\n', [reads("src/a.py")]),
        ('Path("src/a.py").read_bytes()\n', [reads("src/a.py")]),
        ('P = Path("src/a.py")\nwith P.open() as f:\n    f.read()\n', [reads("src/a.py", 2)]),
        ("handle.read()\n", []),
        ('(ROOT / "a.py").read_text()\n', [reads("a.py")]),
        ('(ROOT / "src" / "a.md").read_text()\n', []),
        ('(tmp_path / "a.py").read_text()\n', []),
        ('(repo.root / "a.py").read_text()\n', []),
        ('(js_repo.root / "a.py").read_text()\n', []),
        ('(TEMP_DIR / "a.py").read_text()\n', []),
        ('(myrepo.root / "a.py").read_text()\n', [reads("a.py")]),
        ('open("src/fixtures/a.py")\n', []),
        ('open("src/Samples/a.py")\n', []),
        ('open("src/fixtures.py")\n', [reads("src/fixtures.py")]),
        ('open("src/test_a.py")\n', []),
        ('open("tests/helpers.py")\n', []),
        ('tmp_path.joinpath("a.py").read_text()\n', []),
        ('Path("src").joinpath("a.py").read_text()\n', [reads("src/a.py")]),
        ('Path("src/a.py").resolve().read_text()\n', [reads("src/a.py")]),
        ('open(os.path.join("src", "a.py"))\n', [reads("src/a.py")]),
        ('open(make("src/a.py"))\n', []),
        ("A = B\nB = A\nopen(A)\n", []),
        ('P: str = "src/a.py"\nopen(P)\n', [reads("src/a.py", 2)]),
        ("P: str\nopen(P)\n", []),
        ('a, b = "src/a.py", "x"\nopen(a)\n', []),
        ("open(__file__)\n", []),
        ("inspect.getsource(total)\n", [reads("inspect.getsource(total)")]),
        ("getsourcelines(total)\n", [reads("getsourcelines(total)")]),
        ("inspect.getsourcefile(total)\n", [reads("inspect.getsourcefile(total)")]),
        (
            'def f():\n    open("src/a.py")\n\n\nopen("src/b.py")\n',
            [reads("src/a.py", 2), reads("src/b.py", 5)],
        ),
        ('subprocess.run(["git", "status"])\n', [runs("git status")]),
        ('subprocess.check_output("git rev-parse HEAD", shell=True)\n', [runs("git rev-parse")]),
        ('subprocess.call(["/usr/bin/git", "log"])\n', [runs("/usr/bin/git log")]),
        ('subprocess.Popen(("git", "diff"))\n', [runs("git diff")]),
        ('os.system("git " + "log")\n', [runs("git log")]),
        ('os.popen("git show")\n', [runs("git show")]),
        ('subprocess.getoutput("git tag")\n', [runs("git tag")]),
        ('subprocess.run(["gitx", "log"])\n', []),
        ('subprocess.run(["ls"])\n', []),
        ("subprocess.run()\n", []),
        ('subprocess.run(["git"])\n', [runs("git")]),
        ('subprocess.run(["git", ref])\n', [runs("git")]),
        ('subprocess.run([binary, "log"])\n', []),
        ('GIT = "git"\nsubprocess.run([GIT, "log"])\n', [runs("git log", 2)]),
        ('CMD = ["git", "log"]\nsubprocess.run(CMD)\n', [runs("git log", 2)]),
        ('subprocess.run(["git", "init"], cwd=tmp_path)\n', []),
        ('subprocess.run(["git", "init"], cwd=ROOT, check=True)\n', [runs("git init")]),
        ('subprocess.run(["git", "init"], check=True)\n', [runs("git init")]),
        ('run_cli("git", "status")\n', []),
        ('SNIPPET = \'open("src/a.py")\'\nNOTE = "git status"\n', []),
    ],
)
def test_python_calls_that_read_product_source_or_run_git_are_found(
    source: str, expected: list[tuple[str, int, str]]
) -> None:
    assert found("tests/test_cart.py", source) == expected


@pytest.mark.parametrize(
    ("source", "expected"),
    [
        ('readFileSync("src/cart.ts");\n', [reads("src/cart.ts")]),
        ('fs.readFile("src/cart.ts", "utf8");\n', [reads("src/cart.ts")]),
        ('fs.promises.readFile("src/cart.ts");\n', [reads("src/cart.ts")]),
        ('Deno.readTextFile("src/cart.ts");\n', [reads("src/cart.ts")]),
        ('Deno.readTextFileSync("src/cart.ts");\n', [reads("src/cart.ts")]),
        ('Bun.file("src/cart.ts");\n', [reads("src/cart.ts")]),
        ('zip.file("src/cart.ts");\n', []),
        ("readFileSync();\n", []),
        ("readFileSync(`src/cart.ts`);\n", [reads("src/cart.ts")]),
        ("readFileSync(`${dir}/cart.ts`);\n", [reads("cart.ts")]),
        ('readFileSync("src/" + "cart.ts");\n', [reads("src/cart.ts")]),
        ('readFileSync(path.resolve(__dirname, "../src/cart.ts"));\n', [reads("../src/cart.ts")]),
        ('readFileSync(new URL("../src/cart.ts", import.meta.url));\n', [reads("../src/cart.ts")]),
        ('readFileSync(join(os.tmpdir(), "cart.ts"));\n', []),
        ('readFileSync(join(__dirname, "__fixtures__", "cart.ts"));\n', []),
        ('readFileSync(make("src/cart.ts"));\n', []),
        ('readFileSync(/* the cart */ "src/cart.ts");\n', [reads("src/cart.ts")]),
        ('readFileSync("src/cart.json");\n', []),
        ('readFileSync("src/cart.test.ts");\n', []),
        ("const a = b;\nconst b = a;\nreadFileSync(a);\n", []),
        ('const CART: string = "src/cart.ts";\nreadFileSync(CART);\n', [reads("src/cart.ts", 2)]),
        ("const { cart } = paths;\nreadFileSync(cart);\n", []),
        (
            'const CART = "src/cart.ts";\ntype CART = number;\nreadFileSync(CART);\n',
            [reads("src/cart.ts", 3)],
        ),
        ('execSync("git status");\n', [runs("git status")]),
        ('exec("git log", done);\n', [runs("git log")]),
        ('execFile("git", ["log"]);\n', [runs("git log")]),
        ('spawnSync("git", ["diff"]);\n', [runs("git diff")]),
        ('spawn("git", ["diff"], { cwd: tmpdir() });\n', []),
        ('spawn("git", ["diff"], { env: env, cwd: root });\n', [runs("git diff")]),
        ('spawn("git", ["diff"], { cwd });\n', [runs("git diff")]),
        ('Bun.spawn(["git", "status"]);\n', [runs("git status")]),
        ('const GIT = ["git", "log"];\nexecaSync(GIT[0]);\nexeca(...GIT);\n', []),
        ('execSync("ls");\n', []),
        ("exec();\n", []),
        ('expect("git status").toBeTruthy();\n', []),
    ],
)
def test_javascript_calls_that_read_product_source_or_run_git_are_found(
    source: str, expected: list[tuple[str, int, str]]
) -> None:
    assert found("src/cart.test.ts", source) == expected


def test_findings_keep_the_line_of_each_call() -> None:
    source = 'const x = 1;\n\nreadFileSync("src/a.ts");\nexecSync("git diff");\n'

    assert scan("src/a.test.js", source, Config()) == [
        Finding(READS_SOURCE, 3, "src/a.ts"),
        Finding(RUNS_GIT, 4, "git diff"),
    ]


def test_the_source_extensions_and_test_globs_of_the_settings_decide_what_is_product_code() -> None:
    settings = Config(source_exts=(".py", ".md"), test_globs=("**/check_*.py",))
    source = 'open("docs/a.md")\nopen("src/check_a.py")\nopen("src/a.ts")\n'

    assert scan("tests/test_a.py", source, settings) == [Finding(READS_SOURCE, 1, "docs/a.md")]


@pytest.mark.parametrize(
    ("path", "source", "line"),
    [
        ("tests/test_a.py", "x = 1\ndef (:\n", 2),
        ("src/a.test.ts", "const x = 1;\nconst = ;\n", 2),
    ],
)
def test_a_file_that_does_not_parse_raises_with_its_line(path: str, source: str, line: int) -> None:
    with pytest.raises(ParseError) as raised:
        scan(path, source, Config())

    assert (raised.value.path, raised.value.line) == (path, line)


@pytest.mark.parametrize(
    ("source", "expected"),
    [
        (
            'def test_a(tmp_path):\n    target = tmp_path / "a.py"\n    target.read_text()\n\n\n'
            'def test_b():\n    target = "src/a.py"\n',
            [],
        ),
        (
            'def test_b():\n    target = "src/a.py"\n    Path(target).read_text()\n\n\n'
            'def test_a(tmp_path):\n    target = tmp_path / "a.py"\n',
            [reads("src/a.py", 3)],
        ),
        (
            'async def test_a(tmp_path):\n    p = tmp_path / "a.py"\n    open(p)\n\n\n'
            'async def test_b():\n    p = "src/a.py"\n',
            [],
        ),
        ('P = "src/a.py"\n\n\ndef test_a():\n    open(P)\n', [reads("src/a.py", 5)]),
        (
            'def test_a():\n    P = "src/a.py"\n\n    def inner():\n        open(P)\n',
            [reads("src/a.py", 5)],
        ),
        ('P = "src/a.py"\n\n\ndef test_a(tmp_path):\n    P = tmp_path / "a.py"\n    open(P)\n', []),
        ('P = "src/a.py"\n\n\ndef helper(P):\n    open(P)\n', []),
        ('P = "src/a.py"\nlambda P: open(P)\nopen(P)\n', [reads("src/a.py", 3)]),
        ('def test_a(tmp_path):\n    root = tmp_path\n    open(root / "a.py")\n', []),
        ('class TestA:\n    P = "src/a.py"\n    open(P)\n', [reads("src/a.py", 3)]),
        (
            'P = "src/a.py"\n\n\nclass TestA:\n    P = "tests/data.txt"\n\n'
            "    def test_a(self):\n        open(P)\n",
            [reads("src/a.py", 8)],
        ),
    ],
)
def test_python_variables_are_looked_up_in_the_scope_that_uses_them(
    source: str, expected: list[tuple[str, int, str]]
) -> None:
    assert found("tests/test_cart.py", source) == expected


@pytest.mark.parametrize(
    ("source", "expected"),
    [
        (
            'test("b", () => { const p = path.join(os.tmpdir(), "a.ts"); fs.readFileSync(p); });\n'
            'test("a", () => { const p = "src/a.ts"; expect(p).toBe("src/a.ts"); });\n',
            [],
        ),
        (
            'test("a", () => { const p = "src/a.ts"; fs.readFileSync(p); });\n'
            'test("b", () => { const p = path.join(os.tmpdir(), "a.ts"); });\n',
            [reads("src/a.ts")],
        ),
        (
            '{ const p = join(tmpdir(), "a.ts"); readFileSync(p); }\n{ const p = "src/a.ts"; }\n',
            [],
        ),
        ('const p = "src/a.ts";\ntest("a", () => { readFileSync(p); });\n', [reads("src/a.ts", 2)]),
        (
            'const p = "src/a.ts";\ntest("a", () => { const p = join(tmpdir(), "a.ts"); '
            "readFileSync(p); });\n",
            [],
        ),
        ('const p = "src/a.ts";\nfunction load(p) { return readFileSync(p); }\n', []),
        ('const p = "src/a.ts";\nconst load = p => readFileSync(p);\n', []),
        ('const p = "src/a.ts";\nclass A { load(p) { readFileSync(p); } }\n', []),
        ('const p = "src/a.ts";\nconst load = (q) => readFileSync(p);\n', [reads("src/a.ts", 2)]),
    ],
)
def test_javascript_variables_are_looked_up_in_the_block_or_function_that_uses_them(
    source: str, expected: list[tuple[str, int, str]]
) -> None:
    assert found("src/cart.test.ts", source) == expected


@pytest.mark.parametrize(
    ("path", "source", "expected"),
    [
        ("tests/test_a.py", 'subprocess.run(f"git show {sha}", shell=True)\n', [runs("git show")]),
        ("tests/test_a.py", 'os.system(f"git log {ref}")\n', [runs("git log")]),
        ("tests/test_a.py", 'subprocess.run(f"{binary} log", shell=True)\n', []),
        ("tests/test_a.py", 'subprocess.run(["git", f"{ref}", "log"])\n', [runs("git")]),
        ("tests/test_a.py", 'open(f"src/a.py")\n', [reads("src/a.py")]),
        ("tests/test_a.py", 'open(f"src/{name}.py")\n', []),
        ("tests/test_a.py", 'ROOT = "src"\nopen(f"{ROOT}/a.py")\n', [reads("src/a.py", 2)]),
        ("src/a.test.ts", "execSync(`git show ${sha}`);\n", [runs("git show")]),
        ("src/a.test.ts", "execSync(`${binary} show`);\n", []),
        (
            "src/a.test.ts",
            'const dir = "src";\nreadFileSync(`${dir}/a.ts`);\n',
            [reads("src/a.ts", 2)],
        ),
        ("src/a.test.ts", 'readFileSync("src/a.ts\\n");\n', [reads("src/a.ts")]),
    ],
)
def test_the_literal_start_of_an_f_string_or_template_is_known_text(
    path: str, source: str, expected: list[tuple[str, int, str]]
) -> None:
    assert found(path, source) == expected


@pytest.mark.parametrize(
    ("path", "source", "expected"),
    [
        (
            "tests/test_a.py",
            'import subprocess as sp\nsp.run(["git", "log"])\n',
            [runs("git log", 2)],
        ),
        (
            "tests/test_a.py",
            'from subprocess import run\nrun(["git", "log"])\n',
            [runs("git log", 2)],
        ),
        ("tests/test_a.py", 'from os import system as sh\nsh("git log")\n', [runs("git log", 2)]),
        ("tests/test_a.py", 'run(["git", "log"])\n', []),
        ("tests/test_a.py", 'from unittest.mock import call\ncall(["git", "fetch"])\n', []),
        ("tests/test_a.py", 'mock.call(["git", "fetch"])\n', []),
        ("tests/test_a.py", 'import os.path\nos.system("git log")\n', [runs("git log", 2)]),
        (
            "src/a.test.ts",
            'import cp from "node:child_process";\ncp.execSync("git log");\n',
            [runs("git log", 2)],
        ),
        (
            "src/a.test.ts",
            'import * as cp from "child_process";\ncp.spawnSync("git", ["log"]);\n',
            [runs("git log", 2)],
        ),
        (
            "src/a.test.ts",
            'const cp = require("child_process");\ncp.exec("git log");\n',
            [runs("git log", 2)],
        ),
        (
            "src/a.test.ts",
            'require("node:child_process").execFileSync("git", ["log"]);\n',
            [runs("git log")],
        ),
        ("src/a.test.ts", 'import cp from "child_process";\ncp.fork("git log");\n', []),
        ("src/a.test.ts", 'import db from "./db";\ndb.exec("git log");\n', []),
        ("src/a.test.ts", '/^git (\\S+)/.exec("git status");\n', []),
        ("src/a.test.ts", 'const re = /^git/;\nre.exec("git status");\n', []),
        ("src/a.test.ts", 'Bun.spawnSync(["git", "log"]);\n', [runs("git log")]),
        ("src/a.test.ts", 'execa("git", ["log"]);\n', [runs("git log")]),
        ("src/a.test.ts", 'execaSync("git", ["log"]);\n', [runs("git log")]),
    ],
)
def test_git_runners_are_known_by_their_module_and_receiver(
    path: str, source: str, expected: list[tuple[str, int, str]]
) -> None:
    assert found(path, source) == expected


@pytest.mark.parametrize(
    ("path", "source", "expected"),
    [
        ("tests/test_a.py", 'subprocess.run(["git", "-C", str(tmp_path), "init"])\n', []),
        ("tests/test_a.py", 'subprocess.run(["git", "-C", tmp_path / "repo", "init"])\n', []),
        ("tests/test_a.py", 'subprocess.run(["git", "--git-dir", str(tmp_path), "log"])\n', []),
        ("tests/test_a.py", 'subprocess.run(["git", f"--work-tree={tmp_path}", "log"])\n', []),
        ("tests/test_a.py", 'subprocess.run(f"git -C {tmp_path} init", shell=True)\n', []),
        ("tests/test_a.py", 'subprocess.run(["git", "-C", root, "init"])\n', [runs("git -C")]),
        (
            "tests/test_a.py",
            'subprocess.run(f"git -C {root} init", shell=True)\n',
            [runs("git -C")],
        ),
        ("tests/test_a.py", 'subprocess.run(["git", "log", str(tmp_path)])\n', [runs("git log")]),
        (
            "tests/test_a.py",
            'subprocess.run(["git", "log", "-C", root, tmp_path])\n',
            [runs("git log")],
        ),
        ("src/a.test.ts", 'execFile("git", ["-C", tmpdir(), "init"]);\n', []),
        ("src/a.test.ts", "execSync(`git -C ${tmpdir()} init`);\n", []),
        ("src/a.test.ts", 'spawn("git", ["-C", root, "init"]);\n', [runs("git -C")]),
    ],
)
def test_git_run_in_a_temporary_folder_named_by_its_options_is_no_finding(
    path: str, source: str, expected: list[tuple[str, int, str]]
) -> None:
    assert found(path, source) == expected


@pytest.mark.parametrize(
    ("path", "source", "expected"),
    [
        (
            "tests/test_a.py",
            'subprocess.run(f"git -C {root} log > {tmp_path}/out.txt", shell=True)\n',
            [runs("git -C")],
        ),
        (
            "tests/test_a.py",
            'subprocess.run(f"git --git-dir={ROOT}/.git log {tmp_path}", shell=True)\n',
            [runs("git --git-dir=")],
        ),
        ("tests/test_a.py", 'os.system(f"git -C {root}{tmp_path} log")\n', [runs("git -C")]),
        ("tests/test_a.py", 'os.system(f"git -C {tmp_path} log > {root}/out.txt")\n', []),
        ("tests/test_a.py", "open(f\"{tmp_path / 'src'}/a.py\")\n", []),
        ("tests/test_a.py", "open(f\"{ROOT / 'src'}/a.py\")\n", [reads("src/a.py")]),
        (
            "src/a.test.ts",
            "execSync(`git -C ${root} diff > ${tmpdir()}/patch`);\n",
            [runs("git -C")],
        ),
        ("src/a.test.ts", "execSync(`git -C ${tmpdir()} diff > ${root}/patch`);\n", []),
    ],
)
def test_a_temporary_folder_later_in_an_f_string_or_template_does_not_hide_its_start(
    path: str, source: str, expected: list[tuple[str, int, str]]
) -> None:
    assert found(path, source) == expected


@pytest.mark.parametrize(
    ("path", "source", "expected"),
    [
        (
            "src/a.test.ts",
            'readFileSync(`${__dirname}/../src/cart.ts`, "utf8");\n',
            [reads("../src/cart.ts")],
        ),
        ("src/a.test.ts", "readFileSync(`${tmpdir()}/src/cart.ts`);\n", []),
        ("src/a.test.ts", "readFileSync(`${root}/src/${name}.ts`);\n", []),
        ("tests/test_a.py", 'open(f"{ROOT}/src/a.py")\n', [reads("src/a.py")]),
        (
            "tests/test_a.py",
            'ROOT = Path(__file__).parent.parent\nPath(f"{ROOT}/src/a.py").read_text()\n',
            [reads("src/a.py", 2)],
        ),
        ("tests/test_a.py", 'open(f"src/{name}/a.py")\n', [reads("src/a.py")]),
        ("tests/test_a.py", 'open(Path(f"{ROOT}/src") / "a.py")\n', [reads("src/a.py")]),
        ("tests/test_a.py", 'open(f"{tmp_path}/src/a.py")\n', []),
        ("tests/test_a.py", 'open(f"{ROOT}/src/a.md")\n', []),
        ("tests/test_a.py", 'subprocess.run(["git", f"{ref}x", "log"])\n', [runs("git")]),
        ("tests/test_a.py", 'os.system("git " + f"-C {tmp_path} log")\n', []),
        ("tests/test_a.py", 'os.system("git " + f"-C {root} log")\n', [runs("git -C")]),
        (
            "tests/test_a.py",
            'os.system(f"git -C {root} log" + f" > {tmp_path}/out")\n',
            [runs("git -C")],
        ),
    ],
)
def test_the_literal_tail_of_an_f_string_or_template_path_after_an_unknown_root_is_kept(
    path: str, source: str, expected: list[tuple[str, int, str]]
) -> None:
    assert found(path, source) == expected


@pytest.mark.parametrize(
    ("path", "source", "expected"),
    [
        ("tests/test_a.py", 'open(TEMPLATE_DIR / "a.py")\n', [reads("a.py")]),
        (
            "tests/test_a.py",
            'def test_a(template_dir):\n    open(template_dir / "a.py")\n',
            [reads("a.py", 2)],
        ),
        ("tests/test_a.py", 'open(attempt_root / "a.py")\n', [reads("a.py")]),
        ("tests/test_a.py", 'open(temperature / "a.py")\n', [reads("a.py")]),
        (
            "tests/test_a.py",
            'subprocess.run(["git", "log"], cwd=template_root)\n',
            [runs("git log")],
        ),
        ("tests/test_a.py", 'open(tmpdir / "a.py")\n', []),
        ("tests/test_a.py", 'open(TMPDIR / "a.py")\n', []),
        ("tests/test_a.py", 'open(tempdir / "a.py")\n', []),
        ("tests/test_a.py", 'open(tmpfile.parent / "a.py")\n', []),
        ("tests/test_a.py", 'open(Path(tempfile.mkdtemp()) / "a.py")\n', []),
        ("tests/test_a.py", 'open(Path(mkstemp()[1]).parent / "a.py")\n', []),
        ("tests/test_a.py", 'open(Path(gettempdir()) / "a.py")\n', []),
        ("tests/test_a.py", 'open(tmp_path_factory.mktemp("x") / "a.py")\n', []),
        ("tests/test_a.py", 'subprocess.run(["git", "log"], cwd=work_tmp2)\n', []),
        ("src/a.test.ts", 'readFileSync(join(templateDir, "cart.ts"));\n', [reads("cart.ts")]),
        ("src/a.test.ts", 'readFileSync(join(attemptDir, "cart.ts"));\n', [reads("cart.ts")]),
        ("src/a.test.ts", 'readFileSync(join(tmpDir, "cart.ts"));\n', []),
        ("src/a.test.ts", 'readFileSync(join(testTempRoot, "cart.ts"));\n', []),
        ("src/a.test.ts", 'readFileSync(join(TMPDir, "cart.ts"));\n', []),
        ("src/a.test.ts", 'readFileSync(join(fs.mkdtempSync("x"), "cart.ts"));\n', []),
    ],
)
def test_a_temporary_folder_is_named_by_a_whole_word_not_by_part_of_one(
    path: str, source: str, expected: list[tuple[str, int, str]]
) -> None:
    assert found(path, source) == expected


@pytest.mark.parametrize(
    ("source", "expected"),
    [
        (
            'import { execSync as run } from "child_process";\nrun("git log");\n',
            [runs("git log", 2)],
        ),
        (
            'import { spawnSync as sh } from "node:child_process";\nsh("git", ["log"]);\n',
            [runs("git log", 2)],
        ),
        (
            'const { execSync: run } = require("child_process");\nrun("git log");\n',
            [runs("git log", 2)],
        ),
        (
            'import { execSync } from "child_process";\nexecSync("git log");\n',
            [runs("git log", 2)],
        ),
        (
            'const exec = promisify(cp.exec);\nexec("git log");\n',
            [runs("git log", 2)],
        ),
        (
            'import { exec } from "child_process";\nconst execAsync = promisify(exec);\n'
            'await execAsync("git log");\n',
            [runs("git log", 3)],
        ),
        (
            'const cp = require("child_process");\nconst run = util.promisify(cp.execFile);\n'
            'await run("git", ["log"]);\n',
            [runs("git log", 3)],
        ),
        ('const run = promisify(readFile);\nrun("git log");\n', []),
        ('const run = wrap(execSync);\nrun("git log");\n', []),
        ('const run = promisify();\nrun("git log");\n', []),
        ('const run = promisify(run);\nrun("git log");\n', []),
        ('import { render as run } from "./ui";\nrun("git log");\n', []),
        ('const { format: run } = require("util");\nrun("git log");\n', []),
    ],
)
def test_a_renamed_child_process_runner_is_followed_to_the_name_it_renames(
    source: str, expected: list[tuple[str, int, str]]
) -> None:
    assert found("src/a.test.ts", source) == expected


@pytest.mark.parametrize(
    ("source", "expected"),
    [
        (
            "ROOT = Path(__file__).parents[1]\n\n\ndef test_a(tmp_path):\n"
            '    path = ROOT / "src" / "a.py"\n    text = path.read_text()\n'
            '    path = tmp_path / "a.py"\n    path.write_text(text)\n',
            [reads("src/a.py", 6)],
        ),
        (
            'def test_a(tmp_path):\n    path = tmp_path / "a.py"\n    path.read_text()\n'
            '    path = ROOT / "src" / "a.py"\n',
            [],
        ),
        (
            'def test_a(tmp_path):\n    path = ROOT + "/src/a.py"\n    open(path).read()\n'
            '    path = tmp_path / "copy.py"\n',
            [reads("/src/a.py", 3)],
        ),
        (
            'def test_a(tmp_path):\n    path = tmp_path / "a.py"\n'
            '    path = ROOT / "src" / "a.py"\n    path.read_text()\n',
            [reads("src/a.py", 4)],
        ),
        (
            'def test_a(tmp_path):\n    path = ROOT / "src" / "a.py"\n'
            '    path = tmp_path / "a.py"\n    path.read_text()\n',
            [],
        ),
        ('path = ROOT / "src"\npath = path / "a.py"\nopen(path)\n', [reads("src/a.py", 3)]),
        (
            'path = ROOT / "src" / "a.py"\npath = tmp_path / copy(\n    open(path).read())\n',
            [reads("src/a.py", 3)],
        ),
        (
            'for name in names:\n    if name:\n        open(p)\n    p = "src/a.py"\n',
            [reads("src/a.py", 3)],
        ),
        ('def helper(p):\n    open(p)\n    p = "src/a.py"\n', []),
    ],
)
def test_a_python_variable_read_stands_for_its_last_assignment_before_the_read(
    source: str, expected: list[tuple[str, int, str]]
) -> None:
    assert found("tests/test_a.py", source) == expected


@pytest.mark.parametrize(
    ("source", "expected"),
    [
        (
            'let p = "src/a.ts";\nfs.readFileSync(p);\np = path.join(os.tmpdir(), "a.ts");\n',
            [reads("src/a.ts", 2)],
        ),
        ('let p = path.join(os.tmpdir(), "a.ts");\nfs.readFileSync(p);\np = "src/a.ts";\n', []),
        (
            'let p = join(tmpdir(), "x.ts");\np = join(__dirname, "../src/cart.ts");\n'
            "readFileSync(p);\n",
            [reads("../src/cart.ts", 3)],
        ),
        ('let p = "src/a.ts";\np = join(tmpdir(), "a.ts");\nreadFileSync(p);\n', []),
        (
            'let p = join(tmpdir(), "a.ts");\nif (x) { p = "src/a.ts"; }\nreadFileSync(p);\n',
            [reads("src/a.ts", 3)],
        ),
        (
            'let p = "src/a.ts";\n'
            'test("a", () => { p = join(tmpdir(), "a.ts"); readFileSync(p); });\n',
            [],
        ),
        ('let p = "src";\np = join(p, "a.ts");\nreadFileSync(p);\n', [reads("src/a.ts", 3)]),
        ('p = "src/a.ts";\nreadFileSync(p);\n', [reads("src/a.ts", 2)]),
        ('let p = join(tmpdir(), "a.ts");\nobj.p = "src/a.ts";\nreadFileSync(p);\n', []),
        ('function load(p) { readFileSync(p); p = "src/a.ts"; }\n', []),
    ],
)
def test_a_javascript_variable_read_stands_for_its_last_assignment_before_the_read(
    source: str, expected: list[tuple[str, int, str]]
) -> None:
    assert found("src/a.test.ts", source) == expected
