"""The scanner behind the `test-isolation` check: which calls of a test file read product
source text or run git."""

import pytest

from gauntlet.ast_engine import ParseError
from gauntlet.config import Config
from gauntlet.isolation_scan import READS_SOURCE, RUNS_GIT, Finding, scan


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
        ("readFileSync(`${dir}/cart.ts`);\n", []),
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
