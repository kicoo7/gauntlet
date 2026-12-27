import json
import os
import re
import signal
import threading
import time
from collections.abc import Callable, Mapping, Sequence
from itertools import pairwise
from pathlib import Path
from types import SimpleNamespace
from typing import cast

import pytest

from gauntlet.core import git_ops, workers
from gauntlet.core.config import Config
from gauntlet.core.errors import UsageError
from gauntlet.gate import baseline, gate, gate_checks, harden
from gauntlet.gate.protocol.plan import Absent
from gauntlet.gate.protocol.plan_checks import Story
from gauntlet.gate.testing import scenarios
from gauntlet.gate.testing.quality import Session
from tests.conftest import Repo, Result, RunCli, check_lines
from tests.stories import caps_line

NO_PLAN = "SKIP scenarios: no .gauntlet/plan.md"
NO_LINTER = "SKIP rules: no linter configured"
CLEAN = "PASS clean-tree: nothing uncommitted or untracked"
ANTI_CHEAT = [
    "PASS secrets: no credential on the added lines of 1 file",
    "SKIP no-skip-only: no changed test file",
    "PASS no-suppressions: no new suppression marker in 1 changed source file",
    "PASS checks-unchanged: no file that decides how the checks run changed",
    "SKIP protected-files: no plan approval recorded",
    "PASS test-count: 1 test, 1 on the base commit",
    "PASS assertions-kept: no test file has fewer assertions than on the base commit",
    "SKIP test-isolation: no changed test file",
]
PLAN_CHECKS = [
    *(
        f"SKIP {name}: no .gauntlet/plan.md"
        for name in ("plan", "plan-unchanged", "plan-drift", "part-size", "scenario-tests-locked")
    ),
    "SKIP repo-memory: no repo memory files",
    "SKIP role-receipts: plan not approved yet",
]
CONVENTIONS = [
    "SKIP branch-name: 0 other branch names known, 10 needed",
    "SKIP commit-format: 2 commits on the base branch, 10 needed",
    "SKIP pr-template: no pull request template",
]
DEPS = [
    "PASS deps: 1 import, no new cycle or forbidden import",
    "PASS deps-audit: no dependency changed",
]
NO_COVERAGE = [
    "SKIP coverage: no coverage command configured",
    "SKIP crap: no coverage command configured",
]
SLOW = ("mutation", "unit-repeat", "bench")
SLOW_UNCONFIGURED = [
    "SKIP mutation: no commands.scenarioTest with {tests} and {out} configured",
    "SKIP unit-repeat: no commands.scenarioTest with {tests} and {out} configured",
    "SKIP bench: no bench configured",
]
SLOW_AFTER_FAILURE = [f"SKIP {name}: earlier checks failed" for name in SLOW]
SLOW_ON_TIER_ZERO = [f"SKIP {name}: tier 0: docs only" for name in SLOW]


def configure(repo: Repo, **commands: str) -> None:
    repo.write(".gauntlet.json", json.dumps({"commands": commands}))


def story(repo: Repo, **commands: str) -> str:
    """A committed story branch with one changed source file, off a base commit that has the
    commands configured. Returns that base commit."""
    configure(repo, **commands)
    base = repo.commit("Configure the gate")
    repo.git("push", "origin", "main")
    repo.story_branch()
    repo.write(repo.source, "changed\n")
    repo.commit("Change the cart")
    return base


def as_json(lines: list[str]) -> list[dict[str, str]]:
    """What `--json` holds for the checks that print these lines."""
    found = [re.fullmatch(r"(\w+) ([\w-]+): (.*)", line) for line in lines]
    return [
        {"name": line[2], "status": line[1].lower(), "detail": line[3]} for line in found if line
    ]


def checks(result: Result) -> dict[str, dict[str, str]]:
    return {check["name"]: check for check in json.loads(result.out)["checks"]}


def test_a_story_branch_with_nothing_configured_passes_with_skips(
    repo: Repo, run_cli: RunCli
) -> None:
    repo.story_branch()
    repo.write(repo.source, "changed\n")
    repo.commit("Change the cart")

    result = run_cli("gate", cwd=repo.root)

    assert result.code == 0
    assert check_lines(result) == [
        CLEAN,
        *ANTI_CHEAT,
        *PLAN_CHECKS,
        CONVENTIONS[0],
        "SKIP commit-format: 1 commit on the base branch, 10 needed",
        CONVENTIONS[2],
        "SKIP lint: no command configured",
        NO_LINTER,
        "SKIP types: no command configured",
        *DEPS,
        "SKIP test: no command configured",
        *NO_COVERAGE,
        NO_PLAN,
        *SLOW_UNCONFIGURED,
    ]
    assert result.next_lines == [
        "next: no command is configured in .gauntlet.json; "
        "configure commands before continuing to review"
    ]


def test_every_command_that_exits_with_0_passes(repo: Repo, run_cli: RunCli) -> None:
    story(repo, lint="true", types="exit 0", test="echo fine")

    result = run_cli("gate", cwd=repo.root)

    assert result.code == 0
    assert check_lines(result) == [
        CLEAN,
        *ANTI_CHEAT,
        *PLAN_CHECKS,
        *CONVENTIONS,
        "PASS lint: true",
        NO_LINTER,
        "PASS types: no errors",
        *DEPS,
        "PASS test: echo fine",
        *NO_COVERAGE,
        NO_PLAN,
        *SLOW_UNCONFIGURED,
    ]


def test_a_failing_command_fails_the_gate_and_later_checks_still_run(
    repo: Repo, run_cli: RunCli
) -> None:
    story(repo, lint="echo 'cart.ts: unused variable'; exit 3", types="true", test="false")

    result = run_cli("gate", cwd=repo.root)

    assert result.code == 1
    assert check_lines(result) == [
        CLEAN,
        *ANTI_CHEAT,
        *PLAN_CHECKS,
        *CONVENTIONS,
        "FAIL lint: exit code 3: echo 'cart.ts: unused variable'; exit 3",
        "cart.ts: unused variable",
        NO_LINTER,
        "PASS types: no errors",
        *DEPS,
        "FAIL test: exit code 1: false",
        *NO_COVERAGE,
        "SKIP scenarios: earlier checks failed",
        *SLOW_AFTER_FAILURE,
    ]
    assert result.next_lines == [
        "next: fix the cause of the failing 'lint' check in product code, then run "
        "gauntlet-next gate again"
    ]


def test_a_failure_shows_the_last_40_lines_of_stdout_and_stderr_together(
    repo: Repo, run_cli: RunCli
) -> None:
    story(repo, test="seq 1 50; echo last >&2; exit 1")

    result = run_cli("gate", "--only", "test", cwd=repo.root)

    assert result.out.splitlines() == [
        "FAIL test: exit code 1: seq 1 50; echo last >&2; exit 1",
        *[str(number) for number in range(12, 51)],
        "last",
    ]


def test_clean_tree_fails_on_uncommitted_and_untracked_files_but_not_on_ignored_ones(
    repo: Repo, run_cli: RunCli
) -> None:
    story(repo)
    repo.write(repo.source, "changed again\n")
    repo.write("notes.txt", "untracked\n")
    repo.write(f"{repo.dep_dir}/extra.txt", "ignored\n")

    result = run_cli("gate", "--only", "clean-tree", cwd=repo.root)

    assert result.code == 1
    assert result.out == f"FAIL clean-tree: uncommitted or untracked: {repo.source}, notes.txt\n"
    assert "failing 'clean-tree' check" in result.next_lines[0]


def test_clean_tree_names_at_most_5_files_and_a_renamed_file_once(
    js_repo: Repo, run_cli: RunCli
) -> None:
    story(js_repo)
    js_repo.git("mv", "README.md", "READ ME.md")
    for number in range(1, 7):
        js_repo.write(f"note{number}.txt", "untracked\n")

    result = run_cli("gate", "--only", "clean-tree", cwd=js_repo.root)

    assert result.out == (
        "FAIL clean-tree: uncommitted or untracked: READ ME.md, note1.txt, note2.txt, note3.txt, "
        "note4.txt, and 2 more\n"
    )


def test_clean_tree_does_not_stop_the_other_checks(js_repo: Repo, run_cli: RunCli) -> None:
    story(js_repo, lint="true")
    js_repo.write("notes.txt", "untracked\n")

    result = run_cli("gate", cwd=js_repo.root)

    assert result.code == 1
    assert check_lines(result)[-12:] == [
        "PASS lint: true",
        NO_LINTER,
        "SKIP types: no command configured",
        *DEPS,
        "SKIP test: no command configured",
        *NO_COVERAGE,
        NO_PLAN,
        *SLOW_AFTER_FAILURE,
    ]


def test_untracked_plan_makes_tree_dirty_while_committed_plan_and_local_approvals_pass(
    js_repo: Repo, run_cli: RunCli
) -> None:
    story(js_repo)
    js_repo.write(".gauntlet/approvals.json", "{}\n")
    js_repo.write(".gauntlet/plan.md", "# Plan\n")

    dirty = run_cli("gate", "--only", "clean-tree", cwd=js_repo.root)
    assert dirty.code == 1
    assert ".gauntlet/plan.md" in dirty.out
    assert ".gauntlet/approvals.json" not in dirty.out

    js_repo.git("add", "--", ".gauntlet/plan.md")
    js_repo.git("commit", "--only", "-m", "Commit plan", "--", ".gauntlet/plan.md")
    clean = run_cli("gate", "--only", "clean-tree", cwd=js_repo.root)
    assert clean.code == 0
    assert clean.out == "PASS clean-tree: nothing uncommitted or untracked\n"


def test_files_and_tests_are_the_changed_files_that_still_exist_each_quoted(
    js_repo: Repo, run_cli: RunCli
) -> None:
    js_repo.write("src/old.ts", "export {};\n")
    js_repo.commit("Add a file the story deletes")
    js_repo.git("push", "origin", "main")
    show = "printf '<%s>\\n' "
    story(js_repo, lint=f"{show}{{files}}; exit 1", test=f"{show}{{tests}}; exit 1")
    js_repo.git("rm", "--quiet", "src/old.ts")
    js_repo.write("src/my cart.ts", "export {};\n")
    js_repo.write("src/it's.test.tsx", "test\n")
    js_repo.write("tests/test_cart.py", "test\n")
    js_repo.write("docs/guide.md", "guide\n")
    js_repo.write("src/$HOME.spec.js", "test\n")
    (js_repo.root / "src" / "dangling.ts").symlink_to("nowhere.ts")
    js_repo.commit("Add files")
    js_repo.write("src/untracked.mjs", "export {};\n")

    found = checks(run_cli("gate", "--json", cwd=js_repo.root))

    assert found["lint"]["output"].splitlines() == [
        "<src/$HOME.spec.js>",
        "<src/cart.ts>",
        "<src/it's.test.tsx>",
        "<src/my cart.ts>",
        "<src/untracked.mjs>",
        "<tests/test_cart.py>",
    ]
    assert found["test"]["output"].splitlines() == [
        "<src/$HOME.spec.js>",
        "<src/it's.test.tsx>",
        "<tests/test_cart.py>",
    ]


def test_the_configured_extensions_and_globs_decide_what_files_and_tests_hold(
    js_repo: Repo, run_cli: RunCli
) -> None:
    js_repo.story_branch()
    js_repo.write(
        ".gauntlet.json",
        json.dumps(
            {
                "commands": {"lint": "echo {files}; exit 1", "test": "echo {tests}; exit 1"},
                "sourceExts": [".vue"],
                "testGlobs": ["checks/**", "*.check.?s"],
            }
        ),
    )
    for name in (
        "src/cart.ts",
        "src/Cart.vue",
        "checks/deep/cart.js",
        "a.check.ts",
        "src/b.check.ts",
    ):
        js_repo.write(name, "changed\n")
    js_repo.commit("Add files")

    lint = checks(run_cli("gate", "--only", "lint", "--json", cwd=js_repo.root))
    test = checks(run_cli("gate", "--only", "test", "--json", cwd=js_repo.root))

    assert lint["lint"]["output"] == "src/Cart.vue"
    assert test["test"]["output"] == "a.check.ts checks/deep/cart.js"


def test_a_command_with_an_empty_list_is_skipped_with_the_reason(
    js_repo: Repo, run_cli: RunCli
) -> None:
    configure(js_repo, lint="eslint {files}", types="true", test="jest {tests} --json {out}")
    js_repo.commit("Configure the gate")
    js_repo.git("push", "origin", "main")
    js_repo.story_branch()
    js_repo.write("README.md", "# Shop\n\nReworded.\n")
    js_repo.commit("Reword the README")

    result = run_cli("gate", cwd=js_repo.root)

    assert result.code == 0
    assert check_lines(result)[-12:] == [
        "SKIP lint: no changed source file",
        NO_LINTER,
        "PASS types: no errors",
        "SKIP deps: no changed source file",
        "PASS deps-audit: no dependency changed",
        "SKIP test: no changed test file",
        *NO_COVERAGE,
        NO_PLAN,
        *SLOW_ON_TIER_ZERO,
    ]


def test_out_is_a_fresh_file_path_that_is_gone_after_the_run(
    js_repo: Repo, run_cli: RunCli
) -> None:
    story(js_repo, lint="echo {out}; echo report > {out}; exit 1", types="echo {out}; exit 1")

    found = checks(run_cli("gate", "--json", cwd=js_repo.root))
    lint_out, types_out = Path(found["lint"]["output"]), Path(found["types"]["output"])

    assert lint_out.is_absolute()
    assert lint_out != types_out
    assert js_repo.root not in lint_out.parents
    assert not lint_out.parent.exists()


def test_commands_run_in_the_repository_root(js_repo: Repo, run_cli: RunCli) -> None:
    story(js_repo, lint="pwd; exit 1")

    result = run_cli("gate", "--only", "lint", cwd=js_repo.root / "src")

    assert result.out.splitlines()[1] == str(js_repo.root)


def test_a_command_never_waits_for_input(js_repo: Repo, run_cli: RunCli) -> None:
    story(js_repo, lint="cat")

    assert run_cli("gate", "--only", "lint", cwd=js_repo.root).out == "PASS lint: cat\n"


def test_only_runs_one_check_and_does_not_call_it_the_gate(js_repo: Repo, run_cli: RunCli) -> None:
    story(js_repo, lint="true", test="false")

    result = run_cli("gate", "--only", "lint", cwd=js_repo.root)

    assert result.code == 0
    assert result.out == "PASS lint: true\n"
    assert result.next_lines == [
        "next: run gauntlet-next gate without --only, the 'lint' check alone is not the whole gate"
    ]


def test_only_refuses_an_unknown_check(js_repo: Repo, run_cli: RunCli) -> None:
    story(js_repo)

    result = run_cli("gate", "--only", "spelling", cwd=js_repo.root)

    assert result.code == 2
    assert (
        "clean-tree, secrets, no-skip-only, no-suppressions, checks-unchanged, protected-files, "
        "test-count, assertions-kept, test-isolation, plan, plan-unchanged, plan-drift, "
        "part-size, scenario-tests-locked, repo-memory, role-receipts, branch-name, commit-format, "
        "pr-template, lint, rules, types, deps, deps-audit, test, coverage, crap, scenarios, "
        "mutation, unit-repeat, bench, review-quotes, review-receipt"
    ) in result.err.replace("'", "")
    assert result.out == ""


def test_json_prints_one_object_and_keeps_the_next_line_on_stderr(
    js_repo: Repo, run_cli: RunCli
) -> None:
    fork = story(js_repo, lint="true", types="echo wrong; exit 2")

    result = run_cli("gate", "--json", cwd=js_repo.root)

    assert result.code == 1
    payload = json.loads(result.out)
    sabotage_info = payload.pop("sabotage")
    assert sabotage_info["cached"] is False
    assert set(sabotage_info["proved"]) >= {
        "clean-tree",
        "secrets",
        "no-skip-only",
        "no-suppressions",
        "checks-unchanged",
        "plan",
        "plan-drift",
        "part-size",
        "repo-memory",
    }
    assert payload == {
        "ok": False,
        "base": fork,
        "baseline": {
            "sha": fork,
            "cached": False,
            "unmeasured": {
                "types": "commands.types printed no error the gate can read and exited with code 2"
            },
        },
        "tier": {"level": 1, "files": []},
        "checks": [
            {
                "name": "clean-tree",
                "status": "pass",
                "detail": "nothing uncommitted or untracked",
            },
            *as_json(ANTI_CHEAT),
            *as_json(PLAN_CHECKS),
            *as_json(CONVENTIONS),
            {"name": "lint", "status": "pass", "detail": "true"},
            {"name": "rules", "status": "skip", "detail": "no linter configured"},
            {
                "name": "types",
                "status": "fail",
                "detail": (
                    "exit code 2: echo wrong; exit 2 (judged by its exit code: the type errors "
                    "of the base commit could not be measured, commands.types printed no error "
                    "the gate can read and exited with code 2)"
                ),
                "output": "wrong",
            },
            *as_json(DEPS),
            {"name": "test", "status": "skip", "detail": "no command configured"},
            *as_json(NO_COVERAGE),
            {"name": "scenarios", "status": "skip", "detail": "earlier checks failed"},
            *as_json(SLOW_AFTER_FAILURE),
        ],
        "approvalsUsed": [],
        "caps": caps_line(js_repo),
        "envScrubbed": 0,
    }
    assert len(result.out.splitlines()) == 1
    assert "failing 'types' check" in result.next_lines[0]


def test_json_of_a_passing_gate_is_ok(js_repo: Repo, run_cli: RunCli) -> None:
    story(js_repo, lint="true")

    result = run_cli("gate", "--json", "--only", "lint", cwd=js_repo.root)

    assert result.code == 0
    assert json.loads(result.out)["ok"] is True
    assert checks(result) == {"lint": {"name": "lint", "status": "pass", "detail": "true"}}


def test_base_is_where_head_left_the_given_ref(js_repo: Repo, run_cli: RunCli) -> None:
    fork = js_repo.head()
    js_repo.git("switch", "--create", "release")
    js_repo.write("src/release.ts", "export {};\n")
    release = js_repo.commit("Prepare the release")
    js_repo.git("switch", "--create", "feat/cart", fork)
    configure(js_repo, lint="echo {files}; exit 1")
    js_repo.write("src/cart.ts", "changed\n")
    first = js_repo.commit("Change the cart")
    js_repo.write("src/tax.ts", "export {};\n")
    js_repo.commit("Add tax")

    against_release = run_cli("gate", "--json", "--base", "release", cwd=js_repo.root)
    against_first = run_cli("gate", "--json", "--base", first[:12], cwd=js_repo.root)

    assert json.loads(against_release.out)["base"] == fork != release
    assert checks(against_release)["lint"]["output"] == "src/cart.ts src/tax.ts"
    assert json.loads(against_first.out)["base"] == first
    assert checks(against_first)["lint"]["output"] == "src/tax.ts"


@pytest.mark.parametrize("ref", ["no-such-branch", "--output=x"])
def test_an_unknown_base_exits_2(js_repo: Repo, run_cli: RunCli, ref: str) -> None:
    story(js_repo)

    result = run_cli("gate", f"--base={ref}", cwd=js_repo.root)

    assert result.code == 2
    assert "does not name a commit" in result.err
    assert result.out == ""


def test_a_wrong_commands_value_exits_2_and_names_the_key(js_repo: Repo, run_cli: RunCli) -> None:
    js_repo.story_branch()
    js_repo.write(".gauntlet.json", '{"commands": {"lint": ["eslint"]}}')

    result = run_cli("gate", cwd=js_repo.root)

    assert result.code == 2
    assert "'commands.lint' must be a shell command line" in result.err
    assert result.out == ""


def test_changed_files_starting_with_a_dash_are_prefixed_with_dot_slash(
    js_repo: Repo, run_cli: RunCli
) -> None:
    js_repo.story_branch()
    configure(js_repo, lint="printf '%s\\n' {files}; exit 1", test="printf '%s\\n' {tests}; exit 1")
    js_repo.write("-flag.ts", "export const x = 1;\n")
    js_repo.write("-u.test.ts", "export {};\n")
    js_repo.commit("Add dash-prefixed files")

    result = run_cli("gate", "--json", cwd=js_repo.root)

    assert checks(result)["lint"]["output"] == "./-flag.ts\n./-u.test.ts"
    assert checks(result)["test"]["output"] == "./-u.test.ts"


@pytest.mark.parametrize("run", [gate_checks.run_shell, gate_checks.run_shell_apart])
def test_a_shell_that_cannot_start_is_reported(
    tmp_path: Path, run: Callable[[str, Path, Sequence[str]], object]
) -> None:
    with pytest.raises(UsageError, match="the shell could not start in .*gone"):
        run("true", tmp_path / "gone", ())


def test_stderr_can_be_kept_apart_from_stdout(tmp_path: Path) -> None:
    ran = gate_checks.run_shell_apart("echo out; echo err >&2; cat; exit 3", tmp_path, ())

    assert ran == (3, "out\n", "err\n")


def test_stdin_bytes_reach_the_command_and_both_streams_come_back(tmp_path: Path) -> None:
    ran = gate_checks.run_shell_apart("cat; printf err >&2", tmp_path, (), stdin_bytes=b"in\n")

    assert ran == (0, "in\n", "err")


def test_exclude_local_command_keeps_local_files_out_of_git_status_and_leaves_plan_visible(
    js_repo: Repo, run_cli: RunCli
) -> None:
    exclude = js_repo.root / ".git" / "info" / "exclude"
    exclude.write_text("/.gauntlet/plan.md\n", encoding="utf-8")
    result = run_cli("exclude-local", cwd=js_repo.root)

    assert result.code == 0
    assert result.next_lines == [
        "next: continue; git now keeps Gauntlet's local .gauntlet/ files out of commits"
    ]
    js_repo.write(".gauntlet/approvals.json", "{}\n")
    js_repo.write(".gauntlet/plan.md", "# Plan\n")
    assert js_repo.git("status", "--porcelain", "--untracked-files=all") == "?? .gauntlet/plan.md"


def test_clean_tree_fails_when_a_local_gauntlet_path_is_tracked_by_git(
    js_repo: Repo, run_cli: RunCli
) -> None:
    js_repo.story_branch()
    js_repo.write(".gauntlet/plan.md", "# Plan\n")
    js_repo.write(".gauntlet/approvals.json", "{}\n")
    js_repo.write(".gauntlet/qa/recording.mp4", "bytes\n")
    js_repo.commit("Commit local gauntlet files by mistake")

    result = run_cli("gate", "--only", "clean-tree", cwd=js_repo.root)

    assert result.code == 1
    assert result.out == (
        "FAIL clean-tree: local Gauntlet path is tracked by git: "
        ".gauntlet/approvals.json, .gauntlet/qa/recording.mp4: "
        "run git rm --cached .gauntlet/approvals.json .gauntlet/qa/recording.mp4 and commit that\n"
    )
    assert result.next_lines == [
        "next: remove the tracked local Gauntlet paths with git rm --cached and commit that, "
        "then run gauntlet-next gate again"
    ]


def test_untracking_local_paths_passes_plan_drift_and_part_size(
    js_repo: Repo, run_cli: RunCli
) -> None:
    from tests.stories import plan_text, publish, write_plan

    publish(js_repo, {".gauntlet/review.json": '{"bugs": []}\n'})
    js_repo.story_branch("feat/cart")
    write_plan(
        js_repo,
        plan_text("  Scenario: S1 ok\n    Then ok\n", ["tests/a.test.ts"], ["src/cart.ts"]),
    )
    js_repo.git("rm", "--cached", ".gauntlet/review.json")
    js_repo.commit("Untrack local review file")

    assert run_cli("gate", "--only", "plan-drift", cwd=js_repo.root).code == 0
    assert run_cli("gate", "--only", "part-size", cwd=js_repo.root).code == 0


def test_tracked_local_paths_match_case_insensitively_and_readonly_exclude_is_usage_error(
    js_repo: Repo, run_cli: RunCli
) -> None:
    js_repo.story_branch()
    js_repo.write(".gauntlet/Approvals.json", "{}\n")
    js_repo.commit("Track mixed-case local approvals")
    assert run_cli("gate", "--only", "clean-tree", cwd=js_repo.root).code == 1

    exclude = js_repo.root / ".git" / "info" / "exclude"
    exclude.parent.mkdir(parents=True, exist_ok=True)
    exclude.write_text("", encoding="utf-8")
    exclude.chmod(0o444)
    try:
        res = run_cli("exclude-local", cwd=js_repo.root)
        assert res.code == 2
        assert "could not be updated" in res.err
    finally:
        exclude.chmod(0o644)


def test_clean_tree_allows_committed_setup_and_rules_under_gauntlet(
    js_repo: Repo, run_cli: RunCli
) -> None:
    js_repo.story_branch()
    js_repo.write(".gauntlet/setup.md", "# Setup\n")
    js_repo.write(".gauntlet/rules/no-foo.yml", "id: no-foo\n")
    js_repo.commit("Commit shared gauntlet config")

    result = run_cli("gate", "--only", "clean-tree", cwd=js_repo.root)

    assert result.code == 0
    assert result.out == "PASS clean-tree: nothing uncommitted or untracked\n"


def test_gate_sweeps_stale_gate_trees_at_start(js_repo: Repo, run_cli: RunCli) -> None:
    import os

    from gauntlet.core import git_ops

    base = js_repo.head()
    story(js_repo)
    stale = git_ops.create_tree(
        js_repo.root, base, "gate-abcdef123456-000001", ("node_modules",), ()
    )
    # Simulate an earlier process that died without removing its tree (releasing the flock).
    fd = git_ops._HELD_LOCKS.pop(stale.parent / f".{stale.name}.lock", None)  # pyright: ignore[reportPrivateUsage]
    if fd is not None:
        os.close(fd)
    assert stale.is_dir()

    result = run_cli("gate", "--only", "clean-tree", cwd=js_repo.root)

    assert result.code == 0
    assert not stale.exists()
    assert "gate-abcdef123456-000001" not in js_repo.git("worktree", "list", "--porcelain")


def test_handle_signals_ignores_followup_signals_and_returns_128_plus_sig(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from gauntlet import cli

    seen_handlers: list[object] = []

    def fake_run(_parser: object, _argv: object) -> object:
        handler = signal.getsignal(signal.SIGTERM)
        seen_handlers.append(handler)
        assert callable(handler)
        handler(int(signal.SIGTERM), None)
        raise AssertionError("handler should have raised _Terminated")

    before = signal.getsignal(signal.SIGTERM)
    monkeypatch.setattr(cli, "_run", fake_run)
    code = cli.main(["version"])
    captured = capsys.readouterr()

    assert code == 128 + int(signal.SIGTERM)
    assert f"next: interrupted by signal {int(signal.SIGTERM)}" in captured.err
    assert signal.getsignal(signal.SIGTERM) == before
    assert seen_handlers


def test_background_child_holding_stdout_does_not_hang_normal_exit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import sys
    import time

    monkeypatch.setattr(gate_checks, "_PIPE_QUIET_GRACE_S", 0.2)
    script = (
        "import subprocess, sys; "
        "subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(30)']); "
        "print('done')"
    )
    start = time.monotonic()
    ran = gate_checks.run_shell(f'{sys.executable} -c "{script}"', tmp_path, ())
    elapsed = time.monotonic() - start

    assert ran.code == 0
    assert "done" in ran.output
    assert 0.15 <= elapsed < 3.0


def test_background_child_writing_late_output_after_parent_exit_is_captured(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import shlex
    import sys
    import time

    monkeypatch.setattr(gate_checks, "_PIPE_QUIET_GRACE_S", 0.2)
    # Two gaps each under the 0.2 s quiet window, total (0.32 s) strictly over 0.2 s so the quiet
    # timer must restart on each chunk.
    child = (
        "import time; time.sleep(0.12); print('late-1', flush=True); "
        "time.sleep(0.14); print('late-2', flush=True)"
    )
    script = f"import subprocess, sys; subprocess.Popen([sys.executable, '-c', {child!r}])"
    start = time.monotonic()
    ran = gate_checks.run_shell(
        f"{shlex.quote(sys.executable)} -c {shlex.quote(script)}", tmp_path, ()
    )
    elapsed = time.monotonic() - start

    assert ran.code == 0
    assert "late-1" in ran.output
    assert "late-2" in ran.output
    assert elapsed < 5.0


def test_s12_unmeasured_baseline_parts_are_shown_and_dead_cache_path_removed(
    js_repo: Repo, run_cli: RunCli
) -> None:
    base = story(js_repo, types="echo 'tsc: not found'; exit 127")
    reason = "commands.types printed no error the gate can read and exited with code 127"

    text = run_cli("gate", cwd=js_repo.root)
    as_json = run_cli("gate", "--json", cwd=js_repo.root)

    assert re.fullmatch(
        rf"baseline {base[:12]}: measured in \d+\.\ds \(unmeasured: types\)",
        text.out.splitlines()[0],
    )
    assert json.loads(as_json.out)["baseline"] == {
        "sha": base,
        "cached": True,
        "unmeasured": {"types": reason},
    }
    assert "/.gauntlet/cache/" not in git_ops.LOCAL_PATHS
    assert not git_ops.is_local_path(".gauntlet/cache/baseline.json")


def test_the_gate_loads_the_baseline_with_each_path_changed_deleted_or_renamed_away(
    repo: Repo, run_cli: RunCli, monkeypatch: pytest.MonkeyPatch
) -> None:
    for name in ("docs/kept.md", "docs/old.md", "docs/gone.md"):
        repo.write(name, f"# {name}\n\nA page long enough for git to see it renamed.\n")
    story(repo)
    repo.write("docs/kept.md", "# Kept\n")
    repo.git("mv", "docs/old.md", "docs/new.md")
    repo.git("rm", "--quiet", "docs/gone.md")
    repo.commit("Touch the docs")
    asked: list[Sequence[str] | None] = []
    real = baseline.load

    def spy(
        root: Path,
        chosen: Config,
        base_sha: str,
        fresh: bool = False,
        touched: Sequence[str] | None = None,
    ) -> baseline.Baseline:
        asked.append(touched)
        return real(root, chosen, base_sha, fresh, touched=touched)

    monkeypatch.setattr(baseline, "load", spy)

    run_cli("gate", "--only", "test-count", cwd=repo.root)

    assert asked == [("docs/gone.md", "docs/kept.md", "docs/new.md", "docs/old.md", repo.source)]


type _Behave = Callable[[str], gate_checks.Result | None]
type _Ran = tuple[list[gate_checks.Result], float, dict[str, float]]
_GATE = vars(gate)
_READ_ONLY: tuple[str, ...] = _GATE["_READ_ONLY"]
_LANES: tuple[tuple[str, ...], ...] = _GATE["_LANES"]
_MUTATED: str = _GATE["_MUTATED"]
_real_check: Callable[[str, object, Sequence[gate_checks.Result]], gate_checks.Result] = _GATE[
    "_check"
]
_run_checks: Callable[[object, gate.Options], _Ran] = _GATE["_run_checks"]
_new_run: Callable[[Story, Session, bool], object] = _GATE["_Run"]
_fix: Callable[[gate_checks.Result], str] = _GATE["_fix"]


class _Interrupt(BaseException):
    """What a real interruption raises inside a lane."""


class _Stamps:
    """When each faked check started and ended."""

    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.rows: list[tuple[str, str, float]] = []

    def add(self, name: str, what: str) -> None:
        with self.lock:
            self.rows.append((name, what, time.monotonic()))

    def spans(self) -> dict[str, tuple[float, float]]:
        starts = {name: at for name, what, at in self.rows if what == "start"}
        ends = {name: at for name, what, at in self.rows if what == "end"}
        return {name: (at, ends[name]) for name, at in starts.items() if name in ends}

    def started(self) -> list[str]:
        return [name for name, what, _ in self.rows if what == "start"]


def _no_change(_name: str) -> gate_checks.Result | None:
    return None


def _faked(
    monkeypatch: pytest.MonkeyPatch,
    durations: Mapping[str, float] | None = None,
    behave: _Behave = _no_change,
) -> _Stamps:
    """Fake every check but `scenarios` and the slow ones, which decide their skips as in a
    real run."""
    stamps = _Stamps()

    def fake(name: str, run: object, done: Sequence[gate_checks.Result]) -> gate_checks.Result:
        if name == scenarios.NAME or name in harden.NAMES:
            return _real_check(name, run, done)
        stamps.add(name, "start")
        try:
            time.sleep((durations or {}).get(name, 0.0))
            return behave(name) or gate_checks.Result(name, "pass", "ok")
        finally:
            stamps.add(name, "end")

    monkeypatch.setattr(gate, "_check", fake)
    return stamps


def _checks_of(
    root: Path, only: str | None = None, as_json: bool = False, fast: bool = True
) -> tuple[list[gate_checks.Result], dict[str, float]]:
    context = SimpleNamespace(root=root)
    story = cast(
        Story, SimpleNamespace(scope=SimpleNamespace(context=context), plan=Absent("no plan"))
    )
    run = _new_run(story, cast(Session, None), fast)
    done, _, timings = _run_checks(run, gate.Options(only=only, as_json=as_json, fast=fast))
    return done, timings


def _overlap(one: tuple[float, float], other: tuple[float, float]) -> bool:
    return one[0] < other[1] and other[0] < one[1]


def test_read_only_checks_are_one_slice_of_checks_and_each_lane_keeps_checks_order() -> None:
    start = gate.CHECKS.index(_READ_ONLY[0])
    assert gate.CHECKS[start : start + len(_READ_ONLY)] == _READ_ONLY
    named = [name for lane in _LANES for name in lane]
    assert sorted(named) == sorted(_READ_ONLY)
    assert len(named) == len(set(named))
    for lane in _LANES:
        assert list(lane) == sorted(lane, key=gate.CHECKS.index)
    assert _LANES[0] == ("lint", "types", "deps-audit")


_SHUFFLED = {"lint": 0.15, "rules": 0.05, "types": 0.05, "deps": 0.12, "deps-audit": 0.0}


def _assert_lane_one_in_order(spans: Mapping[str, tuple[float, float]]) -> None:
    assert spans["lint"][1] <= spans["types"][0]
    assert spans["types"][1] <= spans["deps-audit"][0]


def _assert_one_by_one(stamps: _Stamps) -> None:
    spans = stamps.spans()
    assert [name for name in stamps.started() if name in _READ_ONLY] == list(_READ_ONLY)
    for one, other in pairwise(_READ_ONLY):
        assert spans[one][1] <= spans[other][0]


@pytest.mark.parametrize("cpus", [1, 2, 3, 8])
def test_the_batch_keeps_checks_order_and_the_command_lane_never_overlaps(
    repo: Repo, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], cpus: int
) -> None:
    monkeypatch.setattr(workers, "usable_cpus", lambda: cpus)
    stamps = _faked(monkeypatch, _SHUFFLED)

    done, timings = _checks_of(repo.root)

    assert [result.name for result in done] == list(gate.CHECKS)
    assert list(timings) == list(gate.CHECKS)
    shown = [line.split(":")[0].split(" ", 1)[1] for line in capsys.readouterr().out.splitlines()]
    assert shown == list(gate.CHECKS)
    spans = stamps.spans()
    _assert_lane_one_in_order(spans)
    if cpus == 1:
        _assert_one_by_one(stamps)
    else:
        assert any(_overlap(spans["rules"], spans[name]) for name in _LANES[0])


def test_json_runs_print_nothing_and_keep_checks_order(
    repo: Repo, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(workers, "usable_cpus", lambda: 8)
    stamps = _faked(monkeypatch, _SHUFFLED)

    done, _ = _checks_of(repo.root, as_json=True)

    assert [result.name for result in done] == list(gate.CHECKS)
    assert capsys.readouterr().out == ""
    spans = stamps.spans()
    assert any(_overlap(spans["deps"], spans[name]) for name in _LANES[0])


def _refused(*_args: object, **_kwargs: object) -> None:
    raise AssertionError("an --only run starts no pool and takes no tree state")


@pytest.mark.parametrize("name", ["lint", "rules", "deps"])
def test_only_runs_the_check_alone_without_a_pool_or_a_guard(
    repo: Repo, monkeypatch: pytest.MonkeyPatch, name: str
) -> None:
    stamps = _faked(monkeypatch)
    monkeypatch.setattr(gate, "ThreadPoolExecutor", _refused)
    monkeypatch.setattr(gate, "_tree_state", _refused)

    done, _ = _checks_of(repo.root, only=name)

    assert [(result.name, result.status) for result in done] == [(name, "pass")]
    assert stamps.started() == [name]


def _fails(failing: str) -> _Behave:
    def behave(name: str) -> gate_checks.Result | None:
        return gate_checks.Result(name, "fail", "broken") if name == failing else None

    return behave


@pytest.mark.parametrize(("failing", "cpus"), [("types", 4), ("lint", 1), ("deps", 2)])
def test_a_failing_batch_check_skips_scenarios_and_the_slow_checks(
    repo: Repo, monkeypatch: pytest.MonkeyPatch, failing: str, cpus: int
) -> None:
    monkeypatch.setattr(workers, "usable_cpus", lambda: cpus)
    _faked(monkeypatch, behave=_fails(failing))

    done, _ = _checks_of(repo.root, fast=False)

    found = {result.name: (result.status, result.detail) for result in done}
    assert found[failing] == ("fail", "broken")
    for name in (scenarios.NAME, *harden.NAMES):
        assert found[name] == ("skip", "earlier checks failed"), name


def _writes(root: Path, kind: str) -> tuple[str, _Behave]:
    """The path the faked lint changes, and the behaviour that changes it."""
    path = "notes/new.txt" if kind == "untracked" else "README.md"
    if kind == "dirty":
        (root / path).write_text("a\n", encoding="utf-8")

    def behave(name: str) -> gate_checks.Result | None:
        if name == "lint" and kind == "deleted":
            (root / path).unlink()
        elif name == "lint":
            (root / path).parent.mkdir(parents=True, exist_ok=True)
            (root / path).write_text("b\n", encoding="utf-8")
        return None

    return path, behave


@pytest.mark.parametrize("cpus", [1, 4])
@pytest.mark.parametrize("kind", ["untracked", "tracked", "dirty", "deleted"])
def test_a_check_that_changes_the_tree_fails_all_five_without_running_again(
    repo: Repo, monkeypatch: pytest.MonkeyPatch, kind: str, cpus: int
) -> None:
    monkeypatch.setattr(workers, "usable_cpus", lambda: cpus)
    path, behave = _writes(repo.root, kind)
    stamps = _faked(monkeypatch, {"lint": 0.05}, behave)

    done, _ = _checks_of(repo.root)

    found = {result.name: result for result in done}
    for name in _READ_ONLY:
        assert found[name].status == "fail", name
        assert found[name].detail == f"{_MUTATED} {path}", name
    assert sorted(stamps.started()) == sorted(gate.CHECKS[: gate.CHECKS.index(scenarios.NAME)])
    assert found[scenarios.NAME].detail == "earlier checks failed"
    fix = _fix(found["lint"])
    assert "leave the working tree unchanged" in fix
    assert "drop --fix" in fix


def test_with_groups_refuses_to_start_a_shell_once_stopped(tmp_path: Path) -> None:
    groups = gate_checks.Groups()
    groups.stop(0.0)

    with gate_checks.with_groups(groups), pytest.raises(UsageError):
        gate_checks.run_shell("true", tmp_path, ())
    with pytest.raises(UsageError):
        gate_checks.run_shell_apart("true", tmp_path, (), groups=groups)
    assert gate_checks.run_shell("true", tmp_path, ()).code == 0


def _hangs_then_interrupts(root: Path, pid_file: Path) -> _Behave:
    def behave(name: str) -> gate_checks.Result | None:
        if name == "lint":
            line = f"echo $$ > {pid_file}; exec sleep 30"
            ran = gate_checks.run_shell(line, root, ())
            return gate_checks.Result(name, "fail", f"exit code {ran.code}")
        if name == "rules":
            ends = time.monotonic() + 10
            while not pid_file.exists() and time.monotonic() < ends:
                time.sleep(0.02)
            raise _Interrupt
        return None

    return behave


def _gone(group: int) -> bool:
    try:
        os.killpg(group, 0)
    except ProcessLookupError:
        return True
    return False


def test_an_interruption_stops_every_registered_group_and_joins_the_lanes(
    repo: Repo, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(workers, "usable_cpus", lambda: 4)
    pid_file = tmp_path / "lint.pid"
    stamps = _faked(monkeypatch, behave=_hangs_then_interrupts(repo.root, pid_file))
    started = time.monotonic()

    with pytest.raises(_Interrupt):
        _checks_of(repo.root)

    assert time.monotonic() - started < 10
    assert _gone(int(pid_file.read_text(encoding="utf-8")))
    # The command lane ended before the run returned, and started nothing after lint.
    assert ("lint", "end") in [(name, what) for name, what, _ in stamps.rows]
    assert "types" not in stamps.started()
    assert "deps-audit" not in stamps.started()


class _HeldLanes:
    """A stand-in for `_lane` whose first two lanes wait until released, and a stand-in for
    `_results` that raises an interruption once both have begun."""

    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.began: list[tuple[str, ...]] = []
        self.ended = 0
        self.release = threading.Event()

    def lane(self, names: Sequence[str], _run: object, _groups: object) -> dict[str, object]:
        with self.lock:
            self.began.append(tuple(names))
        try:
            if tuple(names) in _LANES[:2]:
                self.release.wait(5)
            return {}
        finally:
            with self.lock:
                self.ended += 1

    def results(self, _jobs: object) -> dict[str, object]:
        ends = time.monotonic() + 5
        while len(self.began) < 2 and time.monotonic() < ends:
            time.sleep(0.01)
        raise _Interrupt

    def settle(self) -> None:
        self.release.set()
        ends = time.monotonic() + 5
        while self.ended < len(self.began) and time.monotonic() < ends:
            time.sleep(0.01)
        time.sleep(0.2)


def test_an_interruption_neither_waits_past_the_grace_nor_starts_a_queued_lane(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(workers, "usable_cpus", lambda: 2)
    monkeypatch.setattr(gate, "_GRACE", 0.1)
    held = _HeldLanes()
    monkeypatch.setattr(gate, "_lane", held.lane)
    monkeypatch.setattr(gate, "_results", held.results)
    lanes: Callable[[object], object] = _GATE["_lanes"]
    started = time.monotonic()

    try:
        with pytest.raises(_Interrupt):
            lanes(None)
        took = time.monotonic() - started
    finally:
        held.settle()

    assert took < 2
    assert sorted(held.began) == sorted(_LANES[:2])


def test_verdict_defaults_to_configured_when_called_without_flag() -> None:
    verdict_fn: Callable[
        [Sequence[gate_checks.Result], str | None, Sequence[str], int], gate.Verdict
    ] = _GATE["_verdict"]
    assert verdict_fn((), None, (), 1) == gate.Verdict(True, "the gate passed, continue to review")


def test_s603_artifacts_only_diff_classifies_as_tier_0(js_repo: Repo, run_cli: RunCli) -> None:
    from gauntlet.core import config
    from gauntlet.gate import tiers
    from gauntlet.gate.testing.anticheat import Scope

    js_repo.write(
        ".gauntlet.json",
        json.dumps({"lowRiskGlobs": ["docs/**"], "riskGlobs": [".gauntlet/**"]}),
    )
    js_repo.commit("Restrict lowRiskGlobs and flag .gauntlet/** as risky")
    js_repo.git("push", "origin", "main")
    js_repo.story_branch()
    base = js_repo.git("merge-base", "HEAD", "origin/main").strip()
    js_repo.write(".gauntlet/plan.md", "# Plan\n")
    js_repo.git("add", "--", ".gauntlet/plan.md")
    js_repo.git("commit", "--only", "-m", "Commit plan", "--", ".gauntlet/plan.md")

    ctx = gate_checks.context(js_repo.root, config.load(js_repo.root), base, js_repo.root)
    assert tiers.classify(Scope(ctx)) == tiers.Tier(0)
    res = run_cli("gate", "--json", cwd=js_repo.root)
    assert json.loads(res.out)["tier"] == {"level": 0, "files": []}

    # Artifact + low-risk doc stays Tier 0; artifact + product code is Tier 1.
    js_repo.write("docs/guide.md", "# Guide\n")
    js_repo.commit("Add doc")
    assert json.loads(run_cli("gate", "--json", cwd=js_repo.root).out)["tier"] == {
        "level": 0,
        "files": [],
    }
    js_repo.write(js_repo.source, "changed\n")
    js_repo.commit("Change code")
    assert json.loads(run_cli("gate", "--json", cwd=js_repo.root).out)["tier"] == {
        "level": 1,
        "files": [],
    }


def test_stale_merged_plan_passes_full_gate_and_rejects_part_2_on_non_gate_commands(
    js_repo: Repo, run_cli: RunCli
) -> None:
    from gauntlet.core import caps
    from gauntlet.memory import gate_runs

    stale_plan = (
        "# Plan: Old story\n\n"
        "- **Branch:** `feat/old-story` · **Base:** `origin/main`\n\n"
        "## 1. Problem & Goal\nOld.\n\n"
        "## 2. Gherkin Scenarios\n```gherkin\nScenario: S1 — old\n  Then ok\n"
        "Scenario: S2 — old2\n  Then ok\n```\n\n"
        "## 3. Tasks\n\n"
        "### Part 1 of 2 · One · [S1]\n\n"
        "<details>\n<summary><strong>TASK-01</strong> · [S1] · One</summary>\n\n"
        "- **Change:** `tests/a.test.ts`\n\n</details>\n\n"
        "### Part 2 of 2 · Two · [S2]\n\n"
        "<details>\n<summary><strong>TASK-02</strong> · [S2] · Two</summary>\n\n"
        "- **Change:** `tests/b.test.ts`\n\n</details>\n"
    )
    js_repo.write(".gauntlet/plan.md", stale_plan)
    js_repo.git("add", "--", ".gauntlet/plan.md")
    js_repo.git("commit", "--only", "-m", "Merge old plan", "--", ".gauntlet/plan.md")
    js_repo.git("push", "origin", "main")
    base = js_repo.head()

    js_repo.story_branch("feat/new-story")
    js_repo.write(js_repo.source, "changed\n")
    js_repo.commit("Work on new story without own plan")

    with pytest.raises(UsageError, match="plan of 'feat/old-story', not 'feat/new-story'"):
        caps.kept_for(js_repo.root, base, "feat/new-story", 2)

    # Full gate without --part ignores the stale plan, exits 0, and records part 1 cleanly.
    full = run_cli("gate", cwd=js_repo.root)
    assert full.code == 0, (full.out, full.err)
    assert "SKIP plan: .gauntlet/plan.md is the plan of the branch" in full.out
    assert "SKIP role-receipts: plan not approved yet" in full.out
    recorded_pass = gate_runs.last_pass(js_repo.root, "feat/new-story", 1)
    assert recorded_pass is not None and recorded_pass.head == js_repo.head()

    # Non-gate commands MUST still exit EXIT_USAGE (2) on --part 2 without a matching plan.
    for cmd in (
        (
            "receipt",
            "record",
            "--role",
            "coder",
            "--verdict",
            "done",
            "--session",
            "s1",
            "--summary",
            "ok",
            "--part",
            "2",
        ),
        ("episode", "add", "--role", "coder", "--tried", "x", "--outcome", "pass", "--part", "2"),
        ("retro", "--part", "2"),
    ):
        bad = run_cli(*cmd, cwd=js_repo.root)
        assert bad.code == 2, (cmd, bad.out, bad.err)
        assert "plan of 'feat/old-story', not 'feat/new-story'" in bad.err

    # gate --only role-receipts / plan with --part 2 skips cleanly; for_gate falls back to part 1.
    assert caps.for_gate(js_repo.root, "feat/new-story", 2).over == ()
    role_res = run_cli("gate", "--only", "role-receipts", "--part", "2", cwd=js_repo.root)
    assert role_res.code == 0
    assert "SKIP role-receipts: plan not approved yet" in role_res.out
    plan_res = run_cli("gate", "--only", "plan", "--part", "2", cwd=js_repo.root)
    assert plan_res.code == 0
    assert "SKIP plan: .gauntlet/plan.md is the plan of the branch 'feat/old-story'" in plan_res.out

    # Without any plan file, receipt / episode / retro --part 2 also exit EXIT_USAGE (2).
    js_repo.git("rm", "--quiet", ".gauntlet/plan.md")
    js_repo.commit("Remove stale plan")
    for cmd in (
        (
            "receipt",
            "record",
            "--role",
            "coder",
            "--verdict",
            "done",
            "--session",
            "s1",
            "--summary",
            "ok",
            "--part",
            "2",
        ),
        ("episode", "add", "--role", "coder", "--tried", "x", "--outcome", "pass", "--part", "2"),
        ("retro", "--part", "2"),
    ):
        bad_absent = run_cli(*cmd, cwd=js_repo.root)
        assert bad_absent.code == 2, (cmd, bad_absent.out, bad_absent.err)
        assert "there is no .gauntlet/plan.md, so the story has only part 1" in bad_absent.err
