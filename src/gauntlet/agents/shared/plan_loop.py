"""Read-only proof that a plan went through its loop: planned, reviewed twice, and answered."""

import hashlib
import math
from collections.abc import Mapping, Sequence
from pathlib import Path

from gauntlet.agents.shared import records
from gauntlet.agents.shared.records import Event, Install
from gauntlet.core import caps
from gauntlet.memory.episodes import Handoff

REVIEWERS = 2
_PLANNER, _REVIEWER = "gauntlet-planner", "gauntlet-plan-reviewer"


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
