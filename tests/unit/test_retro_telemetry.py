import math
from collections.abc import Mapping
from pathlib import Path
from typing import cast

import pytest

from gauntlet.agents.shared import installer, records
from gauntlet.core import config, state
from gauntlet.core.errors import UsageError
from gauntlet.memory import gate_runs
from gauntlet.memory.gate_runs import GateRun
from tests.conftest import Repo, RunCli
from tests.hook_calls import guard, own_home, payload, pre_tool
from tests.stories import BRANCH


@pytest.fixture
def home(monkeypatch: pytest.MonkeyPatch, tmp_path_factory: pytest.TempPathFactory) -> Path:
    return own_home(monkeypatch, tmp_path_factory)


def test_s1_config_loads_and_validates_retro_thresholds(repo: Repo) -> None:
    loaded = config.load(repo.root)
    retro = getattr(loaded, "retro", None)
    assert retro is not None
    assert (
        retro.max_check_sec,
        retro.max_attempts,
        retro.max_plan_rounds,
        retro.max_tokens_per_line,
        retro.max_repeats,
        retro.max_guard_denials,
        retro.size_ratio_max,
        retro.max_tool_failures,
        retro.max_subagent_sec,
        retro.max_role_respawns,
    ) == (300.0, 1, 10, 5000, 2, 2, 1.5, 5, 1800.0, 3)

    repo.write(
        ".gauntlet.json",
        '{"retro": {'
        '"maxCheckSec": 120.5, "maxAttempts": 2, "maxPlanRounds": 3, '
        '"maxTokensPerLine": 8000, "maxRepeats": 4, "maxGuardDenials": 5, '
        '"sizeRatioMax": 2.0, "maxToolFailures": 7, "maxSubagentSec": 900, '
        '"maxRoleRespawns": 4}}',
    )
    overridden = config.load(repo.root)
    updated = getattr(overridden, "retro", None)
    assert updated is not None
    assert (
        updated.max_check_sec,
        updated.max_attempts,
        updated.max_plan_rounds,
        updated.max_tokens_per_line,
        updated.max_repeats,
        updated.max_guard_denials,
        updated.size_ratio_max,
        updated.max_tool_failures,
        updated.max_subagent_sec,
        updated.max_role_respawns,
    ) == (120.5, 2, 3, 8000, 4, 5, 2.0, 7, 900.0, 4)
    assert overridden.extra == {}

    bad_configs = [
        '{"retro": {"unknownThreshold": 1}}',
        '{"retro": {"maxCheckSec": true}}',
        '{"retro": {"maxToolFailures": false}}',
        '{"retro": {"maxSubagentSec": NaN}}',
        '{"retro": {"sizeRatioMax": Infinity}}',
        '{"retro": {"sizeRatioMax": 0}}',
        '{"retro": {"maxCheckSec": -1.5}}',
        '{"retro": {"maxRoleRespawns": 0}}',
    ]
    for raw in bad_configs:
        repo.write(".gauntlet.json", raw)
        with pytest.raises(UsageError):
            config.load(repo.root)


def test_s2_gate_records_durations_and_reads_legacy_entries(
    js_repo: Repo, run_cli: RunCli, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(state, "now", lambda: 1234.5)
    js_repo.story_branch(BRANCH)
    js_repo.write("README.md", "# Shop\n\nTimed gate run.\n")
    head = js_repo.commit("Update README for timing")

    passed = run_cli("gate", cwd=js_repo.root)
    assert passed.code == 0

    recorded = gate_runs.last_pass(js_repo.root, BRANCH, 1)
    assert recorded is not None
    assert (recorded.branch, recorded.part, recorded.head, recorded.at, recorded.fast) == (
        BRANCH,
        1,
        head,
        1234.5,
        False,
    )
    duration_s: object = getattr(recorded, "duration_s", None)
    checks: object = getattr(recorded, "checks", None)
    assert isinstance(duration_s, float) and math.isfinite(duration_s) and duration_s >= 0.0
    assert isinstance(checks, Mapping)
    check_map = cast(Mapping[str, object], checks)
    assert "clean-tree" in check_map
    assert all(isinstance(v, float) and math.isfinite(v) and v >= 0.0 for v in check_map.values())

    serialized = recorded.to_dict()
    assert "durationS" in serialized and "checks" in serialized
    assert GateRun.from_dict(serialized, "gate-runs.json") == recorded

    legacy = GateRun.from_dict(
        {"branch": BRANCH, "part": 1, "head": head, "at": 100.0, "fast": False},
        "gate-runs.json",
    )
    assert getattr(legacy, "duration_s", None) == 0.0
    assert dict(getattr(legacy, "checks", {})) == {}

    invalid_entries: list[dict[str, object]] = [
        {"branch": BRANCH, "part": 1, "head": head, "at": 1.0, "fast": False, "durationS": True},
        {"branch": BRANCH, "part": 1, "head": head, "at": 1.0, "fast": False, "durationS": -0.5},
        {
            "branch": BRANCH,
            "part": 1,
            "head": head,
            "at": 1.0,
            "fast": False,
            "durationS": float("nan"),
        },
        {
            "branch": BRANCH,
            "part": 1,
            "head": head,
            "at": 1.0,
            "fast": False,
            "durationS": float("inf"),
        },
        {
            "branch": BRANCH,
            "part": 1,
            "head": head,
            "at": 1.0,
            "fast": False,
            "checks": {"clean-tree": -1.0},
        },
        {
            "branch": BRANCH,
            "part": 1,
            "head": head,
            "at": 1.0,
            "fast": False,
            "checks": {"clean-tree": True},
        },
        {
            "branch": BRANCH,
            "part": 1,
            "head": head,
            "at": 1.0,
            "fast": False,
            "checks": {"clean-tree": float("inf")},
        },
        {"branch": BRANCH, "part": 1, "head": head, "at": 1.0, "fast": False, "checks": "bad"},
    ]
    for bad in invalid_entries:
        with pytest.raises(UsageError):
            GateRun.from_dict(bad, "gate-runs.json")


def test_s3_guard_logs_denials_and_tool_failures_safely(
    js_repo: Repo, home: Path, run_cli: RunCli, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert ("PostToolUseFailure", ".*") in installer.EVENTS

    js_repo.story_branch()
    ok = guard(
        run_cli, monkeypatch, pre_tool(js_repo.root, "Read", file_path="README.md"), js_repo.root
    )
    assert ok.code == 0
    assert records.events(js_repo.root) == []

    denied = guard(
        run_cli,
        monkeypatch,
        pre_tool(js_repo.root, "Write", "gauntlet-coder", file_path=".gauntlet/approvals.json"),
        js_repo.root,
    )
    assert denied.code == 2
    denials = [e for e in records.events(js_repo.root) if e.kind == "denial"]
    assert len(denials) == 1
    assert denials[0].role == "coder"
    assert getattr(denials[0], "tool", None) == "Write"

    edit_fail = payload("post-tool-use-failure", js_repo.root, tool_name="Edit", tool_input={})
    assert guard(run_cli, monkeypatch, edit_fail, js_repo.root).code == 0

    js_repo.write("src/tax.ts", "export const tax = 1;\n")
    sha = js_repo.commit("Add tax")
    bash_fail = payload(
        "post-tool-use-failure",
        js_repo.root,
        tool_name="Bash",
        tool_input={"command": "gauntlet-next receipt record --role coder --verdict done"},
    )
    assert guard(run_cli, monkeypatch, bash_fail, js_repo.root).code == 0

    all_events = records.events(js_repo.root)
    failures = [e for e in all_events if e.kind == "failure"]
    assert [getattr(e, "tool", None) for e in failures] == ["Edit", "Bash"]
    assert [e.kind for e in all_events if e.kind == "receipt"] == []
    commit_events = [e for e in all_events if e.kind == "commits"]
    assert len(commit_events) == 1
    assert [c for c, _ in commit_events[0].commits] == [sha]

    unwritable = home / "locked"
    unwritable.mkdir()
    monkeypatch.setenv("HOME", str(unwritable))
    unwritable.chmod(0o500)
    try:
        still_denied = guard(
            run_cli,
            monkeypatch,
            pre_tool(js_repo.root, "Write", "gauntlet-coder", file_path=".gauntlet/approvals.json"),
            js_repo.root,
        )
        assert still_denied.code == 2
        still_ok = guard(run_cli, monkeypatch, edit_fail, js_repo.root)
        assert still_ok.code == 0
    finally:
        unwritable.chmod(0o700)
