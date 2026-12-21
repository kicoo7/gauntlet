import json
import math
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Self, cast

from gauntlet import git_ops
from gauntlet.core import atomic, state
from gauntlet.memory import story
from gauntlet.memory.episodes import bad, req_num, req_obj, req_part, req_str

RUNS_FILE, LOCK_FILE = "gate-runs.json", "gate-runs.lock"


def _non_neg_float(value: object, name: str, w: str) -> float:
    if (
        isinstance(value, bool)
        or not isinstance(value, int | float)
        or not math.isfinite(value)
        or value < 0
    ):
        raise bad(w, f"field '{name}' must be a finite non-negative number")
    return float(value)


def _parse_checks(raw: object, w: str) -> dict[str, float]:
    obj = req_obj(raw, f"{w}:checks")
    return {k: _non_neg_float(v, f"checks.{k}", w) for k, v in obj.items()}


@dataclass(frozen=True)
class GateRun:
    branch: str
    part: int
    head: str
    at: float
    fast: bool
    duration_s: float = 0.0
    checks: Mapping[str, float] = field(default_factory=dict[str, float])

    def to_dict(self) -> dict[str, object]:
        return {
            "branch": self.branch,
            "part": self.part,
            "head": self.head,
            "at": self.at,
            "fast": self.fast,
            "durationS": self.duration_s,
            "checks": dict(self.checks),
        }

    @classmethod
    def from_dict(cls, value: object, w: str) -> Self:
        o = req_obj(value, w)
        if not isinstance(fast := o.get("fast"), bool):
            raise bad(w, "field 'fast' must be a boolean")
        b, h = req_str(o, "branch", w), req_str(o, "head", w)
        duration = _non_neg_float(o.get("durationS", 0.0), "durationS", w)
        checks = _parse_checks(o["checks"], w) if "checks" in o else {}
        return cls(b, req_part(o, "part", w), h, req_num(o, "at", w), fast, duration, checks)


def _read(path: Path) -> dict[str, dict[str, GateRun]]:
    try:
        raw = cast(object, json.loads(path.read_text(encoding="utf-8")))
    except FileNotFoundError:
        return {}
    except (OSError, ValueError) as err:
        raise bad(str(path), f"invalid JSON: {err}") from err
    w = str(path)
    return {
        b: {p: GateRun.from_dict(v, f"{w}:{b}:{p}") for p, v in req_obj(ps, w).items()}
        for b, ps in req_obj(raw, w).items()
    }


def _keeps_full(prev: GateRun | None, run: GateRun) -> bool:
    return bool(prev and prev.head == run.head and not prev.fast and run.fast)


def record_pass(root: Path, run: GateRun) -> None:
    path = git_ops.state_dir(root) / RUNS_FILE
    with atomic.exclusive(path.with_name(LOCK_FILE)):
        data = _read(path)
        if _keeps_full(data.get(run.branch, {}).get(str(run.part)), run):
            return
        data.setdefault(run.branch, {})[str(run.part)] = run
        out = {b: {p: r.to_dict() for p, r in sorted(ps.items())} for b, ps in data.items()}
        atomic.write(path, json.dumps(out, indent=2) + "\n")


def maybe_record(
    root: Path,
    only: str | None,
    part: int | None,
    fast: bool,
    ok: bool,
    duration_s: float = 0.0,
    checks: Mapping[str, float] | None = None,
) -> None:
    if only or not ok or not git_ops.current_branch(root):
        return
    if h := git_ops.try_git("rev-parse", "HEAD", cwd=root):
        run = GateRun(
            *story.key(root, part), h.strip(), state.now(), fast, duration_s, dict(checks or {})
        )
        record_pass(root, run)


def last_pass(root: Path, branch: str, part: int) -> GateRun | None:
    return _read(git_ops.state_dir(root) / RUNS_FILE).get(branch, {}).get(str(part))


def passes(root: Path, branch: str) -> list[GateRun]:
    ps = _read(git_ops.state_dir(root) / RUNS_FILE).get(branch, {})
    return sorted(ps.values(), key=lambda r: r.part)
