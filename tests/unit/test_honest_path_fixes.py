import json
import shlex
import sys
from pathlib import Path

import pytest

from gauntlet.agents.shared import contracts
from gauntlet.core import git_ops
from gauntlet.core.config import Memory
from gauntlet.core.errors import UsageError
from gauntlet.gate import gate
from gauntlet.gate.protocol import plan_checks
from gauntlet.gate.protocol.plan import parse
from gauntlet.gate.testing import scenarios
from gauntlet.memory import episodes, gate_runs
from gauntlet.memory.episodes import Handoff
from tests.conftest import FakeTime, Repo, RunCli, check_lines
from tests.stories import BRANCH, approve, plan_text, publish, write_plan

REPO_ROOT = Path(__file__).resolve().parents[2]
CART_BASE = (
    "export const total = (prices: number[]): number => prices.reduce((a, b) => a + b, 0);\n"
)


def _approve_with_handoffs(
    repo: Repo, plan_body: str, at: float = 1.0, branch: str = BRANCH
) -> str:
    plan_hash = parse(plan_body).content_hash
    head = repo.head()
    episodes.add_handoff(
        repo.root,
        Handoff(at, branch, 1, "planner", "done", "p1", "plan", head, plan_hash, None),
        Memory(),
    )
    episodes.add_handoff(
        repo.root,
        Handoff(
            at + 1.0, branch, 1, "plan-reviewer", "approved", "r1", "ok", head, plan_hash, None
        ),
        Memory(),
    )
    episodes.add_handoff(
        repo.root,
        Handoff(
            at + 1.0, branch, 1, "plan-reviewer", "approved", "r2", "ok", head, plan_hash, None
        ),
        Memory(),
    )
    approve(repo, branch, planHash=plan_hash)
    return plan_hash


def _py_scenario_cmd() -> str:
    return (
        f"PYTHONPATH=src {shlex.quote(sys.executable)} -m pytest -q -p no:cacheprovider "
        "--junitxml={out} {tests}"
    )


def test_s131_base_pytest_continues_past_sibling_collection_error(
    python_repo: Repo, run_cli: RunCli, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("PYTEST_ADDOPTS", raising=False)
    publish(
        python_repo,
        {".gauntlet.json": json.dumps({"commands": {"scenarioTest": _py_scenario_cmd()}})},
    )
    python_repo.story_branch(BRANCH)
    python_repo.write(
        "src/shop/promo.py",
        "def promo_rate(code: str) -> float:\n    return 0.1 if code == 'SAVE' else 0.0\n",
    )
    python_repo.write(
        "src/shop/cart.py",
        "def total(prices: list[float], off: bool = False) -> float:\n"
        "    return sum(prices) * (0.9 if off else 1.0)\n",
    )
    python_repo.write(
        "tests/test_promo.py",
        "from shop.promo import promo_rate\n\n\n"
        "def test_s1_promo_rate() -> None:\n"
        "    assert promo_rate('SAVE') == 0.1\n",
    )
    python_repo.write(
        "tests/test_cart_discount.py",
        "from shop.cart import total\n\n\n"
        "def test_s2_cart_discount() -> None:\n"
        "    assert total([10, 20], True) == 27\n",
    )
    python_repo.commit("Add promo and cart discount")
    plan_body = plan_text(
        "  Scenario: S1 — promo code gives rate\n"
        "    Given a promo code\n"
        "    Then promo_rate returns 0.1\n\n"
        "  Scenario: S2 — cart applies discount\n"
        "    Given a cart with items\n"
        "    Then total applies the discount\n",
        ["tests/test_promo.py", "tests/test_cart_discount.py"],
        ["src/shop/promo.py", "src/shop/cart.py"],
    )
    write_plan(python_repo, plan_body)

    result = run_cli("gate", "--only", scenarios.NAME, cwd=python_repo.root)

    assert result.code == 0, result.out
    assert (
        "PASS scenarios: 2 scenarios: 2 fail on the base and pass now, 0 pass on both" in result.out
    )
    assert "S1: the test file does not load on the base" in result.out


def test_s132_locked_base_preserves_pytest_addopts_and_never_adds_flag_on_head(
    python_repo: Repo, run_cli: RunCli, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.delenv("PYTEST_ADDOPTS", raising=False)
    monkeypatch.setenv("PYTEST_ADDOPTS", "-s")
    log = tmp_path / "addopts.log"
    logged_cmd = (
        "side=$(test -f src/shop/promo.py && echo head || echo base); "
        f'printf "%s|%s\\n" "$side" "${{PYTEST_ADDOPTS:-}}" >> {shlex.quote(str(log))}; '
        + _py_scenario_cmd()
    )
    publish(python_repo, {".gauntlet.json": json.dumps({"commands": {"scenarioTest": logged_cmd}})})
    python_repo.story_branch(BRANCH)
    python_repo.write(
        "tests/test_promo.py",
        "from shop.promo import promo_rate\n\n\n"
        "def test_s1_promo_rate() -> None:\n"
        "    assert promo_rate('SAVE') == 0.1\n",
    )
    python_repo.commit("Add locked scenario test")
    plan_body = plan_text(
        "  Scenario: S1 — promo code gives rate\n"
        "    Given a promo code\n"
        "    Then promo_rate returns 0.1\n",
        ["tests/test_promo.py"],
        ["src/shop/promo.py"],
    )
    write_plan(python_repo, plan_body)
    assert run_cli("lock", "tests", cwd=python_repo.root).code == 0
    python_repo.write(
        "src/shop/promo.py",
        "def promo_rate(code: str) -> float:\n    return 0.1 if code == 'SAVE' else 0.0\n",
    )
    python_repo.commit("Implement promo module")

    result = run_cli("gate", "--only", scenarios.NAME, cwd=python_repo.root)

    assert result.code == 0, result.out
    recorded = dict(line.split("|", 1) for line in log.read_text(encoding="utf-8").splitlines())
    assert recorded["head"].split() == ["-s"]
    assert recorded["base"].split() == ["-s", "--continue-on-collection-errors"]

    log.write_text("", encoding="utf-8")
    monkeypatch.setenv("PYTEST_ADDOPTS", "-s --continue-on-collection-errors")
    again = run_cli("gate", "--only", scenarios.NAME, cwd=python_repo.root)
    assert again.code == 0, again.out
    recorded_again = dict(
        line.split("|", 1) for line in log.read_text(encoding="utf-8").splitlines()
    )
    assert recorded_again["head"].split() == ["-s", "--continue-on-collection-errors"]
    assert recorded_again["base"].split() == ["-s", "--continue-on-collection-errors"]


def test_s133_readme_and_skill_document_junit_xml_and_python_naming() -> None:
    readme = (REPO_ROOT / "README.md").read_text(encoding="utf-8")
    skill = (REPO_ROOT / "skills" / "gauntlet-code" / "SKILL.md").read_text(encoding="utf-8")

    out_lines = [line for line in readme.splitlines() if line.startswith("| `{out}` |")]
    assert len(out_lines) == 1
    assert "JSON" in out_lines[0] and "JUnit XML" in out_lines[0]

    scenario_section = readme.split("### The scenarios check", 1)[1].split(
        "### The slow checks", 1
    )[0]
    assert "test_s1_" in scenario_section
    assert "case-insensitive" in scenario_section.lower()

    assert "test_s1_applies_discount" in skill


def test_s1171_unapproved_plan_fails_plan_unchanged_and_full_gate(
    js_repo: Repo, run_cli: RunCli
) -> None:
    js_repo.story_branch(BRANCH)
    js_repo.write("tests/cart.test.ts", "export const ok = true;\n")
    js_repo.commit("Add test")
    plan_body = plan_text(
        "  Scenario: S1 — applies discount\n    Given a cart\n    Then total drops\n",
        ["tests/cart.test.ts"],
        ["src/cart.ts"],
    )
    write_plan(js_repo, plan_body)

    assert plan_checks.PLAN_UNCHANGED in gate.CHECKS
    alone = run_cli("gate", "--only", plan_checks.PLAN_UNCHANGED, cwd=js_repo.root)
    assert alone.code == 1
    assert alone.out == "FAIL plan-unchanged: plan not approved yet\n"
    assert alone.next_lines and "gauntlet-next approve plan" in alone.next_lines[0]

    full = run_cli("gate", "--fast", cwd=js_repo.root)
    assert full.code == 1
    assert "FAIL plan-unchanged: plan not approved yet" in check_lines(full)
    assert full.next_lines and "gauntlet-next approve plan" in full.next_lines[0]


def test_s1172_plan_passes_before_approval_and_branch_without_plan_skips_plan_unchanged(
    js_repo: Repo, run_cli: RunCli
) -> None:
    js_repo.story_branch(BRANCH)
    plan_body = plan_text(
        "  Scenario: S1 — applies discount\n    Given a cart\n    Then total drops\n",
        ["tests/cart.test.ts"],
        ["src/cart.ts"],
    )
    write_plan(js_repo, plan_body)

    plan_res = run_cli("gate", "--only", plan_checks.PLAN, cwd=js_repo.root)
    assert plan_res.code == 0
    assert plan_res.out.startswith("PASS plan:")

    js_repo.git("switch", "--create", "feat/no-plan", "origin/main")
    assert not (js_repo.root / ".gauntlet" / "plan.md").exists()
    unchanged_res = run_cli("gate", "--only", plan_checks.PLAN_UNCHANGED, cwd=js_repo.root)
    assert unchanged_res.code == 0
    assert unchanged_res.out == "SKIP plan-unchanged: no .gauntlet/plan.md\n"


def test_s1173_readme_documents_plan_unchanged_fails_when_unapproved() -> None:
    readme = (REPO_ROOT / "README.md").read_text(encoding="utf-8")
    plan_section = readme.split("### The plan checks", 1)[1].split("### Locked scenario tests", 1)[
        0
    ]

    table_lines = [
        line for line in plan_section.splitlines() if line.startswith("| `plan-unchanged` |")
    ]
    assert len(table_lines) == 1
    assert "not approved" in table_lines[0].lower() or "unapproved" in table_lines[0].lower()

    bullet_lines = [line for line in readme.splitlines() if line.startswith("- `plan-unchanged`")]
    assert len(bullet_lines) == 1
    assert "fails" in bullet_lines[0].lower()
    assert "plan not approved yet" in bullet_lines[0]
    assert "is skipped with `plan not approved yet`" not in bullet_lines[0]

    assert "FAIL plan-unchanged: plan not approved yet" in readme
    assert "SKIP plan-unchanged: plan not approved yet" not in readme


def test_s1221_gate_records_base_and_rejects_non_default_base_for_push_and_review_receipt(
    js_repo: Repo, run_cli: RunCli, fake_time: FakeTime
) -> None:
    js_repo.story_branch(BRANCH)
    origin_base = js_repo.git("merge-base", "HEAD", "origin/main").strip()
    js_repo.write("tests/setup.test.ts", "test('smoke', () => {});\n")
    story_commit = js_repo.commit("Add smoke test")
    js_repo.write("tests/cart.test.ts", "test('S1 — applies discount', () => {});\n")
    js_repo.commit("Add scenario test")
    plan_body = plan_text(
        "  Scenario: S1 — applies discount\n    Given a cart\n    Then total drops\n",
        ["tests/cart.test.ts"],
        ["src/cart.ts"],
    )
    write_plan(js_repo, plan_body)
    assert run_cli("lock", "tests", cwd=js_repo.root).code == 0

    js_repo.write("src/cart.ts", CART_BASE + "// discount applied\n")
    head = js_repo.commit("Implement discount")
    plan_hash = _approve_with_handoffs(js_repo, plan_body, at=fake_time())

    fake_time.wait(1)
    custom = run_cli("gate", "--base", story_commit, cwd=js_repo.root)
    assert custom.code == 0, custom.out
    recorded = gate_runs.last_pass(js_repo.root, BRANCH, 1)
    assert recorded is not None
    assert getattr(recorded, "base", None) == story_commit

    fake_time.wait(1)
    episodes.add_handoff(
        js_repo.root,
        Handoff(
            fake_time(),
            BRANCH,
            1,
            "code-reviewer",
            "approved",
            "cr1",
            "ok",
            head,
            plan_hash,
            plan_hash,
        ),
        Memory(),
    )

    assert contracts.pushed_part(js_repo.root, head) is None
    assert contracts.before_push(js_repo.root) is not None
    assert run_cli("gate", "--only", contracts.REVIEW_RECEIPT, cwd=js_repo.root).code == 1
    assert (
        run_cli(
            "gate", "--only", contracts.REVIEW_RECEIPT, "--base", story_commit, cwd=js_repo.root
        ).code
        == 1
    )

    fake_time.wait(1)
    default_gate = run_cli("gate", cwd=js_repo.root)
    assert default_gate.code == 0, default_gate.out
    recorded_default = gate_runs.last_pass(js_repo.root, BRANCH, 1)
    assert recorded_default is not None
    assert getattr(recorded_default, "base", None) == origin_base

    assert contracts.pushed_part(js_repo.root, head) == 1
    assert contracts.before_push(js_repo.root) is not None
    assert run_cli("gate", "--only", contracts.REVIEW_RECEIPT, cwd=js_repo.root).code == 1

    fake_time.wait(1)
    episodes.add_handoff(
        js_repo.root,
        Handoff(
            fake_time(),
            BRANCH,
            1,
            "code-reviewer",
            "approved",
            "cr2",
            "ok",
            head,
            plan_hash,
            plan_hash,
        ),
        Memory(),
    )
    assert contracts.before_push(js_repo.root) is not None
    fake_time.wait(1)
    assert run_cli("retro", "--part", "1", cwd=js_repo.root).code == 0
    assert contracts.before_push(js_repo.root) is None
    assert run_cli("gate", "--only", contracts.REVIEW_RECEIPT, cwd=js_repo.root).code == 0


def test_s1222_legacy_gate_runs_row_loads_as_empty_base_and_fails_closed(
    js_repo: Repo,
) -> None:
    js_repo.story_branch(BRANCH)
    js_repo.write("src/cart.ts", CART_BASE + "// change\n")
    head = js_repo.commit("Change cart")
    legacy = {"branch": BRANCH, "part": 1, "head": head, "at": 100.0, "fast": False}

    loaded = gate_runs.GateRun.from_dict(legacy, "legacy-test")
    assert getattr(loaded, "base", None) == ""

    with pytest.raises(UsageError):
        gate_runs.GateRun.from_dict({**legacy, "base": 123}, "bad-base")

    runs_path = git_ops.state_dir(js_repo.root) / gate_runs.RUNS_FILE
    runs_path.parent.mkdir(parents=True, exist_ok=True)
    runs_path.write_text(json.dumps({BRANCH: {"1": legacy}}) + "\n", encoding="utf-8")

    assert gate_runs.last_pass(js_repo.root, BRANCH, 1) == loaded
    assert contracts.pushed_part(js_repo.root, head) is None
    assert contracts.before_push(js_repo.root) is not None


def test_s1223_fast_only_failing_and_detached_runs_never_record_push_eligible_pass(
    js_repo: Repo, run_cli: RunCli, fake_time: FakeTime
) -> None:
    js_repo.story_branch(BRANCH)
    js_repo.write("tests/cart.test.ts", "test('S1 — applies discount', () => {});\n")
    js_repo.commit("Add scenario test")
    plan_body = plan_text(
        "  Scenario: S1 — applies discount\n    Given a cart\n    Then total drops\n",
        ["tests/cart.test.ts"],
        ["src/cart.ts"],
    )
    write_plan(js_repo, plan_body)
    assert run_cli("lock", "tests", cwd=js_repo.root).code == 0

    js_repo.write("src/cart.ts", CART_BASE + "// v1\n")
    head1 = js_repo.commit("Implement v1")
    _approve_with_handoffs(js_repo, plan_body, at=fake_time())

    fake_time.wait(1)
    assert run_cli("gate", cwd=js_repo.root).code == 0
    full_pass = gate_runs.last_pass(js_repo.root, BRANCH, 1)
    assert full_pass is not None and full_pass.head == head1 and not full_pass.fast
    assert contracts.pushed_part(js_repo.root, head1) == 1

    fake_time.wait(1)
    assert run_cli("gate", "--fast", cwd=js_repo.root).code == 0
    assert gate_runs.last_pass(js_repo.root, BRANCH, 1) == full_pass

    fake_time.wait(1)
    assert run_cli("gate", "--only", plan_checks.PLAN, cwd=js_repo.root).code == 0
    assert gate_runs.last_pass(js_repo.root, BRANCH, 1) == full_pass

    fake_time.wait(1)
    dirty = js_repo.root / "untracked.txt"
    dirty.write_text("dirty\n", encoding="utf-8")
    assert run_cli("gate", cwd=js_repo.root).code == 1
    dirty.unlink()
    assert gate_runs.last_pass(js_repo.root, BRANCH, 1) == full_pass

    fake_time.wait(1)
    js_repo.git("checkout", "--detach", head1)
    run_cli("gate", cwd=js_repo.root)
    gate_runs.maybe_record(js_repo.root, None, 1, False, True)
    js_repo.git("switch", BRANCH)
    assert gate_runs.last_pass(js_repo.root, BRANCH, 1) == full_pass

    js_repo.write("src/cart.ts", CART_BASE + "// v2\n")
    head2 = js_repo.commit("Implement v2")

    fake_time.wait(1)
    assert run_cli("gate", "--fast", cwd=js_repo.root).code == 0
    assert contracts.pushed_part(js_repo.root, head2) is None

    fake_time.wait(1)
    assert run_cli("gate", "--only", plan_checks.PLAN, cwd=js_repo.root).code == 0
    assert contracts.pushed_part(js_repo.root, head2) is None

    fake_time.wait(1)
    dirty.write_text("dirty\n", encoding="utf-8")
    assert run_cli("gate", cwd=js_repo.root).code == 1
    dirty.unlink()
    assert contracts.pushed_part(js_repo.root, head2) is None

    fake_time.wait(1)
    js_repo.git("checkout", "--detach", head2)
    run_cli("gate", cwd=js_repo.root)
    gate_runs.maybe_record(js_repo.root, None, 1, False, True)
    js_repo.git("switch", BRANCH)
    assert contracts.pushed_part(js_repo.root, head2) is None
