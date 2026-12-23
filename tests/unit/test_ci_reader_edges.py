import json
import subprocess
from collections.abc import Sequence
from pathlib import Path

import pytest

from gauntlet.ci import reader
from gauntlet.core import git_ops
from gauntlet.core.errors import UsageError

_GH_TOKEN = "ghp_" + "z9Y8x7W6v5U4t3S2r1Q0p9O8n7M6l5K4j3I2"


def _pr_body(
    rollup: object,
    *,
    number: object = 5,
    title: object = "PR title",
    branch: object = "feat/x",
    sha: object = "abc999",
) -> str:
    return json.dumps(
        {
            "number": number,
            "title": title,
            "url": "https://github.com/org/repo/pull/5",
            "headRefName": branch,
            "headRefOid": sha,
            "state": "OPEN",
            "statusCheckRollup": rollup,
        }
    )


def _route(
    exact: dict[tuple[str, ...], reader.GhResult],
    prefix: dict[tuple[str, ...], reader.GhResult] | None = None,
) -> tuple[reader.Runner, list[tuple[str, ...]]]:
    calls: list[tuple[str, ...]] = []
    pmap = prefix or {}

    def _run(args: Sequence[str], _cwd: Path, _timeout: float) -> reader.GhResult:
        argv = tuple(args)
        calls.append(argv)
        if argv in exact:
            return exact[argv]
        for key, res in pmap.items():
            if argv[: len(key)] == key:
                return res
        raise AssertionError(f"unexpected gh argv: {argv}")

    return _run, calls


def test_default_runner_invokes_subprocess_with_hardened_args_and_translates_errors(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seen: list[tuple[tuple[str, ...], dict[str, object]]] = []

    def _fake_sub(cmd: Sequence[str], **kwargs: object) -> subprocess.CompletedProcess[str]:
        seen.append((tuple(cmd), dict(kwargs)))
        return subprocess.CompletedProcess(list(cmd), 0, "ok-out", "ok-err")

    monkeypatch.setattr(subprocess, "run", _fake_sub)
    result = reader.default_runner(["pr", "view", "--", "12"], tmp_path, timeout=15.0)
    assert result == reader.GhResult(0, "ok-out", "ok-err")
    assert len(seen) == 1
    cmd, kw = seen[0]
    assert cmd == ("gh", "pr", "view", "--", "12")
    assert kw == {
        "cwd": tmp_path,
        "capture_output": True,
        "text": True,
        "encoding": "utf-8",
        "errors": "replace",
        "timeout": 15.0,
        "check": False,
    }

    def _raise_fnf(_cmd: Sequence[str], **_kw: object) -> subprocess.CompletedProcess[str]:
        raise FileNotFoundError("gh")

    monkeypatch.setattr(subprocess, "run", _raise_fnf)
    with pytest.raises(UsageError, match="gh CLI not found"):
        reader.default_runner(["pr", "view"], tmp_path)

    def _raise_to(_cmd: Sequence[str], **_kw: object) -> subprocess.CompletedProcess[str]:
        raise subprocess.TimeoutExpired(["gh"], 10.0)

    monkeypatch.setattr(subprocess, "run", _raise_to)
    with pytest.raises(UsageError, match="timed out after 10s"):
        reader.default_runner(["pr", "view"], tmp_path, timeout=10.0)

    def _raise_os(_cmd: Sequence[str], **_kw: object) -> subprocess.CompletedProcess[str]:
        raise OSError(f"boom {_GH_TOKEN}")

    monkeypatch.setattr(subprocess, "run", _raise_os)
    with pytest.raises(UsageError) as os_exc:
        reader.default_runner(["pr", "view"], tmp_path)
    assert _GH_TOKEN not in str(os_exc.value)
    assert "[redacted]" in str(os_exc.value)


def test_read_ci_resolves_default_runner_dynamically_and_uses_current_branch(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def _branch(_root: Path) -> str | None:
        return "feat/auto-branch"

    runner, calls = _route({}, {("pr", "view"): reader.GhResult(0, _pr_body([]), "")})
    monkeypatch.setattr(git_ops, "current_branch", _branch)
    monkeypatch.setattr(reader, "default_runner", runner)

    report = reader.read_ci(tmp_path)

    assert report.status == "none"
    assert calls[0][-2:] == ("--", "feat/auto-branch")


def test_dedup_tiebreakers_in_progress_rerun_and_distinct_workflows(tmp_path: Path) -> None:
    rollup = [
        # Reverse timestamp order: newer pass listed BEFORE older fail -> newer pass wins.
        {
            "__typename": "CheckRun",
            "workflowName": "CI",
            "name": "lint",
            "status": "COMPLETED",
            "conclusion": "SUCCESS",
            "startedAt": "2026-01-01T10:10:00Z",
            "completedAt": "2026-01-01T10:12:00Z",
            "detailsUrl": "https://github.com/org/repo/actions/runs/500",
        },
        {
            "__typename": "CheckRun",
            "workflowName": "CI",
            "name": "lint",
            "status": "COMPLETED",
            "conclusion": "FAILURE",
            "startedAt": "2026-01-01T10:00:00Z",
            "completedAt": "2026-01-01T10:05:00Z",
            "detailsUrl": "https://github.com/org/repo/actions/runs/400",
        },
        # Equal timestamps -> later list order wins.
        {
            "__typename": "CheckRun",
            "workflowName": "CI",
            "name": "tie",
            "status": "COMPLETED",
            "conclusion": "FAILURE",
            "startedAt": "2026-01-01T10:00:00Z",
            "completedAt": "2026-01-01T10:05:00Z",
        },
        {
            "__typename": "CheckRun",
            "workflowName": "CI",
            "name": "tie",
            "status": "COMPLETED",
            "conclusion": "SUCCESS",
            "startedAt": "2026-01-01T10:00:00Z",
            "completedAt": "2026-01-01T10:05:00Z",
        },
        # Same check name in a DIFFERENT workflow is NOT collapsed.
        {
            "__typename": "CheckRun",
            "workflowName": "Release",
            "name": "lint",
            "status": "COMPLETED",
            "conclusion": "SKIPPED",
        },
        # StatusContext without __typename (inferred from context key) deduplicated by context.
        {"context": "ext/ci", "state": "FAILURE", "startedAt": "2026-01-01T09:00:00Z"},
        {"context": "ext/ci", "state": "SUCCESS", "startedAt": "2026-01-01T09:05:00Z"},
    ]
    runner, _ = _route({}, {("pr", "view"): reader.GhResult(0, _pr_body(rollup), "")})
    report = reader.read_ci(tmp_path, pr=1, runner=runner)

    assert report.status == "pass"
    assert len(report.checks) == 4
    by_key = {(c.workflow, c.name): c for c in report.checks}
    assert by_key[("CI", "lint")].run_id == 500
    assert by_key[("CI", "lint")].job_id is None
    assert by_key[("CI", "tie")].bucket == "pass"
    assert by_key[("Release", "lint")].bucket == "skipped"
    assert by_key[("", "ext/ci")].bucket == "pass"

    # Newer IN_PROGRESS rerun (empty completedAt) supersedes earlier failed run.
    rerun_rollup = [
        {
            "__typename": "CheckRun",
            "workflowName": "CI",
            "name": "unit",
            "status": "COMPLETED",
            "conclusion": "FAILURE",
            "startedAt": "2026-01-01T10:00:00Z",
            "completedAt": "2026-01-01T10:02:00Z",
        },
        {
            "__typename": "CheckRun",
            "workflowName": "CI",
            "name": "unit",
            "status": "IN_PROGRESS",
            "conclusion": "",
            "startedAt": "2026-01-01T10:05:00Z",
            "completedAt": "",
        },
    ]
    r2, _ = _route({}, {("pr", "view"): reader.GhResult(0, _pr_body(rerun_rollup), "")})
    rep2 = reader.read_ci(tmp_path, pr=1, runner=r2)
    assert rep2.status == "pending"
    assert rep2.checks[0].bucket == "pending"


@pytest.mark.parametrize(
    ("status", "conclusion", "expected"),
    [
        ("QUEUED", "", "pending"),
        ("WAITING", "", "pending"),
        ("REQUESTED", "", "pending"),
        ("PENDING", "", "pending"),
        ("EXPECTED", "", "pending"),
        ("completed", "skipped", "skipped"),
        ("completed", "neutral", "skipped"),
        ("completed", "timed_out", "fail"),
        ("completed", "cancelled", "fail"),
        ("completed", "action_required", "fail"),
        ("completed", "startup_failure", "fail"),
        ("completed", "stale", "fail"),
        ("completed", "", "fail"),
    ],
)
def test_bucket_normalization_exhaustive(
    tmp_path: Path, status: str, conclusion: str, expected: str
) -> None:
    rollup = [{"__typename": "CheckRun", "name": "c", "status": status, "conclusion": conclusion}]
    runner, _ = _route({}, {("pr", "view"): reader.GhResult(0, _pr_body(rollup), "")})
    report = reader.read_ci(tmp_path, pr=1, include_logs=False, runner=runner)
    assert report.checks[0].bucket == expected
    expected_agg = "pass" if expected == "skipped" else expected
    assert report.status == expected_agg


def test_job_log_fallback_error_paths_and_to_dict(tmp_path: Path) -> None:
    # 1. gh api fails with secret in stderr AND with empty stdout.
    rollup = [
        {
            "__typename": "CheckRun",
            "workflowName": "CI",
            "name": "job-err",
            "status": "COMPLETED",
            "conclusion": "FAILURE",
            "detailsUrl": "https://github.com/org/repo/actions/runs/701/job/801",
        },
        {
            "__typename": "CheckRun",
            "workflowName": "CI",
            "name": "job-empty",
            "status": "COMPLETED",
            "conclusion": "FAILURE",
            "detailsUrl": "https://github.com/org/repo/actions/runs/701/job/802",
        },
        # Duplicate (run_id, job_id) with different check name should not re-fetch job 802.
        {
            "__typename": "CheckRun",
            "workflowName": "CI2",
            "name": "job-empty-dup",
            "status": "COMPLETED",
            "conclusion": "FAILURE",
            "detailsUrl": "https://github.com/org/repo/actions/runs/701/job/802",
        },
    ]
    runner, calls = _route(
        {
            ("run", "view", "701", "--log-failed"): reader.GhResult(0, "", ""),
            ("api", "repos/{owner}/{repo}/actions/jobs/801/logs"): reader.GhResult(
                1, "", f"403 forbidden {_GH_TOKEN}"
            ),
            ("api", "repos/{owner}/{repo}/actions/jobs/802/logs"): reader.GhResult(0, "  \n", ""),
        },
        {("pr", "view"): reader.GhResult(0, _pr_body(rollup, title=f"t {_GH_TOKEN}"), "")},
    )
    report = reader.read_ci(tmp_path, pr=5, max_lines=1, runner=runner)

    assert report.status == "fail"
    assert report.pr_title == "t [redacted]"
    assert len(report.failure_logs) == 2
    assert report.failure_logs[0].error == "403 forbidden [redacted]"
    assert report.failure_logs[1].error == "no failure log output returned by gh"
    assert sum(1 for c in calls if "802/logs" in " ".join(c)) == 1
    serialized = report.to_dict()
    assert len(serialized["failure_logs"]) == 2
    assert serialized["failure_logs"][0]["lines"] == []
    assert serialized["failure_logs"][0]["error"] == "403 forbidden [redacted]"


def test_resolve_jobs_degraded_paths_and_cap(tmp_path: Path) -> None:
    def _branch_run(rid: int) -> str:
        return json.dumps(
            [
                {
                    "databaseId": rid,
                    "name": "",
                    "displayTitle": "fallback-title",
                    "workflowName": "CI",
                    "status": "completed",
                    "conclusion": "failure",
                    "headBranch": "",
                    "headSha": "abc",
                    "url": f"https://github.com/org/repo/actions/runs/{rid}",
                    "startedAt": "2026-01-01T10:00:00Z",
                    "updatedAt": "2026-01-01T10:01:00Z",
                }
            ]
        )

    # --json jobs non-zero with empty stderr -> fallback error note.
    r1, _ = _route(
        {
            ("run", "view", "10", "--log-failed"): reader.GhResult(0, "", ""),
            ("run", "view", "10", "--json", "jobs"): reader.GhResult(1, "", ""),
        },
        {
            ("pr", "view"): reader.GhResult(1, "", "no pull requests found"),
            ("run", "list"): reader.GhResult(0, _branch_run(10), ""),
        },
    )
    rep1 = reader.read_ci(tmp_path, branch="feat/b", runner=r1)
    assert rep1.checks[0].name == "fallback-title"
    assert rep1.branch == "feat/b"
    assert rep1.failure_logs[0].error == "gh run view --json jobs exited with code 1"

    # --json jobs invalid JSON -> degraded error note.
    r2, _ = _route(
        {
            ("run", "view", "11", "--log-failed"): reader.GhResult(0, "", ""),
            ("run", "view", "11", "--json", "jobs"): reader.GhResult(0, "{bad", ""),
        },
        {
            ("pr", "view"): reader.GhResult(1, "", "no pull requests found"),
            ("run", "list"): reader.GhResult(0, _branch_run(11), ""),
        },
    )
    rep2 = reader.read_ci(tmp_path, branch="feat/b", runner=r2)
    assert rep2.failure_logs[0].error is not None
    assert "invalid JSON" in rep2.failure_logs[0].error

    # --json jobs non-list / non-dict / bool id / no failing jobs -> degraded note.
    weird_jobs = {
        "jobs": [
            "not-a-dict",
            {"databaseId": True, "name": "bool-id", "status": "completed", "conclusion": "failure"},
            {"databaseId": 5, "name": "ok", "status": "completed", "conclusion": "success"},
        ]
    }
    r3, _ = _route(
        {
            ("run", "view", "12", "--log-failed"): reader.GhResult(0, "", ""),
            ("run", "view", "12", "--json", "jobs"): reader.GhResult(0, json.dumps(weird_jobs), ""),
        },
        {
            ("pr", "view"): reader.GhResult(1, "", "no pull requests found"),
            ("run", "list"): reader.GhResult(0, _branch_run(12), ""),
        },
    )
    rep3 = reader.read_ci(tmp_path, branch="feat/b", runner=r3)
    assert rep3.failure_logs[0].error == "no failing job IDs found for run"

    # 7 failing jobs from --json jobs -> capped at MAX_FAILURE_LOGS=5; empty name uses check name.
    many_jobs = {
        "jobs": [
            {
                "databaseId": 200 + i,
                "name": "" if i == 1 else f"j{i}",
                "status": "completed",
                "conclusion": "failure",
            }
            for i in range(1, 8)
        ]
    }
    r4, c4 = _route(
        {
            ("run", "view", "13", "--log-failed"): reader.GhResult(0, "", ""),
            ("run", "view", "13", "--json", "jobs"): reader.GhResult(0, json.dumps(many_jobs), ""),
            **{
                ("api", f"repos/{{owner}}/{{repo}}/actions/jobs/{200 + i}/logs"): reader.GhResult(
                    0, f"ERROR job {i}\n", ""
                )
                for i in range(1, 8)
            },
        },
        {
            ("pr", "view"): reader.GhResult(1, "", "no pull requests found"),
            ("run", "list"): reader.GhResult(0, _branch_run(13), ""),
        },
    )
    rep4 = reader.read_ci(tmp_path, branch="feat/b", runner=r4)
    assert len(rep4.failure_logs) == 5
    assert rep4.failure_logs[0].check_name == "fallback-title"
    assert not any("206/logs" in " ".join(c) for c in c4)


def test_seen_runs_dedup_and_branch_list_errors_and_malformed_items(tmp_path: Path) -> None:
    # Two failing checks sharing run_id=900: primary --log-failed runs only ONCE.
    rollup = [
        {
            "__typename": "CheckRun",
            "workflowName": "CI",
            "name": "a",
            "status": "COMPLETED",
            "conclusion": "FAILURE",
            "detailsUrl": "https://github.com/org/repo/actions/runs/900/job/1",
        },
        {
            "__typename": "CheckRun",
            "workflowName": "CI",
            "name": "b",
            "status": "COMPLETED",
            "conclusion": "FAILURE",
            "detailsUrl": "https://github.com/org/repo/actions/runs/900/job/2",
        },
    ]
    r1, c1 = _route(
        {("run", "view", "900", "--log-failed"): reader.GhResult(0, "ERROR: fail\n", "")},
        {("pr", "view"): reader.GhResult(0, _pr_body(rollup, number=True), "")},
    )
    rep1 = reader.read_ci(tmp_path, pr=1, runner=r1)
    assert rep1.pr_number is None
    assert len(rep1.failure_logs) == 1
    assert sum(1 for c in c1 if c[:2] == ("run", "view")) == 1

    # Non-zero gh run list raises UsageError with redacted stderr.
    r2, _ = _route(
        {},
        {
            ("pr", "view"): reader.GhResult(1, "", "no pull requests found"),
            ("run", "list"): reader.GhResult(1, "", f"api failed {_GH_TOKEN}"),
        },
    )
    with pytest.raises(UsageError) as exc:
        reader.read_ci(tmp_path, branch="feat/x", runner=r2)
    assert _GH_TOKEN not in str(exc.value)
    assert "[redacted]" in str(exc.value)

    # Non-dict item inside statusCheckRollup raises UsageError.
    r3, _ = _route({}, {("pr", "view"): reader.GhResult(0, _pr_body(["bad-item"]), "")})
    with pytest.raises(UsageError, match="unexpected JSON shape"):
        reader.read_ci(tmp_path, pr=1, runner=r3)

    # Control char \x00 and \x1f rejected in branch name; valid branch with mid-dash accepted.
    r_ok, _ = _route({}, {("pr", "view"): reader.GhResult(0, _pr_body([]), "")})
    for bad in ("a\x00b", "a\x1fb"):
        with pytest.raises(UsageError):
            reader.read_ci(tmp_path, branch=bad, runner=r_ok)
    ok_rep = reader.read_ci(tmp_path, branch="feat/t12-ci_v1.0", runner=r_ok)
    assert ok_rep.status == "none"


def test_ci_check_to_dict_and_degraded_log_truncated_flag(tmp_path: Path) -> None:
    rollup = [
        {
            "__typename": "CheckRun",
            "workflowName": "CI",
            "name": "unit",
            "status": "COMPLETED",
            "conclusion": "FAILURE",
            "detailsUrl": "https://github.com/org/repo/actions/runs/601/job/602",
        }
    ]
    runner, _ = _route(
        {("run", "view", "601", "--log-failed"): reader.GhResult(1, "", "logs expired")},
        {("pr", "view"): reader.GhResult(0, _pr_body(rollup), "")},
    )
    report = reader.read_ci(tmp_path, pr=5, runner=runner)

    expected_check = {
        "name": "unit",
        "workflow": "CI",
        "bucket": "fail",
        "status": "COMPLETED",
        "conclusion": "FAILURE",
        "url": "https://github.com/org/repo/actions/runs/601/job/602",
        "run_id": 601,
        "job_id": 602,
    }
    assert report.checks[0].to_dict() == expected_check
    assert report.to_dict()["checks"] == [expected_check]
    assert report.failure_logs[0].truncated is False
    assert report.failure_logs[0].total_lines == 0
    assert report.failure_logs[0].error == "logs expired"


def test_rollup_checkrun_disambiguation_with_context_or_missing_name(tmp_path: Path) -> None:
    rollup = [
        {
            "__typename": "CheckRun",
            "workflowName": "CI",
            "name": "tests",
            "context": "ignored-context",
            "status": "COMPLETED",
            "conclusion": "SUCCESS",
        },
        {
            "__typename": "CheckRun",
            "workflowName": "CI",
            "status": "COMPLETED",
            "conclusion": "SUCCESS",
        },
    ]
    runner, _ = _route({}, {("pr", "view"): reader.GhResult(0, _pr_body(rollup), "")})
    report = reader.read_ci(tmp_path, pr=5, runner=runner)

    assert report.status == "pass"
    assert [(c.workflow, c.name, c.bucket) for c in report.checks] == [
        ("CI", "tests", "pass"),
        ("CI", "", "pass"),
    ]


def test_branch_run_dedup_missing_updated_at_and_equal_timestamp_tiebreak(tmp_path: Path) -> None:
    # Newer run has empty updatedAt and newer startedAt -> must supersede older completed run.
    runs_missing_updated = [
        {
            "databaseId": 50,
            "name": "CI",
            "workflowName": "CI",
            "status": "completed",
            "conclusion": "failure",
            "headBranch": "feat/u",
            "headSha": "sha1",
            "url": "https://github.com/org/repo/actions/runs/50",
            "startedAt": "2026-01-01T10:00:00Z",
            "updatedAt": "2026-01-01T10:01:00Z",
        },
        {
            "databaseId": 51,
            "name": "CI",
            "workflowName": "CI",
            "status": "in_progress",
            "conclusion": "",
            "headBranch": "feat/u",
            "headSha": "sha1",
            "url": "https://github.com/org/repo/actions/runs/51",
            "startedAt": "2026-01-01T10:05:00Z",
            "updatedAt": "",
        },
    ]
    r1, _ = _route(
        {},
        {
            ("pr", "view"): reader.GhResult(1, "", "no pull requests found"),
            ("run", "list"): reader.GhResult(0, json.dumps(runs_missing_updated), ""),
        },
    )
    rep1 = reader.read_ci(tmp_path, branch="feat/u", runner=r1)
    assert rep1.status == "pending"
    assert rep1.checks[0].run_id == 51

    # Equal timestamps in newest-first gh run list -> index 0 wins.
    runs_tied = [
        {
            "databaseId": 60,
            "name": "CI",
            "workflowName": "CI",
            "status": "completed",
            "conclusion": "success",
            "headBranch": "feat/t",
            "headSha": "sha2",
            "url": "https://github.com/org/repo/actions/runs/60",
            "startedAt": "2026-01-01T10:00:00Z",
            "updatedAt": "2026-01-01T10:01:00Z",
        },
        {
            "databaseId": 59,
            "name": "CI",
            "workflowName": "CI",
            "status": "completed",
            "conclusion": "failure",
            "headBranch": "feat/t",
            "headSha": "sha2",
            "url": "https://github.com/org/repo/actions/runs/59",
            "startedAt": "2026-01-01T10:00:00Z",
            "updatedAt": "2026-01-01T10:01:00Z",
        },
    ]
    r2, _ = _route(
        {},
        {
            ("pr", "view"): reader.GhResult(1, "", "no pull requests found"),
            ("run", "list"): reader.GhResult(0, json.dumps(runs_tied), ""),
        },
    )
    rep2 = reader.read_ci(tmp_path, branch="feat/t", runner=r2)
    assert rep2.status == "pass"
    assert rep2.checks[0].run_id == 60


def test_failure_log_budget_subtracts_prior_logs_across_checks(tmp_path: Path) -> None:
    rollup = [
        {
            "__typename": "CheckRun",
            "workflowName": "CI",
            "name": "first",
            "status": "COMPLETED",
            "conclusion": "FAILURE",
            "detailsUrl": "https://github.com/org/repo/actions/runs/301",
        },
        {
            "__typename": "CheckRun",
            "workflowName": "CI",
            "name": "second",
            "status": "COMPLETED",
            "conclusion": "FAILURE",
            "detailsUrl": "https://github.com/org/repo/actions/runs/302",
        },
    ]
    jobs_302 = {
        "jobs": [
            {"databaseId": 400 + i, "name": f"j{i}", "status": "completed", "conclusion": "failure"}
            for i in range(1, 7)
        ]
    }
    runner, calls = _route(
        {
            ("run", "view", "301", "--log-failed"): reader.GhResult(0, "ERROR: first\n", ""),
            ("run", "view", "302", "--log-failed"): reader.GhResult(0, "", ""),
            ("run", "view", "302", "--json", "jobs"): reader.GhResult(0, json.dumps(jobs_302), ""),
            **{
                ("api", f"repos/{{owner}}/{{repo}}/actions/jobs/{400 + i}/logs"): reader.GhResult(
                    0, f"ERROR: job {i}\n", ""
                )
                for i in range(1, 7)
            },
        },
        {("pr", "view"): reader.GhResult(0, _pr_body(rollup), "")},
    )
    report = reader.read_ci(tmp_path, pr=5, runner=runner)

    assert len(report.failure_logs) == 5
    assert [fl.job_id for fl in report.failure_logs] == [None, 401, 402, 403, 404]
    assert not any("405/logs" in " ".join(c) for c in calls)
    assert not any("406/logs" in " ".join(c) for c in calls)


def test_go_zero_time_completed_at_and_updated_at_do_not_beat_live_reruns(tmp_path: Path) -> None:
    # gh 2.45.0 emits "0001-01-01T00:00:00Z" for unset completedAt on IN_PROGRESS CheckRuns.
    rollup = [
        {
            "__typename": "CheckRun",
            "workflowName": "CI",
            "name": "tests",
            "status": "COMPLETED",
            "conclusion": "FAILURE",
            "startedAt": "2026-01-01T10:00:00Z",
            "completedAt": "2026-01-01T10:03:00Z",
        },
        {
            "__typename": "CheckRun",
            "workflowName": "CI",
            "name": "tests",
            "status": "IN_PROGRESS",
            "conclusion": "",
            "startedAt": "2026-01-01T10:05:00Z",
            "completedAt": "0001-01-01T00:00:00Z",
        },
    ]
    pr_runner, _ = _route({}, {("pr", "view"): reader.GhResult(0, _pr_body(rollup), "")})
    pr_report = reader.read_ci(tmp_path, pr=5, runner=pr_runner)
    assert pr_report.status == "pending"
    assert pr_report.checks[0].bucket == "pending"

    # Branch runs with Go zero-time updatedAt fall back to startedAt.
    branch_runs = [
        {
            "databaseId": 81,
            "name": "CI",
            "workflowName": "CI",
            "status": "completed",
            "conclusion": "failure",
            "headBranch": "feat/z",
            "headSha": "sha-z",
            "url": "https://github.com/org/repo/actions/runs/81",
            "startedAt": "2026-01-01T10:00:00Z",
            "updatedAt": "2026-01-01T10:02:00Z",
        },
        {
            "databaseId": 82,
            "name": "CI",
            "workflowName": "CI",
            "status": "in_progress",
            "conclusion": "",
            "headBranch": "feat/z",
            "headSha": "sha-z",
            "url": "https://github.com/org/repo/actions/runs/82",
            "startedAt": "2026-01-01T10:05:00Z",
            "updatedAt": "0001-01-01T00:00:00Z",
        },
    ]
    b_runner, _ = _route(
        {},
        {
            ("pr", "view"): reader.GhResult(1, "", "no pull requests found"),
            ("run", "list"): reader.GhResult(0, json.dumps(branch_runs), ""),
        },
    )
    b_report = reader.read_ci(tmp_path, branch="feat/z", runner=b_runner)
    assert b_report.status == "pending"
    assert b_report.checks[0].run_id == 82


def test_newest_runs_prefers_queued_commit_with_zero_started_at_and_fresh_updated_at(
    tmp_path: Path,
) -> None:
    runs = [
        {
            "databaseId": 90,
            "name": "CI",
            "workflowName": "CI",
            "status": "completed",
            "conclusion": "failure",
            "headBranch": "feat/q",
            "headSha": "old-sha",
            "url": "https://github.com/org/repo/actions/runs/90",
            "startedAt": "2026-01-01T10:00:00Z",
            "updatedAt": "2026-01-01T10:02:00Z",
        },
        {
            "databaseId": 91,
            "name": "CI",
            "workflowName": "CI",
            "status": "queued",
            "conclusion": "",
            "headBranch": "feat/q",
            "headSha": "new-queued-sha",
            "url": "https://github.com/org/repo/actions/runs/91",
            "startedAt": "0001-01-01T00:00:00Z",
            "updatedAt": "2026-01-01T10:08:00Z",
        },
    ]
    runner, _ = _route(
        {},
        {
            ("pr", "view"): reader.GhResult(1, "", "no pull requests found"),
            ("run", "list"): reader.GhResult(0, json.dumps(runs), ""),
        },
    )
    report = reader.read_ci(tmp_path, branch="feat/q", runner=runner)

    assert report.status == "pending"
    assert report.head_sha == "new-queued-sha"
    assert report.checks[0].run_id == 91


def test_expired_run_does_not_repeat_log_fetch_or_starve_subsequent_failing_run(
    tmp_path: Path,
) -> None:
    rollup = [
        *[
            {
                "__typename": "CheckRun",
                "workflowName": "CI",
                "name": f"expired-job-{i}",
                "status": "COMPLETED",
                "conclusion": "FAILURE",
                "detailsUrl": f"https://github.com/org/repo/actions/runs/701/job/{i}",
            }
            for i in range(1, 6)
        ],
        {
            "__typename": "CheckRun",
            "workflowName": "CI",
            "name": "fresh-fail",
            "status": "COMPLETED",
            "conclusion": "FAILURE",
            "detailsUrl": "https://github.com/org/repo/actions/runs/702/job/99",
        },
    ]
    runner, calls = _route(
        {
            ("run", "view", "701", "--log-failed"): reader.GhResult(1, "", "run 701 logs expired"),
            ("run", "view", "702", "--log-failed"): reader.GhResult(0, "ERROR: real failure\n", ""),
        },
        {("pr", "view"): reader.GhResult(0, _pr_body(rollup), "")},
    )
    report = reader.read_ci(tmp_path, pr=5, runner=runner)

    assert report.status == "fail"
    assert [fl.run_id for fl in report.failure_logs] == [701, 702]
    assert sum(1 for c in calls if c == ("run", "view", "701", "--log-failed")) == 1
    assert report.failure_logs[0].error == "run 701 logs expired"
    assert report.failure_logs[1].lines == ("ERROR: real failure",)


def test_pr_missing_head_ref_name_does_not_leak_pr_number_into_branch(tmp_path: Path) -> None:
    pr_without_branch = json.dumps(
        {
            "number": 42,
            "title": "no headRefName",
            "url": "https://github.com/org/repo/pull/42",
            "headRefOid": "abc",
            "state": "OPEN",
            "statusCheckRollup": [],
        }
    )
    r_pr, _ = _route({}, {("pr", "view"): reader.GhResult(0, pr_without_branch, "")})
    rep_pr = reader.read_ci(tmp_path, pr=42, runner=r_pr)
    assert rep_pr.branch == ""

    # Branch lookup still falls back to queried branch when PR omits headRefName.
    r_br, _ = _route({}, {("pr", "view"): reader.GhResult(0, pr_without_branch, "")})
    rep_br = reader.read_ci(tmp_path, branch="feat/fallback-branch", runner=r_br)
    assert rep_br.branch == "feat/fallback-branch"
