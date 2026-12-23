"""Read-only proof that a plan went through its loop: planned, reviewed twice, and answered."""

import hashlib
import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from pathlib import Path

from gauntlet.agents.shared import records
from gauntlet.agents.shared.records import Event, Install
from gauntlet.core import approvals, caps, git_ops, spike
from gauntlet.core.config import Memory
from gauntlet.gate.protocol import plan_sections
from gauntlet.gate.protocol.plan import Plan
from gauntlet.gate.protocol.plan_sections import Row
from gauntlet.memory import episodes
from gauntlet.memory.episodes import Handoff, SpikeEpisode

REVIEWERS = 2
_PLANNER, _REVIEWER = "gauntlet-planner", "gauntlet-plan-reviewer"
_SPIKE_STATES = ("verified", "override", "missing")


@dataclass(frozen=True)
class Status:
    """What the records prove about one plan. `spikes` maps each boundary slug, in boundary
    order, to `verified`, `override` or `missing`; the loop is proven without `problems`."""

    plan_hash: str
    mode: str
    rounds: int
    max_rounds: int
    spikes: Mapping[str, str]
    reviewers: tuple[str, ...]
    ledger: tuple[Row, ...]
    problems: tuple[str, ...]


@dataclass(frozen=True)
class _Evidence:
    handoffs: tuple[Handoff, ...]
    outcomes: Mapping[str, str]
    events: tuple[Event, ...]
    active: tuple[str, ...]
    approved_hash: str | None
    approved: frozenset[str]


def receipts_mode(root: Path) -> str:
    """`hooks` once `install-agents` ran in the clone, else what the committed config says."""
    if records.read_install(root) is not None:
        return "hooks"
    return caps.committed(root).settings.protocol.receipts


def _changed_file(files: Mapping[str, str]) -> str | None:
    for path, expected in files.items():
        try:
            digest = hashlib.sha256(Path(path).read_bytes()).hexdigest()
        except OSError:
            return path
        if digest != expected:
            return path
    return None


def install_problem(install: Install | None, settings: Sequence[Path]) -> str | None:
    """Why the hooks cannot vouch for a review; None when they are installed and unchanged."""
    if install is None:
        return "run gauntlet-next install-agents in this clone"
    if disabled := records.hooks_disabled(settings):
        return f"hooks are disabled in {disabled}"
    if records.hooks_digest(Path(install.settings_file), install.command) != install.hooks:
        return f"installed hooks changed in {install.settings_file}"
    changed = _changed_file(install.files)
    return f"installed agent file changed: {changed}" if changed else None


def _receipts(
    handoffs: Sequence[Handoff], role: str, verdict: str, plan_hash: str
) -> list[Handoff]:
    key = (role, verdict, plan_hash)
    return [h for h in handoffs if (h.role, h.verdict, h.plan_hash) == key]


def agent_reviewers(handoffs: Sequence[Handoff], plan_hash: str) -> list[str]:
    """The sessions that approved the plan hash and never planned, by first approval."""
    planners = {h.session for h in handoffs if h.role == "planner"}
    approved = _receipts(handoffs, "plan-reviewer", "approved", plan_hash)
    return list(dict.fromkeys(h.session for h in approved if h.session not in planners))


def _stops(events: Sequence[Event], agent_type: str, plan_hash: str) -> list[Event]:
    key = ("stop", agent_type, plan_hash)
    return [e for e in events if (e.kind, e.agent_type, e.plan_hash) == key]


def _said(events: Sequence[Event], verdict: str, plan_hash: str) -> list[str]:
    """The agent ids with this plan-reviewer verdict on the plan hash, each once."""
    key = ("receipt", "plan-reviewer", verdict, plan_hash)
    found = (e.agent_id for e in events if (e.kind, e.role, e.verdict, e.plan_hash) == key)
    return list(dict.fromkeys(agent_id for agent_id in found if agent_id))


def _since_planned(events: Sequence[Event], plan_hash: str) -> list[Event]:
    """The events from the first planner stop on the plan hash on; none without that stop."""
    start = min((e.at for e in _stops(events, _PLANNER, plan_hash)), default=math.inf)
    return [e for e in events if e.at >= start]


def _other_roles(events: Sequence[Event]) -> set[str | None]:
    return {e.agent_id for e in events if e.agent_type not in (None, _REVIEWER)}


def host_reviewers(events: Sequence[Event], plan_hash: str) -> list[str]:
    """The agent ids the host saw run only as plan reviewers, approve the plan hash and stop on
    it, all after it was planned."""
    since = _since_planned(events, plan_hash)
    stopped = {e.agent_id for e in _stops(since, _REVIEWER, plan_hash)} - _other_roles(events)
    return [agent_id for agent_id in _said(since, "approved", plan_hash) if agent_id in stopped]


def changes_on(handoffs: Sequence[Handoff], events: Sequence[Event], plan_hash: str) -> list[str]:
    """Every session and agent id that recorded plan-reviewer `changes` on the plan hash. No
    later approval withdraws one: only an edit, which gives a new hash, does."""
    sessions = [h.session for h in _receipts(handoffs, "plan-reviewer", "changes", plan_hash)]
    return list(dict.fromkeys([*sessions, *_said(events, "changes", plan_hash)]))


def _entries(
    root: Path, names: Sequence[str], branch: str
) -> tuple[tuple[Handoff, ...], dict[str, str]]:
    """The receipts of the branches, all given as `branch`, and each spike's latest outcome."""
    mine = [x for x in episodes.read_all(root) if x.branch in names]
    handoffs = tuple(replace(x, branch=branch) for x in mine if isinstance(x, Handoff))
    return handoffs, _outcomes([x for x in mine if isinstance(x, SpikeEpisode)])


def _outcomes(spikes: Sequence[SpikeEpisode]) -> dict[str, str]:
    return {x.slug: x.outcome for x in spikes}


def _active(root: Path, names: Sequence[str]) -> tuple[str, ...]:
    found = (r.slug for name in names for r in spike.active_for_branch(root, name))
    return tuple(dict.fromkeys(found))


def _approved(root: Path, names: Sequence[str]) -> tuple[str | None, frozenset[str]]:
    """The approved plan hash, that of the first branch with one, and every approved item."""
    given = [approvals.load(root, name) for name in names]
    plan_hash = next((a.plan_hash for a in given if a.plan_hash), None)
    return plan_hash, frozenset[str]().union(*(a.items for a in given))


def _evidence(root: Path, branch: str) -> _Evidence:
    """The records of HEAD's branch and of `branch`, so a renamed branch keeps its proof."""
    names = [name for name in (git_ops.current_branch(root), branch) if name]
    handoffs, outcomes = _entries(root, names, branch)
    events = tuple(e for e in records.events(root) if e.branch in names)
    return _Evidence(handoffs, outcomes, events, _active(root, names), *_approved(root, names))


def _planned(done: Sequence[Handoff]) -> list[str]:
    return [] if done else ["no planner 'done' receipt on this plan hash"]


def _round_count(rounds: int, limit: int) -> list[str]:
    if 1 <= rounds <= limit:
        return []
    return [f"{rounds} plan review rounds recorded for this approval, not 1 to {limit}"]


def _install(root: Path, mode: str) -> list[str]:
    if mode != "hooks":
        return []
    problem = install_problem(records.read_install(root), records.settings_files(root))
    return [problem] if problem else []


def _reviewed(reviewers: Sequence[str], changes: Sequence[str]) -> list[str]:
    n, again = len(reviewers), "edit the plan, then review it again"
    few = f"{n} of {REVIEWERS} plan-reviewer approvals on this plan hash"
    asked = [f"{who} recorded changes on this plan hash: {again}" for who in changes]
    return [few, *asked] if n < REVIEWERS else asked


def _asked(reviews: Sequence[Handoff], plan_hash: str) -> bool:
    return reviews[0].plan_hash != plan_hash and any(h.verdict == "changes" for h in reviews)


def _unanswered(
    rounds: Sequence[Sequence[Handoff]], plan_hash: str, ledger: Sequence[Row]
) -> list[str]:
    asked = {k for k, reviews in enumerate(rounds, 1) if _asked(reviews, plan_hash)}
    left = sorted(asked - {row.round for row in ledger})
    return [f"round {k} asked for changes but the ledger has no row R{k}-<n>" for k in left]


def _spike_state(slug: str, ev: _Evidence) -> str:
    if ev.outcomes.get(slug) == "verified":
        return "verified"
    return "override" if f"no-spike:{slug}" in ev.approved else "missing"


def _with_state(spikes: Mapping[str, str], state: str) -> list[str]:
    return [slug for slug, found in spikes.items() if found == state]


def _spiked(active: Sequence[str], spikes: Mapping[str, str]) -> list[str]:
    left = [f"spike '{s}' is active: run gauntlet-next spike finish {s}" for s in active]
    missing = _with_state(spikes, "missing")
    return [*left, *(f"spike '{s}' has no verified episode [no-spike:{s}]" for s in missing)]


def status(root: Path, branch: str, plan: Plan, memory: Memory) -> Status:
    """Check every rule of the plan loop on the records of the story; it writes nothing."""
    ev, digest, mode = _evidence(root, branch), plan.content_hash, receipts_mode(root)
    done = _receipts(ev.handoffs, "planner", "done", digest)
    cycle = done[-1].approved_hash if done else ev.approved_hash
    rounds = episodes.plan_rounds(ev.handoffs, branch, cycle)
    count, limit = len(rounds), memory.max_plan_rounds
    by_host, by_agent = host_reviewers(ev.events, digest), agent_reviewers(ev.handoffs, digest)
    reviewers = tuple(by_host if mode == "hooks" else by_agent)
    ledger, slugs = plan_sections.ledger(plan), [b.spike for b in plan_sections.boundaries(plan)]
    spikes = {slug: _spike_state(slug, ev) for slug in dict.fromkeys(slugs)}
    problems = (
        *plan_sections.missing(plan),
        *plan_sections.problems(plan),
        *_planned(done),
        *_round_count(count, limit),
        *_install(root, mode),
        *_reviewed(reviewers, changes_on(ev.handoffs, ev.events, digest)),
        *_unanswered(rounds, digest, ledger),
        *_spiked(ev.active, spikes),
    )
    return Status(digest, mode, count, limit, spikes, reviewers, ledger, problems)


def _spike_line(spikes: Mapping[str, str]) -> str:
    found = ((state, _with_state(spikes, state)) for state in _SPIKE_STATES)
    return ", ".join(f"{state} ({', '.join(slugs)})" for state, slugs in found if slugs) or "none"


def proof(status: Status) -> str:
    """The Plan Loop Proof Summary. An open ledger row is a problem, never a count."""
    named = [f"{who} ({status.mode})" for who in status.reviewers]
    shown = enumerate([*named, "-", "-"][:REVIEWERS], 1)
    closed = sum(row.status == "CLOSED" for row in status.ledger)
    lines = (
        "Plan Loop Proof Summary",
        f"planHash: {status.plan_hash}",
        f"rounds: {status.rounds}/{status.max_rounds}",
        f"spike: {_spike_line(status.spikes)}",
        *(f"reviewer #{n}: {who}" for n, who in shown),
        f"ledger: {len(status.ledger) - closed} addressed, {closed} closed, 0 open",
    )
    return "\n  ".join(lines)
