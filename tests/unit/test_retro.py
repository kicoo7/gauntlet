import io
import json
import sys
from argparse import Namespace
from collections.abc import Mapping, Sequence
from pathlib import Path

import pytest

from gauntlet.agents.shared import records
from gauntlet.core import config, state
from gauntlet.core.config import Config
from gauntlet.memory import episodes, gate_runs, recall, repo_memory, retro, retro_ledger
from gauntlet.memory.episodes import Episode, Handoff
from gauntlet.memory.gate_runs import GateRun
from gauntlet.memory.retro import Anomaly, Report
from tests.conftest import FakeTime, Repo, RunCli, add_script
from tests.hook_calls import own_home
from tests.stories import BRANCH, approve, write_plan

OTHER = "feat/other"
MEMORY = config.Memory(max_repeats=10, max_plan_rounds=20)
FACTS_OF_A_CLEAN_PART: Mapping[str, object] = {
    "working_s": 1800.0,
    "gate_duration_s": 42.0,
    "slowest_check": "tests",
    "slowest_check_s": 30.0,
    "attempts": 1,
    "plan_rounds": 1,
    "tokens": 20_000,
    "diff_lines": 10,
    "tokens_per_line": 2000.0,
    "failed_episodes": 0,
    "denials": 1,
    "escaped_bugs": 0,
    "interventions": 0,
    "estimate_lines": 20,
    "size_ratio": 0.5,
    "tool_failures": 1,
    "subagent_runs": 1,
    "failures_per_subagent_run": 1.0,
    "crashed_subagents": 0,
    "slowest_subagent_s": 600.0,
}


@pytest.fixture
def home(monkeypatch: pytest.MonkeyPatch, tmp_path_factory: pytest.TempPathFactory) -> Path:
    return own_home(monkeypatch, tmp_path_factory)


def _plan(estimate: str = "Estimated non-test diff: ~20 lines (`src/shop/tax.py`).") -> str:
    """A plan of two parts. Part 2 estimates ~5 lines, so a ratio read for part 1 shows that
    the estimate under the selected part's header is the one used."""
    return (
        "# Plan: Audit the shop\n\n"
        f"- **Branch:** `{BRANCH}` · **Base:** `origin/main`\n\n"
        "## 1. Problem & Goal\nAudit the shop.\n\n"
        "## 2. Gherkin Scenarios\n```gherkin\nFeature: Shop\n\n"
        "  Scenario: S1 Tax\n    Given a cart\n\n"
        "  Scenario: S2 Fee\n    Given a cart\n```\n\n"
        "## 3. Tasks\n\n"
        "### Part 1 of 2: Tax [S1]\n\n"
        f"{estimate}\n\n"
        "<details><summary><strong>TASK-01</strong> · [S1] · Tax</summary>\n\n"
        "- **Change:** `src/shop/tax.py`\n\n</details>\n\n"
        "### Part 2 of 2: Fee [S2]\n\n"
        "Estimated non-test diff: ~5 lines (`src/shop/fee.py`).\n\n"
        "<details><summary><strong>TASK-02</strong> · [S2] · Fee</summary>\n\n"
        "- **Change:** `src/shop/fee.py`\n\n</details>\n"
    )


def _story(repo: Repo, product_lines: int, plan: str | None = None) -> str:
    """A committed story branch that adds `product_lines` product lines and a test file."""
    repo.story_branch(BRANCH)
    write_plan(repo, plan if plan is not None else _plan())
    _commit_work(repo, product_lines)
    return repo.head()


def _commit_work(repo: Repo, product_lines: int) -> None:
    if product_lines:
        repo.write("src/shop/tax.py", "".join(f"RATE_{i} = {i}\n" for i in range(product_lines)))
    repo.write("tests/test_tax.py", "def test_tax() -> None:\n    assert True\n")
    repo.commit("Add tax")


def _work(root: Path, clock: FakeTime, minutes: float, tokens: int) -> None:
    state.resume_clock(root, BRANCH, 1)
    clock.wait(minutes)
    state.pause_clock(root, BRANCH, 1, tokens=tokens)


def _gate(root: Path, head: str, at: float, duration: float, checks: Mapping[str, float]) -> None:
    gate_runs.record_pass(root, GateRun(BRANCH, 1, head, at, False, duration, dict(checks)))


def _try(root: Path, tried: str, outcome: str, branch: str = BRANCH, task: str = "TASK-01") -> None:
    ep = Episode(state.now(), branch, 1, "coder", task, tried, outcome, "pytest exit 1", "abc")
    episodes.add_episode(root, ep, MEMORY.max_repeats)


def _handoff(
    root: Path, role: str, verdict: str, summary: str = "", part: int = 1, branch: str = BRANCH
) -> None:
    ho = Handoff(state.now(), branch, part, role, verdict, "s-1", summary, "abc", None, "h" * 8)
    episodes.add_handoff(root, ho, MEMORY)


def _event(
    root: Path,
    at: float,
    kind: str,
    agent: tuple[str | None, str | None] = ("a-1", "gauntlet-coder"),
    branch: str = BRANCH,
    tool: str | None = None,
    session: str = "s-1",
) -> None:
    role = "coder" if kind in ("denial", "failure") else None
    found = records.Event(at, kind, session, *agent, branch, "abc", role=role, tool=tool)
    records.append(root, found)


def _keys(report: Report) -> list[str]:
    return [anomaly.key for anomaly in report.anomalies]


def _one(report: Report, key: str) -> Anomaly:
    found = [anomaly for anomaly in report.anomalies if anomaly.key == key]
    assert len(found) == 1, (key, report.anomalies)
    return found[0]


def _has(anomaly: Anomaly, metric: int, words: Sequence[str]) -> None:
    assert anomaly.metric == metric, anomaly
    for word in words:
        assert word in anomaly.message, (word, anomaly.message)


def _facts(report: Report, wanted: Mapping[str, object]) -> dict[str, object]:
    return {key: report.facts.get(key, "<missing>") for key in wanted}


def test_s4_clean_part_produces_zero_anomalies(
    python_repo: Repo, home: Path, fake_time: FakeTime
) -> None:
    root = python_repo.root
    head = _story(python_repo, 10)
    start = fake_time.at
    _work(root, fake_time, 30, 20_000)
    state.record_attempt(root, BRANCH, 1, "gate")
    _gate(root, head, fake_time.at, 42.0, {"lint": 10.0, "tests": 30.0, "types": 2.0})
    _try(root, "add the tax rates", "pass")
    _handoff(root, "plan-reviewer", "approved", "plan is fine")
    _handoff(root, "code-reviewer", "approved", "looks right")
    approve(python_repo, items=["new-dep:requests", "part-size"])
    _event(root, start, "start")
    _event(root, start + 60, "denial", tool="Write")
    _event(root, start + 120, "failure", tool="Bash")
    _event(root, start + 600, "stop")

    report = retro.analyze(root, config.load(root))

    assert (report.branch, report.part, report.head) == (BRANCH, 1, head)
    assert report.anomalies == ()
    assert _facts(report, FACTS_OF_A_CLEAN_PART) == FACTS_OF_A_CLEAN_PART
    assert retro.analyze(root, config.load(root), part=1) == report


def test_s5_retro_detects_latency_attempts_tokens_and_repetition(
    python_repo: Repo, home: Path, fake_time: FakeTime
) -> None:
    root = python_repo.root
    head = _story(python_repo, 10)
    _work(root, fake_time, 90, 1_200_000)
    for step in ("gate", "gate", "qa"):
        state.record_attempt(root, BRANCH, 1, step)
    _gate(root, head, fake_time.at, 432.5, {"lint": 12.0, "mutation": 420.5})
    for verdict in (*(["changes"] * 10), "approved"):
        _handoff(root, "plan-reviewer", verdict, "plan round")
    _try(root, "run   the tax tests", "fail")
    _try(root, "Run the tax tests", "fail")
    _try(root, "run the tax tests", "fail", branch=OTHER)
    _try(root, "run the tax tests", "fail", task="TASK-02")
    _try(root, "format the tax module", "fail")

    report = retro.analyze(root, Config())

    assert sorted(_keys(report)) == sorted(
        [
            "timebox",
            "check-latency",
            "attempts",
            "plan-rounds",
            "token-cap",
            "tokens-per-line",
            "repetition",
        ]
    )
    _has(_one(report, "timebox"), 1, ["90.0 minutes", "60"])
    latency = _one(report, "check-latency")
    _has(latency, 1, ["mutation", "420.5", "300"])
    assert not any("lint" in line for line in latency.evidence)
    _has(_one(report, "attempts"), 2, ["3", "1"])
    assert "gate: 2" in _one(report, "attempts").evidence
    _has(_one(report, "plan-rounds"), 2, ["11", "10"])
    _has(_one(report, "token-cap"), 3, ["1200000", "1000000"])
    _has(_one(report, "tokens-per-line"), 3, ["120000", "1200000", "10", "5000"])
    repetition = _one(report, "repetition")
    _has(repetition, 4, ["run the tax tests", "2", "TASK-01"])
    assert len(repetition.evidence) == 2
    assert all("run" in line and "pytest exit 1" in line for line in repetition.evidence)
    assert [a.metric for a in report.anomalies] == sorted(a.metric for a in report.anomalies)
    assert _facts(report, {"tokens_per_line": 0, "failed_episodes": 0}) == {
        "tokens_per_line": 120_000.0,
        "failed_episodes": 4,
    }

    python_repo.git("reset", "--hard", "origin/main")
    _commit_work(python_repo, 0)
    _gate(root, python_repo.head(), fake_time.at + 1, 0.0, {})

    zero = retro.analyze(root, Config())

    wanted = {"diff_lines": 0, "tokens_per_line": None, "gate_duration_s": None}
    assert _facts(zero, wanted) == wanted
    assert "token-cap" in _keys(zero)
    assert "tokens-per-line" not in _keys(zero)
    assert "check-latency" not in _keys(zero)


def test_s6_retro_detects_denials_escaped_bugs_interventions_and_sizing(
    python_repo: Repo, home: Path, fake_time: FakeTime
) -> None:
    root = python_repo.root
    head = _story(python_repo, 50)

    quiet = retro.analyze(root, Config())

    assert _facts(quiet, {"denials": 0, "tool_failures": 0, "subagent_runs": 0}) == {
        "denials": 0,
        "tool_failures": 0,
        "subagent_runs": 0,
    }
    assert not records.records_dir(root, create=False).exists()

    for tool in ("Write", "Write", "Bash"):
        _event(root, fake_time.at, "denial", tool=tool)
    for tool in ("Write", "Write"):
        _event(root, fake_time.at, "denial", tool=tool, branch=OTHER)
    _handoff(root, "code-reviewer", "changes", "off-by-one in tax rounding")
    _handoff(root, "code-reviewer", "changes", "part 2 issue", part=2)
    _handoff(root, "code-reviewer", "changes", "another story", branch=OTHER)
    state.record_attempt(root, BRANCH, 1, "review")
    _gate(root, head, fake_time.at + 600, 40.0, {"tests": 30.0})
    _handoff(root, "coder", "plan-blocker", "the plan misses a file")
    approve(
        python_repo,
        items=[
            "unlock-test:S4",
            "unattributed-commit:0123456789ab",
            "extend-caps:1",
            "extend-caps:2",
            "part-size",
        ],
    )

    report = retro.analyze(root, Config(max_diff_lines=40))

    assert {"guard-denials", "escaped-bugs", "interventions", "diff-size", "size-ratio"} <= set(
        _keys(report)
    )
    denials = _one(report, "guard-denials")
    _has(denials, 5, ["3", "2"])
    assert "coder Write: 2" in denials.evidence
    escaped = _one(report, "escaped-bugs")
    _has(escaped, 6, ["1"])
    assert any("off-by-one in tax rounding" in line for line in escaped.evidence)
    assert not any("part 2 issue" in line or "another story" in line for line in escaped.evidence)
    interventions = _one(report, "interventions")
    _has(interventions, 7, ["4"])
    assert sorted(interventions.evidence) == sorted(
        ["unlock-test:S4", "unattributed-commit:0123456789ab", "extend-caps:1", "plan-blocker"]
    )
    _has(_one(report, "diff-size"), 8, ["50", "40"])
    _has(_one(report, "size-ratio"), 8, ["50", "2.50", "~20", "1.5"])
    wanted = {
        "denials": 3,
        "escaped_bugs": 1,
        "interventions": 4,
        "diff_lines": 50,
        "estimate_lines": 20,
        "size_ratio": 2.5,
    }
    assert _facts(report, wanted) == wanted

    write_plan(python_repo, _plan(estimate=""))

    absent = retro.analyze(root, Config())

    assert _facts(absent, {"estimate_lines": 0, "size_ratio": 0}) == {
        "estimate_lines": None,
        "size_ratio": None,
    }
    assert "size-ratio" not in _keys(absent)
    assert "diff-size" not in _keys(absent)
    assert retro.analyze(root, Config(), part=2).facts["escaped_bugs"] == 1


def test_s7_retro_detects_tool_failures_and_subagent_duration_crash_respawns(
    python_repo: Repo, home: Path, fake_time: FakeTime
) -> None:
    root = python_repo.root
    _story(python_repo, 10)

    idle = retro.analyze(root, Config())

    assert _facts(idle, {"subagent_runs": 0, "failures_per_subagent_run": 0}) == {
        "subagent_runs": 0,
        "failures_per_subagent_run": None,
    }

    t = fake_time.at
    coder = "gauntlet-coder"
    turns: list[tuple[str | None, str, float, float | None]] = [
        ("a-1", coder, t, t + 2000),
        ("a-2", coder, t + 2100, t + 2200),
        ("a-3", coder, t + 2300, None),
        ("a-4", coder, t + 2400, t + 2500),
        ("a-5", "gauntlet-code-reviewer", t + 2600, t + 2700),
        (None, "gauntlet-planner", t + 2800, t + 2900),
    ]
    for agent_id, agent_type, began, ended in turns:
        _event(root, began, "start", (agent_id, agent_type))
        if ended is not None:
            _event(root, ended, "stop", (agent_id, agent_type))
    _event(root, t + 50, "start", ("a-9", coder), branch=OTHER)
    for tool in ("Bash", "Bash", "Bash", "Bash", "Edit", "Edit"):
        _event(root, t + 10, "failure", tool=tool)
    for tool in ("Bash", "Bash"):
        _event(root, t + 10, "failure", tool=tool, branch=OTHER)

    report = retro.analyze(root, Config())

    assert {"tool-failures", "slow-subagent", "subagent-crash", "role-respawns"} <= set(
        _keys(report)
    )
    failures = _one(report, "tool-failures")
    _has(failures, 9, ["6", "5"])
    assert "Bash: 4" in failures.evidence and "Edit: 2" in failures.evidence
    _has(_one(report, "slow-subagent"), 10, ["coder", "2000", "1800"])
    _has(_one(report, "subagent-crash"), 10, ["coder", "a-3"])
    _has(_one(report, "role-respawns"), 10, ["coder", "4", "3"])
    assert {anomaly.metric for anomaly in report.anomalies} == {9, 10}
    wanted = {
        "tool_failures": 6,
        "subagent_runs": 6,
        "failures_per_subagent_run": 1.0,
        "crashed_subagents": 1,
        "slowest_subagent_s": 2000.0,
    }
    assert _facts(report, wanted) == wanted

    lenient = config.Retro(max_tool_failures=6, max_subagent_sec=2000.0, max_role_respawns=4)

    calm = retro.analyze(root, Config(retro=lenient))

    assert {"tool-failures", "slow-subagent", "role-respawns"}.isdisjoint(_keys(calm))
    assert "subagent-crash" in _keys(calm)


def _retro_signatures(root: Path) -> list[Episode]:
    return [
        x
        for x in episodes.read_all(root)
        if isinstance(x, Episode)
        and (x.role, x.task, x.outcome) == ("orchestrator", "retro", "pass")
    ]


def test_s9_retro_cli_drafts_issue_asking_user_and_deduplicates_episodes(
    python_repo: Repo, home: Path, fake_time: FakeTime, run_cli: RunCli, bin_dir: Path
) -> None:
    root = python_repo.root
    marker = bin_dir / "gh-ran"
    add_script(bin_dir, "gh", f"echo ran > {marker}")
    head = _story(python_repo, 10)
    _work(root, fake_time, 30, 1_200_000)
    long_task = "TASK-" + "x" * 325
    for _ in range(2):
        _try(root, "run the tax tests", "fail", task=long_task)

    first = run_cli("retro", cwd=root)

    assert first.code == 0
    assert "token-cap" in first.out and "1200000" in first.out
    title = "title: Harness retro: repetition, token-cap, tokens-per-line on feat/cart part 1"
    assert title in first.out
    assert "## Anomalies" in first.out and "## Trend" in first.out
    assert "the Coder used 1200000 tokens, more than coderTokenCap 1000000" in first.out
    assert "run the tax tests — pytest exit 1" in first.out
    assert head[:12] in first.out
    assert first.next_lines == [
        "next: ask the user whether to open a GitHub issue with gh issue create"
    ]
    logged = _retro_signatures(root)
    assert len(logged) == 3
    assert all(len(ep.tried) <= episodes.MAX_FIELD for ep in logged)
    assert {ep.branch for ep in logged} == {BRANCH}
    assert any("repetition" in ep.tried for ep in logged)
    assert not marker.exists()

    _try(root, "run the tax tests", "fail", task=long_task)
    fake_time.wait(1)

    second = run_cli("retro", "--json", cwd=root)

    assert second.code == 0
    found = json.loads(second.out)
    assert found["issue"] is None
    assert found["newAnomalies"] == []
    assert {a["key"] for a in found["anomalies"]} == {"repetition", "token-cap", "tokens-per-line"}
    assert all(len(a["signature"]) <= episodes.MAX_FIELD for a in found["anomalies"])
    assert "3 times" in next(a["message"] for a in found["anomalies"] if a["key"] == "repetition")
    assert second.next_lines == ["next: go on with the delivery; retro has no new issue to propose"]
    assert len(_retro_signatures(root)) == 3
    assert not marker.exists()

    python_repo.git("switch", "--create", OTHER, "origin/main")
    write_plan(python_repo, _plan().replace(BRANCH, OTHER))
    _commit_work(python_repo, 10)
    state.resume_clock(root, OTHER, 1)
    fake_time.wait(90)
    state.pause_clock(root, OTHER, 1, tokens=1_200_000)

    other = run_cli("retro", cwd=root)

    assert other.code == 0
    assert "title: Harness retro: timebox on feat/other part 1" in other.out
    assert "coderTokenCap" in other.out
    assert other.next_lines == [
        "next: ask the user whether to open a GitHub issue with gh issue create"
    ]
    logged = _retro_signatures(root)
    assert len(logged) == 4
    assert [ep.branch for ep in logged].count(OTHER) == 1
    assert "timebox" in next(ep.tried for ep in logged if ep.branch == OTHER)
    assert not marker.exists()


def test_s10_gauntlet_run_skill_closes_loop_within_line_limit() -> None:
    text = (Path(__file__).parents[2] / "skills" / "gauntlet-run" / "SKILL.md").read_text(
        encoding="utf-8"
    )
    lines = text.splitlines()
    each_part = text.split("## Each part", 1)[1].split("\n## ", 1)[0]
    steps = [line for line in each_part.splitlines() if line[:1].isdigit()]

    assert len(lines) <= 60
    assert "gauntlet-next gate --only review-receipt" in steps[-2]
    retro_step = steps[-1]
    assert "gauntlet-next retro --part <n>" in retro_step
    assert "gh issue create" in retro_step
    assert "user" in retro_step and "never" in retro_step
    assert "confirm" in retro_step
    assert [line for line in lines if "gh issue create" in line] == [retro_step]


def test_signature_keys_on_metric_key_and_subject_capped_at_max_field() -> None:
    plain = Anomaly(3, "token-cap", "the Coder used 5 tokens")
    long = Anomaly(4, "repetition", "'x' failed 9 times", subject="T" * 500)

    assert retro.signature(plain) == "retro 3:token-cap"
    assert retro.signature(Anomaly(1, "check-latency", "1.0s", subject="tests")) == (
        "retro 1:check-latency tests"
    )
    assert retro.signature(long) == ("retro 4:repetition " + "T" * 500)[: episodes.MAX_FIELD]


def test_anomalies_name_a_subject_that_holds_no_count(
    python_repo: Repo, home: Path, fake_time: FakeTime
) -> None:
    root = python_repo.root
    head = _story(python_repo, 10)
    _gate(root, head, fake_time.at, 700.0, {"lint": 400.0, "mutation": 600.0})
    for _ in range(3):
        _try(root, "Run  the tax tests", "fail")
    t = fake_time.at
    for n in range(5):
        _event(root, t + n, "start", (f"a-{n}", "gauntlet-coder"))

    report = retro.analyze(root, Config())

    fingerprint = _failed_fingerprint(root)
    assert _one(report, "repetition").subject == f"TASK-01 {fingerprint}"
    assert _one(report, "check-latency").subject == "mutation"
    assert _one(report, "role-respawns").subject == "coder"
    assert {a.subject for a in report.anomalies if a.key == "subagent-crash"} == {"coder"}
    assert _one(report, "check-latency").evidence == ("mutation: 600.0s", "lint: 400.0s")


def _failed_fingerprint(root: Path) -> str:
    return next(x.fingerprint() for x in episodes.read_all(root) if isinstance(x, Episode))


def test_format_issue_drafts_a_title_and_markdown_body() -> None:
    report = Report("feat/cart", 2, "f" * 40, {}, ())
    new = (
        Anomaly(3, "token-cap", "the Coder used 9 tokens", ("line one",)),
        Anomaly(1, "check-latency", "1 gate checks took over", ("tests: 400.0s",), "tests"),
        Anomaly(1, "check-latency", "again", (), "lint"),
    )
    trend = retro_ledger.Trend(1, {"tokens": retro_ledger.TrendLine(9, 4.0, 5.0)})

    issue = retro.format_issue(report, new, trend)

    assert issue.title == "Harness retro: check-latency, token-cap on feat/cart part 2"
    body = issue.body.splitlines()
    assert "`feat/cart` part 2 at `ffffffffffff`" in body[0]
    assert "- **Metric 3 · token-cap:** the Coder used 9 tokens" in body
    assert "  - line one" in body and "  - tests: 400.0s" in body
    assert "## Trend" in body and "  tokens: 9 vs mean 4 (+5)" in body
    assert body.index("## Anomalies") < body.index("## Trend") < body.index("## Signatures")
    assert "- `retro 1:check-latency lint`" in body
    assert body[-1] == "- `retro 3:token-cap`"


def test_clean_part_passes_and_proposes_no_issue(
    python_repo: Repo, home: Path, fake_time: FakeTime, run_cli: RunCli
) -> None:
    root = python_repo.root
    head = _story(python_repo, 10)

    text = run_cli("retro", cwd=root)
    found = json.loads(run_cli("retro", "--json", "--part", "1", cwd=root).out)

    assert text.code == 0
    assert text.out.splitlines()[0] == "PASS retro: no anomalies"
    assert "trend: no prior story parts in retro.jsonl yet" in text.out
    assert "issue" not in text.out
    assert text.next_lines == ["next: go on with the delivery; retro has no new issue to propose"]
    assert (found["branch"], found["part"], found["head"]) == (BRANCH, 1, head)
    assert found["anomalies"] == [] and found["newAnomalies"] == []
    assert found["issue"] is None
    assert found["facts"]["diff_lines"] == 10
    assert found["trend"] == {"priorParts": 0, "metrics": {}}
    assert _retro_signatures(root) == []


def test_one_run_proposes_each_signature_once(
    python_repo: Repo, home: Path, fake_time: FakeTime, run_cli: RunCli
) -> None:
    root = python_repo.root
    _story(python_repo, 10)
    t = fake_time.at
    _event(root, t, "start", ("a-1", "gauntlet-coder"))
    _event(root, t + 1, "start", ("a-2", "gauntlet-coder"))

    found = json.loads(run_cli("retro", "--json", cwd=root).out)

    crashes = [a for a in found["anomalies"] if a["key"] == "subagent-crash"]
    assert len(crashes) == 2
    assert {a["signature"] for a in crashes} == {"retro 10:subagent-crash coder"}
    assert found["newAnomalies"] == ["retro 10:subagent-crash coder"]
    assert found["issue"]["title"] == "Harness retro: subagent-crash on feat/cart part 1"
    assert [ep.tried for ep in _retro_signatures(root)] == ["retro 10:subagent-crash coder"]
    assert _retro_signatures(root)[0].reason == crashes[0]["message"]

    again = run_cli("retro", cwd=root)

    assert again.code == 0
    assert "every anomaly was proposed before by a retro of this repository" in again.out
    assert "title:" not in again.out
    assert "metric 10 subagent-crash: coder a-1 started and never stopped" in again.out
    assert again.next_lines == ["next: go on with the delivery; retro has no new issue to propose"]
    assert len(_retro_signatures(root)) == 1


def test_an_episode_of_another_role_with_a_retro_signature_text_is_not_a_proposal(
    python_repo: Repo, home: Path, fake_time: FakeTime, run_cli: RunCli
) -> None:
    root = python_repo.root
    _story(python_repo, 10)
    t = fake_time.at
    _event(root, t, "start", ("a-1", "gauntlet-coder"))
    _try(root, "retro 10:subagent-crash coder", "fail")

    found = json.loads(run_cli("retro", "--json", cwd=root).out)

    assert found["newAnomalies"] == ["retro 10:subagent-crash coder"]
    assert [ep.tried for ep in _retro_signatures(root)] == ["retro 10:subagent-crash coder"]


class _Flushes(io.StringIO):
    """A stream that keeps what it held each time it was flushed."""

    def __init__(self) -> None:
        super().__init__()
        self.flushed: list[str] = []

    def flush(self) -> None:
        self.flushed.append(self.getvalue())


def test_the_retro_report_reaches_a_pipe_before_the_command_returns(
    python_repo: Repo, home: Path, fake_time: FakeTime, monkeypatch: pytest.MonkeyPatch
) -> None:
    _story(python_repo, 10)
    monkeypatch.chdir(python_repo.root)
    out = _Flushes()
    monkeypatch.setattr(sys, "stdout", out)

    retro.run(Namespace(part=None, json=False))

    assert out.getvalue().startswith("PASS retro: no anomalies")
    assert out.flushed[-1] == out.getvalue()


def _branch_plan(branch: str) -> str:
    return (
        "# Plan: Fix auth\n\n"
        f"- **Branch:** `{branch}` · **Base:** `origin/main`\n\n"
        "## 1. Problem & Goal\nFix auth bug.\n\n"
        "## 2. Gherkin Scenarios\n```gherkin\nFeature: Auth\n\n"
        "  Scenario: S1 Fix\n    Given auth\n```\n\n"
        "## 3. Tasks\n\n"
        "### Part 1 of 1: Fix [S1]\n\n"
        "Estimated non-test diff: ~10 lines (`src/shop/tax.py`).\n\n"
        "<details><summary><strong>TASK-01</strong> · [S1] · Fix</summary>\n\n"
        "- **Change:** `src/shop/tax.py`\n\n</details>\n"
    )


def test_s610_retro_compacts_byte_idempotently_infers_task_type_and_preserves_curated_fields(
    python_repo: Repo, home: Path, fake_time: FakeTime, run_cli: RunCli
) -> None:
    root = python_repo.root
    branch = "fix/auth-bug"
    python_repo.story_branch(branch)
    write_plan(python_repo, _branch_plan(branch))
    _commit_work(python_repo, 5)
    head = python_repo.head()

    # Add one real coder episode + subagent crash so _dedup_and_log logs a retro proposal.
    episodes.add_episode(
        root,
        Episode(fake_time.at, branch, 1, "coder", "TASK-01", "fix auth", "pass", "", head),
        MEMORY.max_repeats,
    )
    records.append(
        root,
        records.Event(fake_time.at, "start", "s-1", "a-1", "gauntlet-coder", branch, head),
    )

    first = run_cli("retro", "--part", "1", cwd=root)
    assert first.code == 0
    ep_path = repo_memory.episodes_file(root)
    assert ep_path.is_file()
    first_bytes = ep_path.read_bytes()
    rows = repo_memory.read_compacted(root)
    assert len(rows) == 1
    assert (rows[0].branch, rows[0].part, rows[0].task_type, rows[0].episodes_raw) == (
        branch,
        1,
        "bugfix",
        1,
    )
    assert any(
        ".gauntlet/memory/episodes.jsonl" in line and "commit" in line.lower()
        for line in first.next_lines
    )

    # Running retro again after time advances must leave episodes.jsonl byte-identical.
    fake_time.wait(10)
    second = run_cli("retro", "--part", "1", cwd=root)
    assert second.code == 0
    assert ep_path.read_bytes() == first_bytes

    # Once episodes.jsonl is committed and clean, retro must omit the commit-memory next step.
    python_repo.git("add", "--", ".gauntlet/memory/episodes.jsonl")
    python_repo.git(
        "commit",
        "--only",
        "-m",
        "chore(memory): record retro",
        "--",
        ".gauntlet/memory/episodes.jsonl",
    )
    fake_time.wait(5)
    clean = run_cli("retro", "--part", "1", cwd=root)
    assert clean.code == 0
    assert ep_path.read_bytes() == first_bytes
    assert all(".gauntlet/memory/episodes.jsonl" not in line for line in clean.next_lines)

    # Curated task_type, lessons, and prs in episodes.jsonl must be preserved across retro runs.
    curated = repo_memory.CompactedEpisode(
        branch=branch,
        part=1,
        task_type="hardening",
        files=("src/shop/tax.py",),
        outcome="pass",
        episodes_raw=0,
        changes=0,
        lessons=("Keep hash injective",),
        prs=(157,),
        at=fake_time.at,
    )
    repo_memory.upsert_compacted(root, curated)
    fake_time.wait(5)
    merged = run_cli("retro", "--part", "1", cwd=root)
    assert merged.code == 0
    merged_bytes = ep_path.read_bytes()
    saved = repo_memory.read_compacted(root)[0]
    assert (saved.task_type, saved.lessons, saved.prs, saved.episodes_raw) == (
        "hardening",
        ("Keep hash injective",),
        (157,),
        1,
    )
    fake_time.wait(5)
    assert run_cli("retro", "--part", "1", cwd=root).code == 0
    assert ep_path.read_bytes() == merged_bytes

    # Verify branch-prefix task_type inference across all prefixes.
    for sample_branch, expected_type in (
        ("bugfix/null-ptr", "bugfix"),
        ("refactor/split-cli", "refactor"),
        ("docs/readme-table", "chore"),
        ("chore/bump-deps", "chore"),
        ("feat/new-thing", "feature"),
    ):
        ep = repo_memory.compact(root, branch=sample_branch, part=1)
        assert ep.task_type == expected_type


def test_s613_lessons_md_promotes_structural_hash_injectivity_and_recalls_for_all_roles() -> None:
    repo_root = Path(__file__).resolve().parents[2]
    checked = repo_memory.check_memory(repo_root)
    assert checked.ok, checked.problems
    assert checked.chars <= repo_memory.DEFAULT_MAX_CHARS

    lessons_text = repo_memory.lessons_file(repo_root).read_text(encoding="utf-8")
    sections = recall.parse_lessons(lessons_text)
    pitfall = sections.get("[PITFALL]", "")
    assert "structural hash injectivity" in pitfall.lower()
    assert "#157" in pitfall

    for role in recall.ROLES:
        rendered = recall.for_role(repo_root, role)
        assert "structural hash injectivity" in rendered.lower(), role
        assert "#157" in rendered, role
