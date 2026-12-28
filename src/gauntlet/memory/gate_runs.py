import json
import math
from collections.abc import Mapping, Sequence
from contextlib import suppress
from dataclasses import dataclass, field
from pathlib import Path
from typing import Self, cast

from gauntlet.core import atomic, git_ops, state
from gauntlet.core.errors import UsageError
from gauntlet.memory import episodes, repo_memory, story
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


def _opt_str(obj: Mapping[str, object], name: str, w: str) -> str:
    if name not in obj:
        return ""
    if not isinstance(value := obj[name], str):
        raise bad(w, f"field '{name}' must be a string")
    return value


@dataclass(frozen=True)
class GateRun:
    branch: str
    part: int
    head: str
    at: float
    fast: bool
    duration_s: float = 0.0
    checks: Mapping[str, float] = field(default_factory=dict[str, float])
    base: str = ""

    def to_dict(self) -> dict[str, object]:
        return {
            "branch": self.branch,
            "part": self.part,
            "head": self.head,
            "at": self.at,
            "fast": self.fast,
            "durationS": self.duration_s,
            "checks": dict(self.checks),
            "base": self.base,
        }

    @classmethod
    def from_dict(cls, value: object, w: str) -> Self:
        o = req_obj(value, w)
        if not isinstance(fast := o.get("fast"), bool):
            raise bad(w, "field 'fast' must be a boolean")
        b, h = req_str(o, "branch", w), req_str(o, "head", w)
        duration = _non_neg_float(o.get("durationS", 0.0), "durationS", w)
        checks = _parse_checks(o["checks"], w) if "checks" in o else {}
        return cls(
            b,
            req_part(o, "part", w),
            h,
            req_num(o, "at", w),
            fast,
            duration,
            checks,
            _opt_str(o, "base", w),
        )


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


def _keeps_full(root: Path, prev: GateRun, run: GateRun) -> bool:
    if prev.head == run.head:
        return run.fast
    return prev.base == run.base and repo_memory.is_episodes_tail(root, prev.head, run.head)


def _write(path: Path, data: dict[str, dict[str, GateRun]]) -> None:
    out = {b: {p: r.to_dict() for p, r in sorted(ps.items())} for b, ps in data.items()}
    atomic.write(path, json.dumps(out, indent=2) + "\n")


def _reset_part(runs: dict[str, GateRun], run: GateRun) -> None:
    for k in [k for k in runs if k.startswith(f"{run.part}:")]:
        del runs[k]
    runs[str(run.part)] = run


def record_pass(root: Path, run: GateRun) -> None:
    path = git_ops.state_dir(root) / RUNS_FILE
    with atomic.exclusive(path.with_name(LOCK_FILE)):
        data = _read(path)
        runs = data.setdefault(run.branch, {})
        prev = runs.get(str(run.part))
        if prev is not None and not prev.fast and _keeps_full(root, prev, run):
            if not run.fast:
                runs[f"{run.part}:{run.head}"] = run
                _write(path, data)
            return
        _reset_part(runs, run)
        _write(path, data)


def maybe_record(
    root: Path,
    only: str | None,
    part: int | None,
    fast: bool,
    ok: bool,
    duration_s: float = 0.0,
    checks: Mapping[str, float] | None = None,
    base: str = "",
) -> None:
    if only or not ok or not git_ops.current_branch(root):
        return
    if h := git_ops.try_git("rev-parse", "HEAD", cwd=root):
        run = GateRun(
            *story.key(root, part),
            h.strip(),
            state.now(),
            fast,
            duration_s,
            dict(checks or {}),
            base,
        )
        record_pass(root, run)


def _skip_failure(only: str | None, ci: bool, failed_names: Sequence[str]) -> bool:
    return bool(only or ci or not failed_names)


def maybe_record_failure(
    root: Path,
    only: str | None,
    part: int | None,
    failed_names: Sequence[str],
    reason: str,
    *,
    ci: bool = False,
) -> None:
    if _skip_failure(only, ci, failed_names) or not git_ops.current_branch(root):
        return
    if not (h := git_ops.try_git("rev-parse", "HEAD", cwd=root)):
        return
    with suppress(UsageError, OSError):
        branch, number = story.key(root, part)
        episodes.log_gate_failure(root, branch, number, h.strip(), failed_names, reason)


def last_pass(root: Path, branch: str, part: int) -> GateRun | None:
    return _read(git_ops.state_dir(root) / RUNS_FILE).get(branch, {}).get(str(part))


def passes(root: Path, branch: str) -> list[GateRun]:
    ps = _read(git_ops.state_dir(root) / RUNS_FILE).get(branch, {})
    return sorted(ps.values(), key=lambda r: r.part)


def part_passes(root: Path, b: str, p: int) -> list[GateRun]:
    rs = (r for r in passes(root, b) if r.part == p) if b else ()
    return sorted(rs, key=lambda r: r.at, reverse=True)
