import os
import re
import shlex
import shutil
import subprocess
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import NamedTuple, Protocol

import pytest

from gauntlet import cli, gate_checks, git_ops, state

GIT_OPTIONS = ("-c", "init.defaultBranch=main", "-c", "commit.gpgsign=false")

README = "# Shop\n\nA small shop.\n"

JS_FILES = {
    "README.md": README,
    ".gitignore": "node_modules/\n",
    "package.json": '{"name": "shop", "private": true, "scripts": {"test": "vitest run"}}\n',
    "tsconfig.json": '{"compilerOptions": {"strict": true}}\n',
    "src/cart.ts": (
        "export function total(prices: number[]): number {\n"
        "  return prices.reduce((sum, price) => sum + price, 0);\n"
        "}\n"
    ),
    "src/cart.test.ts": (
        'import { expect, test } from "vitest";\n'
        'import { total } from "./cart";\n'
        "\n"
        'test("adds the prices", () => {\n'
        "  expect(total([1, 2])).toBe(3);\n"
        "});\n"
    ),
}
JS_DEPENDENCIES = {
    "node_modules/left-pad/package.json": '{"name": "left-pad", "version": "1.3.0"}\n',
    "node_modules/left-pad/index.js": "module.exports = (text) => text;\n",
}

PYTHON_FILES = {
    "README.md": README,
    ".gitignore": ".venv/\n__pycache__/\n",
    "pyproject.toml": '[project]\nname = "shop"\nversion = "0.1.0"\n',
    "src/shop/__init__.py": "",
    "src/shop/cart.py": "def total(prices: list[float]) -> float:\n    return sum(prices)\n",
    "tests/test_cart.py": (
        "from shop.cart import total\n"
        "\n"
        "\n"
        "def test_adds_the_prices() -> None:\n"
        "    assert total([1, 2]) == 3\n"
    ),
}
PYTHON_DEPENDENCIES = {
    ".venv/pyvenv.cfg": "version = 3.12.0\n",
    ".venv/lib/site.py": "",
}


def run_git(cwd: Path, *args: str) -> str:
    done = subprocess.run(
        ["git", *GIT_OPTIONS, *args], cwd=cwd, check=True, capture_output=True, text=True
    )
    return done.stdout.strip()


@dataclass(frozen=True)
class Repo:
    """A checkout on `main` with a bare `origin` beside it, `origin/main` pushed and
    `origin/HEAD` set. `dep_dir` is its untracked, ignored dependency folder."""

    root: Path
    origin: Path
    dep_dir: str
    dep_file: str
    source: str

    def git(self, *args: str) -> str:
        return run_git(self.root, *args)

    def write(self, name: str, text: str) -> Path:
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
        return path

    def commit(self, message: str) -> str:
        self.git("add", "--all")
        self.git("commit", "--message", message)
        return self.head()

    def head(self) -> str:
        return self.git("rev-parse", "HEAD")

    def story_branch(self, name: str = "feat/cart") -> None:
        self.git("switch", "--create", name)

    def linked_worktree(self, branch: str = "feat/linked") -> Path:
        path = self.root.parent / "linked"
        self.git("worktree", "add", "-b", branch, str(path), "origin/main")
        return path


def trees(repo: Repo) -> list[str]:
    """The throwaway trees the clone still has: the name of each folder that is left, and
    "record" for each git worktree record."""
    left = [path.name for path in git_ops.trees_dir(repo.root).glob("*")]
    records = repo.git("worktree", "list", "--porcelain").count("worktree ")
    return [*left, *["record"] * (records - 1)]


def _build(
    folder: Path, files: Mapping[str, str], dependencies: Mapping[str, str], source: str
) -> Repo:
    origin, root = folder / "origin.git", folder / "checkout"
    run_git(folder, "init", "--bare", str(origin))
    run_git(folder, "init", str(root))
    dep_file = next(iter(dependencies))
    repo = Repo(root, origin, dep_file.split("/")[0], dep_file, source)
    repo.git("config", "user.name", "Test Author")
    repo.git("config", "user.email", "author@example.com")
    for name, text in files.items():
        repo.write(name, text)
    repo.commit("Start the shop")
    for name, text in dependencies.items():
        repo.write(name, text)
    repo.git("remote", "add", "origin", str(origin))
    repo.git("push", "--set-upstream", "origin", "main")
    repo.git("remote", "set-head", "origin", "main")
    return repo


@pytest.fixture(autouse=True)
def isolated_git(monkeypatch: pytest.MonkeyPatch) -> None:
    """Keep the developer's git settings and any outer git command out of every test."""
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", os.devnull)
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    for name in ("GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE", "GIT_COMMON_DIR"):
        monkeypatch.delenv(name, raising=False)


@pytest.fixture(autouse=True)
def isolated_credentials(monkeypatch: pytest.MonkeyPatch) -> None:
    """Take the developer's own credentials out of the environment, so that a test decides
    which variables the gate has to keep from the commands it runs."""
    for name in gate_checks.scrubbed(os.environ, ()):
        monkeypatch.delenv(name)


@pytest.fixture(autouse=True)
def isolated_cache(
    monkeypatch: pytest.MonkeyPatch, tmp_path_factory: pytest.TempPathFactory
) -> Path:
    """Keep throwaway trees out of the developer's own cache folder."""
    cache = tmp_path_factory.mktemp("cache").resolve()
    monkeypatch.setenv("XDG_CACHE_HOME", str(cache))
    return cache


def add_script(folder: Path, name: str, body: str) -> None:
    """Put a program `name` into `folder` that runs the shell script `body`."""
    path = folder / name
    path.write_text(f"#!/bin/sh\n{body}\n", encoding="utf-8")
    path.chmod(0o755)


def add_program(folder: Path, name: str, line: str) -> None:
    """Put a program `name` into `folder` that runs the shell command line `line` followed by
    its own arguments."""
    add_script(folder, name, f'exec {line} "$@"')


@pytest.fixture
def bin_dir(monkeypatch: pytest.MonkeyPatch, tmp_path_factory: pytest.TempPathFactory) -> Path:
    """A folder that is the whole PATH and holds only git, so that a test decides which other
    programs this machine has."""
    folder = tmp_path_factory.mktemp("bin").resolve()
    git = shutil.which("git")
    assert git
    add_program(folder, "git", shlex.quote(git))
    monkeypatch.setenv("PATH", str(folder))
    return folder


@pytest.fixture
def js_repo(tmp_path: Path) -> Repo:
    return _build(tmp_path.resolve(), JS_FILES, JS_DEPENDENCIES, "src/cart.ts")


@pytest.fixture
def python_repo(tmp_path: Path) -> Repo:
    return _build(tmp_path.resolve(), PYTHON_FILES, PYTHON_DEPENDENCIES, "src/shop/cart.py")


@pytest.fixture(params=["js_repo", "python_repo"])
def repo(request: pytest.FixtureRequest) -> Repo:
    return request.getfixturevalue(request.param)


class Result(NamedTuple):
    code: int
    out: str
    err: str

    @property
    def next_lines(self) -> list[str]:
        return [line for line in self.err.splitlines() if line.startswith("next: ")]


_BASELINE_LINE = re.compile(r"baseline [0-9a-f]{12}: (cached|measured in \d+\.\ds)")
_TIER_LINE = re.compile(r"tier [012]: ")
_CAPS_LINE = re.compile(r"caps from |built-in caps: ")


_SABOTAGE_LINE = re.compile(
    r"sabotage: \d+ proved(?: \(testGlobs match \d+ of \d+ test files\))?"
    r"(?:; \d+ unproved \([^)]*\))?(?:; \d+ not covered \([^)]*\))? "
    r"\((?:cached|measured in \d+\.\ds)\)"
)


def check_lines(result: Result) -> list[str]:
    """The lines a gate run that loaded the baseline printed about its checks: all but the
    first, which is about the baseline, and the lines about the risk tier, where the caps came
    from and the sabotage proof, which a whole gate run prints after it."""
    first, *rest = result.out.splitlines()
    assert _BASELINE_LINE.fullmatch(first), first
    if rest and _TIER_LINE.match(rest[0]):
        rest = rest[1:]
    if rest and _CAPS_LINE.match(rest[0]):
        rest = rest[1:]
    if rest and _SABOTAGE_LINE.fullmatch(rest[0]):
        rest = rest[1:]
    return rest


class RunCli(Protocol):
    def __call__(self, *args: str, cwd: Path) -> Result: ...


@pytest.fixture
def run_cli(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> RunCli:
    """Run `gauntlet-next <args>` in-process from the folder `cwd`."""

    def run(*args: str, cwd: Path) -> Result:
        monkeypatch.chdir(cwd)
        capsys.readouterr()
        code = cli.main(list(args))
        captured = capsys.readouterr()
        return Result(code, captured.out, captured.err)

    return run


class FakeTime:
    """A clock the test moves by hand, in seconds since the epoch."""

    def __init__(self) -> None:
        self.at = 1_000_000.0

    def __call__(self) -> float:
        return self.at

    def wait(self, minutes: float) -> None:
        self.at += minutes * 60


@pytest.fixture
def fake_time(monkeypatch: pytest.MonkeyPatch) -> FakeTime:
    """Give the Coder clock a time that moves only when the test says so."""
    found = FakeTime()
    monkeypatch.setattr(state, "now", found)
    return found
