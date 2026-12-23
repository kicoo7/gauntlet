import json
import shlex
from collections.abc import Sequence
from pathlib import Path

import pytest

from gauntlet.core import git_ops
from gauntlet.gate import gate, harden
from gauntlet.gate.protocol.plan import parse
from gauntlet.gate.tiers import Tier
from tests.conftest import Repo, RunCli, check_lines, trees
from tests.stories import approve, checks, only, plan_text, publish, story, write_plan
from tests.tools import COVERAGE, ENV, RUNNER, lines, settings

DISCOUNT = "src/discount.ts"
SPEC = "src/discount.spec.ts"
ALONE = f"{RUNNER} {{out}} {{tests}}"
SLOW = ("mutation", "unit-repeat", "bench")
BOUNDARY = "export const big = (total: number): boolean => total >= 100;\n"
STRONG = "// test keeps the boundary | src/discount.ts | total >= 100\n"
WEAK = "// test names the function | src/discount.ts | export const big\n"
BENCH = {"command": """echo '{"bundle": 180}'""", "metrics": {"bundle": {"max": 200, "unit": "kB"}}}


@pytest.fixture
def runs(tmp_path_factory: pytest.TempPathFactory, monkeypatch: pytest.MonkeyPatch) -> Path:
    log = tmp_path_factory.mktemp("log") / "runs.jsonl"
    monkeypatch.setenv("FAKE_RUNNER_LOG", str(log))
    return log


@pytest.fixture
def mutant_trees(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """The names of the throwaway trees the mutation check creates."""
    made: list[str] = []
    create = git_ops.create_tree

    def spy(
        root: Path, commit: str, name: str, dep_dirs: Sequence[str], link_paths: Sequence[str]
    ) -> Path:
        if name.startswith("gate-mutant-"):
            made.append(name)
        return create(root, commit, name, dep_dirs, link_paths)

    monkeypatch.setattr(git_ops, "create_tree", spy)
    return made


def at_line(number: int, code: str) -> str:
    """A TypeScript file with `code` on line `number` and comments above it."""
    return "".join(f"// note {n}\n" for n in range(1, number)) + code


def test_the_slow_checks_run_last_in_this_order() -> None:
    assert harden.NAMES == SLOW
    assert gate.CHECKS[-4:] == ("scenarios", *SLOW)
    assert set(SLOW) < set(gate.ONLY)


def test_scenario_the_slow_checks_are_skipped_when_a_fast_check_fails(
    js_repo: Repo, run_cli: RunCli, runs: Path, mutant_trees: list[str]
) -> None:
    complex_code = (
        "export function price(total: number, code: string, member: boolean): number {\n"
        '  if (code === "A") { return total - 1; }\n'
        '  if (code === "B") { return total - 2; }\n'
        '  if (code === "C") { return total - 3; }\n'
        '  if (code === "D" && member) { return total - 4; }\n'
        "  if (total >= 100) { return total - 5; }\n"
        "  return total;\n"
        "}\n"
    )
    report = "coverage/coverage-final.json"
    publish(
        js_repo,
        {
            **settings(
                commands={
                    "coverage": f"{COVERAGE} istanbul {report} spec.json",
                    "scenarioTest": ALONE,
                },
                coverageReport=report,
                bench=BENCH,
            ),
            ".gitignore": "node_modules/\ncoverage/\n",
            "spec.json": json.dumps({DISCOUNT: {str(n): 0 for n in range(1, 8)}}),
        },
    )
    story(js_repo, {DISCOUNT: complex_code, SPEC: STRONG})

    result = run_cli("gate", "--json", cwd=js_repo.root)

    found = checks(result)
    assert result.code == 1
    assert found["crap"]["status"] == "fail"
    assert [found[name] for name in SLOW] == [
        {"name": name, "status": "skip", "detail": "earlier checks failed"} for name in SLOW
    ]
    assert mutant_trees == []
    assert lines(runs) == []
    assert trees(js_repo) == []


def test_scenario_a_surviving_mutant_is_reported_with_its_file_line_and_change_in_json(
    js_repo: Repo, run_cli: RunCli
) -> None:
    publish(js_repo, settings(commands={"scenarioTest": ALONE}))
    story(js_repo, {DISCOUNT: at_line(24, BOUNDARY), SPEC: WEAK})

    result = run_cli("gate", "--json", cwd=js_repo.root)

    found = checks(result)
    identity = "mutant:src/discount.ts:24:total >= 100#1:>=->>"
    assert result.code == 1
    assert [name for name, check in found.items() if check["status"] == "fail"] == ["mutation"]
    assert found["mutation"] == {
        "name": "mutation",
        "status": "fail",
        "detail": f"1 of 1 mutant not killed: {DISCOUNT}:24: >= -> > [{identity}]",
        "total": 1,
        "killed": 0,
        "timedOut": 0,
        "untested": 0,
        "unconfirmed": 0,
        "mutants": [
            {
                "file": DISCOUNT,
                "line": 24,
                "kind": "comparison",
                "original": ">=",
                "replacement": ">",
                "status": "survived",
                "approval": identity,
                "approved": False,
            }
        ],
    }
    assert found["unit-repeat"]["status"] == "pass"
    assert found["bench"]["status"] == "skip"
    assert "failing 'mutation' check" in result.next_lines[0]
    assert trees(js_repo) == []


def test_a_whole_gate_with_strong_tests_passes_every_slow_check(
    js_repo: Repo, run_cli: RunCli
) -> None:
    publish(js_repo, settings(commands={"scenarioTest": ALONE}, bench=BENCH))
    story(js_repo, {DISCOUNT: BOUNDARY, SPEC: STRONG})

    result = run_cli("gate", cwd=js_repo.root)

    assert result.code == 0
    assert check_lines(result)[-3:] == [
        "PASS mutation: 1 mutant in 1 file: 1 killed",
        "PASS unit-repeat: 3 runs of 1 test file gave the same outcome for 1 test",
        "PASS bench: 1 metric within budget: bundle 180 kB of 200 kB",
    ]


def test_fast_leaves_out_the_slow_checks(
    js_repo: Repo, run_cli: RunCli, runs: Path, mutant_trees: list[str]
) -> None:
    publish(js_repo, settings(commands={"scenarioTest": ALONE}, bench=BENCH))
    story(js_repo, {DISCOUNT: BOUNDARY, SPEC: WEAK})

    result = run_cli("gate", "--fast", cwd=js_repo.root)
    as_json = run_cli("gate", "--fast", "--json", cwd=js_repo.root)

    assert (result.code, as_json.code) == (0, 0)
    assert check_lines(result)[-3:] == [f"SKIP {name}: skipped by --fast" for name in SLOW]
    assert [checks(as_json)[name]["detail"] for name in SLOW] == ["skipped by --fast"] * 3
    assert mutant_trees == []
    assert lines(runs) == []


def test_fast_with_only_skips_a_slow_check(js_repo: Repo, run_cli: RunCli, runs: Path) -> None:
    publish(js_repo, settings(commands={"scenarioTest": ALONE}))
    story(js_repo, {DISCOUNT: BOUNDARY, SPEC: WEAK})

    result = only(run_cli, js_repo, "mutation", "--fast")

    assert (result.code, result.out) == (0, "SKIP mutation: skipped by --fast\n")
    assert lines(runs) == []


def test_a_change_of_tier_0_skips_the_slow_checks(
    js_repo: Repo, run_cli: RunCli, tmp_path_factory: pytest.TempPathFactory, runs: Path
) -> None:
    marker = tmp_path_factory.mktemp("bench") / "ran"
    bench = {**BENCH, "command": f"touch {shlex.quote(str(marker))}; {BENCH['command']}"}
    publish(js_repo, settings(commands={"scenarioTest": ALONE}, bench=bench))
    story(js_repo, {"docs/guide.md": "# Guide\n"})

    result = run_cli("gate", cwd=js_repo.root)

    assert result.code == 0
    assert check_lines(result)[-3:] == [f"SKIP {name}: tier 0: docs only" for name in SLOW]
    assert not marker.exists()
    assert lines(runs) == []


def test_a_slow_check_run_alone_ignores_the_tier(js_repo: Repo, run_cli: RunCli) -> None:
    publish(js_repo, settings(bench=BENCH))
    story(js_repo, {"docs/guide.md": "# Guide\n"})

    result = only(run_cli, js_repo, "bench")

    assert result.out == "PASS bench: 1 metric within budget: bundle 180 kB of 200 kB\n"


def test_a_failed_mutation_check_does_not_skip_the_other_slow_checks(
    js_repo: Repo, run_cli: RunCli
) -> None:
    budget = {**BENCH, "command": """echo '{"bundle": 230}'"""}
    publish(js_repo, settings(commands={"scenarioTest": ALONE}, bench=budget))
    story(js_repo, {DISCOUNT: BOUNDARY, SPEC: WEAK})

    result = run_cli("gate", cwd=js_repo.root)

    shown = check_lines(result)
    assert result.code == 1
    assert [line.split(":")[0] for line in shown[-3:]] == [
        "FAIL mutation",
        "PASS unit-repeat",
        "FAIL bench",
    ]


def test_a_failed_scenarios_check_skips_the_slow_checks(js_repo: Repo, run_cli: RunCli) -> None:
    publish(js_repo, settings(commands={"scenarioTest": ALONE}))
    story(js_repo, {DISCOUNT: BOUNDARY, SPEC: STRONG})
    plan = plan_text("Scenario: S1 — a big order\n", [SPEC], [DISCOUNT])
    write_plan(js_repo, plan)
    approve(js_repo, planHash=parse(plan).content_hash)

    result = run_cli("gate", cwd=js_repo.root)

    shown = check_lines(result)
    assert shown[-4].startswith("FAIL scenarios: ")
    assert shown[-3:] == [f"SKIP {name}: earlier checks failed" for name in SLOW]


@pytest.mark.parametrize(
    ("fast", "failed", "tier", "reason"),
    [
        (True, True, Tier(0), "skipped by --fast"),
        (False, True, Tier(0), "earlier checks failed"),
        (False, False, Tier(0), "tier 0: docs only"),
        (False, False, Tier(1), None),
        (False, False, Tier(2, ("a",)), None),
        (False, False, None, None),
    ],
)
def test_why_the_slow_checks_do_not_run(
    fast: bool, failed: bool, tier: Tier | None, reason: str | None
) -> None:
    assert harden.skip_reason(fast, failed, tier) == reason


def test_every_slow_command_runs_without_the_credentials(
    js_repo: Repo,
    run_cli: RunCli,
    tmp_path_factory: pytest.TempPathFactory,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    log = tmp_path_factory.mktemp("env") / "env.jsonl"
    record = f"{ENV} {shlex.quote(str(log))}"
    bench = {**BENCH, "command": f"{record} bench; {BENCH['command']}"}
    test_line = f"{record} test; {ALONE}"
    publish(js_repo, settings(commands={"scenarioTest": test_line}, bench=bench))
    story(js_repo, {DISCOUNT: BOUNDARY, SPEC: STRONG})
    monkeypatch.setenv("SHOP_API_KEY", "k3y")
    monkeypatch.setenv("SHOP_COLOUR", "blue")

    for name in SLOW:
        only(run_cli, js_repo, name)

    found = [json.loads(line) for line in lines(log)]
    assert {entry["tag"] for entry in found} == {"test", "bench"}
    assert len(found) == 3 + 3 + 1
    assert all("SHOP_API_KEY" not in entry["env"] for entry in found)
    assert all(entry["env"]["SHOP_COLOUR"] == "blue" for entry in found)
