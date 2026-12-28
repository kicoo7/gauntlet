from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

from gauntlet.agents.shared import plan_loop, records
from gauntlet.agents.shared.records import Event, Install
from gauntlet.core import approvals, caps, git_ops, state
from gauntlet.core.errors import UsageError
from gauntlet.gate import gate_checks
from gauntlet.gate.gate_checks import Result
from gauntlet.gate.protocol import memory_check
from gauntlet.gate.protocol import plan as plan_file
from gauntlet.gate.testing import anticheat
from gauntlet.gate.testing.anticheat import Item, Scope, many
from gauntlet.memory import episodes, gate_runs, retro_ledger, story
from gauntlet.memory.episodes import Handoff
from gauntlet.memory.gate_runs import GateRun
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
    code_head: str = ""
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


_PLAN_PATH = ".gauntlet/plan.md"
_EPISODES_PATH = memory_check.EPISODES


def _is_regular_file_diff(out: str, target: str) -> bool:
    parts = out.rstrip("\0").split("\0")
    return (
        len(parts) == 2 and parts[1] == target and parts[0].split()[1:2] in (["100644"], ["100755"])
    )


def _is_single_file_commit(root: Path, sha: str, target: str) -> bool:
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
    return bool(out) and _is_regular_file_diff(out, target)


def _single_parent(root: Path, sha: str) -> str | None:
    out = git_ops.try_git("rev-list", "--parents", "-n", "1", sha, cwd=root)
    parents = (out or "").split()[1:]
    return parents[0] if len(parents) == 1 else None


def _episodes_parent(root: Path, base: str, sha: str) -> str | None:
    if sha == base or not _is_single_file_commit(root, sha, _EPISODES_PATH):
        return None
    return _single_parent(root, sha)


def _tail_base(root: Path, base: str, head: str) -> str:
    cur = head
    while base and cur and (parent := _episodes_parent(root, base, cur)) is not None:
        cur = parent
    return cur


def _memory_dirty(root: Path) -> bool:
    return any(p.startswith(memory_check.MEMORY_PREFIX) for p in git_ops.uncommitted(root))


def _tail_scope(root: Path, base: str, branch: str) -> Scope:
    settings = caps.committed(root).settings
    ctx = gate_checks.context(root, settings, base, root)
    app = approvals.load(root, branch or None)
    given = {g.id: g.commit for g in app.given}
    return Scope(ctx, app.items, app.local_files, given=given)


def _valid_parts(root: Path, branch: str, part: int) -> tuple[int, ...]:
    found = plan_file.read(root, branch or None)
    return tuple(plan_file.part_numbers(found)) if isinstance(found, plan_file.Plan) else (part,)


def _valid_episodes_tail(
    root: Path, base: str, head: str, code_head: str, branch: str, part: int
) -> str | None:
    if code_head == head:
        return None
    if _memory_dirty(root):
        return f"uncommitted changes under {memory_check.MEMORY_PREFIX} on {head[:12]}"
    scope = _tail_scope(root, base, branch)
    mem = memory_check.check(scope, branch or None, part, _valid_parts(root, branch, part))
    if mem.status == "fail":
        return f"episodes-only tail commit failed {memory_check.NAME}: {mem.detail}"
    sec = anticheat.check(anticheat.SECRETS, scope)
    if sec.status == "fail":
        return f"episodes-only tail commit failed {anticheat.SECRETS}: {sec.detail}"
    return None


def _tail_commits(root: Path, code_head: str, head: str) -> frozenset[str]:
    if not code_head or code_head == head:
        return frozenset()
    out = git_ops.try_git("rev-list", f"{code_head}..{head}", cwd=root)
    return frozenset(line for line in (out or "").splitlines() if line)


def _resolve_tail(
    root: Path, base: str, head: str, branch: str, part: int
) -> tuple[str, str | None, frozenset[str]]:
    raw_code = _tail_base(root, base, head)
    err = _valid_episodes_tail(root, base, head, raw_code, branch, part)
    if err is not None:
        return head, err, frozenset()
    return raw_code, None, _tail_commits(root, raw_code, head)


def _exempt_commits(root: Path, commits: Sequence[tuple[str, str, str]]) -> frozenset[str]:
    return frozenset(sha for sha, _, _ in commits if _is_single_file_commit(root, sha, _PLAN_PATH))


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
    root: Path, branch: str, part: int, head: str, code_head: str
) -> tuple[RetroEntry | None, str | None]:
    if not branch or not head:
        return None, None
    rows, err = _retro_rows(root)
    if err is not None:
        return None, err
    return _matching_retro(rows, branch, part, (head, code_head)), None


def _approved_pair(root: Path, cur: str, branch: str) -> tuple[str | None, frozenset[str]]:
    a_cur, a_b = approvals.load(root, cur or None), approvals.load(root, branch or None)
    return a_cur.plan_hash or a_b.plan_hash, a_cur.items | a_b.items


def evidence(root: Path, part: int | None, base: str) -> Evidence:
    head = (git_ops.try_git("rev-parse", "HEAD", cwd=root) or "").strip()
    b, cur, p = _story_ref(root, part, head)
    ah, items = _approved_pair(root, cur, b)
    inst, mode = records.read_install(root), plan_loop.receipts_mode(root)
    evs, hos, gp = _story_records(root, b, cur, p)
    sets, cmts = tuple(records.settings_files(root)), _branch_commits(root, base, head)
    code_head, tail_err, tail_exempt = _resolve_tail(root, base, head, b, p)
    re, re_err = _load_retro(root, b, p, head, code_head)
    exempt = _exempt_commits(root, cmts) | tail_exempt
    return Evidence(
        mode,
        b,
        cur,
        p,
        head,
        base,
        ah,
        evs,
        hos,
        gp,
        inst,
        sets,
        cmts,
        items,
        re,
        re_err,
        exempt,
        code_head,
        tail_err,
    )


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


def _valid_heads(ev: Evidence) -> tuple[str, ...]:
    if ev.tail_error is not None or not ev.code_head:
        return (ev.head,)
    return (ev.head, ev.code_head)


def _review_head(ev: Evidence) -> str:
    if ev.gate_pass is not None and ev.gate_pass.head in _valid_heads(ev):
        return ev.gate_pass.head
    return ev.head


def _review_handoffs(ev: Evidence, pass_at: float) -> list[Handoff]:
    key = ("code-reviewer", "approved", _review_head(ev))
    return [h for h in ev.handoffs if (h.role, h.verdict, h.head) == key and h.at > pass_at]


def _valid_agent_reviews(ev: Evidence, pass_at: float) -> list[Handoff]:
    coders = _sessions(ev, "coder")
    return [h for h in _review_handoffs(ev, pass_at) if h.session not in coders]


def _agent_review(ev: Evidence, pass_at: float) -> Result:
    target = _review_head(ev)
    if not _review_handoffs(ev, pass_at):
        err = f"no code-reviewer approved receipt on {target[:12]} after gate pass ({AGENT_NOTE})"
        return _fail(REVIEW_RECEIPT, err)
    if not _valid_agent_reviews(ev, pass_at):
        err = f"code-reviewer receipt uses the same session as a coder ({AGENT_NOTE})"
        return _fail(REVIEW_RECEIPT, err)
    msg = f"part {ev.part}: agent-written review receipt on {target[:12]} (agent; {AGENT_NOTE})"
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
    target = _review_head(ev)
    if earliest.at <= pass_at:
        return f"{_CODE_REV} {aid} first started before the passing gate on {target[:12]}"
    if (earliest.head, last_stop.head) != (target, target):
        return f"{_CODE_REV} {aid} did not run cleanly on {target[:12]}"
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
    target = _review_head(ev)
    last_err = f"no fresh {_CODE_REV} ran on {target[:12]} after the passing gate"
    for aid in _code_reviewer_ids(ev):
        if (err := _check_reviewer_id(ev, aid, pass_at)) is None:
            msg = f"part {ev.part}: reviewed by {_CODE_REV} {aid} on {target[:12]} (hooks)"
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


def _valid_gate_pass(ev: Evidence) -> float | None:
    gp = ev.gate_pass
    return gp.at if gp is not None and _is_pushable(gp, _valid_heads(ev), ev.base) else None


def _dispatch_review(ev: Evidence, pass_at: float) -> Result:
    return _agent_review(ev, pass_at) if ev.mode == "agent" else _hooks_review(ev, pass_at)


def review_receipt(ev: Evidence) -> Result:
    if ev.approved_hash is None:
        return _fail(REVIEW_RECEIPT, "plan not approved yet")
    if ev.tail_error is not None:
        return _fail(REVIEW_RECEIPT, ev.tail_error)
    if (pass_at := _valid_gate_pass(ev)) is None:
        return _fail(REVIEW_RECEIPT, f"run gauntlet-next gate on HEAD ({ev.head[:12]}) first")
    if err := _role_check_for_review(ev, ev.approved_hash):
        return _fail(REVIEW_RECEIPT, err)
    return _dispatch_review(ev, pass_at)


def _story_branch(root: Path) -> str | None:
    if not git_ops.current_branch(root):
        return None
    try:
        return story.key(root, None)[0]
    except UsageError:
        return None


def _pushable_runs(
    root: Path, branch: str, head: str, heads: Sequence[str] | None = None
) -> list[GateRun]:
    if not (base := default_base(root)):
        return []
    accepted = (head,) if heads is None else heads
    return [r for r in gate_runs.passes(root, branch) if _is_pushable(r, accepted, base)]


def _tail_allows(
    root: Path, base: str, head: str, code_head: str, branch: str, best: GateRun
) -> bool:
    return best.head == head or (
        _valid_episodes_tail(root, base, head, code_head, branch, best.part) is None
    )


def pushed_part(root: Path, head: str) -> int | None:
    if not (branch := _story_branch(root)) or not (base := default_base(root)):
        return None
    code_head = _tail_base(root, base, head)
    if not (full := _pushable_runs(root, branch, head, (head, code_head))):
        return None
    best = max(full, key=lambda r: r.at)
    return best.part if _tail_allows(root, base, head, code_head, branch, best) else None


def _retro_after(ev: Evidence) -> float | None:
    if (pass_at := _valid_gate_pass(ev)) is None:
        return None
    if (review_at := _latest_review_at(ev, pass_at)) is None:
        return None
    return max(pass_at, review_at)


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
