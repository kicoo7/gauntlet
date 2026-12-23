"""Plain-text formatting and CLI runner for `gauntlet-next ci`."""

import json
from pathlib import Path

from gauntlet.ci import logs, reader
from gauntlet.core import live_card
from gauntlet.core.errors import EXIT_ASK_USER, EXIT_CHECK_FAILED, EXIT_OK

_OUTCOMES: dict[reader.ReportStatus, tuple[int, str]] = {
    "pass": (EXIT_OK, "CI checks passed; continue with the next step"),
    "none": (EXIT_OK, "no CI checks found for this target; verify workflows if expected"),
    "fail": (EXIT_CHECK_FAILED, "fix the failing CI checks above and push a new commit"),
    "pending": (EXIT_ASK_USER, "CI checks are still running; wait and re-run `gauntlet-next ci`"),
}


def _header(report: reader.CiReport) -> str:
    if report.pr_number is not None:
        branch = f" ({report.branch})" if report.branch else ""
        target = f"PR #{report.pr_number}{branch}"
    else:
        target = f"branch {report.branch}"
    sha = f" @ {report.head_sha[:7]}" if report.head_sha else ""
    return f"CI {report.status.upper()}: {target}{sha}"


def _format_check(check: reader.CiCheck) -> str:
    label = f"{check.workflow} / {check.name}" if check.workflow else check.name
    detail = check.conclusion or check.status
    suffix = f" ({detail})" if detail else ""
    return f"  [{check.bucket.upper()}] {label}{suffix}"


def _format_log(entry: reader.CiFailureLog) -> list[str]:
    job = f" job {entry.job_id}" if entry.job_id is not None else ""
    span = f" (showing {len(entry.lines)} of {entry.total_lines} lines)" if entry.truncated else ""
    out = [f"--- {entry.check_name} (run {entry.run_id}{job}){span} ---"]
    if entry.error:
        out.append(f"  error: {entry.error}")
    out.extend(f"  {line}" for line in entry.lines)
    return out


def format_report(report: reader.CiReport) -> str:
    """Render a plain-text, ANSI-free summary of a CI report and any failure logs."""
    c = report.counts
    lines = [
        _header(report),
        (
            f"Checks: {c['total']} total ({c['pass']} pass, {c['fail']} fail, "
            f"{c['pending']} pending, {c['skipped']} skipped)"
        ),
    ]
    lines.extend(_format_check(check) for check in report.checks)
    for entry in report.failure_logs:
        lines.append("")
        lines.extend(_format_log(entry))
    return "\n".join(lines)


def _progress_label(pr: int | None, branch: str | None) -> str:
    if pr is not None:
        return f"Checking CI for PR #{pr}"
    if branch is not None:
        return f"Checking CI for {branch}"
    return "Checking CI for current branch"


def run(
    root: Path,
    *,
    pr: int | None = None,
    branch: str | None = None,
    include_logs: bool = True,
    max_lines: int = logs.DEFAULT_MAX_LINES,
    as_json: bool = False,
    runner: reader.Runner | None = None,
) -> tuple[int, str]:
    """Read CI status, emit formatted text or JSON, and return (exit_code, next_step)."""
    live_card.update(_progress_label(pr, branch))
    report = reader.read_ci(
        root,
        pr=pr,
        branch=branch,
        include_logs=include_logs,
        max_lines=max_lines,
        runner=runner,
    )
    rendered = json.dumps(report.to_dict()) if as_json else format_report(report)
    live_card.emit(rendered)
    return _OUTCOMES[report.status]
