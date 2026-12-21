"""What one story spends, counted outside every checkout in `<git-common-dir>/gauntlet/caps.json`,
so that the linked worktrees of a clone share it and git never sees it:

    {"<branch>": {"parts": {"<part>": {"returns": {"gate": 2}, "seconds": 1320.0,
                                        "since": null, "tokens": 950000, "tokenCounts": 1}},
                  "tokenNotice": true}}

`returns` counts the returns to the Coder from each step of a part, and nothing ever lowers it.
`seconds` are the Coder's working seconds that ended with a pause, `since` is when the running
clock was resumed (seconds since the epoch, null while paused), `tokens` the Coder tokens the
pauses reported and `tokenCounts` how many pauses reported one. `tokenNotice` is set once the
gate said that the token cap is not enforced on the branch.

Every change reads the file, changes it and writes it back while it holds a lock file beside
it, so two commands at once never lose an update."""

import json
import math
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import cast

from gauntlet import git_ops
from gauntlet.core import atomic
from gauntlet.core.errors import UsageError

STATE_FILE = "caps.json"
LOCK_FILE = "caps.lock"
STEPS = ("gate", "review", "qa", "ci")

now: Callable[[], float] = time.time
"""The clock the commands read, in seconds since the epoch. Tests replace it."""


@dataclass(frozen=True)
class Attempts:
    """The returns to the Coder recorded for one part of a branch, per step."""

    returns: Mapping[str, int] = field(default_factory=dict[str, int])

    def of(self, step: str) -> int:
        return self.returns.get(step, 0)

    @property
    def total(self) -> int:
        return sum(self.returns.values())


@dataclass(frozen=True)
class Clock:
    """The Coder's clock of one part of a branch. `seconds` are the working seconds that ended
    with a pause, `since` is when the running clock was resumed (None while it is paused),
    `tokens` the Coder tokens the pauses reported and `token_counts` how many pauses reported
    one."""

    seconds: float = 0.0
    since: float | None = None
    tokens: int = 0
    token_counts: int = 0

    @property
    def running(self) -> bool:
        return self.since is not None

    def working_seconds(self, at: float) -> float:
        """The working seconds up to `at`, the running stretch included."""
        running = max(0.0, at - self.since) if self.since is not None else 0.0
        return self.seconds + running


@dataclass(frozen=True)
class _Part:
    attempts: Attempts = Attempts()
    clock: Clock = Clock()


@dataclass(frozen=True)
class _Branch:
    parts: Mapping[int, _Part] = field(default_factory=dict[int, _Part])
    token_notice: bool = False


def state_file(root: Path) -> Path:
    """The file that holds the counters of every branch of the clone."""
    return git_ops.state_dir(root) / STATE_FILE


def _malformed(path: Path, problem: str) -> UsageError:
    return UsageError(
        f"{path} {problem}",
        f"stop and ask the user: deleting {path} resets the returns and the Coder clock of every "
        "branch of this clone",
    )


def _count(path: Path, value: object, what: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise _malformed(path, f"must hold a whole number of 0 or more as {what}")
    return value


def _seconds(path: Path, value: object, what: str) -> float:
    if isinstance(value, bool) or not isinstance(value, int | float) or not 0 <= value < math.inf:
        raise _malformed(path, f"must hold a finite number of 0 or more as {what}")
    return float(value)


def _object(path: Path, value: object, what: str) -> dict[str, object]:
    if not isinstance(value, dict):
        raise _malformed(path, f"must hold an object as {what}")
    return cast(dict[str, object], value)


def _attempts(path: Path, value: object) -> Attempts:
    returns = _object(path, value, "returns")
    return Attempts({step: _count(path, n, f"returns of {step}") for step, n in returns.items()})


def _clock(path: Path, entry: Mapping[str, object]) -> Clock:
    since = entry.get("since")
    return Clock(
        _seconds(path, entry.get("seconds", 0), "seconds"),
        None if since is None else _seconds(path, since, "since"),
        _count(path, entry.get("tokens", 0), "tokens"),
        _count(path, entry.get("tokenCounts", 0), "tokenCounts"),
    )


def _part(path: Path, value: object) -> _Part:
    entry = _object(path, value, "the record of a part")
    return _Part(_attempts(path, entry.get("returns", {})), _clock(path, entry))


def _part_number(path: Path, key: str) -> int:
    if not key.isdecimal() or int(key) < 1:
        raise _malformed(path, f"must name each part by its number, not '{key}'")
    return int(key)


def _branch(path: Path, value: object) -> _Branch:
    entry = _object(path, value, "the record of a branch")
    parts = _object(path, entry.get("parts", {}), "parts")
    return _Branch(
        {_part_number(path, key): _part(path, part) for key, part in parts.items()},
        entry.get("tokenNotice") is True,
    )


def _read(path: Path) -> dict[str, _Branch]:
    try:
        raw = cast(object, json.loads(path.read_text(encoding="utf-8")))
    except FileNotFoundError:
        return {}
    except (OSError, ValueError) as error:
        raise _malformed(path, f"cannot be read as JSON: {error}") from error
    branches = _object(path, raw, "the whole file")
    return {name: _branch(path, value) for name, value in branches.items()}


def _dump_part(part: _Part) -> dict[str, object]:
    clock = part.clock
    return {
        "returns": dict(part.attempts.returns),
        "seconds": clock.seconds,
        "since": clock.since,
        "tokens": clock.tokens,
        "tokenCounts": clock.token_counts,
    }


def _dump(branches: Mapping[str, _Branch]) -> str:
    found = {
        name: {
            "parts": {str(n): _dump_part(part) for n, part in sorted(branch.parts.items())},
            "tokenNotice": branch.token_notice,
        }
        for name, branch in branches.items()
    }
    return json.dumps(found, indent=2) + "\n"


def _load_part(root: Path, branch: str, part: int) -> _Part:
    found = _read(state_file(root)).get(branch, _Branch())
    return found.parts.get(part, _Part())


def _change[T](root: Path, branch: str, change: Callable[[_Branch], tuple[_Branch, T]]) -> T:
    """Apply `change` to the record of the branch while the lock file is held and save it."""
    path = state_file(root)
    with atomic.exclusive(path.with_name(LOCK_FILE)):
        branches = _read(path)
        updated, answer = change(branches.get(branch, _Branch()))
        branches[branch] = updated
        try:
            atomic.write(path, _dump(branches))
        except OSError as error:
            raise UsageError(f"{path} could not be saved: {error}") from error
    return answer


def _change_part[T](
    root: Path,
    branch: str,
    part: int,
    change: Callable[[_Part], _Part],
    answer: Callable[[_Part], T],
) -> T:
    def apply(record: _Branch) -> tuple[_Branch, T]:
        updated = change(record.parts.get(part, _Part()))
        return replace(record, parts={**record.parts, part: updated}), answer(updated)

    return _change(root, branch, apply)


def has_counts(root: Path, branch: str) -> bool:
    """Whether the branch has a record of counts, even an empty one."""
    return branch in _read(state_file(root))


def attempts(root: Path, branch: str, part: int) -> Attempts:
    """The returns recorded for the part of the branch."""
    return _load_part(root, branch, part).attempts


def record_attempt(root: Path, branch: str, part: int, step: str) -> Attempts:
    """Count one more return to the Coder from `step` and give the counts it leads to."""

    def more(record: _Part) -> _Part:
        returns = {**record.attempts.returns, step: record.attempts.of(step) + 1}
        return replace(record, attempts=Attempts(returns))

    return _change_part(root, branch, part, more, lambda record: record.attempts)


def clock(root: Path, branch: str, part: int) -> Clock:
    """The Coder's clock of the part of the branch."""
    return _load_part(root, branch, part).clock


def clocks(root: Path, branch: str) -> dict[int, Clock]:
    """{part: its Coder clock} for every part of the branch that has a record."""
    found = _read(state_file(root)).get(branch, _Branch())
    return {number: part.clock for number, part in found.parts.items()}


def resume_clock(root: Path, branch: str, part: int) -> Clock:
    """Start the Coder's clock of the part. A clock that runs already keeps running from when
    it was resumed, so a missed pause never drops working time."""

    def start(record: _Part) -> _Part:
        if record.clock.running:
            return record
        return replace(record, clock=replace(record.clock, since=now()))

    return _change_part(root, branch, part, start, lambda record: record.clock)


def pause_clock(root: Path, branch: str, part: int, tokens: int | None = None) -> Clock:
    """Stop the Coder's clock of the part, adding the running stretch to its working seconds,
    and add `tokens` to its token total when given. A paused clock only takes the tokens."""

    def stop(record: _Part) -> _Part:
        before = record.clock
        counted = before.token_counts + (tokens is not None)
        after = Clock(before.working_seconds(now()), None, before.tokens + (tokens or 0), counted)
        return replace(record, clock=after)

    return _change_part(root, branch, part, stop, lambda record: record.clock)


def claim_token_notice(root: Path, branch: str) -> bool:
    """Mark that the gate said the token cap is not enforced on the branch. True only for the
    first call, so the gate says it once per branch."""

    def mark(record: _Branch) -> tuple[_Branch, bool]:
        return replace(record, token_notice=True), not record.token_notice

    return _change(root, branch, mark)
