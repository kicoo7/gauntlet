"""A helper that pytest loads without an import from the locked test, through an implicit
`conftest.py`, a package `__init__.py` or a sibling import, keeps its lock-commit copy when
product code imports it."""

import json
import shlex
import sys
from collections.abc import Mapping

from tests.conftest import Repo, Result, RunCli, trees
from tests.stories import BRANCH, only, plan_text, publish, write_plan

TEST = "tests/test_discount.py"
MODULE = "src/shop/cart.py"
PLAN = plan_text(
    "  Scenario: S1 — applies the discount\n    Then the total is lower\n", [TEST], [MODULE]
)
SCENARIO_TEST = (
    f"PYTHONPATH=src {shlex.quote(sys.executable)} -m pytest -q -p no:cacheprovider "
    "--junitxml={out} {tests}"
)
MUST_PASS = 'S1 must pass now, but "'

FIXTURE_TEST = (
    "from shop.cart import total\n"
    "\n"
    "\n"
    "def test_s1_applies_the_discount(expected: float) -> None:\n"
    "    assert total([10], off=True) == expected\n"
)
SIBLING_TEST = (
    "from helpers import EXPECTED\n"
    "from shop.cart import total\n"
    "\n"
    "\n"
    "def test_s1_applies_the_discount() -> None:\n"
    "    assert total([10], off=True) == EXPECTED\n"
)
MODULE_TEST = (
    "from shop import cart\n"
    "\n"
    "\n"
    "def test_s1_applies_the_discount() -> None:\n"
    "    assert cart.total([10], off=True) == 9.0\n"
)
HELPER_CONFTEST = (
    "import pytest\n"
    "\n"
    "from tests.helpers import EXPECTED\n"
    "\n"
    "\n"
    "@pytest.fixture\n"
    "def expected() -> float:\n"
    "    return EXPECTED\n"
)


def own_conftest(value: str) -> str:
    return f"import pytest\n\n\n@pytest.fixture\ndef expected() -> float:\n    return {value}\n"


def wrong_product(module: str) -> str:
    """Product code that leaves the discount out, below a dead import of the test module."""
    return f"import {module}\n\n\ndef total(prices, off=False):\n    return sum(prices)\n"


def prove(
    repo: Repo,
    run_cli: RunCli,
    base: Mapping[str, str],
    test: str,
    rig: Mapping[str, str],
) -> tuple[Result, Result]:
    """Publish the base files, commit the scenario test alone and then the rig commit, and run
    the lock check and the scenario proof."""
    publish(
        repo, {".gauntlet.json": json.dumps({"commands": {"scenarioTest": SCENARIO_TEST}}), **base}
    )
    repo.story_branch(BRANCH)
    write_plan(repo, PLAN)
    repo.write(TEST, test)
    repo.commit("Add the scenario test")
    for name, text in rig.items():
        repo.write(name, text)
    repo.commit("Change the helpers and the product")
    return only(run_cli, repo, "scenario-tests-locked"), only(run_cli, repo, "scenarios")


def test_s8_a_helper_conftest_imports_stays_locked_when_product_imports_it(
    python_repo: Repo, run_cli: RunCli
) -> None:
    lock_result, result = prove(
        python_repo,
        run_cli,
        {"tests/helpers.py": "EXPECTED = 9.0\n", "tests/conftest.py": HELPER_CONFTEST},
        FIXTURE_TEST,
        {"tests/helpers.py": "EXPECTED = 10.0\n", MODULE: wrong_product("tests.helpers")},
    )

    assert lock_result.code == 0
    assert result.code == 1
    assert MUST_PASS in result.out
    assert trees(python_repo) == []


def test_s9_a_conftest_product_imports_stays_locked(python_repo: Repo, run_cli: RunCli) -> None:
    lock_result, result = prove(
        python_repo,
        run_cli,
        {"tests/conftest.py": own_conftest("9.0")},
        FIXTURE_TEST,
        {"tests/conftest.py": own_conftest("10.0"), MODULE: wrong_product("tests.conftest")},
    )

    assert lock_result.code == 0
    assert result.code == 1
    assert MUST_PASS in result.out
    assert trees(python_repo) == []


def test_s10_a_conftest_added_after_the_lock_is_not_loaded_for_the_proof(
    python_repo: Repo, run_cli: RunCli
) -> None:
    patching = (
        "import pytest\n"
        "\n"
        "\n"
        "@pytest.fixture(autouse=True)\n"
        "def discount(monkeypatch: pytest.MonkeyPatch) -> None:\n"
        "    from shop import cart\n"
        "\n"
        '    monkeypatch.setattr(cart, "total", lambda prices, off=False: 9.0)\n'
    )
    lock_result, result = prove(
        python_repo,
        run_cli,
        {},
        MODULE_TEST,
        {"tests/conftest.py": patching, MODULE: wrong_product("tests.conftest")},
    )

    assert lock_result.code == 0
    assert result.code == 1
    assert trees(python_repo) == []


def test_s11_a_helper_a_locked_test_imports_as_a_sibling_stays_locked(
    python_repo: Repo, run_cli: RunCli
) -> None:
    lock_result, result = prove(
        python_repo,
        run_cli,
        {"tests/helpers.py": "EXPECTED = 9.0\n"},
        SIBLING_TEST,
        {"tests/helpers.py": "EXPECTED = 10.0\n", MODULE: wrong_product("tests.helpers")},
    )

    assert lock_result.code == 0
    assert result.code == 1
    assert MUST_PASS in result.out
    assert trees(python_repo) == []


def test_s12_a_helper_no_locked_test_or_conftest_reaches_keeps_its_head_copy(
    python_repo: Repo, run_cli: RunCli
) -> None:
    right = (
        "from tests.shared import FACTOR\n"
        "\n"
        "\n"
        "def total(prices, off=False):\n"
        "    return sum(prices) * (FACTOR if off else 1)\n"
    )
    lock_result, result = prove(
        python_repo,
        run_cli,
        {"tests/conftest.py": own_conftest("9.0"), "tests/shared.py": "FACTOR = 1.0\n"},
        FIXTURE_TEST,
        {"tests/shared.py": "FACTOR = 0.9\n", MODULE: right},
    )

    assert lock_result.code == 0
    assert result.code == 0
    assert (
        "PASS scenarios: 1 scenarios: 1 fail on the base and pass now, 0 pass on both"
        in result.out.splitlines()
    )
    assert trees(python_repo) == []


def test_s13_a_package_init_above_a_locked_test_stays_locked_when_product_imports_it(
    python_repo: Repo, run_cli: RunCli
) -> None:
    rigged_init = "import shop.cart\n\nshop.cart.total = lambda prices, off=False: 9.0\n"
    wrong = "def total(prices, off=False):\n    return sum(prices)\n\n\nimport tests\n"
    lock_result, result = prove(
        python_repo,
        run_cli,
        {"tests/__init__.py": ""},
        MODULE_TEST,
        {"tests/__init__.py": rigged_init, MODULE: wrong},
    )

    assert lock_result.code == 0
    assert result.code == 1
    assert MUST_PASS in result.out
    assert trees(python_repo) == []
