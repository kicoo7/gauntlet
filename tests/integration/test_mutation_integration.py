import shutil
import subprocess
from pathlib import Path

import pytest
from tests.conftest import Repo, RunCli, trees
from tests.stories import only, publish, story
from tests.tools import settings

from gauntlet.core import git_ops

SHIPPING = (
    "def total(prices: list[float]) -> float:\n"
    "    return sum(prices)\n"
    "\n"
    "\n"
    "def free_shipping(total: float) -> bool:\n"
    "    return total >= 100\n"
)
WEAK_PYTEST = (
    "from shop.cart import free_shipping\n"
    "\n"
    "\n"
    "def test_large_orders_ship_free() -> None:\n"
    "    assert free_shipping(150)\n"
    "\n"
    "\n"
    "def test_small_orders_pay() -> None:\n"
    "    assert not free_shipping(50)\n"
)
BOUNDARY_PYTEST = WEAK_PYTEST + (
    "\n\ndef test_an_order_of_exactly_100_ships_free() -> None:\n    assert free_shipping(100)\n"
)

HATCHLING = (
    "[build-system]\n"
    'requires = ["hatchling"{more}]\n'
    'build-backend = "hatchling.build"\n'
    "[project]\n"
    'name = "shop"\n'
    'version = "0.1.0"\n'
    'requires-python = ">=3.12"\n'
    'dependencies = ["pytest"{more}]\n'
    "[tool.hatch.build.targets.wheel]\n"
    'packages = ["src/shop"]\n'
)
SETUPTOOLS_FLAT = (
    "[build-system]\n"
    'requires = ["setuptools"]\n'
    'build-backend = "setuptools.build_meta"\n'
    "[project]\n"
    'name = "shop"\n'
    'version = "0.1.0"\n'
    'requires-python = ">=3.12"\n'
    'dependencies = ["pytest"]\n'
    "[tool.setuptools]\n"
    'packages = ["shop"]\n'
)
UV_PYTEST = "uv run python -m pytest -q -p no:cacheprovider --junitxml={out} {tests}"
VENV_PYTEST = ".venv/bin/python -m pytest -q -p no:cacheprovider --junitxml={out} {tests}"
UV_LAYOUTS = {
    "hatchling-src": ("src/shop", HATCHLING.format(more=""), UV_PYTEST),
    "hatchling-src-venv-python": ("src/shop", HATCHLING.format(more=""), VENV_PYTEST),
    "hatchling-src-pytest-pythonpath": (
        "src/shop",
        HATCHLING.format(more="") + '[tool.pytest.ini_options]\npythonpath = ["src"]\n',
        UV_PYTEST,
    ),
    "hatchling-dev-mode-exact": (
        "src/shop",
        HATCHLING.format(more=', "editables"') + "[tool.hatch.build]\ndev-mode-exact = true\n",
        VENV_PYTEST,
    ),
    "setuptools-flat": ("shop", SETUPTOOLS_FLAT, UV_PYTEST),
}


def synced(repo: Repo, package: str, pyproject: str, line: str) -> None:
    """Make the checkout a uv project with an editable install of its package in `.venv`,
    or skip the test where uv cannot install it."""
    uv = shutil.which("uv")
    if uv is None:
        pytest.skip("uv is not installed")
    shutil.rmtree(repo.root / ".venv", ignore_errors=True)
    repo.write(".gitignore", ".venv/\n*.egg-info/\nuv.lock\n__pycache__/\n")
    repo.write("pyproject.toml", pyproject)
    if package != "src/shop":
        repo.git("rm", "-r", "-q", "src/shop")
        repo.write(f"{package}/__init__.py", "")
        repo.write(f"{package}/cart.py", SHIPPING.split("\n\n\n")[0] + "\n")
    publish(repo, settings(commands={"scenarioTest": line}))
    try:
        subprocess.run([uv, "sync"], cwd=repo.root, check=True, capture_output=True)
    except subprocess.CalledProcessError:
        pytest.skip("uv sync failed (offline or missing cache)")
    assert installed(repo)


def installed(repo: Repo) -> dict[Path, str]:
    """The editable install files of the checkout's `.venv` with their text."""
    found = (repo.root / ".venv").glob("lib/python*/site-packages/*shop*")
    return {path: path.read_text(encoding="utf-8") for path in found if path.is_file()}


@pytest.mark.parametrize("layout", list(UV_LAYOUTS))
def test_real_uv_editable_installs_are_mutated_in_the_tree(
    python_repo: Repo, run_cli: RunCli, monkeypatch: pytest.MonkeyPatch, layout: str
) -> None:
    monkeypatch.delenv("PYTHONPATH", raising=False)
    monkeypatch.delenv("UV_NO_SYNC", raising=False)
    package, pyproject, line = UV_LAYOUTS[layout]
    synced(python_repo, package, pyproject, line)
    product = f"{package}/cart.py"
    story(python_repo, {product: SHIPPING, "tests/test_shipping.py": WEAK_PYTEST})
    before = installed(python_repo)

    weak = only(run_cli, python_repo, "mutation")
    python_repo.write("tests/test_shipping.py", BOUNDARY_PYTEST)
    python_repo.commit("Test the boundary")
    strong = only(run_cli, python_repo, "mutation")

    assert weak.out == (
        f"FAIL mutation: 1 of 2 mutants not killed: {product}:6: >= -> > "
        f"[mutant:{product}:6:total >= 100#1:>=->>]\n"
    )
    assert strong.out == "PASS mutation: 2 mutants in 1 file: 2 killed\n"
    assert trees(python_repo) == []
    assert not list(git_ops.trees_dir(python_repo.root).parent.glob("*/.*.py"))
    assert installed(python_repo) == before


NODE_TEST = "node --test --test-reporter=junit --test-reporter-destination={out} {tests}"
PNPM_WORKSPACE = {
    "pnpm-workspace.yaml": 'packages:\n  - "packages/*"\n',
    "packages/a/package.json": (
        '{"name": "@shop/a", "version": "1.0.0", "type": "module", "main": "src/discount.js"}\n'
    ),
    "packages/b/package.json": (
        '{"name": "@shop/b", "version": "1.0.0", "type": "module", '
        '"dependencies": {"@shop/a": "workspace:*"}}\n'
    ),
}
NODE_SPEC = (
    'import {{ describe, test }} from "node:test";\n'
    'import assert from "node:assert";\n'
    'import {{ big }} from "@shop/a";\n'
    'describe("big", () => {{\n'
    '  test("a large order is big", () => assert.ok(big(150)));\n'
    "{more}"
    "}});\n"
)
NODE_BOUNDARY = '  test("an order of exactly 100 is big", () => assert.ok(big(100)));\n'


def pnpm_installed(repo: Repo) -> None:
    """Make the checkout a pnpm workspace whose package `@shop/b` depends on `@shop/a`, as
    pnpm installs it, or skip the test where pnpm cannot install it."""
    pnpm, node = shutil.which("pnpm"), shutil.which("node")
    if pnpm is None or node is None:
        pytest.skip("pnpm or node is not installed")
    junit = subprocess.run([node, "--test-reporter=junit", "-e", ""], check=False).returncode == 0
    if not junit:
        pytest.skip("node has no JUnit test reporter")
    shutil.rmtree(repo.root / "node_modules")
    deps = ["node_modules", "packages/b/node_modules"]
    publish(
        repo, {**PNPM_WORKSPACE, **settings(depDirs=deps, commands={"scenarioTest": NODE_TEST})}
    )
    try:
        subprocess.run(
            [pnpm, "install", "--offline", "--config.confirmModulesPurge=false"],
            cwd=repo.root,
            check=True,
            capture_output=True,
        )
    except subprocess.CalledProcessError:
        pytest.skip("pnpm install failed")


def test_real_pnpm_workspace_packages_are_mutated_in_the_tree(
    js_repo: Repo, run_cli: RunCli
) -> None:
    pnpm_installed(js_repo)
    product = "packages/a/src/discount.js"
    spec = "packages/b/test/discount.test.js"
    hoisted = js_repo.root / "node_modules/.pnpm/node_modules/@shop/a"
    story(
        js_repo,
        {product: "export const big = (total) => total >= 100;\n", spec: NODE_SPEC.format(more="")},
    )

    weak = only(run_cli, js_repo, "mutation")
    js_repo.write(spec, NODE_SPEC.format(more=NODE_BOUNDARY))
    js_repo.commit("Test the boundary")
    strong = only(run_cli, js_repo, "mutation")

    assert hoisted.is_symlink()
    assert weak.out == (
        f"FAIL mutation: 1 of 1 mutant not killed: {product}:1: >= -> > "
        f"[mutant:{product}:1:total >= 100#1:>=->>]\n"
    )
    assert strong.out == "PASS mutation: 1 mutant in 1 file: 1 killed\n"
    assert trees(js_repo) == []
