import json
import os
import shlex
import sys

import pytest

from gauntlet.core import caps, git_ops
from gauntlet.core.config import Config
from gauntlet.core.errors import EXIT_CHECK_FAILED, EXIT_OK, EXIT_USAGE
from gauntlet.gate import baseline, gate, gate_checks
from gauntlet.gate.protocol import locks, plan_checks
from gauntlet.gate.protocol.plan import parse
from gauntlet.gate.protocol.plan_checks import Story
from gauntlet.gate.testing.anticheat import Scope
from tests.conftest import Repo, RunCli
from tests.stories import BRANCH, checks, plan_text

_CI_LOCAL_ONLY = (
    "plan-unchanged",
    "scenario-tests-locked",
    "role-receipts",
    "branch-name",
    "pr-template",
)


def _commit_plan(repo: Repo, text: str) -> str:
    """Commit `.gauntlet/plan.md` directly without calling `exclude_local_paths`."""
    repo.write(".gauntlet/plan.md", text)
    return repo.commit("Commit story plan")


def _multipart_plan(branch: str = BRANCH) -> str:
    return (
        "# Plan: Multi-part shop\n\n"
        f"- **Branch:** `{branch}` · **Base:** `origin/main`\n\n"
        "## 1. Problem & Goal\nSplit the shop update into two parts.\n\n"
        "## 2. Gherkin Scenarios\n"
        "```gherkin\n"
        "Feature: Shop\n\n"
        "  Scenario: S1 — adds prices\n"
        "    Given prices\n"
        "    Then total adds them\n\n"
        "  Scenario: S2 — applies tax\n"
        "    Given a subtotal\n"
        "    Then tax is added\n"
        "```\n\n"
        "## 3. Tasks\n\n"
        "### Part 1 of 2 · Cart totals · [S1]\n\n"
        "<details>\n"
        "<summary><strong>TASK-01</strong> · [S1] · Add S1 test</summary>\n\n"
        "- **Change:** `src/cart.test.ts`\n\n"
        "</details>\n\n"
        "<details>\n"
        "<summary><strong>TASK-02</strong> · [S1] · Update cart</summary>\n\n"
        "- **Change:** `src/cart.ts`\n\n"
        "</details>\n\n"
        "### Part 2 of 2 · Tax calculation · [S2]\n\n"
        "<details>\n"
        "<summary><strong>TASK-03</strong> · [S2] · Add S2 test</summary>\n\n"
        "- **Change:** `src/cart.test.ts`\n\n"
        "</details>\n\n"
        "<details>\n"
        "<summary><strong>TASK-04</strong> · [S2] · Add tax module</summary>\n\n"
        "- **Change:** `src/tax.ts`\n\n"
        "</details>\n"
    )


def _setup_multipart_base(repo: Repo) -> str:
    repo.write(
        "src/cart.test.ts",
        'import { expect, test } from "vitest";\n'
        'import { total } from "./cart";\n\n'
        'test("S1 — adds prices", () => {\n'
        "  expect(total([1, 2])).toBe(3);\n"
        "});\n",
    )
    base = repo.commit("Add S1 test on base")
    repo.git("push", "origin", "main")
    return base


def test_s618_ci_mode_is_readonly_and_skips_only_local_checks(
    js_repo: Repo, run_cli: RunCli, monkeypatch: pytest.MonkeyPatch
) -> None:
    base = js_repo.head()
    js_repo.story_branch(BRANCH)
    _commit_plan(
        js_repo,
        plan_text(
            "  Scenario: S1 — computes total\n    Given prices\n    Then total works\n",
            ["src/cart.test.ts"],
            ["src/cart.ts"],
            branch=BRANCH,
        ),
    )
    js_repo.write(
        "src/cart.test.ts",
        'import { expect, test } from "vitest";\n'
        'import { total } from "./cart";\n\n'
        'test("adds the prices", () => {\n'
        "  expect(total([1, 2])).toBe(3);\n"
        "});\n\n"
        'test("S1 — computes total", () => {\n'
        "  expect(total([2, 3])).toBe(5);\n"
        "});\n",
    )
    js_repo.commit("Add S1 test")
    js_repo.write(
        "src/cart.ts",
        "export function total(prices: number[]): number {\n"
        "  return prices.reduce((sum, price) => sum + price, 0);\n"
        "}\n"
        "export const currency = 'USD';\n",
    )
    js_repo.commit("Implement S1")
    js_repo.git("checkout", "--detach", "HEAD")

    state_folder = git_ops.common_dir(js_repo.root) / "gauntlet"
    assert not state_folder.exists()
    exclude = git_ops.common_dir(js_repo.root) / "info" / "exclude"
    exclude.write_text("# sentinel\n/.gauntlet/plan.md\n", encoding="utf-8")
    exclude_before = exclude.read_text(encoding="utf-8")

    monkeypatch.setenv("GITHUB_HEAD_REF", BRANCH)
    result = run_cli("gate", "--ci", "--base", base, "--json", cwd=js_repo.root)

    assert result.code == EXIT_OK, result.out + result.err
    assert not state_folder.exists()
    assert exclude.read_text(encoding="utf-8") == exclude_before

    got = checks(result)
    for name in _CI_LOCAL_ONLY:
        assert got[name]["status"] == "skip", (name, got[name])
        assert got[name]["detail"] == "ci mode (local-only check)", (name, got[name])
    for name in (
        "clean-tree",
        "secrets",
        "no-skip-only",
        "no-suppressions",
        "checks-unchanged",
        "test-count",
        "assertions-kept",
        "test-isolation",
        "plan",
        "plan-drift",
        "part-size",
        "deps",
        "deps-audit",
    ):
        assert got[name]["status"] == "pass", (name, got[name])
    for name in (
        "repo-memory",
        "commit-format",
        "lint",
        "rules",
        "types",
        "test",
        "coverage",
        "crap",
        "scenarios",
        "mutation",
        "unit-repeat",
    ):
        assert name in got
        assert got[name]["detail"] != "ci mode (local-only check)"

    # Direct read-only APIs must not create `.git/gauntlet/`, while create=True does.
    assert set(gate.CI_LOCAL_ONLY) == set(_CI_LOCAL_ONLY)
    assert "checks-unchanged" in gate.CI_WAIVABLE
    assert not git_ops.state_dir(js_repo.root, create=False).exists()
    assert not baseline.cache_dir(js_repo.root, create=False).exists()
    ro_caps = caps.for_gate(js_repo.root, BRANCH, 1, read_only=True)
    assert ro_caps.over == ()
    assert ro_caps.notice is None
    assert "caps from" in ro_caps.source or "built-in caps" in ro_caps.source
    assert not plan_checks.has_lock_record(js_repo.root, BRANCH)
    assert locks.recorded(js_repo.root, BRANCH) == ()
    assert not state_folder.exists()

    created = git_ops.state_dir(js_repo.root, create=True)
    assert created.is_dir()


def test_baseline_load_save_false_is_readonly_and_save_true_updates_mtime(
    js_repo: Repo,
) -> None:
    base = js_repo.head()
    settings = Config()
    state_folder = git_ops.common_dir(js_repo.root) / "gauntlet"
    assert not state_folder.exists()

    first = baseline.load(js_repo.root, settings, base, save=False)
    assert first.cached is False
    assert not state_folder.exists()

    saved = baseline.load(js_repo.root, settings, base, save=True)
    assert saved.cached is False
    cfg = baseline.config_hash(settings, js_repo.root)
    cache_path = baseline.cache_file(js_repo.root, base, cfg, create=False)
    assert cache_path.is_file()
    assert cache_path.with_suffix(".sha256").is_file()

    os.utime(cache_path, (1_000, 1_000))
    ro_cached = baseline.load(js_repo.root, settings, base, save=False)
    assert ro_cached.cached is True
    assert int(cache_path.stat().st_mtime) == 1_000

    rw_cached = baseline.load(js_repo.root, settings, base, save=True)
    assert rw_cached.cached is True
    assert int(cache_path.stat().st_mtime) > 1_000


def test_s619_ci_derives_part_from_net_new_scenario_tests_on_detached_head(
    js_repo: Repo, run_cli: RunCli, monkeypatch: pytest.MonkeyPatch
) -> None:
    base = _setup_multipart_base(js_repo)
    js_repo.story_branch(BRANCH)
    _commit_plan(js_repo, _multipart_plan(BRANCH))
    js_repo.write(
        "src/cart.test.ts",
        'import { expect, test } from "vitest";\n'
        'import { total } from "./cart";\n\n'
        'test("S1 — adds prices", () => {\n'
        "  expect(total([1, 2])).toBe(3);\n"
        "});\n\n"
        'test("S2 — applies tax", () => {\n'
        "  expect(total([10])).toBe(10);\n"
        "});\n",
    )
    js_repo.commit("Add net-new S2 test in shared test file")
    js_repo.write("src/tax.ts", "export function tax(n: number): number { return n * 0.1; }\n")
    js_repo.commit("Implement Part 2 tax module")
    js_repo.git("checkout", "--detach", "HEAD")

    monkeypatch.setenv("GITHUB_HEAD_REF", BRANCH)
    result = run_cli("gate", "--ci", "--base", base, "--json", cwd=js_repo.root)

    assert result.code == EXIT_OK, result.out + result.err
    got = checks(result)
    assert got["plan"]["status"] == "pass"
    assert got["plan-drift"]["status"] == "pass"
    assert "part 2" in got["plan-drift"]["detail"]


def test_s619_ci_fails_closed_on_zero_or_ambiguous_parts_unless_part_passed(
    js_repo: Repo, run_cli: RunCli, monkeypatch: pytest.MonkeyPatch
) -> None:
    base = _setup_multipart_base(js_repo)
    js_repo.story_branch(BRANCH)
    _commit_plan(js_repo, _multipart_plan(BRANCH))
    js_repo.write("src/tax.ts", "export function tax(n: number): number { return n * 0.1; }\n")
    js_repo.commit("Change Part 2 product file without net-new scenario test")
    js_repo.git("checkout", "--detach", "HEAD")
    monkeypatch.setenv("GITHUB_HEAD_REF", BRANCH)

    zero_match = run_cli("gate", "--ci", "--base", base, cwd=js_repo.root)
    assert zero_match.code == EXIT_USAGE
    assert "could not determine plan part" in zero_match.err

    explicit_zero = run_cli(
        "gate", "--ci", "--base", base, "--part", "2", "--json", cwd=js_repo.root
    )
    assert explicit_zero.code == EXIT_OK, explicit_zero.out + explicit_zero.err
    assert checks(explicit_zero)["plan-drift"]["status"] == "pass"

    # Now add net-new scenario tests for BOTH S1 and S2 -> ambiguous unless --part is given.
    js_repo.git("switch", BRANCH)
    js_repo.write(
        "src/cart.test.ts",
        'import { expect, test } from "vitest";\n'
        'import { total } from "./cart";\n\n'
        'test("S1 — adds prices", () => {\n'
        "  expect(total([1, 2])).toBe(3);\n"
        "});\n\n"
        'test("S1 — extra part 1 case", () => {\n'
        "  expect(total([3, 4])).toBe(7);\n"
        "});\n\n"
        'test("S2 — applies tax", () => {\n'
        "  expect(total([10])).toBe(10);\n"
        "});\n",
    )
    js_repo.commit("Add net-new tests for both S1 and S2")

    ambiguous = run_cli("gate", "--ci", "--base", base, cwd=js_repo.root)
    assert ambiguous.code == EXIT_USAGE
    assert "ambiguous plan part" in ambiguous.err

    explicit_amb = run_cli(
        "gate", "--ci", "--base", base, "--part", "2", "--json", cwd=js_repo.root
    )
    assert explicit_amb.code == EXIT_OK, explicit_amb.out + explicit_amb.err

    # Renamed shared test file still recognizes base S1 as pre-existing and only S2 as net-new.
    js_repo.git("reset", "--hard", "HEAD~1")
    js_repo.git("mv", "src/cart.test.ts", "src/shop.test.ts")
    js_repo.write(
        "src/shop.test.ts",
        'import { expect, test } from "vitest";\n'
        'import { total } from "./cart";\n\n'
        'test("S1 — adds prices", () => {\n'
        "  expect(total([1, 2])).toBe(3);\n"
        "});\n\n"
        'test("S2 — renamed file tax test", () => {\n'
        "  expect(total([10])).toBe(10);\n"
        "});\n",
    )
    js_repo.commit("Rename shared test file and add S2 only")
    parsed = parse(_multipart_plan(BRANCH))
    assert locks.new_scenario_ids(js_repo.root, Config(), base, parsed) == {"S2"}


def test_s619_ci_missing_plan_fails_closed_for_non_bot_tier1_and_skips_bots_or_tier0(
    js_repo: Repo, run_cli: RunCli, monkeypatch: pytest.MonkeyPatch
) -> None:
    base = js_repo.head()
    js_repo.story_branch("dependabot/npm/spoofed")
    js_repo.write(
        "src/cart.ts", "export function total(p: number[]): number { return p.length; }\n"
    )
    js_repo.commit("Tier 1 change without plan")
    js_repo.git("checkout", "--detach", "HEAD")
    monkeypatch.setenv("GITHUB_HEAD_REF", "dependabot/npm/spoofed")

    # Non-bot actor MUST fail closed even if branch name mimics dependabot/.
    monkeypatch.setenv("GAUNTLET_CI_ACTOR", "alice")
    human = run_cli("gate", "--ci", "--base", base, "--json", cwd=js_repo.root)
    assert human.code == EXIT_CHECK_FAILED
    assert checks(human)["plan"]["status"] == "fail"
    assert "required in CI for tier 1" in checks(human)["plan"]["detail"]

    for bot in ("dependabot[bot]", "renovate[bot]"):
        monkeypatch.setenv("GAUNTLET_CI_ACTOR", bot)
        bot_res = run_cli("gate", "--ci", "--base", base, "--json", cwd=js_repo.root)
        assert bot_res.code == EXIT_OK, bot_res.out + bot_res.err
        assert checks(bot_res)["plan"]["status"] == "skip"

    # Tier 0 (docs-only) PR without a plan skips cleanly even for a human actor.
    js_repo.git("switch", "-c", "docs/readme-update", base)
    js_repo.write("README.md", "# Shop\n\nUpdated docs.\n")
    js_repo.commit("Update README")
    js_repo.git("checkout", "--detach", "HEAD")
    monkeypatch.setenv("GITHUB_HEAD_REF", "docs/readme-update")
    monkeypatch.setenv("GAUNTLET_CI_ACTOR", "alice")

    docs_res = run_cli("gate", "--ci", "--base", base, "--json", cwd=js_repo.root)
    assert docs_res.code == EXIT_OK, docs_res.out + docs_res.err
    assert checks(docs_res)["plan"]["status"] == "skip"


def test_s620_ci_rejects_incompatible_flags_and_missing_base(
    js_repo: Repo, run_cli: RunCli
) -> None:
    js_repo.story_branch(BRANCH)
    js_repo.write("README.md", "# Updated\n")
    js_repo.commit("Touch docs")

    for bad_args in (
        ("gate", "--ci", "--hook"),
        ("gate", "--ci", "--fast"),
        ("gate", "--ci", "--only", "plan"),
    ):
        res = run_cli(*bad_args, cwd=js_repo.root)
        assert res.code == EXIT_USAGE, (bad_args, res.out, res.err)
        assert "--ci cannot be combined" in res.err

    missing_base = run_cli(
        "gate", "--ci", "--base", "0000000000000000000000000000000000000000", cwd=js_repo.root
    )
    assert missing_base.code == EXIT_USAGE
    assert "does not name a commit" in missing_base.err


def test_s621_waive_approvable_checks_and_granular_repo_memory(
    js_repo: Repo, run_cli: RunCli
) -> None:
    js_repo.write(".github/workflows/ci.yml", "name: CI\n")
    js_repo.write(
        ".gauntlet/memory/lessons.md",
        "# Repo Lessons\n\n## [PITFALL]\n- Keep this base pitfall lesson.\n",
    )
    js_repo.write(".gauntlet/memory/episodes.jsonl", "")
    base = js_repo.commit("Seed workflow and repo memory")
    js_repo.git("push", "origin", "main")

    js_repo.story_branch(BRANCH)
    _commit_plan(
        js_repo,
        plan_text(
            "  Scenario: S1 — updates ci workflow\n    Given ci.yml\n    Then updated\n",
            ["src/cart.test.ts"],
            [".github/workflows/ci.yml"],
            branch=BRANCH,
        ),
    )
    js_repo.write(".github/workflows/ci.yml", "name: CI Updated\n")
    js_repo.write(
        ".gauntlet/memory/lessons.md",
        "# Repo Lessons\n\n## [PITFALL]\n- Graduated replacement lesson.\n",
    )
    js_repo.commit("Edit protected workflow and prune lessons")

    # Without waivers, both checks-unchanged and repo-memory fail.
    plain = run_cli("gate", "--ci", "--base", base, "--json", cwd=js_repo.root)
    assert plain.code == EXIT_CHECK_FAILED
    got_plain = checks(plain)
    assert got_plain["checks-unchanged"]["status"] == "fail"
    assert got_plain["repo-memory"]["status"] == "fail"

    # Repeatable --waive passes both visibly.
    waived = run_cli(
        "gate",
        "--ci",
        "--base",
        base,
        "--waive",
        "checks-unchanged",
        "--waive",
        "repo-memory",
        "--json",
        cwd=js_repo.root,
    )
    assert waived.code == EXIT_OK, waived.out + waived.err
    got_waived = checks(waived)
    assert got_waived["checks-unchanged"]["status"] == "pass"
    assert "(waived in CI)" in got_waived["checks-unchanged"]["detail"]
    assert got_waived["repo-memory"]["status"] == "pass"
    assert "(edits waived in CI)" in got_waived["repo-memory"]["detail"]

    # Non-approvable repo-memory hard-fail still fails even with --waive repo-memory.
    js_repo.write(".gauntlet/memory/evil.py", "x = 1\n")
    js_repo.commit("Add forbidden file in memory folder")
    hard_fail = run_cli(
        "gate",
        "--ci",
        "--base",
        base,
        "--waive",
        "checks-unchanged",
        "--waive",
        "repo-memory",
        "--waive",
        "plan-drift",
        "--json",
        cwd=js_repo.root,
    )
    assert hard_fail.code == EXIT_CHECK_FAILED
    assert checks(hard_fail)["repo-memory"]["status"] == "fail"
    assert "evil.py" in checks(hard_fail)["repo-memory"]["detail"]

    # Non-approvable check rejected by --waive, and --waive without --ci rejected.
    bad_waive = run_cli("gate", "--ci", "--base", base, "--waive", "secrets", cwd=js_repo.root)
    assert bad_waive.code == EXIT_USAGE
    assert "--waive does not allow: secrets" in bad_waive.err

    no_ci = run_cli("gate", "--waive", "plan-drift", cwd=js_repo.root)
    assert no_ci.code == EXIT_USAGE
    assert "--waive requires --ci" in no_ci.err


def test_s621_waive_scenarios_lock_runs_head_tests_without_rewinding(
    python_repo: Repo, run_cli: RunCli, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("PYTEST_ADDOPTS", raising=False)
    pytest_cmd = (
        f"PYTHONPATH=src {shlex.quote(sys.executable)} -m pytest -q -p no:cacheprovider "
        "--junitxml={out} {tests}"
    )
    python_repo.write(".gauntlet.json", json.dumps({"commands": {"scenarioTest": pytest_cmd}}))
    base = python_repo.commit("Configure scenarioTest")
    python_repo.git("push", "origin", "main")

    python_repo.story_branch(BRANCH)
    _commit_plan(
        python_repo,
        plan_text(
            "  Scenario: S1 — adds handling fee\n    Given prices\n    Then total adds 1\n",
            ["tests/test_cart.py"],
            ["src/shop/cart.py"],
            branch=BRANCH,
        ),
    )
    # Commit 1 locks a buggy scenario test (expects 999).
    python_repo.write(
        "tests/test_cart.py",
        "from shop.cart import total\n\n\n"
        "def test_adds_the_prices() -> None:\n"
        "    assert total([1, 2]) >= 3\n\n\n"
        "def test_s1_adds_handling_fee() -> None:\n"
        "    assert total([1, 2]) == 999\n",
    )
    python_repo.commit("Commit initial buggy S1 test")
    # Commit 2 implements product code and fixes the test expectation to 4.
    python_repo.write(
        "src/shop/cart.py",
        "def total(prices: list[float]) -> float:\n    return sum(prices) + 1\n",
    )
    python_repo.write(
        "tests/test_cart.py",
        "from shop.cart import total\n\n\n"
        "def test_adds_the_prices() -> None:\n"
        "    assert total([1, 2]) >= 3\n\n\n"
        "def test_s1_adds_handling_fee() -> None:\n"
        "    assert total([1, 2]) == 4\n",
    )
    python_repo.commit("Implement handling fee and fix test")

    # Without --waive scenarios-lock, scenarios rewinds to Commit 1 (999) and fails.
    rewound = run_cli("gate", "--ci", "--base", base, "--json", cwd=python_repo.root)
    assert rewound.code == EXIT_CHECK_FAILED
    assert checks(rewound)["scenarios"]["status"] == "fail"

    # With --waive scenarios-lock, scenarios runs HEAD's fixed test on base and HEAD and passes.
    waived = run_cli(
        "gate", "--ci", "--base", base, "--waive", "scenarios-lock", "--json", cwd=python_repo.root
    )
    assert waived.code == EXIT_OK, waived.out + waived.err
    assert checks(waived)["scenarios"]["status"] == "pass"
    assert not (git_ops.common_dir(python_repo.root) / "gauntlet").exists()

    # Direct locks.resolve check with waived scenarios-lock returns empty without writing state.
    ctx = gate_checks.context(python_repo.root, Config(), base, python_repo.root)
    parsed = parse((python_repo.root / ".gauntlet/plan.md").read_text(encoding="utf-8"))
    resolved = locks.resolve(
        Story(Scope(ctx), parsed, BRANCH, 1, ci=True, waived=frozenset({"scenarios-lock"}))
    )
    assert resolved.by_scenario == {}
    assert resolved.locked == ()
