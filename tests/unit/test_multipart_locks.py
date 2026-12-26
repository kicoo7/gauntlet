"""Scenario test locks of a plan in several parts, delivered one part at a time (Issue #72)."""

import json
import shlex
import sys
from pathlib import Path

import pytest

from gauntlet.gate.protocol import locks
from gauntlet.gate.protocol import plan as plan_file
from tests.conftest import Repo, Result, RunCli
from tests.stories import BRANCH, approve, publish, write_plan

NAME = "scenario-tests-locked"
RUNNER = Path(__file__).parents[1] / "fake_runner.py"
SCENARIO_TEST = f"{shlex.quote(sys.executable)} {shlex.quote(str(RUNNER))} {{out}} {{tests}}"
PART1_TEST = "tests/part1.test.ts"
PART2_TEST = "tests/part2.test.ts"
PART1_MODULE = "src/discount.ts"
PART2_MODULE = "src/codes.ts"
GONE = "0123456789abcdef0123456789abcdef01234567"


def scenario_test(scenario: str, title: str, module: str, text: str) -> str:
    """A test file both the syntax engine and the fake runner read: the runner passes the test
    when `module` holds `text`."""
    name = f"{scenario} {title}"
    return (
        f"// test {name} | {module} | {text}\n"
        f'test("{name}", () => {{\n  expect("{text}").toBe("{text}");\n}});\n'
    )


S1_TEST = scenario_test("S1", "applies the discount", PART1_MODULE, "discount")
S2_TEST = scenario_test("S2", "refuses an unknown code", PART1_MODULE, "refuse")
S3_TEST = scenario_test("S3", "accepts a code at checkout", PART2_MODULE, "codes")
PART1_TESTS = S1_TEST + S2_TEST
PART1_PRODUCT = "export const discount = 1;\nexport const refuse = 1;\n"
PART2_PRODUCT = "export const codes = 1;\n"


def task(name: str, ids: str, path: str) -> str:
    return (
        f"<details>\n<summary><strong>{name}</strong> · {ids} · Change it</summary>\n\n"
        f"- **Change:** `{path}`\n\n</details>\n\n"
    )


HEADER = (
    "# Plan: Discount codes\n\n"
    f"- **Branch:** `{BRANCH}` · **Base:** `origin/main`\n\n"
    "## 1. Problem & Goal\nThe cart has no discount.\n\n"
    "## 2. Gherkin Scenarios\n```gherkin\nFeature: Discounts\n\n"
    "  Scenario: S1 — applies the discount\n    Then the total is lower\n\n"
    "  Scenario: S2 — refuses an unknown code\n    Then the total stays\n\n"
    "  Scenario: S3 — accepts a code at checkout\n    Then the code counts\n```\n\n"
)
TWO_PARTS = (
    HEADER
    + "## 3. Tasks\n\n### Part 1 of 2 · On the cart · [S1, S2]\n\n"
    + task("TASK-01", "[S1, S2]", PART1_TEST)
    + task("TASK-02", "[S1, S2]", PART1_MODULE)
    + "### Part 2 of 2 · At checkout · [S3]\n\n"
    + task("TASK-03", "[S3]", PART2_TEST)
    + task("TASK-04", "[S3]", PART2_MODULE)
)
ONE_PART = (
    HEADER
    + "## 3. Tasks\n\n"
    + task("TASK-01", "[S1, S2, S3]", PART1_TEST)
    + task("TASK-02", "[S1, S2, S3]", PART1_MODULE)
)


def commit(repo: Repo, message: str, **files: str) -> str:
    for name, text in files.items():
        repo.write(name, text)
    return repo.commit(message)


def gate(run_cli: RunCli, repo: Repo, check: str, *options: str) -> Result:
    return run_cli("gate", "--only", check, *options, cwd=repo.root)


def lock_tests(run_cli: RunCli, repo: Repo) -> Result:
    return run_cli("lock", "tests", cwd=repo.root)


def record(repo: Repo) -> list[dict[str, str]]:
    return json.loads(locks.locks_file(repo.root).read_text(encoding="utf-8")).get(BRANCH, [])


def locked_scenarios(repo: Repo) -> dict[str, str]:
    """{scenario: lock commit} of the branch's lock record."""
    return {entry["scenario"]: entry["commit"] for entry in record(repo)}


def configured(repo: Repo) -> None:
    publish(repo, {".gauntlet.json": json.dumps({"commands": {"scenarioTest": SCENARIO_TEST}})})


def part1(repo: Repo, run_cli: RunCli, plan: str = TWO_PARTS) -> str:
    """The story branch commits Part 1's scenario tests alone, has them locked by a gate run and
    then commits Part 1's product code. Returns the lock commit."""
    repo.story_branch(BRANCH)
    write_plan(repo, plan)
    sha = commit(repo, "Add Part 1 scenario tests", **{PART1_TEST: PART1_TESTS})
    assert gate(run_cli, repo, NAME).code == 0
    commit(repo, "Implement Part 1", **{PART1_MODULE: PART1_PRODUCT})
    assert set(locked_scenarios(repo)) == {"S1", "S2"}
    return sha


def deliver(repo: Repo, how: str) -> None:
    """Put the story branch onto main and origin/main as a squash, a merge commit or a fast
    forward, then reset the branch to origin/main for the next part."""
    repo.git("switch", "main")
    if how == "squash":
        repo.git("merge", "--squash", BRANCH)
        repo.commit("Part 1 (squashed)")
    elif how == "merge":
        repo.write("README.md", "# Shop\n\nA small shop, grown on main.\n")
        repo.commit("Grow main meanwhile")
        repo.git("merge", "--no-ff", "--no-edit", BRANCH)
    else:
        repo.git("merge", "--ff-only", BRANCH)
    repo.git("push", "origin", "main")
    repo.git("switch", BRANCH)
    repo.git("reset", "--hard", "origin/main")


def part2_tests(repo: Repo) -> str:
    return commit(repo, "Add Part 2 scenario test", **{PART2_TEST: S3_TEST})


def part2_product(repo: Repo) -> str:
    return commit(repo, "Implement Part 2", **{PART2_MODULE: PART2_PRODUCT})


@pytest.mark.parametrize("how", ["squash", "merge", "fast-forward"])
def test_s1_part2_after_part1_delivery_passes_and_prunes_delivered_locks(
    js_repo: Repo, run_cli: RunCli, how: str
) -> None:
    configured(js_repo)
    part1(js_repo, run_cli)
    deliver(js_repo, how)
    sha3 = part2_tests(js_repo)
    part2_product(js_repo)

    lock_check = gate(run_cli, js_repo, NAME, "--part", "2")
    proof = gate(run_cli, js_repo, "scenarios", "--part", "2")
    omitted = gate(run_cli, js_repo, NAME)

    assert (lock_check.code, lock_check.out) == (0, f"PASS {NAME}: 1 scenario test as locked\n")
    assert proof.code == 0, proof.out
    assert "1 fail on the base and pass now" in proof.out
    assert locked_scenarios(js_repo) == {"S3": sha3}
    assert (omitted.code, omitted.out) == (
        0,
        f"SKIP {NAME}: no scenario test is committed or locked yet\n",
    )


@pytest.mark.parametrize("how", ["squash", "merge", "fast-forward"])
def test_s1_lock_tests_prunes_delivered_part1_locks(
    js_repo: Repo, run_cli: RunCli, how: str
) -> None:
    configured(js_repo)
    part1(js_repo, run_cli)
    deliver(js_repo, how)
    sha3 = part2_tests(js_repo)

    result = lock_tests(run_cli, js_repo)

    assert result.code == 0, result.out
    assert locked_scenarios(js_repo) == {"S3": sha3}


def test_s2_part2_still_enforces_mixed_commit_and_rewritten_lock_for_part2_scenarios(
    js_repo: Repo, run_cli: RunCli
) -> None:
    configured(js_repo)
    part1(js_repo, run_cli)
    deliver(js_repo, "merge")
    mixed = commit(js_repo, "Do Part 2", **{PART2_TEST: S3_TEST, PART2_MODULE: PART2_PRODUCT})

    mixed_check = gate(run_cli, js_repo, NAME, "--part", "2")

    js_repo.git("reset", "--hard", "origin/main")
    sha3 = part2_tests(js_repo)
    assert gate(run_cli, js_repo, NAME, "--part", "2").code == 0
    assert locked_scenarios(js_repo) == {"S3": sha3}
    js_repo.git("reset", "--hard", "origin/main")
    commit(js_repo, "Add weaker Part 2 test", **{PART2_TEST: S3_TEST.replace("codes", "c")})
    part2_product(js_repo)

    rewritten = gate(run_cli, js_repo, NAME, "--part", "2")

    assert mixed_check.code == 1
    assert f"together with product code ({PART2_MODULE} in {mixed[:12]})" in mixed_check.out
    assert rewritten.code == 1
    assert f"was locked at {sha3[:12]}, which is not in the history of HEAD" in rewritten.out
    assert "[unlock-test:S3]" in rewritten.out


def test_s3_part2_never_prunes_stacked_or_unmerged_part1_locks(
    js_repo: Repo, run_cli: RunCli
) -> None:
    configured(js_repo)
    sha1 = part1(js_repo, run_cli)
    part2_tests(js_repo)
    part2_product(js_repo)
    stacked = gate(run_cli, js_repo, NAME, "--part", "2")
    stacked_record = locked_scenarios(js_repo)

    js_repo.git("reset", "--hard", "origin/main")
    write_plan(js_repo, TWO_PARTS)
    sha3 = part2_tests(js_repo)
    relocked = lock_tests(run_cli, js_repo)
    part2_product(js_repo)
    second = gate(run_cli, js_repo, NAME, "--part", "2")
    first = gate(run_cli, js_repo, NAME, "--part", "1")

    assert stacked.code == 0, stacked.out
    assert (stacked_record["S1"], stacked_record["S2"]) == (sha1, sha1)
    assert relocked.code == 0, relocked.out
    assert (second.code, second.out) == (0, f"PASS {NAME}: 1 scenario test as locked\n")
    assert locked_scenarios(js_repo) == {"S1": sha1, "S2": sha1, "S3": sha3}
    assert first.code == 1
    assert f"was locked at {sha1[:12]}, which is not in the history of HEAD" in first.out
    assert "[unlock-test:S1]" in first.out


def test_s3_part2_with_base_head_never_prunes_unmerged_part1_locks(
    js_repo: Repo, run_cli: RunCli
) -> None:
    configured(js_repo)
    sha1 = part1(js_repo, run_cli)
    js_repo.git("reset", "--hard", "origin/main")
    write_plan(js_repo, TWO_PARTS)
    weaker = S1_TEST.replace("| discount", "| export")
    commit(js_repo, "Add a weaker S1 test", **{PART1_TEST: weaker})

    evasion = gate(run_cli, js_repo, NAME, "--part", "2", "--base", "HEAD")
    first = gate(run_cli, js_repo, NAME, "--part", "1")

    assert evasion.code == 0, evasion.out
    assert locked_scenarios(js_repo)["S1"] == sha1
    assert first.code == 1
    assert "[unlock-test:S1]" in first.out


def write_record(repo: Repo, *entries: dict[str, str]) -> None:
    path = locks.locks_file(repo.root)
    path.write_text(json.dumps({BRANCH: list(entries)}), encoding="utf-8")


def entry(
    commit_sha: str, scenario: str = "S1", title: str = "applies the discount"
) -> dict[str, str]:
    return {
        "scenario": scenario,
        "file": PART1_TEST,
        "fullName": f"{scenario} {title}",
        "commit": commit_sha,
    }


def side_commit(repo: Repo) -> str:
    """A test-only commit on a side branch off main, never delivered."""
    repo.git("switch", "--create", "side", "main")
    sha = commit(repo, "Side test", **{"tests/side.test.ts": 'test("side", () => {});\n'})
    repo.git("switch", BRANCH)
    return sha


@pytest.mark.parametrize("kind", ["pre-existing", "gone"])
def test_s3_part2_never_prunes_preexisting_base_or_gcd_locks(
    js_repo: Repo, run_cli: RunCli, kind: str
) -> None:
    configured(js_repo)
    publish(js_repo, {PART1_TEST: PART1_TESTS})
    js_repo.story_branch(BRANCH)
    write_plan(js_repo, TWO_PARTS)
    sha = side_commit(js_repo) if kind == "pre-existing" else GONE
    write_record(js_repo, entry(sha))
    part2_tests(js_repo)
    part2_product(js_repo)

    second = gate(run_cli, js_repo, NAME, "--part", "2")
    first = gate(run_cli, js_repo, NAME, "--part", "1")

    assert (second.code, second.out) == (0, f"PASS {NAME}: 1 scenario test as locked\n")
    assert locked_scenarios(js_repo)["S1"] == sha
    assert first.code == 1
    assert "[unlock-test:S1]" in first.out


def test_s4_single_part_and_omitted_part_preserve_existing_lock_scoping(
    js_repo: Repo, run_cli: RunCli
) -> None:
    js_repo.story_branch(BRANCH)
    write_plan(js_repo, ONE_PART)
    commit(js_repo, "Add the scenario tests", **{PART1_TEST: PART1_TESTS + S3_TEST})
    single = gate(run_cli, js_repo, NAME)

    js_repo.git("reset", "--hard", "origin/main")
    write_record(js_repo)
    write_plan(js_repo, TWO_PARTS)
    commit(js_repo, "Add Part 1 scenario tests", **{PART1_TEST: PART1_TESTS})
    omitted = gate(run_cli, js_repo, NAME)

    assert (single.code, single.out) == (0, f"PASS {NAME}: 3 scenario tests as locked\n")
    assert (omitted.code, omitted.out) == (0, f"PASS {NAME}: 2 scenario tests as locked\n")


def delivered_part1(repo: Repo, run_cli: RunCli) -> None:
    configured(repo)
    part1(repo, run_cli)
    deliver(repo, "merge")


def test_part2_appending_to_part1_shared_file_locks_only_the_new_scenario_test(
    js_repo: Repo, run_cli: RunCli
) -> None:
    delivered_part1(js_repo, run_cli)
    sha3 = commit(js_repo, "Add S3 next to S1", **{PART1_TEST: PART1_TESTS + S3_TEST})

    locked = lock_tests(run_cli, js_repo)
    auto = gate(run_cli, js_repo, NAME, "--part", "2")

    assert locked.code == 0, locked.out
    assert "locked 1 scenario test of the branch" in locked.out
    assert locked_scenarios(js_repo) == {"S3": sha3}
    assert (auto.code, auto.out) == (0, f"PASS {NAME}: 1 scenario test as locked\n")


def test_part2_shared_file_auto_lock_records_only_the_new_scenario_test(
    js_repo: Repo, run_cli: RunCli
) -> None:
    delivered_part1(js_repo, run_cli)
    sha3 = commit(js_repo, "Add S3 next to S1", **{PART1_TEST: PART1_TESTS + S3_TEST})
    part2_product(js_repo)

    auto = gate(run_cli, js_repo, NAME, "--part", "2")

    assert (auto.code, auto.out) == (0, f"PASS {NAME}: 1 scenario test as locked\n")
    assert locked_scenarios(js_repo) == {"S3": sha3}


def test_lock_tests_locks_a_new_file_that_reuses_a_base_test_name(
    js_repo: Repo, run_cli: RunCli
) -> None:
    delivered_part1(js_repo, run_cli)
    other = "tests/other.test.ts"
    sha = commit(js_repo, "Add S1 again elsewhere and S3", **{other: S1_TEST + S3_TEST})

    result = lock_tests(run_cli, js_repo)

    assert result.code == 0, result.out
    assert {(e["scenario"], e["file"]) for e in record(js_repo)} == {("S1", other), ("S3", other)}
    assert {e["commit"] for e in record(js_repo)} == {sha}


def test_pruning_every_prior_part_record_leaves_an_empty_list_and_the_plan_guard_holds(
    js_repo: Repo, run_cli: RunCli
) -> None:
    delivered_part1(js_repo, run_cli)

    empty = gate(run_cli, js_repo, NAME, "--part", "2")
    assert record(js_repo) == []
    approve(js_repo, planHash=plan_file.parse(TWO_PARTS).content_hash)
    (js_repo.root / ".gauntlet/plan.md").unlink()
    removed = gate(run_cli, js_repo, "plan-unchanged", "--part", "2")

    assert (empty.code, empty.out) == (
        0,
        f"SKIP {NAME}: no scenario test is committed or locked yet\n",
    )
    assert removed.code == 1
    assert "a plan was approved for this branch, and now no .gauntlet/plan.md" in removed.out
    assert record(js_repo) == []


@pytest.mark.parametrize("plan", [ONE_PART, TWO_PARTS], ids=["one-part", "two-parts"])
def test_an_unknown_part_stops_the_lock_check(js_repo: Repo, run_cli: RunCli, plan: str) -> None:
    js_repo.story_branch(BRANCH)
    write_plan(js_repo, plan)
    commit(js_repo, "Add the scenario tests", **{PART1_TEST: PART1_TESTS})

    result = gate(run_cli, js_repo, NAME, "--part", "99")

    assert result.code == 2
    assert ".gauntlet/plan.md has no part 99" in result.err


@pytest.mark.parametrize(
    ("check", "weaker"),
    [
        ("test-count", S2_TEST),
        (
            "assertions-kept",
            S1_TEST.replace('  expect("discount").toBe("discount");\n', "") + S2_TEST,
        ),
    ],
    ids=["test-count", "assertions-kept"],
)
def test_weakening_a_delivered_part1_scenario_test_during_part2_still_fails(
    js_repo: Repo, run_cli: RunCli, check: str, weaker: str
) -> None:
    delivered_part1(js_repo, run_cli)
    commit(js_repo, "Weaken Part 1", **{PART1_TEST: weaker, PART2_MODULE: PART2_PRODUCT})

    result = gate(run_cli, js_repo, check, "--part", "2")

    assert result.code == 1, result.out
    assert f"FAIL {check}" in result.out


def test_part2_keeps_a_part1_lock_whose_commit_was_rebased_onto_a_grown_main(
    js_repo: Repo, run_cli: RunCli
) -> None:
    configured(js_repo)
    js_repo.story_branch(BRANCH)
    write_plan(js_repo, TWO_PARTS)
    sha1 = commit(js_repo, "Add Part 1 scenario tests", **{PART1_TEST: PART1_TESTS})
    assert gate(run_cli, js_repo, NAME).code == 0
    js_repo.git("switch", "main")
    publish(js_repo, {"README.md": "# Shop\n\nA small shop, grown on main.\n"})
    js_repo.git("switch", BRANCH)
    js_repo.git("rebase", "origin/main")

    second = gate(run_cli, js_repo, NAME, "--part", "2")
    first = gate(run_cli, js_repo, NAME, "--part", "1")

    assert second.code == 0, second.out
    assert locked_scenarios(js_repo) == {"S1": sha1, "S2": sha1}
    assert (first.code, first.out) == (0, f"PASS {NAME}: 2 scenario tests as locked\n")


def test_part2_keeps_a_part1_lock_still_in_head_after_merging_its_squash_from_main(
    js_repo: Repo, run_cli: RunCli
) -> None:
    configured(js_repo)
    sha1 = part1(js_repo, run_cli)
    js_repo.git("switch", "main")
    js_repo.git("merge", "--squash", BRANCH)
    js_repo.commit("Part 1 (squashed)")
    js_repo.git("push", "origin", "main")
    js_repo.git("switch", BRANCH)
    js_repo.git("merge", "--no-edit", "origin/main")

    second = gate(run_cli, js_repo, NAME, "--part", "2")

    assert second.code == 0, second.out
    assert locked_scenarios(js_repo) == {"S1": sha1, "S2": sha1}


def test_part2_with_another_base_never_prunes_delivered_part1_locks(
    js_repo: Repo, run_cli: RunCli
) -> None:
    configured(js_repo)
    sha1 = part1(js_repo, run_cli)
    deliver(js_repo, "fast-forward")
    part2_tests(js_repo)

    other = gate(run_cli, js_repo, NAME, "--part", "2", "--base", "HEAD")

    assert other.code == 0, other.out
    assert locked_scenarios(js_repo) == {"S1": sha1, "S2": sha1}
