import json
import sys
from argparse import ArgumentParser, ArgumentTypeError, Namespace
from collections.abc import Callable, Sequence
from pathlib import Path

from gauntlet.agents.shared import plan_loop
from gauntlet.core import approvals, brand, caps, config, git_ops, spike, state
from gauntlet.core.errors import EXIT_ASK_USER, EXIT_CHECK_FAILED, EXIT_OK, UsageError
from gauntlet.gate.protocol import plan as plan_file
from gauntlet.memory import episodes, repo_memory, story
from gauntlet.memory import recall as recall_mod
from gauntlet.memory.episodes import Entry, Episode, Handoff, SpikeEpisode, StopAsk

_CONFIRM = (
    "ask the user to confirm the plan and to run gauntlet-next approve plan in their own terminal"
)
_NEXT = {
    ("planner", "done"): (
        "start two fresh gauntlet-plan-reviewer subagents, each with its own session"
    ),
    ("plan-reviewer", "approved"): (
        f"run gauntlet-next receipt plan-status; when it passes, {_CONFIRM}"
    ),
    ("plan-reviewer", "changes"): "send the review to a fresh Planner",
    ("coder", "done"): "run gauntlet-next gate on this part",
    ("code-reviewer", "approved"): "run gauntlet-next gate --only review-receipt",
    ("code-reviewer", "changes"): "send confirmed bugs back to the Coder",
}


def add_arguments(ep_p: ArgumentParser, rec_p: ArgumentParser, pt: Callable[[str], int]) -> None:
    ep = ep_p.add_subparsers(dest="action", required=True)
    add, lst = ep.add_parser("add"), ep.add_parser("list")
    receipt = rec_p.add_subparsers(dest="action", required=True)
    rec = receipt.add_parser("record", allow_abbrev=False)
    receipt.add_parser("plan-status", allow_abbrev=False)
    for p, fs in ((add, ("--role", "--tried")), (rec, ("--role", "--verdict", "--session"))):
        for f in fs:
            p.add_argument(f, required=True)
    add.add_argument("--outcome", required=True, choices=episodes.OUTCOMES)
    add.add_argument("--reason", default="")
    lst.add_argument("--json", action="store_true")
    grp = rec.add_mutually_exclusive_group(required=True)
    grp.add_argument("--summary")
    grp.add_argument("--summary-file")
    rec.add_argument("--plan-hash", help="content hash of the plan as it was read")
    for p in (add, lst, rec):
        p.add_argument("--part", type=pt)
        if p is not rec:
            p.add_argument("--task")


def _pos_int(value: str) -> int:
    if not (value.isascii() and value.isdecimal()) or int(value) < 1:
        raise ArgumentTypeError(f"'{value}' must be a positive integer")
    return int(value)


def _add_compact(p: ArgumentParser, pt: Callable[[str], int]) -> None:
    p.add_argument("--branch")
    p.add_argument("--part", type=pt)
    p.add_argument("--task-type", default="feature")
    p.add_argument("--outcome")
    p.add_argument("--file", dest="files", action="append")
    p.add_argument("--lesson", dest="lessons", action="append", default=[])
    p.add_argument("--pr", dest="prs", action="append", type=_pos_int, default=[])
    p.add_argument("--json", action="store_true")


def _add_recall(p: ArgumentParser) -> None:
    p.add_argument("--role", choices=recall_mod.ROLES, default=recall_mod.DEFAULT_ROLE)
    p.add_argument("--json", action="store_true")
    p.add_argument("--context", action="store_true", help="print what a new subagent is given")
    p.add_argument("paths", nargs="*")


def _add_check(p: ArgumentParser) -> None:
    p.add_argument("--max-chars", type=_pos_int, default=repo_memory.DEFAULT_MAX_CHARS)
    p.add_argument("--json", action="store_true")


def add_memory_arguments(mem_p: ArgumentParser, pt: Callable[[str], int]) -> None:
    sub = mem_p.add_subparsers(dest="action", required=True)
    _add_compact(sub.add_parser("compact", allow_abbrev=False), pt)
    _add_recall(sub.add_parser("recall", allow_abbrev=False))
    _add_check(sub.add_parser("check", allow_abbrev=False))


def _matches(x: Entry, b: str, p: int, a: Namespace) -> bool:
    if x.branch != b or (a.part and x.part != p):
        return False
    return a.task is None or (isinstance(x, Episode) and x.task == a.task)


def _list_ep(root: Path, b: str, p: int, a: Namespace, limit: int) -> tuple[int, str]:
    xs = [x for x in episodes.read_all(root) if _matches(x, b, p, a)]
    if a.json:
        print(json.dumps({"branch": b, "items": [x.to_dict() for x in xs]}))
    elif lines := episodes.digest(xs, limit):
        print("\n".join(lines), flush=True)
    return EXIT_OK, "put these lines at the end of the subagent's prompt"


def run_episode(a: Namespace) -> tuple[int, str]:
    root = config.repo_root()
    b, p, mem = *story.key(root, a.part), caps.committed(root).settings.memory
    if a.action == "list":
        return _list_ep(root, b, p, a, mem.digest_chars)
    h = git_ops.git("rev-parse", "HEAD", cwd=root).strip()
    ep = Episode(state.now(), b, p, a.role, a.task, a.tried, a.outcome, a.reason, h)
    try:
        episodes.add_episode(root, ep, mem.max_repeats)
    except StopAsk as stop:
        print(f"STOP: {stop}", flush=True)
        return EXIT_ASK_USER, stop.next_step
    return EXIT_OK, "go on; read gauntlet-next episode list before the next attempt"


def _summary(a: Namespace) -> str:
    if a.summary is not None:
        return str(a.summary)
    try:
        return Path(a.summary_file).read_text("utf-8")
    except OSError as err:
        raise UsageError(f"cannot read '{a.summary_file}': {err}") from err


def _show_receipt(ho: Handoff, f: plan_file.Plan | plan_file.Absent) -> None:
    """Print the role's banner and the verdict: the handoff line a human reads, never
    coloured, also when stdout is not a terminal."""
    r = brand.role(ho.role)
    total = len(plan_file.part_numbers(f)) if r.per_part and isinstance(f, plan_file.Plan) else None
    line = f"{brand.banner(r.name, ho.branch, ho.part, total, r.phase)} receipt recorded: "
    print(brand.fit(line + ho.verdict, sys.stdout), flush=True)


def _bound_hash(given: str | None, f: plan_file.Plan | plan_file.Absent) -> str | None:
    """The hash of the plan as it is now, which must be the one `given`, if any."""
    now = f.content_hash if isinstance(f, plan_file.Plan) else None
    if given not in (None, now):
        raise UsageError(
            f"--plan-hash {given} is not the hash of {plan_file.PLAN_FILE}: the plan changed "
            "since it was read",
            "read the plan again, then record a verdict on the plan as it is now",
        )
    return now


def _record_receipt(root: Path, a: Namespace) -> tuple[int, str]:
    b, p, cur = *story.key(root, a.part), git_ops.current_branch(root)
    f, h = plan_file.read(root, b), git_ops.git("rev-parse", "HEAD", cwd=root).strip()
    ph = _bound_hash(getattr(a, "plan_hash", None), f)
    ah = approvals.load(root, cur).plan_hash or approvals.load(root, b).plan_hash
    ho = Handoff(state.now(), b, p, a.role, a.verdict, a.session, _summary(a), h, ph, ah)
    try:
        episodes.add_handoff(root, ho, caps.committed(root).settings.memory)
    except StopAsk as stop:
        print(f"STOP: {stop}", flush=True)
        return EXIT_ASK_USER, stop.next_step
    _show_receipt(ho, f)
    fb = "stop and ask the user to approve an amended plan"
    other = fb if ho.verdict == "plan-blocker" else "stop and ask the user"
    return EXIT_OK, _NEXT.get((ho.role, ho.verdict), other)


def _run_plan_status(root: Path, _: Namespace) -> tuple[int, str]:
    """Print whether the records prove the plan loop, and the proof; it writes nothing."""
    branch = story.key(root)[0]
    plan = plan_file.read(root, branch)
    if isinstance(plan, plan_file.Absent):
        raise UsageError(
            f"{plan.reason}, so there is no plan loop to prove",
            f"write the plan of '{branch}' to {plan_file.PLAN_FILE}, then run this again",
        )
    found = plan_loop.status(root, branch, plan, caps.committed(root).settings.memory)
    line = f"FAIL plan-loop: {'; '.join(found.problems)}" if found.problems else "PASS plan-loop"
    print(f"{line}\n{plan_loop.proof(found)}", flush=True)
    if found.problems:
        return EXIT_CHECK_FAILED, "finish the loop, then run gauntlet-next receipt plan-status"
    return EXIT_OK, _CONFIRM


_RECEIPT_ACTIONS: dict[str, Callable[[Path, Namespace], tuple[int, str]]] = {
    "record": _record_receipt,
    "plan-status": _run_plan_status,
}


def run_receipt(a: Namespace) -> tuple[int, str]:
    return _RECEIPT_ACTIONS[getattr(a, "action", "record")](config.repo_root(), a)


def _run_compact(root: Path, a: Namespace) -> tuple[int, str]:
    ep = repo_memory.compact(
        root,
        branch=a.branch,
        part=a.part,
        task_type=a.task_type,
        outcome=a.outcome,
        files=a.files,
        lessons=a.lessons,
        prs=a.prs,
    )
    if a.json:
        print(json.dumps(ep.to_dict()))
    else:
        print(
            f"compacted {ep.branch} part {ep.part} ({ep.task_type}, {ep.outcome}, "
            f"{len(ep.files)} files, {ep.episodes_raw} raw episodes)"
        )
    return EXIT_OK, "commit .gauntlet/memory/episodes.jsonl with the story or PR"


def _print_context(root: Path, a: Namespace) -> None:
    """Print the role's context: without files, what the SubagentStart hook injects."""
    if a.json:
        raise UsageError(
            "--context prints text and cannot go with --json", "run again with one of the two"
        )
    if text := recall_mod.for_role(root, a.role, a.paths):
        print(text)


def _print_recall(root: Path, a: Namespace) -> None:
    res = recall_mod.recall(root, role=a.role, paths=a.paths)
    if res.over_cap:
        print(
            f"warning: {repo_memory.lessons_file(root)} has {res.lessons_chars} chars "
            f"(max {res.max_chars}); trim .gauntlet/memory/lessons.md",
            file=sys.stderr,
        )
    if a.json:
        print(json.dumps(res.to_dict()))
    elif text := recall_mod.format_recall(res):
        print(text)


def _run_recall(root: Path, a: Namespace) -> tuple[int, str]:
    show = _print_context if a.context else _print_recall
    show(root, a)
    return EXIT_OK, "apply these recalled lessons and churn alerts before making changes"


def _run_check(root: Path, a: Namespace) -> tuple[int, str]:
    res = repo_memory.check_memory(root, max_chars=a.max_chars)
    if a.json:
        print(json.dumps(res.to_dict()))
    else:
        status = "PASS" if res.ok else "FAIL"
        print(
            f"{status} memory: {res.episodes_count} episodes, "
            f"{res.chars}/{res.max_chars} lessons chars"
        )
        for problem in res.problems:
            print(f"  - {problem}")
    if res.ok:
        return EXIT_OK, "repo memory is valid"
    return EXIT_CHECK_FAILED, "fix the repo memory problems above and rerun memory check"


_MEMORY_ACTIONS: dict[str, Callable[[Path, Namespace], tuple[int, str]]] = {
    "compact": _run_compact,
    "recall": _run_recall,
    "check": _run_check,
}


def run_memory(a: Namespace) -> tuple[int, str]:
    return _MEMORY_ACTIONS[a.action](config.repo_root(), a)


def add_spike_arguments(spike_p: ArgumentParser) -> None:
    sub = spike_p.add_subparsers(dest="action", required=True)
    start = sub.add_parser("start", allow_abbrev=False)
    start.add_argument("slug", help="short lowercase name for the spike")
    start.add_argument("--json", action="store_true")
    status = sub.add_parser("status", allow_abbrev=False)
    status.add_argument("--json", action="store_true")
    finish = sub.add_parser("finish", allow_abbrev=False)
    finish.add_argument("slug", help="slug of the active spike to finish")
    grp = finish.add_mutually_exclusive_group()
    grp.add_argument("--summary", help="verified findings summary")
    grp.add_argument("--summary-file", help="UTF-8 file with verified findings summary")
    grp.add_argument("--abort", action="store_true", help="abort the spike and discard worktree")
    finish.add_argument("--json", action="store_true")


def _spike_record_dict(r: spike.SpikeRecord) -> dict[str, object]:
    return {
        "slug": r.slug,
        "storyBranch": r.story_branch,
        "spikeBranch": r.spike_branch,
        "worktree": str(r.worktree),
        "baseCommit": r.base_commit,
        "startedAt": r.started_at,
        "maxMinutes": r.max_minutes,
        "maxTurns": r.max_turns,
        "maxProbes": r.max_probes,
    }


def _spike_status_dict(st: spike.SpikeStatus) -> dict[str, object]:
    return {
        **_spike_record_dict(st.record),
        "elapsedSeconds": round(st.elapsed_seconds, 1),
        "remainingSeconds": round(st.remaining_seconds, 1),
        "overBudget": st.over_budget,
        "worktreeExists": st.worktree_exists,
    }


def _format_spike_status(st: spike.SpikeStatus) -> str:
    budget = "OVER BUDGET" if st.over_budget else f"{st.remaining_seconds:.0f}s left"
    where = str(st.record.worktree) if st.worktree_exists else f"{st.record.worktree} (missing)"
    return (
        f"spike '{st.record.slug}' ({st.record.spike_branch}): "
        f"{st.elapsed_seconds:.0f}s elapsed, {budget} at {where}"
    )


def _print_spike_status(
    branch: str | None, items: Sequence[spike.SpikeStatus], as_json: bool
) -> None:
    if as_json:
        print(json.dumps({"branch": branch, "spikes": [_spike_status_dict(s) for s in items]}))
    elif items:
        print("\n".join(_format_spike_status(s) for s in items))
    else:
        print("no active discovery spikes")


def _run_spike_start(root: Path, a: Namespace) -> tuple[int, str]:
    record = spike.start(root, config.load(root), a.slug)
    if a.json:
        print(json.dumps(_spike_record_dict(record)))
    else:
        print(
            f"started spike '{record.slug}' at {record.worktree} "
            f"(branch {record.spike_branch}, cap {record.max_minutes}m / "
            f"{record.max_turns} turns / {record.max_probes} probes)"
        )
    return (
        EXIT_OK,
        f"run discovery in {record.worktree}, then run gauntlet-next spike finish {record.slug}",
    )


def _run_spike_status(root: Path, a: Namespace) -> tuple[int, str]:
    branch = git_ops.current_branch(root)
    items = spike.status(root, branch)
    _print_spike_status(branch, items, a.json)
    if items:
        return (
            EXIT_OK,
            f"finish active spike with gauntlet-next spike finish {items[0].record.slug}",
        )
    return EXIT_OK, "start a spike with gauntlet-next spike start <slug> if needed"


def _spike_summary(a: Namespace) -> tuple[str, str]:
    if a.abort:
        return "aborted", "aborted"
    if a.summary is not None:
        return "verified", str(a.summary).strip()
    if a.summary_file is None:
        raise UsageError("one of --summary, --summary-file, or --abort is required")
    try:
        return "verified", Path(a.summary_file).read_text(encoding="utf-8").strip()
    except (OSError, UnicodeDecodeError) as err:
        raise UsageError(f"cannot read '{a.summary_file}': {err}") from err


def _spike_part(root: Path, branch: str) -> int:
    plan = plan_file.read(root, branch)
    if isinstance(plan, plan_file.Plan):
        return plan_file.part_numbers(plan)[0]
    return 1


def _run_spike_finish(root: Path, a: Namespace) -> tuple[int, str]:
    mem = caps.committed(root).settings.memory
    outcome, summary = _spike_summary(a)
    episodes.validate_spike_summary(summary, mem)
    result = spike.finish(root, config.load(root), a.slug)
    branch = result.record.story_branch
    head = git_ops.git("rev-parse", "HEAD", cwd=root).strip()
    ep = SpikeEpisode(
        state.now(), branch, _spike_part(root, branch), result.record.slug, outcome, summary, head
    )
    episodes.add_spike(root, ep, mem)
    if a.json:
        payload = {
            "slug": result.record.slug,
            "storyBranch": branch,
            "spikeBranch": result.record.spike_branch,
            "worktreeRemoved": result.worktree_removed,
            "branchDeleted": result.branch_deleted,
            "episode": ep.to_dict(),
        }
        print(json.dumps(payload))
    else:
        print(f"finished spike '{ep.slug}' ({ep.outcome}): {ep.summary}")
    return EXIT_OK, "continue planning; findings are recorded in gauntlet-next episode list"


_SPIKE_ACTIONS: dict[str, Callable[[Path, Namespace], tuple[int, str]]] = {
    "start": _run_spike_start,
    "status": _run_spike_status,
    "finish": _run_spike_finish,
}


def run_spike(a: Namespace) -> tuple[int, str]:
    return _SPIKE_ACTIONS[a.action](config.repo_root(), a)
