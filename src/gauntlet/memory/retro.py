"""The retrospective of one story part: ten deterministic metrics read from the records Gauntlet
already keeps (`caps.json`, `gate-runs.json`, `episodes.jsonl`, the hook records,
`.gauntlet/approvals.json` and the plan), each compared with the `retro` thresholds of
`.gauntlet.json`. Nothing here asks a model, and nothing is written."""

import re
from collections import Counter
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from itertools import chain
from pathlib import Path

from gauntlet import approvals, caps, git_ops, secret_scan, state
from gauntlet import plan as plan_file
from gauntlet.agents.shared import records, roles
from gauntlet.config import Config
from gauntlet.gate_checks import is_test_support, matches_any
from gauntlet.memory import episodes, gate_runs, story
from gauntlet.memory.episodes import Episode, Handoff
from gauntlet.memory.gate_runs import GateRun

type Fact = float | int | str | None
type _Found = tuple[dict[str, Fact], list["Anomaly"]]

_INTERVENTIONS = (approvals.UNLOCK_TEST, "unattributed-commit:")
_PART = re.compile(r"^#{3,6}\s*Part\s+(\d+)\b", re.IGNORECASE)
_ESTIMATE = re.compile(r"Estimated non-test diff:\s*~\s*(\d+)\s*lines", re.IGNORECASE)


@dataclass(frozen=True)
class Anomaly:
    """One finding: the metric (1-10) it comes from, a short key, a line with the measured
    numbers and the records behind it."""

    metric: int
    key: str
    message: str
    evidence: tuple[str, ...] = ()


@dataclass(frozen=True)
class Report:
    """The retrospective of one part: what each metric measured and what exceeded a threshold."""

    branch: str
    part: int
    head: str
    facts: Mapping[str, Fact] = field(default_factory=dict[str, Fact])
    anomalies: tuple[Anomaly, ...] = ()


@dataclass(frozen=True)
class _Story:
    """Everything the metrics read for one part. `items` and `events` are the branch's."""

    settings: Config
    part: int
    now: float
    clock: state.Clock
    attempts: state.Attempts
    gate: GateRun | None
    diff_lines: int
    items: tuple[Episode | Handoff, ...]
    events: tuple[records.Event, ...]
    approved: approvals.Approvals
    plan_text: str


def _counted(path: str, is_test: Callable[[str], bool]) -> bool:
    skipped = is_test(path) or is_test_support(path) or secret_scan.lock_file(path)
    return not (skipped or git_ops.is_local_path(path))


def _diff_lines(root: Path, settings: Config) -> int:
    """The non-test lines added and removed since where HEAD left the default branch."""
    base = caps.committed(root).base
    if base is None:
        return 0
    is_test = matches_any(settings.test_globs)
    counts = git_ops.line_counts(root, base)
    return sum(n for path, n in counts.items() if _counted(path, is_test))


def _plan_text(root: Path) -> str:
    path = root / plan_file.PLAN_FILE
    return path.read_text(encoding="utf-8", errors="replace") if path.is_file() else ""


def _gather(root: Path, settings: Config, branch: str, part: int) -> _Story:
    return _Story(
        settings,
        part,
        state.now(),
        state.clock(root, branch, part),
        state.attempts(root, branch, part),
        gate_runs.last_pass(root, branch, part),
        _diff_lines(root, settings),
        tuple(x for x in episodes.read_all(root) if x.branch == branch),
        tuple(e for e in records.events(root) if e.branch == branch),
        approvals.load(root, branch),
        _plan_text(root),
    )


def _tally(names: Iterable[str]) -> tuple[str, ...]:
    return tuple(f"{name}: {n}" for name, n in sorted(Counter(names).items()))


def _who(event: records.Event) -> str:
    role = roles.by_agent_type(event.agent_type)
    return event.role or (role.key if role else event.agent_type) or "main"


def _of(s: _Story, kind: str) -> list[records.Event]:
    return [e for e in s.events if e.kind == kind]


def _check_timebox(s: _Story) -> _Found:
    seconds = s.clock.working_seconds(s.now)
    limit = s.settings.coder_timebox_min
    if seconds / 60 <= limit:
        return {"working_s": seconds}, []
    said = f"the Coder worked {seconds / 60:.1f} minutes, more than coderTimeboxMin {limit}"
    return {"working_s": seconds}, [Anomaly(1, "timebox", said)]


def _timed(run: GateRun | None) -> GateRun | None:
    """The run, or None when it was recorded before gate timings were kept and measured
    nothing: its `durationS` 0.0 is no 0-second gate."""
    return run if run is not None and (run.duration_s or run.checks) else None


def _slowest(checks: Mapping[str, float]) -> tuple[str | None, float | None]:
    if not checks:
        return None, None
    name = max(checks, key=lambda found: (checks[found], found))
    return name, checks[name]


def _check_latency(s: _Story) -> _Found:
    run = _timed(s.gate)
    if run is None:
        return {"gate_duration_s": None, "slowest_check": None, "slowest_check_s": None}, []
    slowest, seconds = _slowest(run.checks)
    facts: dict[str, Fact] = {
        "gate_duration_s": run.duration_s,
        "slowest_check": slowest,
        "slowest_check_s": seconds,
    }
    limit = s.settings.retro.max_check_sec
    slow = sorted(((t, name) for name, t in run.checks.items() if t > limit), reverse=True)
    if not slow:
        return facts, []
    said = f"{len(slow)} gate checks took over maxCheckSec {limit:g}s; slowest {slow[0][1]} "
    lines = tuple(f"{name}: {t:.1f}s" for t, name in slow)
    return facts, [Anomaly(1, "check-latency", f"{said}{slow[0][0]:.1f}s", lines)]


def _steps(attempts: state.Attempts) -> tuple[str, ...]:
    return tuple(f"{step}: {n}" for step, n in sorted(attempts.returns.items()) if n)


def _check_attempts(s: _Story) -> _Found:
    total, r = s.attempts.total, s.settings.retro
    rounds = sum(isinstance(x, Handoff) and x.role == "plan-reviewer" for x in s.items)
    found: list[Anomaly] = []
    if total > r.max_attempts:
        said = f"{total} returns to the Coder, more than maxAttempts {r.max_attempts}"
        found.append(Anomaly(2, "attempts", said, _steps(s.attempts)))
    if rounds > r.max_plan_rounds:
        said = f"{rounds} plan review rounds, more than maxPlanRounds {r.max_plan_rounds}"
        found.append(Anomaly(2, "plan-rounds", said))
    return {"attempts": total, "plan_rounds": rounds}, found


def _check_tokens(s: _Story) -> _Found:
    tokens, lines, cap = s.clock.tokens, s.diff_lines, s.settings.coder_token_cap
    per_line = tokens / lines if lines else None
    limit = s.settings.retro.max_tokens_per_line
    found: list[Anomaly] = []
    if tokens > cap:
        said = f"the Coder used {tokens} tokens, more than coderTokenCap {cap}"
        found.append(Anomaly(3, "token-cap", said))
    if per_line is not None and per_line > limit:
        said = f"{per_line:.0f} tokens per non-test changed line ({tokens} / {lines} lines)"
        found.append(Anomaly(3, "tokens-per-line", f"{said}, more than maxTokensPerLine {limit}"))
    return {"tokens": tokens, "diff_lines": lines, "tokens_per_line": per_line}, found


def _attempt(ep: Episode) -> str:
    """The attempt as `episode add` compares it: lower case, every run of whitespace as one
    space, so the lines of one repetition read alike."""
    return " ".join(ep.tried.lower().split())


def _line(ep: Episode) -> str:
    why = f" — {ep.reason}" if ep.reason else ""
    return f"[p{ep.part} {ep.task or '-'} {ep.role} {ep.outcome}] {_attempt(ep)}{why}"


def _repeated(eps: list[Episode], limit: int) -> Anomaly:
    first = eps[0]
    where = first.task or f"part {first.part}"
    said = f"'{_attempt(first)}' failed {len(eps)} times on {where} (maxRepeats {limit})"
    return Anomaly(4, "repetition", said, tuple(_line(ep)[: episodes.MAX_FIELD] for ep in eps))


def _failed(s: _Story) -> list[Episode]:
    return [
        x for x in s.items if isinstance(x, Episode) and (x.part, x.outcome) == (s.part, "fail")
    ]


def _check_repetition(s: _Story) -> _Found:
    """The same attempt failing `maxRepeats` times is what makes `episode add` stop, so it is
    reported as soon as it is reached."""
    failed = _failed(s)
    groups: dict[tuple[str | None, str], list[Episode]] = {}
    for ep in failed:
        groups.setdefault((ep.task, ep.fingerprint()), []).append(ep)
    limit = s.settings.retro.max_repeats
    found = [_repeated(eps, limit) for eps in groups.values() if len(eps) >= limit]
    return {"failed_episodes": len(failed)}, found


def _check_denials(s: _Story) -> _Found:
    denied, limit = _of(s, "denial"), s.settings.retro.max_guard_denials
    if len(denied) <= limit:
        return {"denials": len(denied)}, []
    said = f"{len(denied)} guard denials, more than maxGuardDenials {limit}"
    lines = _tally(f"{_who(e)} {e.tool or '-'}" for e in denied)
    return {"denials": len(denied)}, [Anomaly(5, "guard-denials", said, lines)]


def _handoffs(s: _Story, role: str | None, verdict: str) -> list[Handoff]:
    found = [
        x for x in s.items if isinstance(x, Handoff) and (x.part, x.verdict) == (s.part, verdict)
    ]
    return [x for x in found if role in (None, x.role)]


def _check_escaped_bugs(s: _Story) -> _Found:
    """A rejection by the code reviewer counts even after the Coder fixed it and the gate passed
    again, since that later pass replaces the part's entry in `gate-runs.json`."""
    rejected = _handoffs(s, "code-reviewer", "changes")
    count = max(len(rejected), s.attempts.of("review"))
    if not count:
        return {"escaped_bugs": 0}, []
    said = f"{count} bugs passed the gate and were caught in code review"
    lines = tuple(x.summary[: episodes.MAX_FIELD] for x in rejected)
    return {"escaped_bugs": count}, [Anomaly(6, "escaped-bugs", said, lines)]


def _is_intervention(item: str, part: int) -> bool:
    return item.startswith(_INTERVENTIONS) or item == f"{approvals.EXTEND_CAPS}{part}"


def _check_interventions(s: _Story) -> _Found:
    found = [g.id for g in s.approved.given if _is_intervention(g.id, s.part)]
    found += ["plan-blocker" for _ in _handoffs(s, None, "plan-blocker")]
    if not found:
        return {"interventions": 0}, []
    said = f"{len(found)} user interventions on part {s.part}"
    return {"interventions": len(found)}, [Anomaly(7, "interventions", said, tuple(found))]


def _estimate(text: str, part: int) -> int | None:
    """The `Estimated non-test diff: ~<N> lines` under the part's header of the plan."""
    current: int | None = None
    for line in text.splitlines():
        if header := _PART.match(line):
            current = int(header[1])
        elif (found := _ESTIMATE.search(line)) and current == part:
            return int(found[1])
    return None


def _check_sizing(s: _Story) -> _Found:
    lines, estimate = s.diff_lines, _estimate(s.plan_text, s.part)
    ratio = lines / estimate if estimate else None
    limit, most = s.settings.max_diff_lines, s.settings.retro.size_ratio_max
    found: list[Anomaly] = []
    if lines > limit:
        said = f"{lines} non-test changed lines, more than maxDiffLines {limit}"
        found.append(Anomaly(8, "diff-size", said))
    if ratio is not None and ratio > most:
        said = f"{lines} non-test changed lines are {ratio:.2f}x the estimated ~{estimate}"
        found.append(Anomaly(8, "size-ratio", f"{said}, more than sizeRatioMax {most:g}"))
    return {"estimate_lines": estimate, "size_ratio": ratio}, found


def _check_tool_failures(s: _Story) -> _Found:
    failed, runs = _of(s, "failure"), len(_of(s, "start"))
    limit = s.settings.retro.max_tool_failures
    facts: dict[str, Fact] = {
        "tool_failures": len(failed),
        "subagent_runs": runs,
        "failures_per_subagent_run": len(failed) / runs if runs else None,
    }
    if len(failed) <= limit:
        return facts, []
    said = f"{len(failed)} tool failures, more than maxToolFailures {limit}"
    return facts, [Anomaly(9, "tool-failures", said, _tally(e.tool or "-" for e in failed))]


def _agent(event: records.Event) -> tuple[str | None, str]:
    return event.agent_id or event.agent_type, event.session


def _turns(s: _Story) -> tuple[list[tuple[records.Event, float]], list[records.Event]]:
    """(each closed subagent turn with its seconds, each start no stop followed), pairing a stop
    with the earliest open start of the same agent id (else agent type) and session."""
    open_starts: dict[tuple[str | None, str], list[records.Event]] = {}
    closed: list[tuple[records.Event, float]] = []
    for e in sorted(s.events, key=lambda found: found.at):
        starts = open_starts.setdefault(_agent(e), [])
        if e.kind == "start":
            starts.append(e)
        elif e.kind == "stop" and starts:
            began = starts.pop(0)
            closed.append((began, e.at - began.at))
    return closed, list(chain.from_iterable(open_starts.values()))


def _slow_turns(closed: list[tuple[records.Event, float]], limit: float) -> list[Anomaly]:
    said = "turn took {:.0f}s, more than maxSubagentSec {:g}"
    return [
        Anomaly(10, "slow-subagent", f"{_who(e)} {said.format(t, limit)}")
        for e, t in closed
        if t > limit
    ]


def _crashes(crashed: list[records.Event]) -> list[Anomaly]:
    said = "started and never stopped"
    return [Anomaly(10, "subagent-crash", f"{_who(e)} {e.agent_id or '-'} {said}") for e in crashed]


def _respawns(s: _Story, limit: int) -> list[Anomaly]:
    spawns = Counter(_who(e) for e in _of(s, "start"))
    said = "times, more than maxRoleRespawns"
    return [
        Anomaly(10, "role-respawns", f"{who} started {n} {said} {limit}")
        for who, n in sorted(spawns.items())
        if n > limit
    ]


def _check_subagents(s: _Story) -> _Found:
    closed, crashed = _turns(s)
    r = s.settings.retro
    found = _slow_turns(closed, r.max_subagent_sec) + _crashes(crashed)
    found += _respawns(s, r.max_role_respawns)
    slowest = max((t for _, t in closed), default=None)
    return {"crashed_subagents": len(crashed), "slowest_subagent_s": slowest}, found


_CHECKS: tuple[Callable[[_Story], _Found], ...] = (
    _check_timebox,
    _check_latency,
    _check_attempts,
    _check_tokens,
    _check_repetition,
    _check_denials,
    _check_escaped_bugs,
    _check_interventions,
    _check_sizing,
    _check_tool_failures,
    _check_subagents,
)


def analyze(root: Path, settings: Config, part: int | None = None) -> Report:
    """The retrospective of the part (the plan's first part when None) of HEAD's story."""
    branch, number = story.key(root, part)
    s = _gather(root, settings, branch, number)
    found = [check(s) for check in _CHECKS]
    facts = {key: value for f, _ in found for key, value in f.items()}
    head = git_ops.git("rev-parse", "HEAD", cwd=root).strip()
    return Report(branch, number, head, facts, tuple(a for _, al in found for a in al))
