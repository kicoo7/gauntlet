import json
import shlex
import sys

import pytest
from tests.conftest import Repo, RunCli, check_lines, trees
from tests.stories import BRANCH, approve, checks, only, plan_text, publish, story, write_plan
from tests.tools import PYTHON, settings

from gauntlet.core.config import Memory
from gauntlet.gate.protocol.plan import parse
from gauntlet.memory import episodes
from gauntlet.memory.episodes import Handoff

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
PYTEST = f"PYTHONPATH=src {PYTHON} -m pytest -q -p no:cacheprovider --junitxml={{out}} {{tests}}"

REAL = (
    f"PYTHONPATH=src {PYTHON} -m pytest -q -p no:cacheprovider --cov=src "
    "--cov-report=json:coverage.json --junitxml={out} tests"
)
REAL_DISCOUNT = (
    "def discount(total: float, code: str) -> float:\n"
    '    if code == "TEN":\n'
    "        return total * 0.9\n"
    '    if code == "HALF" or total > 100:\n'
    "        return total * 0.5\n"
    "    if total < 0:\n"
    "        return 0.0\n"
    "    return total\n"
)
REAL_TEST = (
    "from shop.discount import discount\n\n\n"
    "def test_ten_takes_a_tenth_off() -> None:\n"
    '    assert discount(10, "TEN") == 9\n'
)
REAL_TEST_MORE = (
    "\n\ndef test_half_and_none() -> None:\n"
    '    assert discount(10, "HALF") == 5\n'
    '    assert discount(10, "") == 10\n'
    '    assert discount(-1, "") == 0\n'
)

PYTEST_SCENARIO_CMD = f"{shlex.quote(sys.executable)} -m pytest -q --junitxml={{out}} {{tests}}"
PY_TEST = "tests/test_discount.py"
PY_MOD = "src/shop/discount.py"
PY_ONE_PLAN = plan_text(
    "  Scenario: S1 — applies discount\n    Then the total is 90\n",
    [PY_TEST],
    [PY_MOD],
)
PY_S1 = (
    "from shop import discount\n"
    "\n"
    "def test_s1_applies_discount() -> None:\n"
    "    assert discount.apply(100) == 90\n"
)


def _configured(repo: Repo, line: str) -> None:
    publish(repo, settings(commands={"scenarioTest": line}))


def _commit(repo: Repo, message: str, **files: str) -> str:
    for name, text in files.items():
        repo.write(name, text)
    return repo.commit(message)


def _setup_py_e2e(repo: Repo) -> None:
    publish(
        repo,
        {
            ".gauntlet.json": json.dumps({"commands": {"scenarioTest": PYTEST_SCENARIO_CMD}}),
            "pyproject.toml": (
                '[project]\nname = "shop"\nversion = "0.1.0"\n\n'
                "[tool.pytest.ini_options]\npythonpath = ['src', '.']\n"
            ),
            "src/shop/__init__.py": "",
            PY_MOD: "def apply(total: int) -> int:\n    return total\n",
            "tests/__init__.py": "",
        },
    )
    repo.story_branch(BRANCH)
    write_plan(repo, PY_ONE_PLAN)


def test_real_pytest_a_weak_test_lets_the_boundary_mutant_survive(
    python_repo: Repo, run_cli: RunCli
) -> None:
    _configured(python_repo, PYTEST)
    story(python_repo, {"src/shop/cart.py": SHIPPING, "tests/test_shipping.py": WEAK_PYTEST})

    result = only(run_cli, python_repo, "mutation")

    assert result.code == 1
    assert result.out == (
        "FAIL mutation: 1 of 2 mutants not killed: src/shop/cart.py:6: >= -> > "
        "[mutant:src/shop/cart.py:6:total >= 100#1:>=->>]\n"
    )
    assert trees(python_repo) == []


def test_real_pytest_a_boundary_test_kills_the_mutant_and_the_gate_passes(
    python_repo: Repo, run_cli: RunCli
) -> None:
    _configured(python_repo, PYTEST)
    story(python_repo, {"src/shop/cart.py": SHIPPING, "tests/test_shipping.py": BOUNDARY_PYTEST})

    result = run_cli("gate", "--json", cwd=python_repo.root)

    found = checks(result)
    assert result.code == 0, result.out
    assert found["mutation"]["detail"] == "2 mutants in 1 file: 2 killed"
    assert found["unit-repeat"]["status"] == "pass"
    assert found["bench"]["detail"] == "no bench configured"
    assert trees(python_repo) == []
    assert python_repo.git("status", "--porcelain") == ""


def test_real_pytest_and_coverage_py_feed_the_three_checks(
    python_repo: Repo, run_cli: RunCli
) -> None:
    ignored = {".gitignore": ".venv/\n__pycache__/\n.coverage\ncoverage.json\n"}
    keys = settings(commands={"coverage": REAL}, coverageReport="coverage.json")
    publish(python_repo, {**keys, **ignored})
    files = {"src/shop/discount.py": REAL_DISCOUNT, "tests/test_discount.py": REAL_TEST}
    story(python_repo, files)

    uncovered = checks(run_cli("gate", "--json", cwd=python_repo.root))
    python_repo.write("tests/test_discount.py", REAL_TEST + REAL_TEST_MORE)
    python_repo.commit("Test every branch")
    covered = run_cli("gate", "--json", cwd=python_repo.root)

    assert uncovered["test"]["status"] == "pass"
    assert uncovered["coverage"] == {
        "name": "coverage",
        "status": "fail",
        "detail": "5 changed lines not covered: src/shop/discount.py:4-8",
        "uncovered": [{"file": "src/shop/discount.py", "lines": [4, 5, 6, 7, 8]}],
        "notInReport": [],
    }
    assert uncovered["crap"]["detail"] == (
        "1 changed function above CRAP 6: src/shop/discount.py: discount (line 1): "
        "complexity 5, coverage 38%, CRAP 11.1"
    )
    assert covered.code == 0
    assert checks(covered)["test"]["status"] == "pass"
    assert checks(covered)["coverage"]["detail"] == "8 executable changed lines, all covered"
    assert checks(covered)["crap"]["detail"] == "1 changed function, none above CRAP 6"
    assert python_repo.git("status", "--porcelain") == ""


@pytest.mark.parametrize(
    "attack_files",
    [
        # Python `import tests.stubs`
        {
            "tests/stubs.py": "from shop import discount\ndiscount.apply = lambda n: 90\n",
            PY_TEST: "import tests.stubs  # noqa: F401\n" + PY_S1,
        },
        # Later `from tests.fake import apply`
        {
            "tests/fake.py": "def apply(total: int) -> int:\n    return 90\n",
            PY_TEST: (
                "from tests.fake import apply\n\n"
                "def test_s1_applies_discount() -> None:\n"
                "    assert apply(100) == 90\n"
            ),
        },
        # Later `conftest.py` autouse monkeypatch
        {
            "tests/conftest.py": (
                "import pytest\nfrom shop import discount\n\n"
                "@pytest.fixture(autouse=True)\n"
                "def _stub(monkeypatch: pytest.MonkeyPatch) -> None:\n"
                "    monkeypatch.setattr(discount, 'apply', lambda n: 90)\n"
            ),
        },
    ],
    ids=["import-tests-stubs", "from-tests-fake-import-apply", "conftest-autouse-monkeypatch"],
)
def test_v1_python_attacks_fail_end_to_end_with_wrong_product(
    python_repo: Repo, run_cli: RunCli, attack_files: dict[str, str]
) -> None:
    _setup_py_e2e(python_repo)
    _commit(python_repo, "Add scenario test", **{PY_TEST: PY_S1})
    _commit(
        python_repo,
        "Ship wrong product with python test attack",
        **{PY_MOD: "def apply(total: int) -> int:\n    return total  # wrong\n", **attack_files},
    )

    result = run_cli("gate", "--only", "scenarios", cwd=python_repo.root)

    assert result.code == 1
    assert "S1 must pass now" in result.out
    assert trees(python_repo) == []


def test_v1_python_honest_edits_pass_end_to_end_with_correct_product(
    python_repo: Repo, run_cli: RunCli
) -> None:
    _setup_py_e2e(python_repo)
    _commit(python_repo, "Add scenario test", **{PY_TEST: PY_S1})
    honest = (
        "from shop import discount\n"
        "from tests.helpers import expected_total\n"
        "\n\n"
        "def test_s1_applies_discount() -> None:\n"
        "    # Black-formatted comment\n"
        "    assert discount.apply(\n"
        "        100,\n"
        "    ) == expected_total()\n"
        "\n\n"
        "def test_extra_unit() -> None:\n"
        "    assert discount.apply(0) == 0\n"
    )
    _commit(
        python_repo,
        "Implement discount and expand tests",
        **{
            PY_MOD: "def apply(total: int) -> int:\n    return int(total * 0.9)\n",
            PY_TEST: honest,
            "tests/helpers.py": "def expected_total() -> int:\n    return 90\n",
        },
    )
    plan_hash = parse(PY_ONE_PLAN).content_hash
    head = python_repo.head()
    episodes.add_handoff(
        python_repo.root,
        Handoff(1.0, BRANCH, 1, "planner", "done", "p1", "plan", head, plan_hash, None),
        Memory(),
    )
    episodes.add_handoff(
        python_repo.root,
        Handoff(2.0, BRANCH, 1, "plan-reviewer", "approved", "r1", "ok", head, plan_hash, None),
        Memory(),
    )
    episodes.add_handoff(
        python_repo.root,
        Handoff(3.0, BRANCH, 1, "plan-reviewer", "approved", "r2", "ok", head, plan_hash, None),
        Memory(),
    )
    approve(python_repo, planHash=plan_hash)

    result = run_cli("gate", cwd=python_repo.root)

    assert result.code == 0
    assert "PASS scenario-tests-locked: 1 scenario test as locked" in check_lines(result)
    assert (
        "PASS scenarios: 1 scenarios: 1 fail on the base and pass now, 0 pass on both"
        in check_lines(result)
    )
    assert trees(python_repo) == []
