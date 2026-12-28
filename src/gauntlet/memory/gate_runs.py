import json
import math
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Self, cast

from gauntlet.core import atomic, git_ops, state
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


_EPISODES_PATH = ".gauntlet/memory/episodes.jsonl"
_FILE_MODES = (["100644"], ["100755"])


def _is_regular_episodes_diff(out: str) -> bool:
    parts = out.rstrip("\0").split("\0")
    return len(parts) == 2 and parts[1] == _EPISODES_PATH and parts[0].split()[1:2] in _FILE_MODES


def _is_episodes_tail_advance(root: Path, older: str, newer: str) -> bool:
    is_anc = git_ops.try_git("merge-base", "--is-ancestor", older, newer, cwd=root) is not None
    out = (
        git_ops.try_git(
            "diff-tree",
            "-r",
            "--no-renames",
            "--ignore-submodules=none",
            "--raw",
            "-z",
            older,
            newer,
            cwd=root,
        )
        if is_anc
        else None
    )
    return bool(out) and _is_regular_episodes_diff(out)


def _keeps_full(root: Path, prev: GateRun, run: GateRun) -> bool:
    if prev.head == run.head:
        return run.fast
    return prev.base == run.base and _is_episodes_tail_advance(root, prev.head, run.head)


def record_pass(root: Path, run: GateRun) -> None:
    path = git_ops.state_dir(root) / RUNS_FILE
    with atomic.exclusive(path.with_name(LOCK_FILE)):
        data = _read(path)
        prev = data.get(run.branch, {}).get(str(run.part))
        if prev is not None and not prev.fast and _keeps_full(root, prev, run):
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


def last_pass(root: Path, branch: str, part: int) -> GateRun | None:
    return _read(git_ops.state_dir(root) / RUNS_FILE).get(branch, {}).get(str(part))


def passes(root: Path, branch: str) -> list[GateRun]:
    ps = _read(git_ops.state_dir(root) / RUNS_FILE).get(branch, {})
    return sorted(ps.values(), key=lambda r: r.part)
