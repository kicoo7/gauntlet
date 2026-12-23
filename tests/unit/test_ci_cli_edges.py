"""Edge, boundary, and LiveCard integration tests for `gauntlet-next ci`."""

import json
import sys
from collections.abc import Sequence
from pathlib import Path

import pytest

from gauntlet import cli
from gauntlet.ci import logs as ci_logs
from gauntlet.ci import output as ci_output
from gauntlet.ci import reader as ci_reader
from gauntlet.core import live_card
from tests.conftest import Repo, RunCli


def _pr_json(
    number: int,
    rollup: list[dict[str, object]],
    *,
    branch: str = "feat/demo",
    sha: str = "abcdef1234567890",
) -> str:
    return json.dumps(
        {
            "number": number,
            "title": "Demo",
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
    run_id: int = 501,
    job_id: int = 601,
) -> dict[str, object]:
    return {
        "__typename": "CheckRun",
        "name": name,
        "workflowName": workflow,
        "status": status,
        "conclusion": conclusion,
        "startedAt": "2026-01-01T00:00:00Z",
        "completedAt": "2026-01-01T00:01:00Z" if status == "COMPLETED" else "",
        "detailsUrl": f"https://github.com/org/repo/actions/runs/{run_id}/job/{job_id}",
    }


def _hook_card(monkeypatch: pytest.MonkeyPatch) -> tuple[list[str | None], list[str]]:
    updates: list[str | None] = []
    emitted: list[str] = []

    def _capture_update(msg: str | None = None, *, body: Sequence[str] | None = None) -> None:
        del body
        updates.append(msg)

    def _capture_emit(text: str, *, stream: object = None, end: str = "\n") -> None:
        del stream, end
        emitted.append(text)

    monkeypatch.setattr(live_card, "update", _capture_update)
    monkeypatch.setattr(live_card, "emit", _capture_emit)
    return updates, emitted


def test_format_report_pr_with_checks_and_logs() -> None:
    report = ci_reader.CiReport(
        source="pr",
        status="fail",
        branch="feat/demo",
        head_sha="abcdef1234567890",
        pr_number=42,
        checks=(
            ci_reader.CiCheck("pytest", "CI", "fail", "COMPLETED", "FAILURE", "", 501, 601),
            ci_reader.CiCheck("deploy", "", "pending", "IN_PROGRESS", "", ""),
            ci_reader.CiCheck("lint", "Lint", "pass", "", "", ""),
            ci_reader.CiCheck("docs", "CI", "skipped", "COMPLETED", "SKIPPED", ""),
        ),
        failure_logs=(
            ci_reader.CiFailureLog(501, 601, "pytest", ("line 1", "line 2"), True, 10),
            ci_reader.CiFailureLog(502, None, "build", (), False, 0, error="logs expired"),
        ),
    )

    expected = "\n".join(
        [
            "CI FAIL: PR #42 (feat/demo) @ abcdef1",
            "Checks: 4 total (1 pass, 1 fail, 1 pending, 1 skipped)",
            "  [FAIL] CI / pytest (FAILURE)",
            "  [PENDING] deploy (IN_PROGRESS)",
            "  [PASS] Lint / lint",
            "  [SKIPPED] CI / docs (SKIPPED)",
            "",
            "--- pytest (run 501 job 601) (showing 2 of 10 lines) ---",
            "  line 1",
            "  line 2",
            "",
            "--- build (run 502) ---",
            "  error: logs expired",
        ]
    )
    assert ci_output.format_report(report) == expected


def test_format_report_pr_without_branch_and_branch_report() -> None:
    pr_only = ci_reader.CiReport("pr", "none", "", "", pr_number=9)
    assert ci_output.format_report(pr_only) == (
        "CI NONE: PR #9\nChecks: 0 total (0 pass, 0 fail, 0 pending, 0 skipped)"
    )

    branch_rep = ci_reader.CiReport("branch", "pass", "main", "1234567890")
    assert ci_output.format_report(branch_rep) == (
        "CI PASS: branch main @ 1234567\nChecks: 0 total (0 pass, 0 fail, 0 pending, 0 skipped)"
    )


def test_ci_output_run_pass_none_pending_and_progress(
    js_repo: Repo, monkeypatch: pytest.MonkeyPatch
) -> None:
    js_repo.story_branch("feat/demo")
    updates, emitted = _hook_card(monkeypatch)

    def _pass_runner(_args: Sequence[str], _cwd: Path, _t: float = 30.0) -> ci_reader.GhResult:
        return ci_reader.GhResult(0, _pr_json(7, [_check_run("test", "COMPLETED", "SUCCESS")]), "")

    def _none_runner(_args: Sequence[str], _cwd: Path, _t: float = 30.0) -> ci_reader.GhResult:
        return ci_reader.GhResult(0, _pr_json(7, []), "")

    def _pending_runner(_args: Sequence[str], _cwd: Path, _t: float = 30.0) -> ci_reader.GhResult:
        return ci_reader.GhResult(0, _pr_json(7, [_check_run("test", "IN_PROGRESS", "")]), "")

    monkeypatch.setattr(ci_reader, "default_runner", _pass_runner)
    assert ci_output.run(js_repo.root) == (0, "CI checks passed; continue with the next step")
    assert updates[-1] == "Checking CI for current branch"
    assert "CI PASS: PR #7 (feat/demo) @ abcdef1" in emitted[-1]

    assert ci_output.run(js_repo.root, pr=7, runner=_none_runner) == (
        0,
        "no CI checks found for this target; verify workflows if expected",
    )
    assert updates[-1] == "Checking CI for PR #7"

    assert ci_output.run(js_repo.root, branch="release/1.0", runner=_pending_runner) == (
        3,
        "CI checks are still running; wait and re-run `gauntlet-next ci`",
    )
    assert updates[-1] == "Checking CI for release/1.0"


def test_ci_output_run_fail_log_options_and_json(
    js_repo: Repo, monkeypatch: pytest.MonkeyPatch
) -> None:
    js_repo.story_branch("feat/demo")
    _, emitted = _hook_card(monkeypatch)
    log_calls: list[tuple[str, ...]] = []

    def _fail_runner(args: Sequence[str], _cwd: Path, _t: float = 30.0) -> ci_reader.GhResult:
        argv = tuple(args)
        log_calls.append(argv)
        if argv[:2] == ("pr", "view"):
            return ci_reader.GhResult(
                0, _pr_json(7, [_check_run("pytest", "COMPLETED", "FAILURE", run_id=99)]), ""
            )
        return ci_reader.GhResult(0, "line 1\nline 2\nline 3", "")

    assert ci_output.run(js_repo.root, runner=_fail_runner) == (
        1,
        "fix the failing CI checks above and push a new commit",
    )
    assert ("run", "view", "99", "--log-failed") in log_calls
    assert "  line 1\n  line 2\n  line 3" in emitted[-1]

    ci_output.run(js_repo.root, max_lines=1, runner=_fail_runner)
    assert "(showing 1 of 3 lines)" in emitted[-1]

    log_calls.clear()
    ci_output.run(js_repo.root, include_logs=False, runner=_fail_runner)
    assert all(argv[:2] != ("run", "view") for argv in log_calls)

    ci_output.run(js_repo.root, as_json=True, runner=_fail_runner)
    parsed = json.loads(emitted[-1])
    assert parsed["status"] == "fail"
    assert parsed["failure_logs"][0]["lines"] == ["line 1", "line 2", "line 3"]


def test_cli_ci_parser_boundaries_and_live_card(
    js_repo: Repo, run_cli: RunCli, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    parser = cli.build_parser()
    defaults = parser.parse_args(["ci"])
    assert defaults.pr is None
    assert defaults.branch is None
    assert defaults.logs is True
    assert defaults.max_lines == ci_logs.DEFAULT_MAX_LINES
    assert defaults.json is False

    ones = parser.parse_args(["ci", "--pr", "1", "--max-lines", "1", "--no-logs", "--json"])
    assert ones.pr == 1
    assert ones.max_lines == 1
    assert ones.logs is False
    assert ones.json is True

    explicit_logs = parser.parse_args(["ci", "--logs", "--branch", "main"])
    assert explicit_logs.logs is True
    assert explicit_logs.branch == "main"

    for bad_val in ("0", "-1", "1.5", "", "\u0661", "abc"):
        res = run_cli("ci", "--pr", bad_val, cwd=js_repo.root)
        assert res.code == 2
        assert "positive integer" in res.err

    # Colour TTY uses LiveCard for `ci`
    js_repo.story_branch("feat/demo")
    monkeypatch.setattr(sys.stdout, "isatty", lambda: True)
    monkeypatch.setattr(sys.stderr, "isatty", lambda: True)
    monkeypatch.setenv("TERM", "xterm-256color")
    monkeypatch.delenv("NO_COLOR", raising=False)
    monkeypatch.setenv("GAUNTLET_STYLE", "hybrid")

    saw_live_card = False

    def _tty_runner(_args: Sequence[str], _cwd: Path, _t: float = 30.0) -> ci_reader.GhResult:
        nonlocal saw_live_card
        saw_live_card = live_card.current() is not None
        return ci_reader.GhResult(0, _pr_json(1, [_check_run("test", "COMPLETED", "SUCCESS")]), "")

    monkeypatch.setattr(ci_reader, "default_runner", _tty_runner)
    tty_res = run_cli("ci", "--pr", "1", "--max-lines", "1", cwd=js_repo.root)
    assert tty_res.code == 0, tty_res.err
    assert saw_live_card is True

    # Outside a git checkout -> UsageError exit 2
    monkeypatch.setattr(sys.stdout, "isatty", lambda: False)
    monkeypatch.setattr(sys.stderr, "isatty", lambda: False)
    outside = run_cli("ci", cwd=tmp_path)
    assert outside.code == 2
    assert "not inside a git checkout" in outside.err
