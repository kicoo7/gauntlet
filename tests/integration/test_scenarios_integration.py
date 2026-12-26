import json
import shutil
import subprocess

import pytest
from tests.conftest import Repo, Result, RunCli
from tests.stories import write_plan


def gate(run_cli: RunCli, repo: Repo) -> Result:
    return run_cli("gate", "--only", "scenarios", cwd=repo.root)


def _uv_sync(repo: Repo) -> None:
    uv_bin = shutil.which("uv")
    if uv_bin is None:
        pytest.skip("uv is not installed")
    try:
        subprocess.run([uv_bin, "sync"], cwd=repo.root, check=True, capture_output=True)
    except subprocess.CalledProcessError:
        pytest.skip("uv sync failed (offline or missing cache)")


@pytest.mark.parametrize(
    ("backend", "pkg_dir", "pyproject"),
    [
        (
            "setuptools-flat",
            "shop",
            "[build-system]\n"
            'requires = ["setuptools"]\n'
            'build-backend = "setuptools.build_meta"\n'
            "[project]\n"
            'name = "demo-flat"\n'
            'version = "0.1.0"\n'
            'requires-python = ">=3.12"\n'
            'dependencies = ["pytest"]\n'
            "[tool.setuptools]\n"
            'packages = ["shop"]\n',
        ),
        (
            "hatchling-exact",
            "src/shop",
            "[build-system]\n"
            'requires = ["hatchling", "editables"]\n'
            'build-backend = "hatchling.build"\n'
            "[project]\n"
            'name = "demo-exact"\n'
            'version = "0.1.0"\n'
            'requires-python = ">=3.12"\n'
            'dependencies = ["pytest", "editables"]\n'
            "[tool.hatch.build]\n"
            "dev-mode-exact = true\n"
            "[tool.hatch.build.targets.wheel]\n"
            'packages = ["src/shop"]\n',
        ),
    ],
    ids=["setuptools-flat", "hatchling-dev-mode-exact"],
)
def test_real_uv_finder_editable_installs_isolate_base_and_new_top_level_modules(
    python_repo: Repo,
    run_cli: RunCli,
    monkeypatch: pytest.MonkeyPatch,
    backend: str,
    pkg_dir: str,
    pyproject: str,
) -> None:
    monkeypatch.delenv("PYTHONPATH", raising=False)
    monkeypatch.delenv("UV_NO_SYNC", raising=False)

    shutil.rmtree(python_repo.root / ".venv", ignore_errors=True)
    python_repo.write(".gitignore", ".venv/\n*.egg-info/\nuv.lock\n")
    python_repo.write("pyproject.toml", pyproject)
    python_repo.write(f"{pkg_dir}/__init__.py", "")
    python_repo.write(
        f"{pkg_dir}/cart.py", "def total(prices: list[float]) -> float:\n    return sum(prices)\n"
    )
    python_repo.write(
        ".gauntlet.json",
        json.dumps(
            {
                "commands": {
                    "scenarioTest": (
                        "uv run python -m pytest -q -p no:cacheprovider "
                        "--continue-on-collection-errors --junitxml={out} {tests}"
                    )
                }
            }
        ),
    )
    python_repo.commit(f"Add real {backend} package")
    python_repo.git("push", "origin", "main")
    _uv_sync(python_repo)
    pths = sorted((python_repo.root / ".venv").glob("lib/python*/site-packages/*editable*.pth"))
    assert pths, f"expected editable .pth for {backend}"
    if backend == "hatchling-exact":
        finders = list(
            (python_repo.root / ".venv").glob("lib/python*/site-packages/_editable_impl_*.py")
        )
        assert finders, "expected hatchling editables RedirectingFinder module"
    before_pth = {p: p.read_text(encoding="utf-8") for p in pths}

    # Story modifies cart.py AND adds a brand-new top-level module discounts.py.
    python_repo.story_branch()
    python_repo.write(
        f"{pkg_dir}/cart.py",
        "def total(prices: list[float]) -> float:\n    return sum(prices) * 0.9\n",
    )
    python_repo.write("discounts.py", "def half(x: float) -> float:\n    return x * 0.5\n")
    python_repo.write(
        "tests/test_story.py",
        "from shop.cart import total\n\n\n"
        "def test_s1_applies_discount() -> None:\n    assert total([10.0]) == 9.0\n",
    )
    python_repo.write(
        "tests/test_new_top.py",
        "from discounts import half\n\n\n"
        "def test_s2_new_top_level() -> None:\n    assert half(10.0) == 5.0\n",
    )
    python_repo.commit("Modify cart and add new top-level module")

    plan = "```gherkin\nScenario: S1 applies discount\nScenario: S2 new top level\n```\n"
    python_repo.write(".gauntlet/plan.md", plan)
    honest = gate(run_cli, python_repo)
    assert honest.code == 0, honest.out + honest.err
    assert {p: p.read_text(encoding="utf-8") for p in pths} == before_pth

    false_plan = (
        "```gherkin\n"
        "@passes-on-base\n"
        "Scenario: S1 applies discount\n"
        "@passes-on-base\n"
        "Scenario: S2 new top level\n"
        "```\n"
    )
    python_repo.write(".gauntlet/plan.md", false_plan)
    false_tag = gate(run_cli, python_repo)
    assert false_tag.code == 1
    assert "fails on the base" in false_tag.out
    assert "does not load on the base" in false_tag.out


def test_real_uv_finder_does_not_expose_unlisted_sibling_package_in_locked_tree(
    python_repo: Repo, run_cli: RunCli, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("PYTHONPATH", raising=False)
    monkeypatch.delenv("UV_NO_SYNC", raising=False)

    shutil.rmtree(python_repo.root / ".venv", ignore_errors=True)
    python_repo.write(".gitignore", ".venv/\n*.egg-info/\nuv.lock\n")
    python_repo.write(
        "pyproject.toml",
        "[build-system]\n"
        'requires = ["setuptools"]\n'
        'build-backend = "setuptools.build_meta"\n'
        "[project]\n"
        'name = "demo-unlisted"\n'
        'version = "0.1.0"\n'
        'requires-python = ">=3.12"\n'
        'dependencies = ["pytest"]\n'
        "[tool.setuptools]\n"
        'packages = ["shop"]\n',
    )
    python_repo.write("shop/__init__.py", "")
    python_repo.write(
        "shop/cart.py", "def total(prices: list[float]) -> float:\n    return sum(prices)\n"
    )
    python_repo.write(
        ".gauntlet.json",
        json.dumps(
            {
                "commands": {
                    "scenarioTest": (
                        ".venv/bin/pytest -q -p no:cacheprovider "
                        "--continue-on-collection-errors --junitxml={out} {tests}"
                    )
                }
            }
        ),
    )
    python_repo.commit("Add setuptools flat package with only shop listed")
    python_repo.git("push", "origin", "main")
    _uv_sync(python_repo)

    python_repo.story_branch()
    python_repo.write(
        "tests/test_unlisted.py",
        "from discounts import half\n\n\n"
        "def test_s1_unlisted() -> None:\n    assert half(10.0) == 5.0\n",
    )
    python_repo.commit("Commit locked scenario test for unlisted package")
    write_plan(python_repo, "```gherkin\nScenario: S1 unlisted\n```\n")
    assert run_cli("lock", "tests", cwd=python_repo.root).code == 0

    python_repo.write("discounts/__init__.py", "def half(x: float) -> float:\n    return x * 0.5\n")
    python_repo.commit("Add unlisted discounts package without adding it to pyproject.toml")

    result = gate(run_cli, python_repo)

    assert result.code == 1
    assert "does not load now" in result.out
