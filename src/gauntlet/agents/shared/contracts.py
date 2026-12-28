import re
from collections.abc import Sequence
from dataclasses import dataclass, replace
from pathlib import Path

from gauntlet.agents.shared import plan_loop, records
from gauntlet.agents.shared.records import Event, Install
from gauntlet.core import approvals, caps, git_ops, state
from gauntlet.core.errors import UsageError
from gauntlet.gate import gate_checks
from gauntlet.gate.gate_checks import Result
from gauntlet.gate.protocol import memory_check
from gauntlet.gate.testing import anticheat
from gauntlet.gate.testing.anticheat import Item, Scope, many
from gauntlet.memory import episodes, gate_runs, repo_memory, retro_ledger, story
from gauntlet.memory.episodes import Handoff
from gauntlet.memory.gate_runs import GateRun
from gauntlet.memory.repo_memory import CompactedEpisode
from gauntlet.memory.retro_ledger import RetroEntry

ROLE_RECEIPTS, REVIEW_RECEIPT = "role-receipts", "review-receipt"
AGENT_NOTE = "on Claude Code run gauntlet-next install-agents"
PLAN_BLOCKER_MSG = "stop and ask the user to approve an amended plan"
_REPLAN = "edit the plan and ask the user to approve it again"
_PLANNER, _PLAN_REV = "gauntlet-planner", "gauntlet-plan-reviewer"
_CODER, _CODE_REV = "gauntlet-coder", "gauntlet-code-reviewer"


@dataclass(frozen=True)
class Evidence:
    mode: str
    branch: str
    current: str
    part: int
    head: str
    base: str
    approved_hash: str | None
    events: tuple[Event, ...]
    handoffs: tuple[Handoff, ...]
    gate_pass: GateRun | None
    install: Install | None
    settings: tuple[Path, ...]
    commits: tuple[tuple[str, str, str], ...] = ()
    approved: frozenset[str] = frozenset()
    retro: RetroEntry | None = None
    retro_error: str | None = None
    exempt_commits: frozenset[str] = frozenset()
    tail_heads: tuple[str, ...] = ()
    tail_error: str | None = None


def _commit_dicts(root: Path, rng: str, log: str) -> tuple[dict[str, str], dict[str, str]]:
    p_lines = git_ops.git("patch-id", "--stable", cwd=root, stdin=log).splitlines()
    pids = {c: p for p, c in (ln.split() for ln in p_lines)}
    s_lines = git_ops.git("log", "--no-merges", "--reverse", "--format=%H %s", rng, cwd=root)
    subjs = {ln.partition(" ")[0]: ln.partition(" ")[2] for ln in s_lines.splitlines()}
    return pids, subjs


def _log_shas(root: Path, rng: str) -> tuple[str, list[str]]:
    opts = ("--no-merges", "--reverse", "-p", "--no-color", "--no-ext-diff", "--no-textconv")
    log = git_ops.try_git("log", *opts, "--format=commit %H", rng, cwd=root) or ""
    return log, [ln.removeprefix("commit ") for ln in log.splitlines() if ln.startswith("commit ")]


def _branch_commits(root: Path, base: str, head: str) -> tuple[tuple[str, str, str], ...]:
    if not base or not head or base == head:
        return ()
    rng = f"{base}..{head}"
    log, shas = _log_shas(root, rng)
    if not shas:
        return ()
    pids, subjs = _commit_dicts(root, rng, log)
    return tuple((sha, pids.get(sha, ""), subjs.get(sha, "")) for sha in shas)


def _is_regular_plan_diff(out: str) -> bool:
    parts = out.rstrip("\0").split("\0")
    return (
        len(parts) == 2
        and parts[1] == ".gauntlet/plan.md"
        and parts[0].split()[1:2] in (["100644"], ["100755"])
    )


def _is_plan_only_commit(root: Path, sha: str) -> bool:
    out = git_ops.try_git(
        "diff-tree",
        "--root",
        "--no-commit-id",
        "--no-renames",
        "--ignore-submodules=none",
        "--raw",
        "-z",
        "-r",
        sha,
        cwd=root,
    )
    return bool(out) and _is_regular_plan_diff(out)


def _exempt_commits(root: Path, commits: Sequence[tuple[str, str, str]]) -> frozenset[str]:
    return frozenset(
        s
        for s, _, _ in commits
        if _is_plan_only_commit(root, s) or repo_memory.episodes_parent(root, s) is not None
    )


_OUTCOMES = frozenset({"pass", "fail", "partial", "blocked", "changes"})
_SAFE_FILE = re.compile(r"^[A-Za-z0-9._/+-]+$")


def _bad_path(f: str) -> bool:
    return not f or f[0] == "/" or ".." in f.split("/") or not all(32 <= ord(c) != 127 for c in f)


def _valid_files(root: Path, base: str, anchor: str, fs: Sequence[str]) -> bool:
    present, deleted = git_ops.changed_files(root, base) if base else ([], [])
    tracked = (git_ops.try_git("ls-tree", "-r", "--name-only", anchor, cwd=root) or "").splitlines()
    real = {*present, *deleted, *tracked}
    return all(not _bad_path(f) and (_SAFE_FILE.fullmatch(f) is not None or f in real) for f in fs)


def _row_at(rows: Sequence[CompactedEpisode], b: str, p: int) -> CompactedEpisode | None:
    return next((r for r in rows if (r.branch, r.part) == (b, p)), None)


def _curated(ep: CompactedEpisode | None, b: str) -> tuple[object, ...]:
    return (ep.task_type, ep.lessons, ep.prs) if ep else (repo_memory.infer_task_type(b), (), ())


def _curated_error(root: Path, base: str, anchor: str, b: str, p: int) -> str | None:
    head_row = _row_at(repo_memory.read_compacted(root), b, p)
    raw = git_ops.try_git("show", f"{anchor}:{memory_check.EPISODES}", cwd=root)
    prev_row = _row_at(repo_memory.parse_compacted(raw, anchor), b, p) if raw else None
    if _curated(head_row, b) != _curated(prev_row, b):
        return "episodes-only tail commit altered curated lessons, prs, or task_type"
    if head_row is None:
        return None
    if head_row.outcome not in _OUTCOMES:
        return "episodes-only tail commit has invalid outcome"
    if not _valid_files(root, base, anchor, head_row.files):
        return "episodes-only tail commit has unsafe files entry"
    return None


def _tail_checks(scope: Scope, b: str, p: int) -> str | None:
    rs = (memory_check.check(scope, b or None, p, (p,)), anticheat.check(anticheat.SECRETS, scope))
    return next(
        (
            f"episodes-only tail commit failed {r.name}: {r.detail}"
            for r in rs
            if r.status == "fail"
        ),
        None,
    )


def _valid_episodes_tail(
    root: Path, base: str, head: str, anchor: str, b: str, p: int, ch: Sequence[str]
) -> str | None:
    if len(ch) > 1 and any(
        f.startswith(memory_check.MEMORY_PREFIX) for f in git_ops.uncommitted(root)
    ):
        return f"uncommitted changes under {memory_check.MEMORY_PREFIX} on {head[:12]}"
    if anchor == head:
        return None
    scope = Scope(gate_checks.context(root, caps.committed(root).settings, anchor, root))
    return _tail_checks(scope, b, p) or _curated_error(root, base, anchor, b, p)


def _tail_cands(
    root: Path, base: str, head: str, b: str, p: int, ch: Sequence[str], cs: Sequence[GateRun]
) -> tuple[list[GateRun], list[GateRun]]:
    on_chain = [r for r in cs if _is_pushable(r, ch, base)]
    good = [r for r in on_chain if _valid_episodes_tail(root, base, head, r.head, b, p, ch) is None]
    return on_chain, good


def _resolve_tail(
    root: Path, base: str, head: str, b: str, p: int, cs: Sequence[GateRun]
) -> tuple[list[GateRun], tuple[str, ...], str | None, frozenset[str]]:
    ch = repo_memory.tail_chain(root, base, head)
    on_chain, good = _tail_cands(root, base, head, b, p, ch, cs)
    if good:
        return good, ch, None, frozenset()
    anchor = on_chain[0].head if on_chain else (ch[-1] if ch else head)
    if err := _valid_episodes_tail(root, base, head, anchor, b, p, ch):
        return [], (head,), err, frozenset(ch[:-1])
    return [], ch, None, frozenset()


def _story_ref(root: Path, part: int | None, head: str) -> tuple[str, str, int]:
    if not (cur := git_ops.current_branch(root)):
        return "", "", part or 1
    b, p = story.key(root)
    chosen = pushed_part(root, head) if part is None else part
    return b, cur, chosen or p


def _story_records(
    root: Path, branch: str, cur: str, part: int
) -> tuple[tuple[Event, ...], tuple[Handoff, ...], GateRun | None]:
    names = {branch, cur} - {""}
    evs = tuple(e for e in records.events(root) if e.branch in names)
    hos = tuple(episodes.handoffs(root, branch)) if branch else ()
    return evs, hos, gate_runs.last_pass(root, branch, part) if branch else None


def _retro_rows(root: Path) -> tuple[list[RetroEntry], str | None]:
    try:
        return retro_ledger.entries(root), None
    except UsageError as err:
        return [], str(err)


def _matching_retro(
    rows: Sequence[RetroEntry], branch: str, part: int, heads: Sequence[str]
) -> RetroEntry | None:
    found = [r for r in rows if (r.branch, r.part) == (branch, part) and r.head in heads]
    return max(found, key=lambda r: r.at) if found else None


def _load_retro(
    root: Path, branch: str, part: int, heads: Sequence[str]
) -> tuple[RetroEntry | None, str | None]:
    if not branch or not heads:
        return None, None
    rows, err = _retro_rows(root)
    if err is not None:
        return None, err
    return _matching_retro(rows, branch, part, heads), None


def _apply_good(ev: Evidence, good: Sequence[GateRun]) -> Evidence:
    if not good:
        return ev
    ok = (r for r in good if _latest_review_at(replace(ev, head=r.head), r.at) is not None)
    return replace(ev, gate_pass=next(ok, good[0]))


def evidence(root: Path, part: int | None, base: str) -> Evidence:
    head = (git_ops.try_git("rev-parse", "HEAD", cwd=root) or "").strip()
    b, cur, p = _story_ref(root, part, head)
    a_cur, a_b = approvals.load(root, cur or None), approvals.load(root, b or None)
    inst, mode = records.read_install(root), plan_loop.receipts_mode(root)
    evs, hos, gp = _story_records(root, b, cur, p)
    sets, cmts = tuple(records.settings_files(root)), _branch_commits(root, base, head)
    ah, items = a_cur.plan_hash or a_b.plan_hash, a_cur.items | a_b.items
    good, heads, tail_err, bad_tail = _resolve_tail(
        root, base, head, b, p, gate_runs.part_passes(root, b, p)
    )
    re, re_err = _load_retro(root, b, p, heads)
    exempt = _exempt_commits(root, cmts) - bad_tail
    args = (mode, b, cur, p, head, base, ah, evs, hos, gp, inst, sets, cmts, items, re, re_err)
    return _apply_good(Evidence(*args, exempt, heads, tail_err), good)


def _plan_blocker(ev: Evidence) -> str | None:
    roles = ("coder", "code-reviewer")
    for ho in ev.handoffs:
        if (ho.verdict, ho.approved_hash) == (
            "plan-blocker",
            ev.approved_hash,
        ) and ho.role in roles:
            return f"plan blocker recorded by {ho.role}: {PLAN_BLOCKER_MSG}"
    return None


def _types_by_id(events: Sequence[Event]) -> dict[str, set[str]]:
    found: dict[str, set[str]] = {}
    for e in events:
        if e.agent_id and e.agent_type:
            found.setdefault(e.agent_id, set()).add(e.agent_type)
    return found


def _role_receipt_events(events: Sequence[Event], aid: str, role: str, after: float) -> list[Event]:
    key = ("receipt", aid, role)
    return [e for e in events if (e.kind, e.agent_id, e.role) == key and e.at >= after]


def _approved_receipt_at(
    events: Sequence[Event], aid: str, role: str, after: float
) -> float | None:
    recs = _role_receipt_events(events, aid, role, after)
    if not recs:
        return None
    latest = max(recs, key=lambda e: e.at)
    return latest.at if latest.verdict == "approved" else None


def _approved_receipt(events: Sequence[Event], aid: str, role: str, after: float) -> bool:
    return _approved_receipt_at(events, aid, role, after) is not None


def _stops(evs: Sequence[Event], who: str, h: str | None) -> list[Event]:
    return [e for e in evs if (e.kind, e.agent_type, e.plan_hash) == ("stop", who, h)]


def _planner_stop(ev: Evidence) -> tuple[Event | None, str | None]:
    stops = _stops(ev.events, _PLANNER, ev.approved_hash)
    return (min(stops, key=lambda e: e.at), None) if stops else (None, f"no stop for {_PLANNER}")


def _record_commit_event(e: Event, shas: set[str], pids: set[str], authors: dict[str, str]) -> None:
    for sha, pid in e.commits:
        if e.agent_type == _CODER:
            shas.add(sha)
            if pid:
                pids.add(pid)
        else:
            authors[sha] = e.agent_type or "the main agent"


def _coder_records(events: Sequence[Event]) -> tuple[set[str], set[str], dict[str, str]]:
    shas, pids, authors = set[str](), set[str](), dict[str, str]()
    for e in events:
        if e.kind == "commits":
            _record_commit_event(e, shas, pids, authors)
    return shas, pids, authors


def _is_attributed(
    sha: str, pid: str, ev: Evidence, coder_shas: set[str], coder_pids: set[str]
) -> bool:
    return sha in coder_shas or sha in ev.exempt_commits or bool(pid and pid in coder_pids)


def _commit_items(ev: Evidence) -> list[Item]:
    coder_shas, coder_pids, authors = _coder_records(ev.events)
    items: list[Item] = []
    for sha, pid, subj in ev.commits:
        if not _is_attributed(sha, pid, ev, coder_shas, coder_pids):
            who = authors.get(sha, "an unrecorded caller")
            text = f'commit {sha[:12]} "{subj}" was made by {who}, not by a {_CODER} subagent'
            items.append(Item(f"unattributed-commit:{sha[:12]}", text))
    return items


def _plan_handoffs(ev: Evidence, role: str, verdict: str) -> list[Handoff]:
    k = (role, verdict, ev.approved_hash)
    return [h for h in ev.handoffs if (h.role, h.verdict, h.plan_hash) == k]


def _fail(name: str, detail: str) -> Result:
    return Result(name, "fail", detail)


def _sessions(ev: Evidence, role: str) -> set[str]:
    return {h.session for h in ev.handoffs if h.role == role}


def _changes(ev: Evidence, plan_hash: str) -> str | None:
    who = ", ".join(plan_loop.changes_on(ev.handoffs, ev.events, plan_hash))
    return f"{who} recorded changes on the approved plan hash: {_REPLAN}" if who else None


def _too_few(reviewers: Sequence[str], role: str) -> str | None:
    n, needed = len(reviewers), plan_loop.REVIEWERS
    text = f"{n} of {needed} {role} approvals on the approved plan hash"
    return f"{text}: run gauntlet-next receipt plan-status" if n < needed else None


def _agent_role_receipts(ev: Evidence, plan_hash: str) -> Result:
    if changes := _changes(ev, plan_hash):
        return _fail(ROLE_RECEIPTS, changes)
    if not _plan_handoffs(ev, "planner", "done"):
        return _fail(ROLE_RECEIPTS, f"no planner receipt 'done' for plan ({AGENT_NOTE})")
    if few := _too_few(plan_loop.agent_reviewers(ev.handoffs, plan_hash), "plan-reviewer"):
        return _fail(ROLE_RECEIPTS, f"{few} ({AGENT_NOTE})")
    ok = f"agent-written receipts, not verified by the host (agent; {AGENT_NOTE})"
    return Result(ROLE_RECEIPTS, "pass", ok)


def _hooks_plan_check(ev: Evidence, plan_hash: str) -> tuple[list[str], str | None]:
    """The ids of the planner and its plan reviewers, and why the host cannot vouch for them."""
    problem = _changes(ev, plan_hash) or plan_loop.install_problem(ev.install, ev.settings)
    if problem:
        return [], problem
    planner, missing = _planner_stop(ev)
    if planner is None:
        return [], missing
    reviewers = plan_loop.host_reviewers(ev.events, plan_hash)
    ids = [planner.agent_id or "?", *reviewers[: plan_loop.REVIEWERS]]
    return ids, _too_few(reviewers, _PLAN_REV)


def _coder_commit_count(ev: Evidence) -> int:
    return sum(sha not in ev.exempt_commits for sha, _, _ in ev.commits)


def _hooks_role_receipts(ev: Evidence, plan_hash: str, scope: Scope) -> Result:
    ids, err = _hooks_plan_check(ev, plan_hash)
    if err is not None:
        return _fail(ROLE_RECEIPTS, err)
    pid, *rids = (agent_id[:8] for agent_id in ids)
    by = f"{_PLAN_REV} {' and '.join(rids)}"
    n = many(_coder_commit_count(ev), "commit")
    ok = f"plan by {_PLANNER} {pid}, reviewed by {by}, {n} by {_CODER} (hooks)"
    return anticheat.settled(ROLE_RECEIPTS, _commit_items(ev), scope, ok, "unattributed commit")


def role_receipts(ev: Evidence, scope: Scope) -> Result:
    if ev.approved_hash is None:
        return Result(ROLE_RECEIPTS, "skip", "plan not approved yet")
    if blocker := _plan_blocker(ev):
        return _fail(ROLE_RECEIPTS, blocker)
    if ev.mode == "agent":
        return _agent_role_receipts(ev, ev.approved_hash)
    return _hooks_role_receipts(ev, ev.approved_hash, scope)


def _review_handoffs(ev: Evidence, pass_at: float) -> list[Handoff]:
    key = ("code-reviewer", "approved", ev.head)
    return [h for h in ev.handoffs if (h.role, h.verdict, h.head) == key and h.at > pass_at]


def _valid_agent_reviews(ev: Evidence, pass_at: float) -> list[Handoff]:
    coders = _sessions(ev, "coder")
    return [h for h in _review_handoffs(ev, pass_at) if h.session not in coders]


def _agent_review(ev: Evidence, pass_at: float) -> Result:
    if not _review_handoffs(ev, pass_at):
        err = f"no code-reviewer approved receipt on {ev.head[:12]} after gate pass ({AGENT_NOTE})"
        return _fail(REVIEW_RECEIPT, err)
    if not _valid_agent_reviews(ev, pass_at):
        err = f"code-reviewer receipt uses the same session as a coder ({AGENT_NOTE})"
        return _fail(REVIEW_RECEIPT, err)
    msg = f"part {ev.part}: agent-written review receipt on {ev.head[:12]} (agent; {AGENT_NOTE})"
    return Result(REVIEW_RECEIPT, "pass", msg)


def _by_kind(events: Sequence[Event], kind: str) -> list[Event]:
    return [e for e in events if e.kind == kind]


def _reviewer_bounds(mine: Sequence[Event]) -> tuple[Event, Event] | None:
    starts, stops = _by_kind(mine, "start"), _by_kind(mine, "stop")
    if not starts or not stops:
        return None
    return min(starts, key=lambda e: e.at), max(stops, key=lambda e: e.at)


def _check_reviewer_timing(
    ev: Evidence, aid: str, mine: Sequence[Event], bounds: tuple[Event, Event], pass_at: float
) -> str | None:
    earliest, last_stop = bounds
    if earliest.at <= pass_at:
        return f"{_CODE_REV} {aid} first started before the passing gate on {ev.head[:12]}"
    if (earliest.head, last_stop.head) != (ev.head, ev.head):
        return f"{_CODE_REV} {aid} did not run cleanly on {ev.head[:12]}"
    if not _approved_receipt(mine, aid, "code-reviewer", earliest.at):
        return f"{_CODE_REV} {aid} recorded no approved receipt after starting"
    return None


def _check_reviewer_id(ev: Evidence, aid: str, pass_at: float) -> str | None:
    mine = [e for e in ev.events if e.agent_id == aid]
    bounds = _reviewer_bounds(mine)
    if bounds is None:
        return f"{_CODE_REV} {aid} has no start and stop record"
    return _check_reviewer_timing(ev, aid, mine, bounds, pass_at)


def _code_reviewer_ids(ev: Evidence) -> list[str]:
    return [aid for aid, ts in _types_by_id(ev.events).items() if ts == {_CODE_REV}]


def _hooks_reviewer_at(ev: Evidence, aid: str, pass_at: float) -> float | None:
    mine = [e for e in ev.events if e.agent_id == aid]
    bounds = _reviewer_bounds(mine)
    if bounds is None or _check_reviewer_timing(ev, aid, mine, bounds, pass_at) is not None:
        return None
    return _approved_receipt_at(mine, aid, "code-reviewer", bounds[0].at)


def _latest_hooks_review_at(ev: Evidence, pass_at: float) -> float | None:
    times = [
        at
        for aid in _code_reviewer_ids(ev)
        if (at := _hooks_reviewer_at(ev, aid, pass_at)) is not None
    ]
    return max(times) if times else None


def _latest_review_at(ev: Evidence, pass_at: float) -> float | None:
    if ev.mode == "agent":
        revs = _valid_agent_reviews(ev, pass_at)
        return max(h.at for h in revs) if revs else None
    return _latest_hooks_review_at(ev, pass_at)


def _hooks_review(ev: Evidence, pass_at: float) -> Result:
    last_err = f"no fresh {_CODE_REV} ran on {ev.head[:12]} after the passing gate"
    for aid in _code_reviewer_ids(ev):
        if (err := _check_reviewer_id(ev, aid, pass_at)) is None:
            msg = f"part {ev.part}: reviewed by {_CODE_REV} {aid} on {ev.head[:12]} (hooks)"
            return Result(REVIEW_RECEIPT, "pass", msg)
        last_err = err
    return _fail(REVIEW_RECEIPT, last_err)


def _unapproved_commit(ev: Evidence) -> str | None:
    items = (f"{i.text} [{i.approval}]" for i in _commit_items(ev) if i.approval not in ev.approved)
    return next(items, None)


def _role_check_for_review(ev: Evidence, plan_hash: str) -> str | None:
    if blocker := _plan_blocker(ev):
        return blocker
    if ev.mode == "agent":
        res = _agent_role_receipts(ev, plan_hash)
        return res.detail if res.status == "fail" else None
    _, err = _hooks_plan_check(ev, plan_hash)
    return err or _unapproved_commit(ev)


def default_base(root: Path) -> str | None:
    branch = caps.committed(root).settings.default_branch
    out = git_ops.try_git("merge-base", "HEAD", f"refs/remotes/origin/{branch}", cwd=root)
    return out.strip() if out else None


def _is_pushable(run: GateRun, heads: Sequence[str], base: str) -> bool:
    return bool(base) and not run.fast and run.base == base and run.head in heads


def _valid_gate_pass(ev: Evidence) -> GateRun | None:
    gp = ev.gate_pass
    hs = ev.tail_heads if ev.tail_heads and ev.tail_error is None else (ev.head,)
    return gp if gp is not None and _is_pushable(gp, hs, ev.base) else None


def review_receipt(ev: Evidence) -> Result:
    if ev.approved_hash is None:
        return _fail(REVIEW_RECEIPT, "plan not approved yet")
    if ev.tail_error is not None:
        return _fail(REVIEW_RECEIPT, ev.tail_error)
    if (gp := _valid_gate_pass(ev)) is None:
        return _fail(REVIEW_RECEIPT, f"run gauntlet-next gate on HEAD ({ev.head[:12]}) first")
    if err := _role_check_for_review(ev, ev.approved_hash):
        return _fail(REVIEW_RECEIPT, err)
    rev = replace(ev, head=gp.head)
    return _agent_review(rev, gp.at) if ev.mode == "agent" else _hooks_review(rev, gp.at)


def _story_branch(root: Path) -> str | None:
    if not git_ops.current_branch(root):
        return None
    try:
        return story.key(root, None)[0]
    except UsageError:
        return None


def _pushable_runs(root: Path, b: str, head: str, hs: Sequence[str] | None = None) -> list[GateRun]:
    if not (base := default_base(root)):
        return []
    return [
        r for r in gate_runs.passes(root, b) if _is_pushable(r, (head,) if hs is None else hs, base)
    ]


def pushed_part(root: Path, head: str) -> int | None:
    if not (b := _story_branch(root)) or not (base := default_base(root)):
        return None
    ch = repo_memory.tail_chain(root, base, head)
    valid = [
        r
        for r in _pushable_runs(root, b, head, ch)
        if _valid_episodes_tail(root, base, head, r.head, b, r.part, ch) is None
    ]
    return max(valid, key=lambda r: r.at).part if valid else None


def _retro_after(ev: Evidence) -> float | None:
    if (gp := _valid_gate_pass(ev)) is None:
        return None
    if (review_at := _latest_review_at(replace(ev, head=gp.head), gp.at)) is None:
        return None
    return max(gp.at, review_at)


def _retro_timing_error(ev: Evidence, entry: RetroEntry) -> str | None:
    if entry.at > state.now():
        return (
            f"retro entry for part {ev.part} on {ev.head[:12]} is dated in the future; "
            f"run gauntlet-next retro --part {ev.part}"
        )
    after = _retro_after(ev)
    if after is None or entry.at < after:
        return (
            f"retro for part {ev.part} on {ev.head[:12]} predates the latest gate pass or "
            f"code review; run gauntlet-next retro --part {ev.part}"
        )
    return None


def check_retro(ev: Evidence) -> str | None:
    if ev.retro_error is not None:
        return (
            f"retro.jsonl is invalid ({ev.retro_error}); "
            f"fix it and run gauntlet-next retro --part {ev.part}"
        )
    if ev.retro is None:
        return f"run gauntlet-next retro --part {ev.part} on HEAD ({ev.head[:12]}) first"
    return _retro_timing_error(ev, ev.retro)


def before_push(root: Path) -> str | None:
    head = (git_ops.try_git("rev-parse", "HEAD", cwd=root) or "").strip()
    if not head:
        return "no HEAD commit"
    if (part := pushed_part(root, head)) is None:
        return f"run gauntlet-next gate on HEAD ({head[:12]}) first"
    base = git_ops.base_commit(root, caps.committed(root).settings.default_branch, None)
    ev = evidence(root, part, base)
    res = review_receipt(ev)
    return res.detail if res.status == "fail" else check_retro(ev)
