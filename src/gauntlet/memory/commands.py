import json
import sys
from argparse import ArgumentParser, Namespace
from collections.abc import Callable
from pathlib import Path

from gauntlet import approvals, caps, git_ops
from gauntlet import plan as plan_file
from gauntlet.core import brand, config, state
from gauntlet.core.errors import EXIT_ASK_USER, EXIT_OK, UsageError
from gauntlet.memory import episodes, story
from gauntlet.memory.episodes import Episode, Handoff, StopAsk

_NEXT = {
    ("planner", "done"): "start a fresh gauntlet-plan-reviewer subagent",
    ("plan-reviewer", "approved"): (
        "ask the user to confirm the plan and to run gauntlet-next approve plan"
        " in their own terminal"
    ),
    ("plan-reviewer", "changes"): "send the review to a fresh Planner",
    ("coder", "done"): "run gauntlet-next gate on this part",
    ("code-reviewer", "approved"): "run gauntlet-next gate --only review-receipt",
    ("code-reviewer", "changes"): "send confirmed bugs back to the Coder",
}


def add_arguments(ep_p: ArgumentParser, rec_p: ArgumentParser, pt: Callable[[str], int]) -> None:
    ep = ep_p.add_subparsers(dest="action", required=True)
    add, lst = ep.add_parser("add"), ep.add_parser("list")
    rec = rec_p.add_subparsers(dest="action", required=True).add_parser("record")
    for p, fs in ((add, ("--role", "--tried")), (rec, ("--role", "--verdict", "--session"))):
        for f in fs:
            p.add_argument(f, required=True)
    add.add_argument("--outcome", required=True, choices=episodes.OUTCOMES)
    add.add_argument("--reason", default="")
    lst.add_argument("--json", action="store_true")
    grp = rec.add_mutually_exclusive_group(required=True)
    grp.add_argument("--summary")
    grp.add_argument("--summary-file")
    for p in (add, lst, rec):
        p.add_argument("--part", type=pt)
        if p is not rec:
            p.add_argument("--task")


def _matches(x: Episode | Handoff, b: str, p: int, a: Namespace) -> bool:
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


def run_receipt(a: Namespace) -> tuple[int, str]:
    root = config.repo_root()
    b, p, cur = *story.key(root, a.part), git_ops.current_branch(root)
    f, h = plan_file.read(root, b), git_ops.git("rev-parse", "HEAD", cwd=root).strip()
    ph = f.content_hash if isinstance(f, plan_file.Plan) else None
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
