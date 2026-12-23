"""Read-only GitHub Actions CI status and failure log reader via gh CLI."""

import json
import re
import subprocess
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Literal, NamedTuple, TypedDict, cast

from gauntlet.ci import logs
from gauntlet.core import git_ops
from gauntlet.core.errors import UsageError

TIMEOUT_SEC = 30.0
MAX_FAILURE_LOGS = 5

type CheckBucket = Literal["pass", "fail", "pending", "skipped"]
type ReportStatus = Literal["pass", "fail", "pending", "none"]
type ReportSource = Literal["pr", "branch"]
type Runner = Callable[[Sequence[str], Path, float], "GhResult"]
type _Dict = dict[str, object]
type _Rank = tuple[str, str]
type _Job = tuple[int, str]
type _Item = tuple[tuple[str, ...], _Rank, "CiCheck"]

_RUN_FIELDS = (
    "databaseId,name,workflowName,status,conclusion,"
    "headBranch,headSha,url,startedAt,updatedAt,displayTitle"
)
_ACTIONS_RE = re.compile(r"/actions/runs/(\d+)(?:/job/(\d+))?")
_BAD_BRANCH_RE = re.compile(r"^-|://|[\s\x00-\x1f\x7f]")
_PENDING = frozenset({"QUEUED", "IN_PROGRESS", "WAITING", "REQUESTED", "PENDING", "EXPECTED"})
_BUCKETS: dict[str, CheckBucket] = {"SUCCESS": "pass", "SKIPPED": "skipped", "NEUTRAL": "skipped"}
_AUTH_STEP = "check `gh auth status`, repository access, and PR/branch target, then retry"
_JSON_STEP = "verify `gh` CLI version and output, then retry"


class CiReportDict(TypedDict):
    source: ReportSource
    status: ReportStatus
    branch: str
    head_sha: str
    pr_number: int | None
    pr_title: str | None
    pr_url: str | None
    pr_state: str | None
    counts: dict[str, int]
    checks: list[_Dict]
    failure_logs: list[_Dict]


class GhResult(NamedTuple):
    returncode: int
    stdout: str
    stderr: str


class CiCheck(NamedTuple):
    name: str
    workflow: str
    bucket: CheckBucket
    status: str
    conclusion: str
    url: str
    run_id: int | None = None
    job_id: int | None = None

    def to_dict(self) -> _Dict:
        return dict(self._asdict())


class CiFailureLog(NamedTuple):
    run_id: int
    job_id: int | None
    check_name: str
    lines: tuple[str, ...]
    truncated: bool
    total_lines: int
    error: str | None = None

    def to_dict(self) -> _Dict:
        return {**self._asdict(), "lines": list(self.lines)}


class CiReport(NamedTuple):
    source: ReportSource
    status: ReportStatus
    branch: str
    head_sha: str
    pr_number: int | None = None
    pr_title: str | None = None
    pr_url: str | None = None
    pr_state: str | None = None
    checks: tuple[CiCheck, ...] = ()
    failure_logs: tuple[CiFailureLog, ...] = ()

    @property
    def counts(self) -> dict[str, int]:
        out = {"pass": 0, "fail": 0, "pending": 0, "skipped": 0, "total": len(self.checks)}
        for check in self.checks:
            out[check.bucket] += 1
        return out

    def to_dict(self) -> CiReportDict:
        raw = self._asdict()
        raw["counts"], raw["checks"] = self.counts, [c.to_dict() for c in self.checks]
        raw["failure_logs"] = [e.to_dict() for e in self.failure_logs]
        return cast(CiReportDict, raw)


def _run_safe(action: Callable[[], GhResult], timeout: float) -> GhResult:
    try:
        return action()
    except FileNotFoundError as exc:
        raise UsageError("gh CLI not found on PATH", "install gh and run `gh auth login`") from exc
    except subprocess.TimeoutExpired as exc:
        raise UsageError(f"gh timed out after {timeout:g}s", "check network and retry") from exc
    except OSError as exc:
        raise UsageError(f"failed to run gh: {logs.sanitize_text(str(exc))}", "verify gh") from exc


def default_runner(args: Sequence[str], cwd: Path, timeout: float = TIMEOUT_SEC) -> GhResult:
    """Invoke `gh` with explicit timeout and UTF-8 replacement decoding."""

    def _exec() -> GhResult:
        p = subprocess.run(
            ["gh", *args],
            cwd=cwd,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
            check=False,
        )
        return GhResult(p.returncode, p.stdout, p.stderr)

    return _run_safe(_exec, timeout)


def _pos_int(value: int, name: str, step: str) -> int:
    if isinstance(value, bool) or value < 1:
        raise UsageError(f"{name} must be a positive integer, got {value!r}", step)
    return value


def _branch_target(root: Path, branch: str | None) -> str:
    name = branch if branch is not None else git_ops.current_branch(root)
    if name is None:
        raise UsageError("HEAD is detached; cannot determine branch", "pass --pr or --branch")
    if not name or _BAD_BRANCH_RE.search(name):
        raise UsageError(f"invalid branch: {logs.sanitize_text(name)!r}", "pass a plain branch")
    return name


def _resolve_target(root: Path, pr: int | None, branch: str | None) -> tuple[int | None, str]:
    if pr is not None and branch is not None:
        raise UsageError("cannot combine --pr and --branch", "pass either --pr or --branch")
    if pr is not None:
        return _pos_int(pr, "pr", "pass a positive PR number such as --pr 42"), str(pr)
    return None, _branch_target(root, branch)


def _opt(d: _Dict, k: str) -> str | None:
    return logs.sanitize_text(v) if isinstance((v := d.get(k)), str) else None


def _c(d: _Dict, k: str) -> str:
    return _opt(d, k) or ""


def _ts(d: _Dict, k: str) -> str:
    v = _c(d, k)
    return "" if v.startswith("0001-01-01") else v


def _i(d: _Dict, k: str) -> int | None:
    return v if isinstance((v := d.get(k)), int) and not isinstance(v, bool) else None


def _note(cmd: str, res: GhResult) -> str:
    return logs.sanitize_text(res.stderr).strip() or f"{cmd} exited with code {res.returncode}"


def _bucket(status: str, conclusion: str) -> CheckBucket:
    s, c = status.strip().upper(), conclusion.strip().upper()
    if s in _PENDING or (s in ("", "COMPLETED") and c in _PENDING):
        return "pending"
    return "fail" if s not in ("", "COMPLETED") else _BUCKETS.get(c, "fail")


class _Session:
    def __init__(self, call: Runner, root: Path, include_logs: bool, max_lines: int) -> None:
        self.call, self.root, self.include_logs = call, root, include_logs
        self.max_lines, self.seen_runs = max_lines, set[int]()
        self.seen_jobs: set[tuple[int, int]] = set()

    def gh(self, args: Sequence[str]) -> GhResult:
        return _run_safe(lambda: self.call(args, self.root, TIMEOUT_SEC), TIMEOUT_SEC)

    def parse_json(self, raw: str, ctx: str) -> object:
        try:
            return json.loads(raw)
        except json.JSONDecodeError as exc:
            msg = f"invalid JSON from {ctx}: {logs.sanitize_text(str(exc))}"
            raise UsageError(msg, _JSON_STEP) from exc

    def _dict_list(self, raw: object, ctx: str) -> list[_Dict]:
        if isinstance(raw, list) and all(isinstance(x, dict) for x in cast(list[object], raw)):
            return cast(list[_Dict], raw)
        raise UsageError(f"unexpected JSON shape from {ctx}: expected object list", _JSON_STEP)

    def _dedup(self, items: Sequence[_Item]) -> tuple[CiCheck, ...]:
        best: dict[tuple[str, ...], tuple[_Rank, CiCheck]] = {}
        for key, rank, check in items:
            if key not in best or rank >= best[key][0]:
                best[key] = (rank, check)
        return tuple(pair[1] for pair in best.values())

    def _aggregate(self, checks: Sequence[CiCheck]) -> ReportStatus:
        b = {c.bucket for c in checks}
        return "fail" if "fail" in b else "pending" if "pending" in b else "pass" if b else "none"

    def _ids(self, url: str) -> tuple[int | None, int | None]:
        m = _ACTIONS_RE.search(url)
        return (int(m[1]), int(m[2]) if m[2] else None) if m else (None, None)

    def _rollup_item(self, e: _Dict) -> _Item:
        started = _ts(e, "startedAt")
        rank: _Rank = (_ts(e, "completedAt") or started, started)
        if e.get("__typename") == "StatusContext" or ("context" in e and "name" not in e):
            st, name, url = _c(e, "state"), _c(e, "context"), _c(e, "targetUrl")
            chk = CiCheck(name, "", _bucket("", st), st, st, url)
            return ("StatusContext", "", name), rank, chk
        wf, name, url = _c(e, "workflowName"), _c(e, "name"), _c(e, "detailsUrl")
        st, conc, (rid, jid) = _c(e, "status"), _c(e, "conclusion"), self._ids(url)
        chk = CiCheck(name, wf, _bucket(st, conc), st, conc, url, rid, jid)
        return ("CheckRun", wf, name), rank, chk

    def _run_item(self, e: _Dict) -> _Item:
        started, updated = _ts(e, "startedAt"), _ts(e, "updatedAt")
        wf, name = _c(e, "workflowName"), _c(e, "name") or _c(e, "displayTitle")
        st, conc, url = _c(e, "status"), _c(e, "conclusion"), _c(e, "url")
        chk = CiCheck(name, wf, _bucket(st, conc), st, conc, url, _i(e, "databaseId"))
        return (wf, name), (updated or started, started), chk

    def _newest_runs(self, runs: Sequence[_Dict]) -> tuple[str, list[_Dict]]:
        best = max(
            (_ts(r, "startedAt") or _ts(r, "updatedAt"), _ts(r, "updatedAt"), -i)
            for i, r in enumerate(runs)
        )
        sha = _c(runs[-best[2]], "headSha")
        return sha, [r for r in runs if _c(r, "headSha") == sha]

    def _failing_job(self, item: object) -> _Job | None:
        if not isinstance(item, dict):
            return None
        job = cast(_Dict, item)
        jid, b = _i(job, "databaseId"), _bucket(_c(job, "status"), _c(job, "conclusion"))
        return (jid, _c(job, "name")) if jid is not None and b == "fail" else None

    def _extract_jobs(self, parsed: object) -> list[_Job]:
        raw = cast(_Dict, parsed).get("jobs") if isinstance(parsed, dict) else None
        items = cast(list[object], raw) if isinstance(raw, list) else []
        return [p for x in items if (p := self._failing_job(x))]

    def _err(self, rid: int, jid: int | None, name: str, note: str) -> CiFailureLog:
        return CiFailureLog(rid, jid, name, (), False, 0, note)

    def _job_log(self, rid: int, jid: int, name: str) -> CiFailureLog:
        res = self.gh(["api", f"repos/{{owner}}/{{repo}}/actions/jobs/{jid}/logs"])
        if res.returncode != 0:
            return self._err(rid, jid, name, _note("gh api", res))
        if not res.stdout.strip():
            return self._err(rid, jid, name, "no failure log output returned by gh")
        return CiFailureLog(rid, jid, name, *logs.excerpt_log(res.stdout, self.max_lines))

    def _resolve_jobs(self, rid: int) -> tuple[list[_Job], str | None]:
        res = self.gh(["run", "view", str(rid), "--json", "jobs"])
        if res.returncode != 0:
            return [], _note("gh run view --json jobs", res)
        try:
            found = self._extract_jobs(json.loads(res.stdout))
        except json.JSONDecodeError as exc:
            return [], f"invalid JSON from gh run view --json jobs: {logs.sanitize_text(str(exc))}"
        return (found, None) if found else ([], "no failing job IDs found for run")

    def _jobs(self, rid: int, fb: str, jobs: Sequence[_Job], n: int) -> list[CiFailureLog]:
        out: list[CiFailureLog] = []
        for jid, jname in jobs:
            if len(out) < n and (rid, jid) not in self.seen_jobs:
                self.seen_jobs.add((rid, jid))
                out.append(self._job_log(rid, jid, jname or fb))
        return out

    def _fallback(self, c: CiCheck, r: int, n: int) -> list[CiFailureLog]:
        jobs, err = ([(c.job_id, c.name)], None) if c.job_id is not None else self._resolve_jobs(r)
        return [self._err(r, None, c.name, err)] if err else self._jobs(r, c.name, jobs, n)

    def _fetch_check(self, c: CiCheck, n: int) -> list[CiFailureLog]:
        rid = c.run_id
        if rid is None or rid in self.seen_runs:
            return []
        res = self.gh(["run", "view", str(rid), "--log-failed"])
        if res.returncode != 0:
            self.seen_runs.add(rid)
            return [self._err(rid, c.job_id, c.name, _note("gh run view", res))]
        if res.stdout.strip():
            self.seen_runs.add(rid)
            ex = logs.excerpt_log(res.stdout, self.max_lines)
            return [CiFailureLog(rid, c.job_id, c.name, *ex)]
        return self._fallback(c, rid, n)

    def _logs(self, status: ReportStatus, checks: Sequence[CiCheck]) -> tuple[CiFailureLog, ...]:
        if status != "fail" or not self.include_logs:
            return ()
        out: list[CiFailureLog] = []
        for check in checks:
            if check.bucket == "fail" and len(out) < MAX_FAILURE_LOGS:
                out.extend(self._fetch_check(check, MAX_FAILURE_LOGS - len(out)))
        return tuple(out[:MAX_FAILURE_LOGS])

    def branch_report(self, branch: str) -> CiReport:
        res = self.gh(["run", "list", f"--branch={branch}", "--limit", "20", "--json", _RUN_FIELDS])
        if res.returncode != 0:
            raise UsageError(_note("gh run list", res), _AUTH_STEP)
        runs = self._dict_list(self.parse_json(res.stdout, "gh run list"), "gh run list")
        if not runs:
            return CiReport("branch", "none", branch, "")
        sha, matching = self._newest_runs(runs)
        checks = self._dedup([self._run_item(r) for r in reversed(matching)])
        st = self._aggregate(checks)
        b_name, flogs = _c(matching[0], "headBranch") or branch, self._logs(st, checks)
        return CiReport("branch", st, b_name, sha, checks=checks, failure_logs=flogs)

    def pr_report(self, raw: object, fb_branch: str) -> CiReport:
        if not isinstance(raw, dict):
            raise UsageError("unexpected JSON shape from gh pr view: expected object", _JSON_STEP)
        d = cast(_Dict, raw)
        r = d.get("statusCheckRollup")
        entries = [] if r is None else self._dict_list(r, "gh pr view statusCheckRollup")
        checks = self._dedup([self._rollup_item(e) for e in entries])
        st, b_name = self._aggregate(checks), _c(d, "headRefName") or fb_branch
        sha, num, flogs = _c(d, "headRefOid"), _i(d, "number"), self._logs(st, checks)
        t, u, s = _opt(d, "title"), _opt(d, "url"), _opt(d, "state")
        return CiReport("pr", st, b_name, sha, num, t, u, s, checks, flogs)


def read_ci(
    root: Path,
    *,
    pr: int | None = None,
    branch: str | None = None,
    include_logs: bool = True,
    max_lines: int = logs.DEFAULT_MAX_LINES,
    runner: Runner | None = None,
) -> CiReport:
    """Read CI status and optional sanitized failure logs for a PR or branch."""
    _pos_int(max_lines, "max_lines", "pass a positive integer such as --max-lines 60")
    pr_num, target = _resolve_target(root, pr, branch)
    session = _Session(default_runner if runner is None else runner, root, include_logs, max_lines)
    fields = "number,title,url,headRefName,headRefOid,state,statusCheckRollup"
    res = session.gh(["pr", "view", "--json", fields, "--", target])
    if res.returncode != 0:
        if pr_num is None and "no pull requests found" in res.stderr.lower():
            return session.branch_report(target)
        raise UsageError(_note("gh pr view", res), _AUTH_STEP)
    fb_branch = "" if pr_num is not None else target
    return session.pr_report(session.parse_json(res.stdout, "gh pr view"), fb_branch)
