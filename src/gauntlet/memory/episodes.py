import hashlib
import json
import math
import re
from collections.abc import Iterable, Iterator, Mapping, Sequence
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Self, cast

from gauntlet import git_ops
from gauntlet.core import atomic
from gauntlet.core.config import Memory
from gauntlet.core.errors import UsageError

STORE_FILE, LOCK_FILE, MAX_FIELD = "episodes.jsonl", "episodes.lock", 400
ROLES = ("orchestrator", "planner", "plan-reviewer", "coder", "code-reviewer")
OUTCOMES = ("pass", "fail", "blocked")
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


def store_file(root: Path) -> Path:
    return git_ops.state_dir(root) / STORE_FILE


def _parse(line: str, w: str) -> Episode | Handoff:
    try:
        raw = cast(object, json.loads(line))
    except ValueError as err:
        raise bad(w, f"invalid JSON: {err}") from err
    if (kind := req_obj(raw, w).get("kind")) in ("try", "handoff"):
        return Episode.from_dict(raw, w) if kind == "try" else Handoff.from_dict(raw, w)
    raise bad(w, "field 'kind' must be 'try' or 'handoff'")


def read_all(root: Path) -> list[Episode | Handoff]:
    path = store_file(root)
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except FileNotFoundError:
        return []
    except OSError as err:
        raise bad(str(path), f"cannot read: {err}") from err
    return [_parse(ln, f"{path}:{i}") for i, ln in enumerate(lines, 1) if ln.strip()]


def _same_fail(x: Episode | Handoff, ep: Episode, fp: str) -> bool:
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


def _same_round(x: Episode | Handoff, ho: Handoff) -> bool:
    k = ("plan-reviewer", "changes", ho.branch, ho.approved_hash)
    return isinstance(x, Handoff) and (x.role, x.verdict, x.branch, x.approved_hash) == k


def add_handoff(root: Path, handoff: Handoff, settings: Memory) -> int:
    _arg(handoff.role, tuple(VERDICTS), "role", "receipt")
    _arg(handoff.verdict, VERDICTS[handoff.role], "verdict", "receipt")
    if not _SESSION.fullmatch(handoff.session) or len(handoff.summary) > settings.handoff_chars:
        raise UsageError(f"receipt: invalid session or summary > {settings.handoff_chars} chars")
    path = store_file(root)
    with atomic.exclusive(path.with_name(LOCK_FILE)):
        items = read_all(root)
        with path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(handoff.to_dict(), sort_keys=True) + "\n")
        if (handoff.role, handoff.verdict) != ("plan-reviewer", "changes"):
            return 0
        if (n := 1 + sum(_same_round(x, handoff) for x in items)) >= settings.max_plan_rounds:
            raise StopAsk(f"{n} plan rounds", f"stop and ask the user ({n} rounds)")
        return n


def handoffs(root: Path, branch: str) -> list[Handoff]:
    return [x for x in read_all(root) if isinstance(x, Handoff) and x.branch == branch]


def _reviews(items: Sequence[Episode | Handoff]) -> Iterator[tuple[int, Handoff]]:
    return (
        (i, x) for i, x in enumerate(items) if isinstance(x, Handoff) and x.role == "code-reviewer"
    )


def _answered(items: Sequence[Episode | Handoff]) -> set[int]:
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


def verified(items: Iterable[Episode | Handoff]) -> list[Episode | Handoff]:
    """The items, in order, without each Review a Verifier answered: a code-reviewer `changes`
    receipt awaits the next code-reviewer receipt of its branch, part and head, its Verifier,
    which is never awaited itself and alone speaks for the round. So two unverified `changes`
    receipts at one head count once, and a `changes` receipt nobody answered stays."""
    found = list(items)
    answered = _answered(found)
    return [x for i, x in enumerate(found) if i not in answered]


def _format_item(x: Episode | Handoff) -> str:
    if isinstance(x, Episode):
        why = f" — {x.reason}" if x.reason else ""
        return f"[try p{x.part} {x.task or '-'} {x.role} {x.outcome}] {x.tried}{why}"
    return f"[handoff p{x.part} {x.role} {x.verdict} {x.session}] {x.summary}"


def digest(items: Sequence[Episode | Handoff], limit: int) -> list[str]:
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
