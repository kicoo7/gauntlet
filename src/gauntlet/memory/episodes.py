import hashlib
import json
import math
import re
from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from contextlib import suppress
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Self, TypeGuard, cast

from gauntlet.core import atomic, git_ops, spike, state
from gauntlet.core.config import Memory
from gauntlet.core.errors import UsageError

STORE_FILE, LOCK_FILE, MAX_FIELD = "episodes.jsonl", "episodes.lock", 400
ROLES = ("orchestrator", "planner", "plan-reviewer", "coder", "code-reviewer")
OUTCOMES = ("pass", "fail", "blocked")
SPIKE_OUTCOMES = ("verified", "aborted")
VERDICTS: Mapping[str, tuple[str, ...]] = {
    "planner": ("done", "blocked"),
    "plan-reviewer": ("approved", "changes"),
    "coder": ("done", "blocked", "plan-blocker"),
    "code-reviewer": ("approved", "changes", "plan-blocker"),
}
_SESSION = re.compile(r"[A-Za-z0-9._:-]{1,100}")


class StopAsk(Exception):
    def __init__(self, message: str, next_step: str) -> None:
        super().__init__(message)
        self.next_step = next_step


def bad(where: str, problem: str) -> UsageError:
    return UsageError(f"{where}: {problem}", f"stop and ask the user: fix or remove {where}")


def req_obj(val: object, w: str) -> Mapping[str, object]:
    if not isinstance(val, dict):
        raise bad(w, "record must be a JSON object")
    return cast(Mapping[str, object], val)


def req_str(o: Mapping[str, object], k: str, w: str, empty: bool = False) -> str:
    if not isinstance(v := o.get(k), str) or (not empty and not v):
        raise bad(w, f"field '{k}' must be a string")
    return v


def _opt(o: Mapping[str, object], k: str, w: str) -> str | None:
    if (v := o.get(k)) is not None and not isinstance(v, str):
        raise bad(w, f"field '{k}' must be a string or null")
    return v


def req_num(o: Mapping[str, object], k: str, w: str) -> float:
    if isinstance(v := o.get(k), bool) or not isinstance(v, int | float) or not math.isfinite(v):
        raise bad(w, f"field '{k}' invalid number")
    return float(v)


def req_part(o: Mapping[str, object], k: str, w: str) -> int:
    if isinstance(v := o.get(k), bool) or not isinstance(v, int) or v < 1:
        raise bad(w, f"field '{k}' must be an int >= 1")
    return v


def _one(v: str, allowed: Sequence[str], k: str, w: str) -> str:
    if v not in allowed:
        raise bad(w, f"field '{k}' must be one of {', '.join(allowed)}")
    return v


def _arg(v: str, allowed: Sequence[str], k: str, w: str) -> None:
    if v not in allowed:
        raise UsageError(f"{w}: {k} must be one of {', '.join(allowed)}")


@dataclass(frozen=True)
class Episode:
    at: float
    branch: str
    part: int
    role: str
    task: str | None
    tried: str
    outcome: str
    reason: str
    head: str

    def fingerprint(self) -> str:
        return hashlib.sha256(" ".join(self.tried.lower().split()).encode()).hexdigest()

    def to_dict(self) -> dict[str, object]:
        return {"v": 1, "kind": "try", **asdict(self)}

    @classmethod
    def from_dict(cls, value: object, w: str) -> Self:
        o = req_obj(value, w)
        b, r, tr, o2, h = (req_str(o, k, w) for k in ("branch", "role", "tried", "outcome", "head"))
        r, o2 = _one(r, ROLES, "role", w), _one(o2, OUTCOMES, "outcome", w)
        at, p = req_num(o, "at", w), req_part(o, "part", w)
        return cls(at, b, p, r, _opt(o, "task", w), tr, o2, req_str(o, "reason", w, True), h)


@dataclass(frozen=True)
class Handoff:
    at: float
    branch: str
    part: int
    role: str
    verdict: str
    session: str
    summary: str
    head: str
    plan_hash: str | None
    approved_hash: str | None

    def to_dict(self) -> dict[str, object]:
        d = asdict(self)
        d["planHash"], d["approvedHash"] = d.pop("plan_hash"), d.pop("approved_hash")
        return {"v": 1, "kind": "handoff", **d}

    @classmethod
    def from_dict(cls, value: object, w: str) -> Self:
        o = req_obj(value, w)
        b, r, v, s, h = (req_str(o, k, w) for k in ("branch", "role", "verdict", "session", "head"))
        _one(v, VERDICTS[_one(r, tuple(VERDICTS), "role", w)], "verdict", w)
        if not _SESSION.fullmatch(s):
            raise bad(w, "field 'session' invalid")
        at, p, ph, ah = (
            req_num(o, "at", w),
            req_part(o, "part", w),
            _opt(o, "planHash", w),
            _opt(o, "approvedHash", w),
        )
        return cls(at, b, p, r, v, s, req_str(o, "summary", w, True), h, ph, ah)


@dataclass(frozen=True)
class SpikeEpisode:
    at: float
    branch: str
    part: int
    slug: str
    outcome: str
    summary: str
    head: str

    def to_dict(self) -> dict[str, object]:
        return {"v": 1, "kind": "spike", **asdict(self)}

    @classmethod
    def from_dict(cls, value: object, w: str) -> Self:
        o = req_obj(value, w)
        b, sl, oc, su, h = (
            req_str(o, k, w) for k in ("branch", "slug", "outcome", "summary", "head")
        )
        oc = _one(oc, SPIKE_OUTCOMES, "outcome", w)
        at, p = req_num(o, "at", w), req_part(o, "part", w)
        return cls(at, b, p, sl, oc, su, h)


type Entry = Episode | Handoff | SpikeEpisode

_PARSERS: Mapping[str, Callable[[object, str], Entry]] = {
    "try": Episode.from_dict,
    "handoff": Handoff.from_dict,
    "spike": SpikeEpisode.from_dict,
}


def store_file(root: Path) -> Path:
    return git_ops.state_dir(root) / STORE_FILE


def _parse(line: str, w: str) -> Entry:
    try:
        raw = cast(object, json.loads(line))
    except ValueError as err:
        raise bad(w, f"invalid JSON: {err}") from err
    kind = req_obj(raw, w).get("kind")
    if isinstance(kind, str) and (parser := _PARSERS.get(kind)) is not None:
        return parser(raw, w)
    raise bad(w, "field 'kind' must be 'try', 'handoff', or 'spike'")


def read_all(root: Path) -> list[Entry]:
    path = store_file(root)
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except FileNotFoundError:
        return []
    except OSError as err:
        raise bad(str(path), f"cannot read: {err}") from err
    return [_parse(ln, f"{path}:{i}") for i, ln in enumerate(lines, 1) if ln.strip()]


def _same_fail(x: Entry, ep: Episode, fp: str) -> bool:
    k = ("fail", ep.branch, ep.part, ep.task)
    return (
        isinstance(x, Episode)
        and (x.outcome, x.branch, x.part, x.task) == k
        and x.fingerprint() == fp
    )


def _check_repeat(root: Path, ep: Episode, max_repeats: int) -> None:
    if (
        ep.outcome == "fail"
        and (n := sum(_same_fail(x, ep, ep.fingerprint()) for x in read_all(root))) >= max_repeats
    ):
        m = f"stop and ask the user: '{ep.tried}' failed {n} times on {ep.task or ep.part}"
        raise StopAsk(m, f"{m}; offer another approach or fresh Coder")


def add_episode(root: Path, episode: Episode, max_repeats: int) -> None:
    _arg(episode.role, ROLES, "role", "episode")
    _arg(episode.outcome, OUTCOMES, "outcome", "episode")
    if (
        not episode.tried.strip()
        or len(episode.tried) > MAX_FIELD
        or len(episode.reason) > MAX_FIELD
    ):
        raise UsageError(f"episode: tried/reason exceeds {MAX_FIELD} chars")
    path = store_file(root)
    with atomic.exclusive(path.with_name(LOCK_FILE)):
        _check_repeat(root, episode, max_repeats)
        with path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(episode.to_dict(), sort_keys=True) + "\n")


def is_gate_failure(entry: Entry) -> TypeGuard[Episode]:
    return isinstance(entry, Episode) and (entry.role, entry.task, entry.outcome) == (
        "coder",
        "gate",
        "fail",
    )


def _has_gate_failure(items: Sequence[Entry], key: tuple[str, int, str, str]) -> bool:
    return any(is_gate_failure(x) and (x.branch, x.part, x.head, x.tried) == key for x in items)


def log_gate_failure(
    root: Path,
    branch: str,
    part: int,
    head: str,
    failed_names: Sequence[str],
    reason: str,
) -> None:
    if not failed_names:
        return
    tried = f"gate failed: {', '.join(failed_names)}"[:MAX_FIELD]
    why = " ".join(reason.split())[:MAX_FIELD]
    ep = Episode(state.now(), branch, part, "coder", "gate", tried, "fail", why, head)
    key = (branch, part, head, tried)
    with suppress(UsageError, OSError):
        path = store_file(root)
        with atomic.exclusive(path.with_name(LOCK_FILE)):
            if not _has_gate_failure(read_all(root), key):
                with path.open("a", encoding="utf-8") as fh:
                    fh.write(json.dumps(ep.to_dict(), sort_keys=True) + "\n")


def plan_rounds(entries: Iterable[Entry], branch: str, cycle: str | None) -> list[list[Handoff]]:
    """The plan-reviewer receipts of `branch` in the approval cycle `cycle`, one list for each
    plan hash reviewed, in order of first receipt. One without a plan hash is its own round."""
    rounds: dict[str, list[Handoff]] = {}
    key = ("plan-reviewer", branch, cycle)
    for i, x in enumerate(entries):
        if isinstance(x, Handoff) and (x.role, x.branch, x.approved_hash) == key:
            rounds.setdefault(x.plan_hash or f"#{i}", []).append(x)
    return list(rounds.values())


def add_handoff(root: Path, handoff: Handoff, settings: Memory) -> int:
    _arg(handoff.role, tuple(VERDICTS), "role", "receipt")
    _arg(handoff.verdict, VERDICTS[handoff.role], "verdict", "receipt")
    if not _SESSION.fullmatch(handoff.session) or len(handoff.summary) > settings.handoff_chars:
        raise UsageError(f"receipt: invalid session or summary > {settings.handoff_chars} chars")
    path = store_file(root)
    with atomic.exclusive(path.with_name(LOCK_FILE)):
        items = [*read_all(root), handoff]
        with path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(handoff.to_dict(), sort_keys=True) + "\n")
        if (handoff.role, handoff.verdict) != ("plan-reviewer", "changes"):
            return 0
        n = len(plan_rounds(items, handoff.branch, handoff.approved_hash))
        if n >= settings.max_plan_rounds:
            raise StopAsk(f"{n} plan rounds", f"stop and ask the user ({n} rounds)")
        return n


def validate_spike_summary(summary: str, settings: Memory) -> None:
    if not summary.strip() or len(summary) > settings.handoff_chars:
        raise UsageError(f"spike: summary must be non-empty and <= {settings.handoff_chars} chars")


def add_spike(root: Path, item: SpikeEpisode, settings: Memory) -> None:
    spike.validate_slug(item.slug)
    _arg(item.outcome, SPIKE_OUTCOMES, "outcome", "spike")
    validate_spike_summary(item.summary, settings)
    path = store_file(root)
    with atomic.exclusive(path.with_name(LOCK_FILE)), path.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(item.to_dict(), sort_keys=True) + "\n")


def handoffs(root: Path, branch: str) -> list[Handoff]:
    return [x for x in read_all(root) if isinstance(x, Handoff) and x.branch == branch]


def _reviews(items: Sequence[Entry]) -> Iterator[tuple[int, Handoff]]:
    return (
        (i, x) for i, x in enumerate(items) if isinstance(x, Handoff) and x.role == "code-reviewer"
    )


def _answered(items: Sequence[Entry]) -> set[int]:
    """The positions of the Review receipts a Verifier answered."""
    awaiting: dict[tuple[str, int, str], int] = {}
    answered: set[int] = set()
    for i, x in _reviews(items):
        key = (x.branch, x.part, x.head)
        if key in awaiting:
            answered.add(awaiting.pop(key))
        elif x.verdict == "changes":
            awaiting[key] = i
    return answered


def verified(items: Iterable[Entry]) -> list[Entry]:
    """The items, in order, without each Review a Verifier answered: a code-reviewer `changes`
    receipt awaits the next code-reviewer receipt of its branch, part and head, its Verifier,
    which is never awaited itself and alone speaks for the round. So two unverified `changes`
    receipts at one head count once, and a `changes` receipt nobody answered stays."""
    found = list(items)
    answered = _answered(found)
    return [x for i, x in enumerate(found) if i not in answered]


def _format_item(x: Entry) -> str:
    if isinstance(x, Episode):
        why = f" — {x.reason}" if x.reason else ""
        return f"[try p{x.part} {x.task or '-'} {x.role} {x.outcome}] {x.tried}{why}"
    if isinstance(x, SpikeEpisode):
        return f"[spike p{x.part} {x.slug} {x.outcome}] {x.summary}"
    return f"[handoff p{x.part} {x.role} {x.verdict} {x.session}] {x.summary}"


def digest(items: Sequence[Entry], limit: int) -> list[str]:
    kept, used = cast(list[str], []), 0
    for x in reversed(items):
        ln = _format_item(x)
        if not kept and len(ln) > limit:
            return [ln[:limit]]
        if used + len(ln) + bool(kept) > limit:
            break
        used += len(ln) + bool(kept)
        kept.append(ln)
    return kept
