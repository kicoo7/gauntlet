"""The cross-story trend ledger of `gauntlet-next retro`: one row per (branch, part, head) in
`<git-common-dir>/gauntlet/retro.jsonl`. A rerun at the same commit replaces its row, so reruns
never weigh twice, and each part is compared with the latest row of every other story part."""

import json
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from statistics import fmean
from typing import NamedTuple, Self, cast

from gauntlet.core import atomic, git_ops
from gauntlet.memory.episodes import bad, req_num, req_obj, req_part, req_str

LEDGER_FILE, LOCK_FILE = "retro.jsonl", "retro.lock"
METRICS = (
    "duration_s",
    "attempts",
    "tokens",
    "denials",
    "failures",
    "escaped_bugs",
    "diff_lines",
    "anomalies",
)
_COUNTS = (
    ("attempts", "attempts"),
    ("tokens", "tokens"),
    ("denials", "denials"),
    ("failures", "failures"),
    ("escaped_bugs", "escapedBugs"),
    ("diff_lines", "diffLines"),
)


def _count(o: Mapping[str, object], k: str, w: str) -> int:
    if isinstance(v := o.get(k), bool) or not isinstance(v, int) or v < 0:
        raise bad(w, f"field '{k}' must be an int >= 0")
    return v


def _seconds(o: Mapping[str, object], w: str) -> float:
    if (v := req_num(o, "durationS", w)) < 0:
        raise bad(w, "field 'durationS' must be >= 0")
    return v


def _str_list(v: object, k: str, w: str) -> tuple[str, ...]:
    if not isinstance(v, list) or not all(isinstance(x, str) for x in cast(list[object], v)):
        raise bad(w, f"field '{k}' must be a list of strings")
    return tuple(cast(list[str], v))


def _names(o: Mapping[str, object], w: str) -> tuple[str, ...]:
    return _str_list(o.get("anomalies"), "anomalies", w)


def _unmeasured(o: Mapping[str, object], w: str) -> tuple[str, ...]:
    if "unmeasured" not in o:
        return ()
    return _str_list(o["unmeasured"], "unmeasured", w)


@dataclass(frozen=True)
class RetroEntry:
    """What one retro measured for one part at one commit, with the keys of its anomalies."""

    at: float
    branch: str
    part: int
    head: str
    duration_s: float
    attempts: int
    tokens: int
    denials: int
    failures: int
    escaped_bugs: int
    diff_lines: int
    anomalies: tuple[str, ...] = ()
    unmeasured: tuple[str, ...] = ()

    def metrics(self) -> dict[str, float]:
        counts = (self.attempts, self.tokens, self.denials, self.failures)
        values = (self.duration_s, *counts, self.escaped_bugs, self.diff_lines, len(self.anomalies))
        return dict(zip(METRICS, values, strict=True))

    def to_dict(self) -> dict[str, object]:
        where = {"v": 1, "at": self.at, "branch": self.branch, "part": self.part, "head": self.head}
        counts = {name: self.metrics()[key] for key, name in _COUNTS}
        row: dict[str, object] = {
            **where,
            "durationS": self.duration_s,
            **counts,
            "anomalies": list(self.anomalies),
        }
        if self.unmeasured:
            row["unmeasured"] = list(self.unmeasured)
        return row

    @classmethod
    def from_dict(cls, value: object, w: str) -> Self:
        o = req_obj(value, w)
        where = (req_num(o, "at", w), req_str(o, "branch", w), req_part(o, "part", w))
        counts = {key: _count(o, name, w) for key, name in _COUNTS}
        head, seconds = req_str(o, "head", w), _seconds(o, w)
        return cls(
            *where, head, seconds, anomalies=_names(o, w), unmeasured=_unmeasured(o, w), **counts
        )


class TrendLine(NamedTuple):
    current: float | None
    mean: float | None
    delta: float | None


@dataclass(frozen=True)
class Trend:
    """The current part's metrics against the mean of `prior_parts` other story parts."""

    prior_parts: int
    metrics: Mapping[str, TrendLine] = field(default_factory=dict[str, TrendLine])


def ledger_file(root: Path) -> Path:
    return git_ops.state_dir(root) / LEDGER_FILE


def _parse(line: str, w: str) -> RetroEntry:
    try:
        raw = cast(object, json.loads(line))
    except ValueError as err:
        raise bad(w, f"invalid JSON: {err}") from err
    return RetroEntry.from_dict(raw, w)


def entries(root: Path) -> list[RetroEntry]:
    path = ledger_file(root)
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except FileNotFoundError:
        return []
    except (OSError, UnicodeDecodeError) as err:
        raise bad(str(path), f"cannot read: {err}") from err
    return [_parse(ln, f"{path}:{i}") for i, ln in enumerate(lines, 1) if ln.strip()]


def _key(entry: RetroEntry) -> tuple[str, int, str]:
    return entry.branch, entry.part, entry.head


def record(root: Path, entry: RetroEntry) -> None:
    """Add the row, in place of the row of the same (branch, part, head) when there is one."""
    path = ledger_file(root)
    with atomic.exclusive(path.with_name(LOCK_FILE)):
        kept = [e for e in entries(root) if _key(e) != _key(entry)] + [entry]
        atomic.write(path, "".join(json.dumps(e.to_dict(), sort_keys=True) + "\n" for e in kept))


def _latest(current: RetroEntry, history: Sequence[RetroEntry]) -> list[RetroEntry]:
    """The last row of every story part other than the current one."""
    found = {(e.branch, e.part): e for e in history}
    found.pop((current.branch, current.part), None)
    return list(found.values())


def _prior_mean(latest: Sequence[RetroEntry], key: str) -> float | None:
    priors = [e.metrics()[key] for e in latest if key not in e.unmeasured]
    return fmean(priors) if priors else None


def _trend_line(
    current: RetroEntry, now: Mapping[str, float], latest: Sequence[RetroEntry], key: str
) -> TrendLine:
    cur = None if key in current.unmeasured else now[key]
    mean = _prior_mean(latest, key)
    delta = None if cur is None or mean is None else cur - mean
    return TrendLine(cur, mean, delta)


def trend(current: RetroEntry, history: Sequence[RetroEntry]) -> Trend:
    """Compare with the latest row of every story part other than the current one."""
    latest = _latest(current, history)
    if not latest:
        return Trend(0)
    now = current.metrics()
    return Trend(len(latest), {k: _trend_line(current, now, latest, k) for k in METRICS})


def _num(value: float | None, sign: str = "") -> str:
    if value is None:
        return "n/a"
    return f"{value:{sign}.1f}".removesuffix(".0")


def lines(found: Trend) -> list[str]:
    if not found.prior_parts:
        return ["trend: no prior story parts in retro.jsonl yet"]
    head = f"trend vs {found.prior_parts} prior story parts in retro.jsonl:"
    return [head] + [
        f"  {k}: {_num(t.current)} vs mean {_num(t.mean)} ({_num(t.delta, '+')})"
        for k, t in found.metrics.items()
    ]
