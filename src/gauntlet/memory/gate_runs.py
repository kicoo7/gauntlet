import json
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Self, cast

from gauntlet import atomic, git_ops, state
from gauntlet.memory import story
from gauntlet.memory.episodes import bad, req_num, req_obj, req_part, req_str

RUNS_FILE, LOCK_FILE = "gate-runs.json", "gate-runs.lock"


@dataclass(frozen=True)
class GateRun:
    branch: str
    part: int
    head: str
    at: float
    fast: bool

    def to_dict(self) -> dict[str, object]:
        return asdict(self)

    @classmethod
    def from_dict(cls, value: object, w: str) -> Self:
        o = req_obj(value, w)
        if not isinstance(fast := o.get("fast"), bool):
            raise bad(w, "field 'fast' must be a boolean")
        b, h = req_str(o, "branch", w), req_str(o, "head", w)
        return cls(b, req_part(o, "part", w), h, req_num(o, "at", w), fast)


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


def maybe_record(root: Path, only: str | None, part: int | None, fast: bool, ok: bool) -> None:
    if only or not ok or not git_ops.current_branch(root):
        return
    if h := git_ops.try_git("rev-parse", "HEAD", cwd=root):
        record_pass(root, GateRun(*story.key(root, part), h.strip(), state.now(), fast))


def last_pass(root: Path, branch: str, part: int) -> GateRun | None:
    return _read(git_ops.state_dir(root) / RUNS_FILE).get(branch, {}).get(str(part))


def passes(root: Path, branch: str) -> list[GateRun]:
    ps = _read(git_ops.state_dir(root) / RUNS_FILE).get(branch, {})
    return sorted(ps.values(), key=lambda r: r.part)
