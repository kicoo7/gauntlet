import json
import subprocess
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path

import pytest

from gauntlet.ci import reader
from gauntlet.core import git_ops
from gauntlet.core.errors import UsageError

# Assemble fake credentials from parts so no literal line looks like a real secret.
_GH_TOKEN = "ghp_" + "a1B2c3D4e5F6g7H8i9J0k1L2m3N4o5P6q7R8"


def _make_runner(
    handler: Callable[[tuple[str, ...]], reader.GhResult],
) -> tuple[reader.Runner, list[tuple[tuple[str, ...], Path, float]]]:
    calls: list[tuple[tuple[str, ...], Path, float]] = []

    def _run(args: Sequence[str], cwd: Path, timeout: float) -> reader.GhResult:
        argv = tuple(args)
        calls.append((argv, cwd, timeout))
        return handler(argv)

    return _run, calls


def _const_runner(
    result: reader.GhResult,
) -> tuple[reader.Runner, list[tuple[tuple[str, ...], Path, float]]]:
    def _handle(_argv: tuple[str, ...]) -> reader.GhResult:
        return result

    return _make_runner(_handle)


def _route_runner(
    routes: Mapping[tuple[str, ...], reader.GhResult],
    prefix_routes: Mapping[tuple[str, ...], reader.GhResult] | None = None,
) -> tuple[reader.Runner, list[tuple[tuple[str, ...], Path, float]]]:
    prefix_map = dict(prefix_routes or {})

    def _handle(argv: tuple[str, ...]) -> reader.GhResult:
        if argv in routes:
            return routes[argv]
        for prefix, result in prefix_map.items():
            if argv[: len(prefix)] == prefix:
                return result
        raise AssertionError(f"unexpected gh argv: {argv}")

    return _make_runner(_handle)


def _pr_json(
    number: int,
    rollup: object,
    *,
    title: str = "feat: add ci reader",
    branch: str = "feat/ci",
    sha: str = "abc1234",
) -> str:
    return json.dumps(
        {
            "number": number,
            "title": title,
            "url": f"https://github.com/org/repo/pull/{number}",
            "headRefName": branch,
            "headRefOid": sha,
            "state": "OPEN",
            "statusCheckRollup": rollup,
        }
    )


def _check_run(
    name: str,
    status: str,
    conclusion: str,
    *,
    workflow: str = "CI",
    started: str = "2026-01-01T10:10:00Z",
    completed: str = "2026-01-01T10:11:00Z",
    run_id: int | None = None,
    job_id: int | None = None,
) -> dict[str, object]:
    entry: dict[str, object] = {
        "__typename": "CheckRun",
        "workflowName": workflow,
        "name": name,
        "status": status,
        "conclusion": conclusion,
        "startedAt": started,
        "completedAt": completed,
    }
    if run_id is not None:
        suffix = f"/job/{job_id}" if job_id is not None else ""
        entry["detailsUrl"] = f"https://github.com/org/repo/actions/runs/{run_id}{suffix}"
    return entry


def _workflow_run(
    run_id: int,
    branch: str,
    sha: str,
    conclusion: str,
    *,
    started: str,
    updated: str,
) -> dict[str, object]:
    return {
        "databaseId": run_id,
        "name": "CI",
        "workflowName": "CI",
        "status": "completed",
        "conclusion": conclusion,
        "headBranch": branch,
        "headSha": sha,
        "url": f"https://github.com/org/repo/actions/runs/{run_id}",
        "startedAt": started,
        "updatedAt": updated,
        "displayTitle": f"run {run_id}",
    }


def _raise_exc(exc: BaseException) -> reader.Runner:
    def _run(_args: Sequence[str], _cwd: Path, _timeout: float) -> reader.GhResult:
        raise exc

    return _run


def _no_branch(_root: Path) -> str | None:
    return None


def _assert_invalid_inputs(tmp_path: Path, noop_runner: reader.Runner) -> None:
    with pytest.raises(UsageError):
        reader.read_ci(tmp_path, pr=1, branch="main", runner=noop_runner)
    for bad_pr in (True, False, 0, -3):
        with pytest.raises(UsageError):
            reader.read_ci(tmp_path, pr=bad_pr, runner=noop_runner)
    for bad_max in (True, False, 0, -1):
        with pytest.raises(UsageError):
            reader.read_ci(tmp_path, pr=1, max_lines=bad_max, runner=noop_runner)
    for bad_branch in (
        "",
        "   ",
        "-flag",
        "--json",
        "https://github.com/org/repo/pull/1",
        "feat/has space",
        "feat\nnewline",
        "feat\x7fdel",
    ):
        with pytest.raises(UsageError):
            reader.read_ci(tmp_path, branch=bad_branch, runner=noop_runner)


def _assert_bad_pr_payloads(tmp_path: Path) -> None:
    for bad_stdout in ("{not-json", "[]", json.dumps({"statusCheckRollup": "oops"})):
        bad_runner, _ = _const_runner(reader.GhResult(0, bad_stdout, ""))
        with pytest.raises(UsageError) as bad_exc:
            reader.read_ci(tmp_path, pr=1, runner=bad_runner)
        assert bad_exc.value.next_step


def test_s12_pr_check_lookup_deduplicates_reruns_handles_null_and_normalizes_fail_closed(
    tmp_path: Path,
) -> None:
    rollup = [
        _check_run(
            "tests",
            "COMPLETED",
            "FAILURE",
            started="2026-01-01T10:00:00Z",
            completed="2026-01-01T10:05:00Z",
            run_id=111,
            job_id=222,
        ),
        _check_run(
            "tests",
            "COMPLETED",
            "SUCCESS",
            started="2026-01-01T10:10:00Z",
            completed="2026-01-01T10:15:00Z",
            run_id=333,
            job_id=444,
        ),
        {
            "__typename": "StatusContext",
            "context": "codecov/patch",
            "state": "SUCCESS",
            "targetUrl": "https://ci.invalid/cov",
            "startedAt": "2026-01-01T10:12:00Z",
        },
        _check_run("docs", "COMPLETED", "SKIPPED", run_id=333, job_id=445),
        _check_run("optional", "COMPLETED", "NEUTRAL", run_id=333, job_id=446),
    ]
    runner, calls = _const_runner(reader.GhResult(0, _pr_json(42, rollup), ""))

    report = reader.read_ci(tmp_path, pr=42, runner=runner)

    assert len(calls) == 1
    assert calls[0][0][:3] == ("pr", "view", "--json")
    assert calls[0][0][-2:] == ("--", "42")
    assert calls[0][2] == reader.TIMEOUT_SEC
    assert report.source == "pr"
    assert report.status == "pass"
    assert report.pr_number == 42
    assert report.pr_title == "feat: add ci reader"
    assert report.pr_url == "https://github.com/org/repo/pull/42"
    assert report.pr_state == "OPEN"
    assert report.branch == "feat/ci"
    assert report.head_sha == "abc1234"
    assert len(report.checks) == 4
    by_name = {check.name: check for check in report.checks}
    assert by_name["tests"].bucket == "pass"
    assert by_name["tests"].run_id == 333
    assert by_name["tests"].job_id == 444
    assert by_name["codecov/patch"].bucket == "pass"
    assert by_name["codecov/patch"].run_id is None
    assert by_name["docs"].bucket == "skipped"
    assert by_name["optional"].bucket == "skipped"
    assert report.counts == {"pass": 2, "fail": 0, "pending": 0, "skipped": 2, "total": 4}
    assert report.failure_logs == ()
    payload = report.to_dict()
    assert payload["status"] == "pass"
    assert payload["source"] == "pr"
    assert payload["counts"] == report.counts
    checks_payload = payload["checks"]
    assert isinstance(checks_payload, list)
    assert len(checks_payload) == 4

    # Null statusCheckRollup yields a clean "none" report with zero checks.
    null_runner, _ = _const_runner(reader.GhResult(0, _pr_json(43, None), ""))
    null_report = reader.read_ci(tmp_path, pr=43, runner=null_runner)
    assert null_report.source == "pr"
    assert null_report.status == "none"
    assert null_report.checks == ()
    assert null_report.counts == {"pass": 0, "fail": 0, "pending": 0, "skipped": 0, "total": 0}

    # Unknown conclusion or unknown status fails closed as bucket "fail".
    unknown_rollup = [
        _check_run("mystery-conclusion", "COMPLETED", "FUTURE_CONCLUSION"),
        _check_run("mystery-status", "FUTURE_STATUS", "SUCCESS"),
    ]
    unk_runner, _ = _const_runner(reader.GhResult(0, _pr_json(44, unknown_rollup), ""))
    unk_report = reader.read_ci(tmp_path, pr=44, include_logs=False, runner=unk_runner)
    assert unk_report.status == "fail"
    assert [c.bucket for c in unk_report.checks] == ["fail", "fail"]

    # Pending states normalize case-insensitively to "pending".
    pending_rollup = [
        _check_run("build", "in_progress", ""),
        {"__typename": "StatusContext", "context": "deploy/preview", "state": "EXPECTED"},
    ]
    pend_runner, _ = _const_runner(reader.GhResult(0, _pr_json(45, pending_rollup), ""))
    pend_report = reader.read_ci(tmp_path, pr=45, runner=pend_runner)
    assert pend_report.status == "pending"
    assert [c.bucket for c in pend_report.checks] == ["pending", "pending"]


def test_s13_failing_checks_fetch_logs_and_fall_back_to_job_logs_api(tmp_path: Path) -> None:
    pr_body = _pr_json(
        77,
        [_check_run("unit", "COMPLETED", "FAILURE", run_id=50761780942, job_id=158192529227)],
        title="fix: broken test",
        branch="fix/broken",
        sha="deadbeef",
    )
    raw_job_log = (
        "\ufeff"
        + f"\x1b[31m2026-01-01T00:00:01Z token={_GH_TOKEN}\x1b[0m\n"
        + "".join(f"2026-01-01T00:00:02Z info line {i}\n" for i in range(40))
        + "2026-01-01T00:00:03Z E   AssertionError: expected 1 == 2\n"
        + "2026-01-01T00:00:04Z FAILED tests/test_demo.py::test_fail\n"
    )
    runner, calls = _route_runner(
        routes={
            ("run", "view", "50761780942", "--log-failed"): reader.GhResult(0, "   \n", ""),
            ("api", "repos/{owner}/{repo}/actions/jobs/158192529227/logs"): reader.GhResult(
                0, raw_job_log, ""
            ),
        },
        prefix_routes={("pr", "view"): reader.GhResult(0, pr_body, "")},
    )

    report = reader.read_ci(tmp_path, pr=77, include_logs=True, max_lines=20, runner=runner)

    assert report.status == "fail"
    assert len(report.failure_logs) == 1
    flog = report.failure_logs[0]
    assert flog.run_id == 50761780942
    assert flog.job_id == 158192529227
    assert flog.check_name == "unit"
    assert flog.error is None
    assert flog.truncated is True
    assert len(flog.lines) == 20
    joined = "\n".join(flog.lines)
    assert "\ufeff" not in joined
    assert "\x1b" not in joined
    assert _GH_TOKEN not in joined
    assert "AssertionError: expected 1 == 2" in joined
    assert "FAILED tests/test_demo.py::test_fail" in joined
    assert not any("--json" in argv and "jobs" in argv for argv, _, _ in calls)

    # Branch-run fallback has no job_id in detailsUrl, so it resolves failing jobs via --json jobs.
    branch_runs = [
        _workflow_run(
            98765,
            "feat/demo",
            "face1234",
            "failure",
            started="2026-01-01T11:00:00Z",
            updated="2026-01-01T11:05:00Z",
        )
    ]
    jobs_payload = {
        "jobs": [
            {"databaseId": 1001, "name": "lint", "status": "completed", "conclusion": "success"},
            {"databaseId": 1002, "name": "pytest", "status": "completed", "conclusion": "failure"},
        ]
    }
    b_runner, b_calls = _route_runner(
        routes={
            ("run", "view", "98765", "--log-failed"): reader.GhResult(0, "", ""),
            ("run", "view", "98765", "--json", "jobs"): reader.GhResult(
                0, json.dumps(jobs_payload), ""
            ),
            ("api", "repos/{owner}/{repo}/actions/jobs/1002/logs"): reader.GhResult(
                0, "FAILED tests/unit/test_x.py::test_y\n", ""
            ),
        },
        prefix_routes={
            ("pr", "view"): reader.GhResult(1, "", 'no pull requests found for branch "feat/demo"'),
            ("run", "list"): reader.GhResult(0, json.dumps(branch_runs), ""),
        },
    )

    b_report = reader.read_ci(tmp_path, branch="feat/demo", include_logs=True, runner=b_runner)

    assert b_report.source == "branch"
    assert b_report.status == "fail"
    assert len(b_report.failure_logs) == 1
    assert b_report.failure_logs[0].run_id == 98765
    assert b_report.failure_logs[0].job_id == 1002
    assert b_report.failure_logs[0].check_name == "pytest"
    assert b_report.failure_logs[0].lines == ("FAILED tests/unit/test_x.py::test_y",)
    assert b_report.failure_logs[0].error is None
    assert not any("1001" in " ".join(argv) for argv, _, _ in b_calls)


def test_s14_branch_fallback_filters_to_newest_sha_and_empty_runs_yield_none(
    tmp_path: Path,
) -> None:
    runs = [
        _workflow_run(
            10,
            "feat/no-pr",
            "oldsha111",
            "failure",
            started="2026-01-01T09:00:00Z",
            updated="2026-01-01T09:05:00Z",
        ),
        _workflow_run(
            11,
            "feat/no-pr",
            "newsha222",
            "failure",
            started="2026-01-01T10:00:00Z",
            updated="2026-01-01T10:02:00Z",
        ),
        _workflow_run(
            12,
            "feat/no-pr",
            "newsha222",
            "success",
            started="2026-01-01T10:05:00Z",
            updated="2026-01-01T10:08:00Z",
        ),
    ]
    runner, calls = _route_runner(
        routes={},
        prefix_routes={
            ("pr", "view"): reader.GhResult(
                1, "", 'no pull requests found for branch "feat/no-pr"'
            ),
            ("run", "list", "--branch=feat/no-pr"): reader.GhResult(0, json.dumps(runs), ""),
        },
    )

    report = reader.read_ci(tmp_path, branch="feat/no-pr", runner=runner)

    assert len(calls) == 2
    assert "--branch=feat/no-pr" in calls[1][0]
    assert report.source == "branch"
    assert report.status == "pass"
    assert report.branch == "feat/no-pr"
    assert report.head_sha == "newsha222"
    assert report.pr_number is None
    assert len(report.checks) == 1
    assert report.checks[0].bucket == "pass"
    assert report.checks[0].run_id == 12

    empty_runner, _ = _route_runner(
        routes={},
        prefix_routes={
            ("pr", "view"): reader.GhResult(
                1, "", 'no pull requests found for branch "feat/empty"'
            ),
            ("run", "list", "--branch=feat/empty"): reader.GhResult(0, "[]", ""),
        },
    )
    empty_report = reader.read_ci(tmp_path, branch="feat/empty", runner=empty_runner)
    assert empty_report.source == "branch"
    assert empty_report.status == "none"
    assert empty_report.branch == "feat/empty"
    assert empty_report.head_sha == ""
    assert empty_report.checks == ()
    assert empty_report.failure_logs == ()


def test_s15_errors_malformed_json_smuggling_and_detached_head_fail_closed_redacted(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    with pytest.raises(UsageError, match="gh") as fnf_exc:
        reader.read_ci(tmp_path, pr=1, runner=_raise_exc(FileNotFoundError("gh")))
    assert fnf_exc.value.next_step

    with pytest.raises(UsageError, match="timed out") as to_exc:
        reader.read_ci(tmp_path, pr=1, runner=_raise_exc(subprocess.TimeoutExpired(["gh"], 30.0)))
    assert to_exc.value.next_step

    with pytest.raises(UsageError) as os_exc:
        reader.read_ci(tmp_path, pr=1, runner=_raise_exc(OSError(f"cannot exec {_GH_TOKEN}")))
    assert _GH_TOKEN not in str(os_exc.value)
    assert "[redacted]" in str(os_exc.value)
    assert os_exc.value.next_step

    auth_runner, _ = _const_runner(reader.GhResult(1, "", f"HTTP 401: bad credentials {_GH_TOKEN}"))
    with pytest.raises(UsageError) as auth_exc:
        reader.read_ci(tmp_path, branch="main", runner=auth_runner)
    assert _GH_TOKEN not in str(auth_exc.value)
    assert "[redacted]" in str(auth_exc.value)
    assert auth_exc.value.next_step

    # Missing explicit --pr MUST raise UsageError and never fall back to branch runs.
    missing_pr_runner, missing_calls = _const_runner(
        reader.GhResult(1, "", "no pull requests found for 999")
    )
    with pytest.raises(UsageError) as missing_exc:
        reader.read_ci(tmp_path, pr=999, runner=missing_pr_runner)
    assert len(missing_calls) == 1
    assert missing_exc.value.next_step

    _assert_bad_pr_payloads(tmp_path)

    noop_runner, noop_calls = _const_runner(reader.GhResult(0, "{}", ""))
    _assert_invalid_inputs(tmp_path, noop_runner)
    assert noop_calls == []

    monkeypatch.setattr(git_ops, "current_branch", _no_branch)
    with pytest.raises(UsageError, match="detached") as det_exc:
        reader.read_ci(tmp_path, runner=noop_runner)
    assert det_exc.value.next_step
    assert noop_calls == []


def test_s16_disable_logs_cap_at_max_failure_logs_skip_status_context_and_degrade_gracefully(
    tmp_path: Path,
) -> None:
    rollup: list[dict[str, object]] = [
        {
            "__typename": "StatusContext",
            "context": "external/check",
            "state": "FAILURE",
            "targetUrl": "https://ci.invalid/ext",
        },
        *[
            _check_run(
                f"job-{i}",
                "COMPLETED",
                "FAILURE",
                started=f"2026-01-01T10:0{i}:00Z",
                completed=f"2026-01-01T10:0{i}:30Z",
                run_id=100 + i,
                job_id=200 + i,
            )
            for i in range(1, 8)
        ],
    ]
    pr_body = _pr_json(88, rollup, title="feat: many failures", branch="feat/fail", sha="cafebabe")
    routes = {
        ("run", "view", "101", "--log-failed"): reader.GhResult(
            1, "", f"expired log token={_GH_TOKEN}"
        ),
        **{
            ("run", "view", str(100 + i), "--log-failed"): reader.GhResult(
                0, f"ERROR: failure in run {100 + i}\n", ""
            )
            for i in range(2, 8)
        },
    }
    prefix_routes = {("pr", "view"): reader.GhResult(0, pr_body, "")}

    no_log_runner, no_log_calls = _route_runner(routes=routes, prefix_routes=prefix_routes)
    no_log_report = reader.read_ci(tmp_path, pr=88, include_logs=False, runner=no_log_runner)
    assert no_log_report.status == "fail"
    assert no_log_report.failure_logs == ()
    assert len(no_log_calls) == 1

    log_runner, log_calls = _route_runner(routes=routes, prefix_routes=prefix_routes)
    log_report = reader.read_ci(tmp_path, pr=88, include_logs=True, runner=log_runner)
    assert reader.MAX_FAILURE_LOGS == 5
    assert log_report.status == "fail"
    assert len(log_report.failure_logs) == 5
    assert [fl.run_id for fl in log_report.failure_logs] == [101, 102, 103, 104, 105]
    assert all(fl.check_name != "external/check" for fl in log_report.failure_logs)

    degraded = log_report.failure_logs[0]
    assert degraded.lines == ()
    assert degraded.error is not None
    assert _GH_TOKEN not in degraded.error
    assert "[redacted]" in degraded.error

    assert log_report.failure_logs[1].lines == ("ERROR: failure in run 102",)
    assert log_report.failure_logs[1].error is None

    fetched_runs = [argv[2] for argv, _, _ in log_calls if argv[:2] == ("run", "view")]
    assert fetched_runs == ["101", "102", "103", "104", "105"]
