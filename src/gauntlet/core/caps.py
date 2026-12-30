"""The caps on the Coder's work in one part of a story: returns to the Coder per step and in
all, working minutes and tokens. The counts live in `state`, the limits come from
`.gauntlet.json`, and each `approve extend-caps` of the part adds one more of every limit."""

from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import NamedTuple

from gauntlet.core import approvals, config, git_ops, state
from gauntlet.core.approvals import Approvals, Given
from gauntlet.core.config import Config
from gauntlet.core.errors import EXIT_ASK_USER, EXIT_OK, UsageError
from gauntlet.core.state import Clock
from gauntlet.gate.protocol import plan as plan_file
from gauntlet.gate.protocol import plan_checks

AGAIN = "gauntlet-next gate"
EXTEND = "gauntlet-next approve extend-caps"


class Outcome(NamedTuple):
    code: int
    next_step: str


@dataclass(frozen=True)
class Limits:
    """The caps of one part: each base limit of `.gauntlet.json` times one more than the number
    of `extensions` the user gave for the part."""

    step_returns: int
    total_returns: int
    minutes: int
    tokens: int
    extensions: tuple[Given, ...] = ()

    def named(self, key: str, value: int) -> str:
        """The limit with the setting it comes from, such as `3 (maxStepReturns, extended
        once)`."""
        more = len(self.extensions)
        times = {0: "", 1: ", extended once"}.get(more, f", extended {more} times")
        return f"{value} ({key}{times})"


class Source(NamedTuple):
    """Where the caps come from: the settings, the commit they were read at (None for the
    built-in caps) and a line that says so."""

    settings: Config
    base: str | None
    line: str


def committed(root: Path) -> Source:
    """The settings the caps come from: `.gauntlet.json` as it is where HEAD left the default
    branch, so an edit on the branch or in the working tree cannot lift them. The default
    branch is the one `origin/HEAD` names, else `main`, never what `.gauntlet.json` says.
    Without `origin/<default>` the local `<default>` stands in, and without that the built-in
    caps."""
    default = git_ops.origin_default_branch(root) or "main"
    for ref, name in (
        (f"refs/remotes/origin/{default}", f"origin/{default}"),
        (f"refs/heads/{default}", default),
    ):
        found = git_ops.try_git("merge-base", "HEAD", ref, cwd=root)
        if found:
            base = found.strip()
            note = _unusual(root, default, base)
            line = f"caps from {config.CONFIG_FILE} at {base[:12]} ({name}{note})"
            return Source(config.load_at(root, base), base, line)
    line = f"built-in caps: neither origin/{default} nor {default} shares a commit with HEAD"
    return Source(Config(), None, line + _unusual(root, default, None))


_SIBLING = {"main": "master", "master": "main"}


def _unusual(root: Path, default: str, base: str | None) -> str:
    """What is unusual about the default branch: one other than main or master, or the other
    of main and master on `origin` too, where HEAD left it at another commit than `base`."""
    sibling = _SIBLING.get(default)
    if sibling is None:
        return ", the branch origin/HEAD names instead of main or master"
    return _sibling_note(root, sibling, base)


def _sibling_note(root: Path, sibling: str, base: str | None) -> str:
    ref = f"refs/remotes/origin/{sibling}"
    if git_ops.try_git("rev-parse", "--verify", "--quiet", ref, cwd=root) is None:
        return ""
    found = (git_ops.try_git("merge-base", "HEAD", ref, cwd=root) or "").strip()
    if found == base:
        return ""
    where = f"at a different base {found[:12]}" if found else "sharing no commit with HEAD"
    return f", but origin/{sibling} also exists, {where}"


def limits(settings: Config, approved: Approvals, part: int) -> Limits:
    """The caps of the part: `settings` are those `committed` gives."""
    extensions = approved.extensions(part)
    times = 1 + len(extensions)
    return Limits(
        settings.max_step_returns * times,
        settings.max_total_returns * times,
        settings.coder_timebox_min * times,
        settings.coder_token_cap * times,
        extensions,
    )


def _copied_from(named: str, branch: str) -> UsageError:
    return UsageError(
        f"{plan_file.PLAN_FILE} is the plan of the branch '{named}', which still exists, and "
        f"HEAD on '{branch}' continues its story: its counts and caps stay with '{named}'",
        f"switch to '{named}' and run the same command there, or stop and ask the user",
    )


def _kept_branch(
    root: Path, base: str | None, branch: str, named: str | None, refuse_copy: bool
) -> str:
    """The branch the counts are kept for. They follow the branch the plan names only when HEAD
    continues that branch's recorded story, that branch is gone, and HEAD's own branch has no
    counts or lock record of its own: an honest rename. A copy of a branch that still exists
    is refused, or counted as HEAD's branch where `refuse_copy` is False."""
    if named is None or named == branch or base is None:
        return branch
    if not plan_checks.continues_story_of(root, base, named):
        return branch
    if git_ops.try_git("rev-parse", "--verify", "--quiet", f"refs/heads/{named}", cwd=root):
        if refuse_copy:
            raise _copied_from(named, branch)
        return branch
    if state.has_counts(root, branch) or plan_checks.has_lock_record(root, branch):
        return branch
    return named


def _branch_plan(
    root: Path, base: str | None, branch: str, refuse_copy: bool
) -> tuple[str, plan_file.Plan | None, str | None]:
    path = root / plan_file.PLAN_FILE
    if not path.is_file():
        return branch, None, None
    plan = plan_file.parse(path.read_text(encoding="utf-8", errors="replace"))
    kept = _kept_branch(root, base, branch, plan.branch, refuse_copy)
    if plan.branch is not None and plan.branch != kept:
        return kept, None, plan.branch
    return kept, plan, None


def _missing_plan_part(
    kept: str, part: int | None, other_branch: str | None, fallback_part_one: bool
) -> tuple[str, int]:
    if fallback_part_one or part in (None, 1):
        return kept, 1
    why = (
        f"{plan_file.PLAN_FILE} is the plan of '{other_branch}', not '{kept}'"
        if other_branch is not None
        else f"there is no {plan_file.PLAN_FILE}"
    )
    raise UsageError(f"{why}, so the story has only part 1", "run the same command without --part")


def kept_for(
    root: Path,
    base: str | None,
    branch: str,
    part: int | None,
    refuse_copy: bool = True,
    *,
    fallback_part_one: bool = False,
) -> tuple[str, int]:
    """(the branch the counts of the story are kept for, the part a command counts for), as
    `_kept_branch` tells. The part is `part` when given, else the plan's first part; a story
    without a plan has only part 1."""
    kept, plan, other = _branch_plan(root, base, branch, refuse_copy)
    if plan is None:
        return _missing_plan_part(kept, part, other, fallback_part_one)
    return kept, plan_file.select_part(plan, part)


class Counted(NamedTuple):
    """What a command counts for: the branch and part, their caps and where those came from."""

    branch: str
    part: int
    limit: Limits
    source: str


def counted(root: Path, branch: str, part: int | None, refuse_copy: bool = True) -> Counted:
    source = committed(root)
    kept, number = kept_for(root, source.base, branch, part, refuse_copy)
    limit = limits(source.settings, approvals.load(root, kept), number)
    return Counted(kept, number, limit, source.line)


def story(root: Path, part: int | None) -> Counted:
    """What a command of the branch HEAD is on counts for."""
    branch = git_ops.current_branch(root)
    if branch is None:
        raise UsageError(
            "HEAD is on no branch, and returns and the Coder clock are kept per branch",
            "switch to the story branch, then run the same command again",
        )
    return counted(root, branch, part)


def over(clock: Clock, limit: Limits, at: float) -> list[str]:
    """What the Coder's clock spent beyond its caps at the time `at`."""
    minutes = clock.working_seconds(at) / 60
    found: list[str] = []
    if minutes > limit.minutes:
        found.append(
            f"the Coder worked {minutes:.1f} minutes, more than "
            f"{limit.named('coderTimeboxMin', limit.minutes)}"
        )
    if clock.tokens > limit.tokens:
        found.append(
            f"the Coder used {clock.tokens} tokens, more than "
            f"{limit.named('coderTokenCap', limit.tokens)}"
        )
    return found


def stop_step(part: int) -> str:
    return (
        "stop and ask the user: show each open finding, and offer to go on after the user runs "
        f"{EXTEND}, to ship as it is, or to restart part {part} with a fresh Coder"
    )


def approval_line(given: Given) -> str:
    """How an approval is listed where it counts: its id, its commit and, for an `unlock-test`
    approval, the correction recorded on it."""
    correction = f", correction {given.correction[:12]}" if given.correction else ""
    return f"  {given.id} (given at {given.commit[:12]}{correction})"


def show_extensions(extensions: Sequence[Given]) -> None:
    if extensions:
        lines = [approval_line(given) for given in extensions]
        print("\n".join(["Approvals used:", *lines]), flush=True)


def _stopped(reasons: Sequence[str], part: int) -> Outcome:
    print(f"STOP: {'; '.join(reasons)}", flush=True)
    return Outcome(EXIT_ASK_USER, stop_step(part))


def attempt(root: Path, step: str, part: int | None) -> Outcome:
    """Record one return to the Coder from `step`. Stop when the step or the part reached its
    cap of returns; the return is recorded all the same."""
    branch, number, limit, source = story(root, part)
    counts = state.record_attempt(root, branch, number, step)
    print(
        f"return {counts.of(step)} of {limit.step_returns} from {step} on part {number} of "
        f"'{branch}', {counts.total} of {limit.total_returns} returns in all\n{source}",
        flush=True,
    )
    show_extensions(limit.extensions)
    caps = (
        (counts.of(step), limit.step_returns, step, "maxStepReturns"),
        (counts.total, limit.total_returns, f"part {number}", "maxTotalReturns"),
    )
    reasons = [
        f"{who} reached {limit.named(key, cap)} returns"
        for count, cap, who, key in caps
        if count >= cap
    ]
    if reasons:
        return _stopped(reasons, number)
    return Outcome(EXIT_OK, f"return to the Coder with what {step} found, then run {AGAIN} again")


def _clock_line(clock: Clock, limit: Limits, branch: str, part: int) -> str:
    minutes = clock.working_seconds(state.now()) / 60
    running = "running" if clock.running else "paused"
    unknown = (
        " (no pause passed --tokens yet, so the token cap is not enforced)"
        if not clock.token_counts
        else ""
    )
    return (
        f"Coder clock of part {part} of '{branch}': {running}, {minutes:.1f} of {limit.minutes} "
        f"minutes, {clock.tokens} of {limit.tokens} tokens{unknown}"
    )


_CLOCK_NEXT = {
    "resume": (
        "start the Coder's turn, then run gauntlet-next clock pause as soon as it ends (with "
        "--tokens <n> when the host reports the Coder's tokens)"
    ),
    "pause": "continue with the next step of the story",
    "status": "continue with the next step of the story",
}


def _act(root: Path, action: str, branch: str, part: int, tokens: int | None) -> Clock:
    if action == "resume":
        return state.resume_clock(root, branch, part)
    if action == "pause":
        return state.pause_clock(root, branch, part, tokens)
    return state.clock(root, branch, part)


def clock(root: Path, action: str, part: int | None, tokens: int | None) -> Outcome:
    """Resume, pause or show the Coder's clock of the part. Stop when its working time or its
    tokens are beyond their caps; a resume beyond them leaves the clock paused."""
    branch, number, limit, source = story(root, part)
    before = state.clock(root, branch, number)
    reasons = over(before, limit, state.now()) if action == "resume" else []
    found = before if reasons else _act(root, action, branch, number, tokens)
    print(f"{_clock_line(found, limit, branch, number)}\n{source}", flush=True)
    show_extensions(limit.extensions)
    reasons = reasons or over(found, limit, state.now())
    if reasons:
        return _stopped(reasons, number)
    return Outcome(EXIT_OK, _CLOCK_NEXT[action])


@dataclass(frozen=True)
class GateCaps:
    """What the caps add to a gate run: why a failing gate must stop and ask the user, the
    note that the token cap is not enforced (once per branch) and the extensions in force."""

    over: tuple[str, ...] = ()
    notice: str | None = None
    extensions: tuple[Given, ...] = ()
    source: str = ""


NOTICE = (
    "the Coder token cap is not enforced on this story: no gauntlet-next clock pause passed "
    "--tokens"
)


def _notice(root: Path, branch: str) -> str | None:
    clocks = state.clocks(root, branch)
    if not clocks or any(found.token_counts for found in clocks.values()):
        return None
    return NOTICE if state.claim_token_notice(root, branch) else None


def for_gate(
    root: Path, branch: str | None, part: int | None, *, read_only: bool = False
) -> GateCaps:
    """The caps of the part a gate run checks."""
    if branch is None or read_only:
        return GateCaps(source=committed(root).line)
    # The gate checks a story without a plan whatever part it names, and counts it as part 1.
    # A copy of a story branch is refused by the plan checks, so here it counts as itself.
    source = committed(root)
    kept, number = kept_for(root, source.base, branch, part, False, fallback_part_one=True)
    limit = limits(source.settings, approvals.load(root, kept), number)
    reasons = over(state.clock(root, kept, number), limit, state.now())
    return GateCaps(tuple(reasons), _notice(root, kept), limit.extensions, source.line)
