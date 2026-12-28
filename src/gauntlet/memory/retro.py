"""The retrospective of one story part: ten deterministic metrics read from the records Gauntlet
already keeps (`caps.json`, `gate-runs.json`, `episodes.jsonl`, the hook records,
`.gauntlet/approvals.json` and the plan), each compared with the `retro` thresholds of
`.gauntlet.json`. Nothing here asks a model. `run` records the part in the trend ledger and
logs each newly proposed anomaly as a repo-level episode, so no story proposes it again; it
drafts a GitHub issue for the user and never files one. Metric 11 (`lint_candidates`) only
advises: it lists lint rules for the user to approve and is never an anomaly."""

import json
import re
import sys
from argparse import ArgumentParser, Namespace
from bisect import bisect_left
from collections import Counter
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from itertools import chain, compress
from pathlib import Path
from typing import NamedTuple, TypeGuard

from gauntlet.agents.shared import plan_loop, records, roles
from gauntlet.core import approvals, caps, config, git_ops, state
from gauntlet.core.config import Config
from gauntlet.core.errors import EXIT_OK, UsageError
from gauntlet.gate.gate_checks import is_test_support, matches_any
from gauntlet.gate.protocol import plan as plan_file
from gauntlet.gate.static import secret_scan
from gauntlet.memory import (
    episodes,
    gate_runs,
    lint_candidates,
    repo_memory,
    retro_ledger,
    story,
)
from gauntlet.memory.episodes import Entry, Episode, Handoff
from gauntlet.memory.gate_runs import GateRun

type Fact = float | int | str | None
type _Found = tuple[dict[str, Fact], list["Anomaly"]]

_INTERVENTIONS = (approvals.UNLOCK_TEST, "unattributed-commit:")
_PART = re.compile(r"^#{3,6}\s*Part\s+(\d+)\b", re.IGNORECASE)
_ESTIMATE = re.compile(r"Estimated non-test diff:\s*~\s*(\d+)\s*lines", re.IGNORECASE)
ISSUE_NEXT = "ask the user whether to open a GitHub issue with gh issue create"
DONE_NEXT = "go on with the delivery; retro has no new issue to propose"
EPISODES_REL = ".gauntlet/memory/episodes.jsonl"
MEMORY_NEXT = "commit .gauntlet/memory/episodes.jsonl before pushing"
CANDIDATES_NEXT = (
    "show the lint-rule candidates to the user and ask which, if any, they approve; "
    "edit no linter config or rule file without that approval"
)
CANDIDATES_HEADING = (
    "Lint-rule candidates (advisory: nothing was changed; each needs the user's approval):"
)


@dataclass(frozen=True)
class Anomaly:
    """One finding: the metric (1-10) it comes from, a short key, a line with the measured
    numbers, the records behind it and what it is about (a check, a role, a repeated attempt),
    without the numbers, so that its signature stays the same when only a count grows."""

    metric: int
    key: str
    message: str
    evidence: tuple[str, ...] = ()
    subject: str = ""


@dataclass(frozen=True)
class Report:
    """The retrospective of one part: what each metric measured, what exceeded a threshold, and
    the advisory lint-rule candidates of the repository with the notes on configs left unread."""

    branch: str
    part: int
    head: str
    facts: Mapping[str, Fact] = field(default_factory=dict[str, Fact])
    anomalies: tuple[Anomaly, ...] = ()
    candidates: tuple[lint_candidates.Candidate, ...] = ()
    candidate_notes: tuple[str, ...] = ()
    churn_alerts: tuple[repo_memory.ChurnAlert, ...] = ()
    unmeasured: tuple[str, ...] = ()


@dataclass(frozen=True)
class _Story:
    """Everything the metrics read for one part. `items` are the story's, `events` only the
    part's (every event of the story when it has no receipt to scope them by)."""

    settings: Config
    part: int
    now: float
    clock: state.Clock
    attempts: state.Attempts
    gate: GateRun | None
    diff_lines: int
    items: tuple[Entry, ...]
    events: tuple[records.Event, ...]
    approved: approvals.Approvals
    plan_text: str
    receipts_mode: str = "agent"


def _counted(path: str, is_test: Callable[[str], bool]) -> bool:
    skipped = is_test(path) or is_test_support(path) or secret_scan.lock_file(path)
    return not (skipped or git_ops.is_local_path(path) or git_ops.is_gauntlet_artifact(path))


def _diff_lines(root: Path, settings: Config) -> int:
    """The non-test lines added and removed since where HEAD left the default branch."""
    base = caps.committed(root).base
    if base is None:
        return 0
    is_test = matches_any(settings.test_globs)
    counts = git_ops.line_counts(root, base)
    return sum(n for path, n in counts.items() if _counted(path, is_test))


def _plan_text(root: Path, names: Sequence[str]) -> str:
    path = root / plan_file.PLAN_FILE
    if not path.is_file():
        return ""
    text = path.read_text(encoding="utf-8", errors="replace")
    named = plan_file.parse(text).branch
    return "" if named is not None and named not in names else text


def _agent(event: records.Event) -> tuple[str | None, str]:
    return event.agent_id or event.agent_type, event.session


type _Pair = tuple[records.Event, records.Event]


def _pairs(events: Iterable[records.Event]) -> tuple[list[_Pair], list[records.Event]]:
    """(each start with the stop that closed it, each start no stop closed), sorted by `at`: a
    stop closes the earliest open start of the same agent id (else agent type) and session."""
    open_starts: dict[tuple[str | None, str], list[records.Event]] = {}
    closed: list[_Pair] = []
    for e in sorted(events, key=lambda found: found.at):
        starts = open_starts.setdefault(_agent(e), [])
        if e.kind == "start":
            starts.append(e)
        elif e.kind == "stop" and starts:
            closed.append((starts.pop(0), e))
    return closed, list(chain.from_iterable(open_starts.values()))


def _receipts(items: Iterable[Entry]) -> list[Handoff]:
    """The receipts of every role, by `at`: the sort is stable, so file order breaks a tie."""
    return sorted((x for x in items if isinstance(x, Handoff)), key=lambda ho: ho.at)


def _parts(events: Sequence[records.Event], receipts: Sequence[Handoff]) -> list[int]:
    """The part of each event: that of the first receipt at or after it, else of the last
    receipt. A stop that closed a start takes the part of that start, so a turn stays whole.
    Stops are told apart by identity, since two stops can be equal."""
    ats, last = [ho.at for ho in receipts], len(receipts) - 1
    began = {id(stop): start.at for start, stop in _pairs(events)[0]}
    return [receipts[min(bisect_left(ats, began.get(id(e), e.at)), last)].part for e in events]


def _scoped(
    events: Sequence[records.Event], items: Iterable[Entry], part: int
) -> tuple[records.Event, ...]:
    """The events of the part. With no receipt nothing can be scoped, so every event stays."""
    if not (receipts := _receipts(items)):
        return tuple(events)
    return tuple(compress(events, (p == part for p in _parts(events, receipts))))


def _names(root: Path, branch: str) -> tuple[str, ...]:
    """The kept branch, then HEAD's current branch when it has another name."""
    return tuple(dict.fromkeys(filter(None, (branch, git_ops.current_branch(root)))))


def _approved(root: Path, names: Sequence[str]) -> approvals.Approvals:
    """The approvals of every name of the story: `given` of the kept name, then of the current."""
    given = tuple(g for name in names for g in approvals.load(root, name).given)
    return approvals.Approvals(items=frozenset(g.id for g in given), given=given)


def _of_story(items: Iterable[Entry], names: Sequence[str]) -> list[Entry]:
    return [x for x in items if x.branch in names]


def _gather(root: Path, settings: Config, branch: str, part: int) -> _Story:
    """The records of the story under its kept branch and HEAD's current branch; the clock, the
    attempts and the gate run stay keyed by the kept branch. The items are the verified history,
    but the events are scoped by every receipt, a Review the Verifier answered included."""
    names = _names(root, branch)
    everything = episodes.read_all(root)
    items = tuple(_of_story(episodes.verified(everything), names))
    events = [e for e in records.events(root) if e.branch in names]
    return _Story(
        settings,
        part,
        state.now(),
        state.clock(root, branch, part),
        state.attempts(root, branch, part),
        gate_runs.last_pass(root, branch, part),
        _diff_lines(root, settings),
        items,
        _scoped(events, _of_story(everything, names), part),
        _approved(root, names),
        _plan_text(root, names),
        plan_loop.receipts_mode(root),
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
    return facts, [Anomaly(1, "check-latency", f"{said}{slow[0][0]:.1f}s", lines, slow[0][1])]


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
    lines = tuple(_line(ep)[: episodes.MAX_FIELD] for ep in eps)
    return Anomaly(4, "repetition", said, lines, f"{where} {first.fingerprint()}")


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
    """A rejection is one the Verifier confirmed or nobody verified (`episodes.verified`). It
    counts even after the Coder fixed it and the gate passed again, since that later pass
    replaces the part's entry in `gate-runs.json`."""
    rejected = _handoffs(s, "code-reviewer", "changes")
    count = max(len(rejected), s.attempts.of("review"))
    if not count:
        return {"escaped_bugs": 0}, []
    said = f"{count} bugs passed the gate and were caught in code review"
    lines = tuple(x.summary[: episodes.MAX_FIELD] for x in rejected)
    return {"escaped_bugs": count}, [Anomaly(6, "escaped-bugs", said, lines)]


def _lists(plan: plan_file.Plan, part: int, scenario: str) -> bool:
    """Whether an `unlock-test` of the scenario counts on the part: the part lists the scenario,
    or no part does, so that it stays visible on every part."""
    holders = [
        n for n in plan_file.part_numbers(plan) if scenario in plan_file.scenario_ids_of(plan, n)
    ]
    return part in holders or not holders


def _is_intervention(item: str, part: int, plan: plan_file.Plan | None) -> bool:
    if plan is not None and item.startswith(approvals.UNLOCK_TEST):
        return _lists(plan, part, item.removeprefix(approvals.UNLOCK_TEST))
    return item.startswith(_INTERVENTIONS) or item == f"{approvals.EXTEND_CAPS}{part}"


def _interventions(s: _Story) -> list[str]:
    """The approvals that count on the part. The plan is read only for an `unlock-test`."""
    given = [g.id for g in s.approved.given]
    unlocks = any(item.startswith(approvals.UNLOCK_TEST) for item in given)
    plan = plan_file.parse(s.plan_text) if unlocks else None
    return [item for item in given if _is_intervention(item, s.part, plan)]


def _check_interventions(s: _Story) -> _Found:
    found = _interventions(s)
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


def _turns(s: _Story) -> tuple[list[tuple[records.Event, float]], list[records.Event]]:
    """(each closed subagent turn with its seconds, each start no stop followed), as `_pairs`
    pairs them."""
    closed, crashed = _pairs(s.events)
    return [(start, stop.at - start.at) for start, stop in closed], crashed


def _slow_turns(closed: list[tuple[records.Event, float]], limit: float) -> list[Anomaly]:
    said = "turn took {:.0f}s, more than maxSubagentSec {:g}"
    return [
        Anomaly(10, "slow-subagent", f"{_who(e)} {said.format(t, limit)}", subject=_who(e))
        for e, t in closed
        if t > limit
    ]


def _crashes(crashed: list[records.Event]) -> list[Anomaly]:
    said = "started and never stopped"
    return [
        Anomaly(10, "subagent-crash", f"{_who(e)} {e.agent_id or '-'} {said}", subject=_who(e))
        for e in crashed
    ]


def _respawns(s: _Story, limit: int) -> list[Anomaly]:
    spawns = Counter(_who(e) for e in _of(s, "start"))
    said = "times, more than maxRoleRespawns"
    return [
        Anomaly(10, "role-respawns", f"{who} started {n} {said} {limit}", subject=who)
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


def _clock_unmeasured(clock: state.Clock) -> tuple[str, ...]:
    missing: list[str] = []
    if clock.seconds == 0 and not clock.running:
        missing.append("duration_s")
    if clock.token_counts == 0:
        missing.append("tokens")
    return tuple(missing)


def _unmeasured(s: _Story) -> tuple[str, ...]:
    hooks = ("denials", "failures") if s.receipts_mode == "agent" and not s.events else ()
    return (*_clock_unmeasured(s.clock), *hooks)


def analyze(root: Path, settings: Config, part: int | None = None) -> Report:
    """The retrospective of the part (the plan's first part when None) of HEAD's story."""
    branch, number = story.key(root, part)
    s = _gather(root, settings, branch, number)
    found = [check(s) for check in _CHECKS]
    facts = {key: value for f, _ in found for key, value in f.items()}
    head = git_ops.git("rev-parse", "HEAD", cwd=root).strip()
    anomalies = tuple(a for _, al in found for a in al)
    candidates, notes = lint_candidates.rank(root, settings, episodes.read_all(root))
    alerts = repo_memory.churn_alerts_for(root)
    return Report(branch, number, head, facts, anomalies, candidates, notes, alerts, _unmeasured(s))


def signature(anomaly: Anomaly) -> str:
    """The anomaly as its repo-level episode records it: metric, key and subject, never a count,
    so a rerun at a higher count and another story with the same anomaly read alike."""
    subject = f" {anomaly.subject}" if anomaly.subject else ""
    return f"retro {anomaly.metric}:{anomaly.key}{subject}"[: episodes.MAX_FIELD]


def _is_logged(x: Entry) -> TypeGuard[Episode]:
    return isinstance(x, Episode) and (x.role, x.task, x.outcome) == (
        "orchestrator",
        "retro",
        "pass",
    )


def _log(root: Path, report: Report, anomaly: Anomaly, max_repeats: int) -> None:
    why = anomaly.message[: episodes.MAX_FIELD]
    where = (state.now(), report.branch, report.part, "orchestrator", "retro")
    episodes.add_episode(
        root, Episode(*where, signature(anomaly), "pass", why, report.head), max_repeats
    )


def _dedup_and_log(root: Path, report: Report, max_repeats: int) -> tuple[Anomaly, ...]:
    """The anomalies whose signature no retro of any story of the repository proposed before,
    each logged now as proposed."""
    seen = {x.tried for x in episodes.read_all(root) if _is_logged(x)}
    new: list[Anomaly] = []
    for anomaly in report.anomalies:
        if signature(anomaly) not in seen:
            seen.add(signature(anomaly))
            new.append(anomaly)
            _log(root, report, anomaly, max_repeats)
    return tuple(new)


class Issue(NamedTuple):
    title: str
    body: str


def _bullets(anomaly: Anomaly) -> list[str]:
    said = f"- **Metric {anomaly.metric} · {anomaly.key}:** {anomaly.message}"
    return [said, *(f"  - {line}" for line in anomaly.evidence)]


def format_issue(report: Report, new: Sequence[Anomaly], trend: retro_ledger.Trend) -> Issue:
    """A GitHub issue for the user to file: the new anomalies with their numbers and records,
    the trend against other story parts and the signatures that keep it from being proposed
    again."""
    keys = ", ".join(sorted({a.key for a in new}))
    where = f"`{report.branch}` part {report.part} at `{report.head[:12]}`"
    body = [f"The retro of {where} found anomalies no earlier retro proposed.", ""]
    body += ["## Anomalies", "", *chain.from_iterable(_bullets(a) for a in new), ""]
    body += ["## Trend", "", *retro_ledger.lines(trend), "", "## Signatures", ""]
    body += [f"- `{name}`" for name in sorted({signature(a) for a in new})]
    return Issue(f"Harness retro: {keys} on {report.branch} part {report.part}", "\n".join(body))


def add_arguments(parser: ArgumentParser, part_type: Callable[[str], int]) -> None:
    parser.add_argument("--part", type=part_type, help="the part to audit (default: the first)")
    parser.add_argument(
        "--json", action="store_true", help="print one JSON object instead of the report"
    )


def _number(facts: Mapping[str, Fact], key: str) -> float:
    value = facts.get(key)
    return float(value) if isinstance(value, int | float) else 0.0


def _entry(report: Report) -> retro_ledger.RetroEntry:
    def n(key: str) -> int:
        return int(_number(report.facts, key))

    where = (state.now(), report.branch, report.part, report.head)
    counts = (n("attempts"), n("tokens"), n("denials"), n("tool_failures"))
    keys = tuple(a.key for a in report.anomalies)
    seconds = _number(report.facts, "working_s")
    return retro_ledger.RetroEntry(
        *where, seconds, *counts, n("escaped_bugs"), n("diff_lines"), keys, report.unmeasured
    )


def _report_lines(report: Report) -> list[str]:
    if not report.anomalies:
        return ["PASS retro: no anomalies"]
    found = f"{len(report.anomalies)} anomalies on {report.branch} part {report.part}"
    lines = [f"retro: {found} at {report.head[:12]}"]
    for a in report.anomalies:
        lines += [f"  metric {a.metric} {a.key}: {a.message}", *(f"    {e}" for e in a.evidence)]
    return lines


def _candidate_line(c: lint_candidates.Candidate) -> str:
    e = c.evidence
    said = f"score {c.score}; {e.count} items; stories {', '.join(e.stories)}"
    said += f"; checks {', '.join(e.checks) or 'none'}"
    return f"{c.rank}. [{c.tool}] {c.rule_id} — {c.summary} ({said}) — {c.rationale}"


def format_candidates(
    candidates: Sequence[lint_candidates.Candidate], notes: Sequence[str]
) -> list[str]:
    """The advisory Metric 11 block: each candidate by rank, or none, then each note."""
    lines = [CANDIDATES_HEADING] if candidates else ["Lint-rule candidates: none"]
    return lines + [f"  {_candidate_line(c)}" for c in candidates] + list(notes)


def _churn_lines(alerts: Sequence[repo_memory.ChurnAlert]) -> list[str]:
    return [alert.message for alert in alerts]


def _churn_json(alerts: Sequence[repo_memory.ChurnAlert]) -> list[dict[str, object]]:
    return [alert.to_dict() for alert in alerts]


def _text(report: Report, trend: retro_ledger.Trend, issue: Issue | None) -> str:
    lines = _report_lines(report) + format_candidates(report.candidates, report.candidate_notes)
    lines += retro_ledger.lines(trend) + _churn_lines(report.churn_alerts)
    if issue is not None:
        lines += ["GitHub issue draft, not filed:", f"title: {issue.title}", issue.body]
    elif report.anomalies:
        lines.append("every anomaly was proposed before by a retro of this repository")
    return "\n".join(lines)


def _anomaly_json(a: Anomaly) -> dict[str, object]:
    said = {"metric": a.metric, "key": a.key, "message": a.message, "evidence": list(a.evidence)}
    return {**said, "subject": a.subject, "signature": signature(a)}


def _json(
    report: Report, trend: retro_ledger.Trend, new: Sequence[Anomaly], issue: Issue | None
) -> str:
    metrics = {
        k: {"current": t.current, "priorMean": t.mean, "delta": t.delta}
        for k, t in trend.metrics.items()
    }
    where = {"branch": report.branch, "part": report.part, "head": report.head}
    return json.dumps(
        {
            **where,
            "facts": dict(report.facts),
            "anomalies": [_anomaly_json(a) for a in report.anomalies],
            "newAnomalies": [signature(a) for a in new],
            "trend": {"priorParts": trend.prior_parts, "metrics": metrics},
            "issue": issue._asdict() if issue else None,
            "lintCandidates": [c.to_dict() for c in report.candidates],
            "lintCandidateNotes": list(report.candidate_notes),
            "churnAlerts": _churn_json(report.churn_alerts),
        }
    )


def _episodes_dirty(root: Path) -> bool:
    return EPISODES_REL in git_ops.uncommitted(root)


def _base_next(issue: Issue | None, report: Report) -> str:
    if not report.candidates:
        return ISSUE_NEXT if issue else DONE_NEXT
    return f"{ISSUE_NEXT}; {CANDIDATES_NEXT}" if issue else CANDIDATES_NEXT


def _next(issue: Issue | None, report: Report, memory_dirty: bool = False) -> str:
    """What the orchestrator does next. Lint-rule candidates go to the user, never to a config."""
    base = _base_next(issue, report)
    return f"{base}; {MEMORY_NEXT}" if memory_dirty else base


def _safe_compact(root: Path, branch: str, part: int) -> str | None:
    try:
        repo_memory.compact(root, branch=branch, part=part, merge_existing=True)
    except (UsageError, OSError) as err:
        return f"warning: could not compact {EPISODES_REL}: {err}"
    return None


def run(args: Namespace) -> tuple[int, str]:
    """Audit the part, record it in the trend ledger and draft an issue for what is new. It
    exits 0 whatever it finds and never runs `gh` or a linter: only the user decides to file the
    issue or to add a lint rule."""
    root = config.repo_root()
    settings = caps.committed(root).settings
    report = analyze(root, settings, args.part)
    entry = _entry(report)
    trend = retro_ledger.trend(entry, retro_ledger.entries(root))
    retro_ledger.record(root, entry)
    new = _dedup_and_log(root, report, settings.memory.max_repeats)
    warn = _safe_compact(root, report.branch, report.part)
    issue = format_issue(report, new, trend) if new else None
    out = _json(report, trend, new, issue) if args.json else _text(report, trend, issue)
    print(out, flush=True)
    if warn is not None:
        print(warn, file=sys.stderr, flush=True)
    return EXIT_OK, _next(issue, report, warn is None and _episodes_dirty(root))
