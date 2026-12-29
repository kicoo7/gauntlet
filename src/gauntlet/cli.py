import argparse
import secrets
import shlex
import signal
import sys
from collections.abc import Callable, Generator, Sequence
from contextlib import contextmanager
from pathlib import Path
from typing import Any, NamedTuple

from gauntlet import __version__
from gauntlet.agents.shared import guard, installer, plan_loop, roles
from gauntlet.ci import logs as ci_logs
from gauntlet.ci import output as ci_output
from gauntlet.core import approvals, brand, caps, config, git_ops, live_card, models, state
from gauntlet.core.config import Config
from gauntlet.core.errors import EXIT_ASK_USER, EXIT_CHECK_FAILED, EXIT_OK, EXIT_USAGE, UsageError
from gauntlet.gate import gate, sabotage
from gauntlet.gate.protocol import locks, plan_checks
from gauntlet.gate.protocol import plan as plan_file
from gauntlet.gate.protocol.plan import Absent, Plan
from gauntlet.gate.static import rules
from gauntlet.gate.testing import anticheat
from gauntlet.gate.testing.anticheat import many
from gauntlet.memory import commands as memory_commands
from gauntlet.memory import recall, retro
from gauntlet.setup import freshness, scan_probe, setup_scan

PROG = "gauntlet-next"
HOOK_API = 2
NOT_BUILT = (
    "checks",
    "stats",
)


class Outcome(NamedTuple):
    code: int
    next_step: str


def _not_built(command: str) -> Outcome:
    print(f"{PROG}: '{command}' is not built yet", file=sys.stderr)
    return Outcome(EXIT_USAGE, f"skip '{PROG} {command}' and tell the user this version lacks it")


def _validate_waive(waive: Sequence[str], ci: bool) -> frozenset[str]:
    if not waive:
        return frozenset()
    if not ci:
        raise UsageError("--waive requires --ci", f"pass --ci with --waive, or run {PROG} approve")
    if bad := sorted(set(waive) - gate.CI_WAIVABLE):
        raise UsageError(
            f"--waive does not allow: {', '.join(bad)}",
            f"allowed: {', '.join(sorted(gate.CI_WAIVABLE))}",
        )
    return frozenset(waive)


def _validate_gate(root: Path, args: argparse.Namespace) -> frozenset[str]:
    ci = bool(getattr(args, "ci", False))
    if ci and any((args.hook, args.fast, args.only)):
        raise UsageError(
            "--ci cannot be combined with --hook, --fast, or --only", f"run {PROG} gate --ci"
        )
    waived = _validate_waive(getattr(args, "waive", ()), ci)
    if ci and args.base:
        git_ops.resolve_commit(root, args.base)
    return waived


def _gate(args: argparse.Namespace) -> Outcome:
    root = config.repo_root()
    waived = _validate_gate(root, args)
    if args.hook:
        if any((args.only, args.part, args.base, args.fast, args.no_baseline_cache)):
            raise UsageError(
                "--hook cannot be combined with full-gate options",
                f"run {PROG} gate --hook on its own",
            )
        try:
            settings = config.load(root)
        except UsageError as error:
            print(f"{PROG}: warning: {error}; skipping pre-commit hook", file=sys.stderr)
            return Outcome(EXIT_OK, "fix .gauntlet.json before running the full gate")
        verdict = sabotage.run_hook(root, settings, as_json=args.json)
        return Outcome(EXIT_OK if verdict.ok else EXIT_CHECK_FAILED, verdict.next_step)
    settings = config.load(root)
    if git_ops.current_branch(root) == settings.default_branch:
        raise UsageError(
            f"HEAD is on the default branch '{settings.default_branch}', and the gate checks a "
            "story branch against it",
            "create a story branch (git switch -c <branch-name>), commit the work there, then "
            f"run {PROG} gate again",
        )
    options = gate.Options(
        args.base,
        args.only,
        args.json,
        args.no_baseline_cache,
        args.part,
        args.fast,
        bool(getattr(args, "ci", False)),
        waived,
    )
    verdict = gate.run(root, settings, options)
    if verdict.stop:
        return Outcome(EXIT_ASK_USER, verdict.next_step)
    return Outcome(EXIT_OK if verdict.ok else EXIT_CHECK_FAILED, verdict.next_step)


def _approval_branch(root: Path, settings: Config) -> str:
    branch = git_ops.current_branch(root)
    if branch is None or branch == settings.default_branch:
        where = "on no branch" if branch is None else f"on the default branch '{branch}'"
        raise UsageError(
            f"HEAD is {where}, and approvals are kept for a story branch",
            f"switch to the story branch, then run {PROG} approve again",
        )
    return branch


def _loop_proof(root: Path, branch: str, plan: Plan) -> str:
    """The proof that this very plan went through its loop, under the committed settings."""
    status = plan_loop.status(root, branch, plan, caps.committed(root).settings.memory)
    if status.problems:
        raise UsageError(
            f"the plan loop of '{branch}' is not proven: {'; '.join(status.problems)}",
            f"run {PROG} receipt plan-status, finish the loop, then ask the user again",
        )
    return plan_loop.proof(status)


def _approve_plan(root: Path, settings: Config, branch: str, head: str) -> Outcome:
    plan = plan_file.read(root, branch)
    if isinstance(plan, Absent):
        raise UsageError(
            f"{plan.reason}, so there is no plan to approve",
            f"write the plan of '{branch}' to {plan_file.PLAN_FILE}, then ask the user again",
        )
    problems = plan_checks.problems(plan, settings)
    if problems:
        raise UsageError(
            f"{plan_file.PLAN_FILE} is not a plan a story can be held to: {'; '.join(problems)}",
            f"correct {plan_file.PLAN_FILE}, then ask the user to confirm it again",
        )
    proof = _loop_proof(root, branch, plan)
    local = anticheat.local_files(root, settings)
    approvals.approve_plan(root, branch, plan.content_hash, local, head)
    files = f": {', '.join(local)}" if local else ""
    print(
        f"approved the plan of '{branch}' at {head[:12]}, its scenarios and tasks hashed as "
        f"{plan.content_hash[:12]}, {many(len(local), 'local file')} recorded{files}\n{proof}",
        flush=True,
    )
    return Outcome(
        EXIT_OK, "start the story: commit the scenario tests alone, before any product code"
    )


def _extend_caps(root: Path, branch: str, head: str, part: int | None) -> Outcome:
    branch, number, _, _ = caps.counted(root, branch, part)
    times = approvals.extend_caps(root, branch, number, head)
    _, _, limit, source = caps.counted(root, branch, number)
    print(
        f"extended the caps of part {number} of '{branch}' at {head[:12]}, "
        f"{many(times, 'time')} in all: "
        f"{limit.step_returns} returns per step, {limit.total_returns} in all, "
        f"{limit.minutes} Coder minutes, {limit.tokens} Coder tokens\n{source}",
        flush=True,
    )
    return Outcome(
        EXIT_OK, "go on with the story where it stopped, without recording that return again"
    )


def _item(args: argparse.Namespace) -> str:
    """The approval id the command line names: `unlock-test S1` stands for `unlock-test:S1`."""
    if args.scenario is None:
        item = args.item
    elif args.item == "unlock-test":
        item = f"{approvals.UNLOCK_TEST}{args.scenario}"
    else:
        raise UsageError(
            f"'{args.item}' takes no second word, only unlock-test takes a scenario id"
        )
    if not approvals.is_approvable(item):
        raise UsageError(
            f"'{item}' is not an approval id the gate prints",
            "copy the id from the square brackets of the failing check, quoted as one word",
        )
    return item


def _refuse_stray_part(args: argparse.Namespace) -> None:
    if args.part is not None and args.item != "extend-caps":
        raise UsageError("--part goes with approve extend-caps only")


def _approve(args: argparse.Namespace) -> Outcome:
    root = config.repo_root()
    settings = config.load(root)
    branch = _approval_branch(root, settings)
    head = git_ops.git("rev-parse", "HEAD", cwd=root).strip()
    _refuse_stray_part(args)
    if args.item == "plan" and args.scenario is None:
        return _approve_plan(root, settings, branch, head)
    if args.item == "extend-caps" and args.scenario is None:
        return _extend_caps(root, branch, head, args.part)
    item = _item(args)
    approvals.approve_item(root, branch, item, head)
    if item.startswith(approvals.UNLOCK_TEST):
        locks.forget_corrections(root, branch, item)
    print(f"approved {item} on '{branch}' at {head[:12]}", flush=True)
    return Outcome(EXIT_OK, f"run {PROG} gate again, it lists the approval under Approvals used")


def _attempt(args: argparse.Namespace) -> Outcome:
    root = config.repo_root()
    found = caps.attempt(root, args.step, args.part)
    return Outcome(found.code, found.next_step)


def _clock(args: argparse.Namespace) -> Outcome:
    root = config.repo_root()
    tokens = getattr(args, "tokens", None)
    found = caps.clock(root, args.action, args.part, tokens)
    return Outcome(found.code, found.next_step)


def _tree_create(args: argparse.Namespace) -> Outcome:
    root = config.repo_root()
    settings = config.load(root)
    if args.ref:
        commit = git_ops.resolve_commit(root, args.ref)
    else:
        commit = git_ops.base_commit(root, settings.default_branch)
    if args.name and args.name.startswith(git_ops.MANAGED_TREE_PREFIXES):
        prefixes = ", ".join(f"'{p}'" for p in git_ops.MANAGED_TREE_PREFIXES)
        raise UsageError(
            f"tree name '{args.name}' uses a reserved prefix ({prefixes})",
            "pick a --name that does not start with 'gate-' or 'baseline-'",
        )
    name = args.name or f"{commit[:12]}-{secrets.token_hex(3)}"
    tree = git_ops.create_tree(root, commit, name, settings.dep_dirs, settings.link_paths)
    try:
        env = git_ops.tree_env(root, tree, settings.dep_dirs)
    except BaseException:
        git_ops.remove_tree(root, name, settings.dep_dirs)
        raise
    print(tree)
    if env:
        exports = " ".join(f"{k}={shlex.quote(v)}" for k, v in env.items())
        print(f"export {exports}", file=sys.stderr)
        return Outcome(
            EXIT_OK,
            f"export the variables above before running uv or Python in that folder, then remove "
            f"it with {PROG} tree remove {name}",
        )
    return Outcome(
        EXIT_OK,
        f"run what you need inside that folder, then remove it with {PROG} tree remove {name}",
    )


def _tree_remove(args: argparse.Namespace) -> Outcome:
    root = config.repo_root()
    git_ops.remove_tree(root, args.name, config.load(root).dep_dirs)
    return Outcome(EXIT_OK, f"continue, the tree '{args.name}' and its worktree record are gone")


def _tree(args: argparse.Namespace) -> Outcome:
    return _tree_create(args) if args.action == "create" else _tree_remove(args)


def _rule(args: argparse.Namespace) -> Outcome:
    act = rules.retire if args.action == "retire" else rules.verify
    verdict = act(config.repo_root(), args.id)
    return Outcome(EXIT_OK if verdict.ok else EXIT_CHECK_FAILED, verdict.next_step)


def _lock(args: argparse.Namespace) -> Outcome:
    root = config.repo_root()
    verdict = locks.lock(root, config.load(root), args.base)
    return Outcome(EXIT_OK if verdict.ok else EXIT_CHECK_FAILED, verdict.next_step)


def _exclude_local(_args: argparse.Namespace) -> Outcome:
    git_ops.exclude_local_paths(config.repo_root())
    return Outcome(
        EXIT_OK, "continue; git now keeps Gauntlet's local .gauntlet/ files out of commits"
    )


def _sabotage(args: argparse.Namespace) -> Outcome:
    root = config.repo_root()
    settings = config.load(root)
    verdict = sabotage.run_sabotage(root, settings, force=args.force, as_json=args.json)
    return Outcome(EXIT_OK if verdict.ok else EXIT_CHECK_FAILED, verdict.next_step)


def _models(args: argparse.Namespace) -> Outcome:
    options = models.Options(args.family, args.model, args.host, args.json, args.check)
    verdict = models.run(options)
    return Outcome(EXIT_OK if verdict.ok else EXIT_CHECK_FAILED, verdict.next_step)


def _init_scan(args: argparse.Namespace) -> Outcome:
    return Outcome(EXIT_OK, setup_scan.run(config.repo_root(), args.json, args.probe_timeout))


def _check_freshness(args: argparse.Namespace) -> Outcome:
    root = config.repo_root()
    return Outcome(EXIT_OK, freshness.run(root, config.load(root), args.json))


def _record_scan(args: argparse.Namespace) -> Outcome:
    root = config.repo_root()
    config.load(root)
    return Outcome(EXIT_OK, freshness.run_record_scan(root, args.json))


def _hook_api(args: argparse.Namespace) -> Outcome:
    print(HOOK_API)
    return Outcome(EXIT_OK, f"install only hooks written for hook API {HOOK_API}")


def _ci(args: argparse.Namespace) -> Outcome:
    code, step = ci_output.run(
        config.repo_root(),
        pr=args.pr,
        branch=args.branch,
        include_logs=args.logs,
        max_lines=args.max_lines,
        as_json=args.json,
    )
    return Outcome(code, step)


def _prompt_text(args: argparse.Namespace) -> str:
    if not args.with_context:
        if args.paths:
            raise UsageError(
                "--path requires --with-context",
                f"run {PROG} prompt {args.role} --with-context --path ...",
            )
        return roles.read_prompt(args.role)
    body = roles.read_prompt(args.role)
    ctx = recall.for_role(config.repo_root(), args.role, args.paths)
    return f"{body}\n\n---\n\n{ctx}" if ctx else body


def _prompt(args: argparse.Namespace) -> Outcome:
    sys.stdout.write(_prompt_text(args))
    return Outcome(
        EXIT_OK, f"pass this prompt to a fresh {args.role} subagent with its own session label"
    )


def _version(args: argparse.Namespace) -> Outcome:
    print(f"{PROG} {__version__}")
    return Outcome(EXIT_OK, f"run {PROG} --help to list the commands")


_BUILT: dict[str, Callable[[argparse.Namespace], Outcome]] = {
    "gate": _gate,
    "ci": _ci,
    "tree": _tree,
    "rule": _rule,
    "lock": _lock,
    "approve": _approve,
    "attempt": _attempt,
    "clock": _clock,
    "episode": lambda args: Outcome(*memory_commands.run_episode(args)),
    "receipt": lambda args: Outcome(*memory_commands.run_receipt(args)),
    "memory": lambda args: Outcome(*memory_commands.run_memory(args)),
    "spike": lambda args: Outcome(*memory_commands.run_spike(args)),
    "retro": lambda args: Outcome(*retro.run(args)),
    "sabotage": _sabotage,
    "exclude-local": _exclude_local,
    "models": _models,
    "guard": lambda args: Outcome(*guard.run(args)),
    "init-scan": _init_scan,
    "check-freshness": _check_freshness,
    "record-scan": _record_scan,
    "install-agents": lambda args: Outcome(*installer.run(args)),
    "prompt": _prompt,
    "hook-api": _hook_api,
    "version": _version,
}


def _add_tree_actions(tree: argparse.ArgumentParser) -> None:
    actions = tree.add_subparsers(dest="action", required=True, metavar="<action>")
    create = actions.add_parser("create", help="check a commit out with dependencies linked in")
    create.add_argument("--ref", help="commit to check out (default: the branch's base commit)")
    create.add_argument("--name", help="folder name of the tree (default: made from the commit)")
    remove = actions.add_parser("remove", help="delete a tree and its git worktree record")
    remove.add_argument("name", help="the name the tree was created with")


def _add_rule_actions(rule: argparse.ArgumentParser) -> None:
    actions = rule.add_subparsers(dest="action", required=True, metavar="<action>")
    verify = actions.add_parser("verify", help="check a rule, its test cases and its hits")
    verify.add_argument("id", help="the rule's id: its file name without .yml")
    retire = actions.add_parser("retire", help="delete a rule and its test file")
    retire.add_argument("id", help="the rule's id: its file name without .yml")


def _add_lock_actions(lock: argparse.ArgumentParser) -> None:
    actions = lock.add_subparsers(dest="action", required=True, metavar="<action>")
    tests = actions.add_parser("tests", help="record the scenario tests as they are now")
    tests.add_argument(
        "--base",
        metavar="REF",
        help="compare with the commit where HEAD left REF (default: origin/<default branch>)",
    )


def _add_part(parser: argparse.ArgumentParser, what: str) -> None:
    parser.add_argument(
        "--part", metavar="N", type=_part, help=f"{what} (default: the plan's first part)"
    )


def _tokens(value: str) -> int:
    if not (value.isascii() and value.isdecimal()):
        raise argparse.ArgumentTypeError(f"'{value}' is not a whole number of tokens")
    return int(value)


def _add_approve(approve: argparse.ArgumentParser) -> None:
    approve.add_argument(
        "item",
        help="plan, extend-caps, or the approval id a failing check prints in square brackets",
    )
    approve.add_argument("scenario", nargs="?", help="the scenario id after unlock-test")
    _add_part(approve, "the part whose caps extend-caps extends")


def _add_attempt(attempt: argparse.ArgumentParser) -> None:
    attempt.add_argument("step", choices=state.STEPS, help="the step that returns to the Coder")
    _add_part(attempt, "the part the return counts for")


def _add_clock_actions(clock: argparse.ArgumentParser) -> None:
    actions = clock.add_subparsers(dest="action", required=True, metavar="<action>")
    resume = actions.add_parser("resume", help="start the Coder clock before a Coder turn")
    pause = actions.add_parser("pause", help="stop the Coder clock after a Coder turn")
    pause.add_argument(
        "--tokens", metavar="N", type=_tokens, help="the tokens the Coder's turn used"
    )
    status = actions.add_parser("status", help="show the Coder's working time and tokens")
    for parser in (resume, pause, status):
        _add_part(parser, "the part the clock counts for")


def _positive_int(value: str) -> int:
    if not (value.isascii() and value.isdecimal()) or int(value) < 1:
        raise argparse.ArgumentTypeError(f"'{value}' is not a positive integer")
    return int(value)


def _add_ci_options(parser: argparse.ArgumentParser) -> None:
    target = parser.add_mutually_exclusive_group()
    target.add_argument("--pr", metavar="N", type=_positive_int, help="pull request number")
    target.add_argument("--branch", help="branch name to inspect (default: current branch)")
    log_opts = parser.add_mutually_exclusive_group()
    log_opts.add_argument(
        "--logs",
        dest="logs",
        action="store_true",
        help="include sanitized failure logs (default)",
    )
    log_opts.add_argument(
        "--no-logs",
        dest="logs",
        action="store_false",
        help="skip fetching failure logs for failing checks",
    )
    parser.set_defaults(logs=True)
    parser.add_argument(
        "--max-lines",
        metavar="N",
        type=_positive_int,
        default=ci_logs.DEFAULT_MAX_LINES,
        help="maximum lines per failure log (default: %(default)d)",
    )
    _add_json_option(parser)


def _part(value: str) -> int:
    if not value.isdecimal() or int(value) < 1:
        raise argparse.ArgumentTypeError(f"'{value}' is not the number of a part, such as 1")
    return int(value)


def _add_gate_options(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--base",
        metavar="REF",
        help="compare with the commit where HEAD left REF (default: origin/<default branch>)",
    )
    parser.add_argument("--only", choices=gate.ONLY, help="run just this check")
    parser.add_argument(
        "--part",
        metavar="N",
        type=_part,
        help="check this part of the plan (default: its first part)",
    )
    parser.add_argument(
        "--json", action="store_true", help="print one JSON object instead of a line per check"
    )
    parser.add_argument(
        "--fast",
        action="store_true",
        help="leave out the slow checks: mutation, unit-repeat and bench",
    )
    parser.add_argument(
        "--no-baseline-cache",
        action="store_true",
        help="measure the base commit again instead of reading its cached baseline",
    )
    parser.add_argument(
        "--hook",
        action="store_true",
        help="fast pre-commit check of staged files against HEAD",
    )
    parser.add_argument(
        "--ci", action="store_true", help="read-only CI mode (writes no .git/gauntlet state)"
    )
    parser.add_argument(
        "--waive",
        action="append",
        default=[],
        metavar="CHECK",
        help="waive an approvable check in --ci mode",
    )


def _add_sabotage_options(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--json", action="store_true", help="print one JSON object instead of a line per check"
    )
    parser.add_argument(
        "--force",
        action="store_true",
        help="run every sabotage probe again instead of reading the cached proof",
    )


def _add_prompt(prompt: argparse.ArgumentParser) -> None:
    prompt.add_argument(
        "role",
        choices=roles.ROLE_KEYS,
        help="the role whose packaged prompt to print",
    )
    prompt.add_argument(
        "--with-context",
        action="store_true",
        help="append recalled repo lessons, churn alerts, and branch episodes",
    )
    prompt.add_argument(
        "--path",
        dest="paths",
        action="append",
        default=[],
        metavar="PATH",
        help="repo path to match episodes against (requires --with-context; repeatable)",
    )


def _add_json_option(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--json", action="store_true", help="print one JSON object instead of a line per fact"
    )


def _seconds(value: str) -> float:
    if not value.isdecimal() or int(value) < 1:
        raise argparse.ArgumentTypeError(f"'{value}' is not a whole number of seconds, such as 60")
    return float(value)


def _add_scan_options(parser: argparse.ArgumentParser) -> None:
    _add_json_option(parser)
    parser.add_argument(
        "--probe-timeout",
        metavar="SECONDS",
        type=_seconds,
        default=scan_probe.TIMEOUT,
        help="the time each lint probe gets (default: %(default)g)",
    )


class _FullNameParser(argparse.ArgumentParser):
    """A parser that takes every option by its full name only. argparse would expand a prefix
    such as `--rol` to `--role`, which the role rules do not read. `add_subparsers` builds each
    nested parser from the class of its parent, so every command gets this class too."""

    def __init__(self, *args: Any, allow_abbrev: bool = False, **kwargs: Any) -> None:
        super().__init__(*args, allow_abbrev=allow_abbrev, **kwargs)


def build_parser() -> argparse.ArgumentParser:
    parser = _FullNameParser(
        prog=PROG, description="Model-free checks for the work of a coding agent."
    )
    commands = parser.add_subparsers(dest="command", required=True, metavar="<command>")
    _add_gate_options(
        commands.add_parser("gate", help="check the story branch against its base commit")
    )
    _add_ci_options(
        commands.add_parser(
            "ci",
            help="inspect GitHub Actions CI checks and failure logs for a PR or branch",
            allow_abbrev=False,
        )
    )
    _add_tree_actions(commands.add_parser("tree", help="create or remove a throwaway git worktree"))
    _add_rule_actions(commands.add_parser("rule", help="verify or retire a custom ast-grep rule"))
    _add_lock_actions(
        commands.add_parser("lock", help="lock the scenario tests before the product code")
    )
    _add_approve(commands.add_parser("approve", help="record an approval of the user"))
    _add_attempt(commands.add_parser("attempt", help="record a return to the Coder"))
    _add_clock_actions(commands.add_parser("clock", help="count the Coder's working time"))
    ep_p, rec_p = commands.add_parser("episode"), commands.add_parser("receipt")
    memory_commands.add_arguments(ep_p, rec_p, _part)
    memory_commands.add_memory_arguments(
        commands.add_parser(
            "memory",
            help="compact, recall, or check git-tracked repo memory",
            allow_abbrev=False,
        ),
        _part,
    )
    memory_commands.add_spike_arguments(
        commands.add_parser(
            "spike",
            help="start, inspect, or finish a throwaway tech discovery spike",
            allow_abbrev=False,
        )
    )
    retro.add_arguments(
        commands.add_parser("retro", help="audit a part and draft an issue for new anomalies"),
        _part,
    )
    _add_sabotage_options(
        commands.add_parser(
            "sabotage", help="prove each gate check catches a planted violation in a throwaway tree"
        )
    )
    commands.add_parser(
        "exclude-local", help="add Gauntlet's local .gauntlet/ paths to git's info/exclude"
    )
    models.add_arguments(
        commands.add_parser("models", help="print the model and the effort of each role")
    )
    guard.add_arguments(
        commands.add_parser("guard", help="record or refuse one Claude Code hook call")
    )
    _add_scan_options(
        commands.add_parser("init-scan", help="list the facts of the repository for setup")
    )
    _add_json_option(
        commands.add_parser(
            "check-freshness", help="say whether setup still describes the code, writing nothing"
        )
    )
    _add_json_option(
        commands.add_parser(
            "record-scan",
            help="record HEAD and the current UTC time in last_scan after a clean setup refresh",
            allow_abbrev=False,
        )
    )
    installer.add_arguments(
        commands.add_parser("install-agents", help="install the role subagents and hooks")
    )
    _add_prompt(
        commands.add_parser(
            "prompt",
            help="print the packaged system prompt of a role",
            allow_abbrev=False,
        )
    )
    commands.add_parser("hook-api", help="print the hook API version")
    commands.add_parser("version", help="print the version")
    for name in NOT_BUILT:
        commands.add_parser(name, help="not built yet")
    return parser


def _parse(
    parser: argparse.ArgumentParser, argv: Sequence[str] | None
) -> argparse.Namespace | Outcome:
    try:
        args, extra = parser.parse_known_args(argv)
        if args.command in NOT_BUILT:
            return _not_built(args.command)
        if extra:
            parser.error(f"unrecognized arguments: {' '.join(extra)}")
        return args
    except SystemExit as stop:
        if stop.code in (None, EXIT_OK):
            return Outcome(EXIT_OK, "pick a command from the help above and run it")
        return Outcome(EXIT_USAGE, f"correct the command line ({PROG} --help lists the commands)")


def _strip_phase(args: argparse.Namespace) -> str | None:
    """The phase of the CLI strip: None for a command without one, for gate --hook, which runs
    on every commit, and when stderr is not a terminal or the output is JSON."""
    phase = brand.CLI_PHASES.get(args.command)
    if phase is None or getattr(args, "hook", False):
        return None
    if not brand.styled(sys.stderr, getattr(args, "json", False)):
        return None
    only = getattr(args, "only", None)
    return f"{phase}: {only}" if only else phase


def _strip_place(part: int | None) -> tuple[str | None, int, int | None]:
    """(branch, part, number of parts) of the checkout the command runs in: no branch outside
    a checkout and no number of parts without a plan. The part is `part` when the plan has it,
    else the plan's first part."""
    top = git_ops.try_git("rev-parse", "--show-toplevel", cwd=Path.cwd())
    if not top:
        return None, 1, None
    root = Path(top.strip())
    branch = git_ops.current_branch(root)
    plan = plan_file.read(root, branch)
    if isinstance(plan, Absent):
        return branch, 1, None
    numbers = plan_file.part_numbers(plan)
    return branch, part if part in numbers else numbers[0], len(numbers)


_LIVE_COMMANDS = frozenset({"gate", "init-scan", "sabotage", "ci"})


class _Banner(NamedTuple):
    phase: str
    place: str
    strip: str


class _RunResult(NamedTuple):
    outcome: Outcome
    footer: str | None
    show_next: bool


def _place(branch: str | None, part: int, total: int | None) -> str:
    segments = [branch or "no branch"]
    if total is not None:
        segments.append(f"Part {part}/{total}")
    return brand.SEPARATOR.join(segments)


def _banner(args: argparse.Namespace) -> _Banner | None:
    """The phase, place, and plain banner of a branded TTY command, or None. Never raises."""
    phase = _strip_phase(args)
    if phase is None:
        return None
    try:
        branch, part, total = _strip_place(getattr(args, "part", None))
    except OSError:
        branch, part, total = None, 1, None
    return _Banner(
        phase,
        _place(branch, part, total),
        brand.banner("CLI", branch, part, total, phase),
    )


def _bubble_footer(banner: _Banner, command: str, outcome: Outcome, with_mascot: bool) -> str:
    verdict, _ = brand.verdict_word(command, outcome.code)
    block = brand.speech_bubble(
        banner.phase,
        banner.place,
        verdict=verdict,
        message=outcome.next_step,
        with_mascot=with_mascot,
        on=True,
    )
    return brand.fit(block, sys.stderr)


def _run_plain(parsed: argparse.Namespace, banner: _Banner) -> _RunResult:
    print(brand.fit(banner.strip, sys.stderr), file=sys.stderr, flush=True)
    outcome = _dispatch(parsed)
    verdict, _ = brand.verdict_word(parsed.command, outcome.code)
    return _RunResult(outcome, brand.fit(f"{banner.strip} {verdict}", sys.stderr), True)


def _run_live(parsed: argparse.Namespace, banner: _Banner) -> _RunResult:
    card = live_card.LiveCard(
        banner.phase, banner.place, message=f"Running {banner.phase.lower()}", stream=sys.stderr
    )
    with card:
        outcome = _dispatch(parsed)
        verdict, _ = brand.verdict_word(parsed.command, outcome.code)
        card.finish(verdict, message=outcome.next_step)
    return _RunResult(outcome, None, False)


def _run_branded(parsed: argparse.Namespace, banner: _Banner) -> _RunResult:
    if not brand.coloured(sys.stderr, False):
        return _run_plain(parsed, banner)
    style_name = brand.style()
    if style_name == "mascot":
        print(brand.fit(banner.strip, sys.stderr), file=sys.stderr, flush=True)
        outcome = _dispatch(parsed)
        return _RunResult(outcome, _bubble_footer(banner, parsed.command, outcome, True), False)
    if parsed.command in _LIVE_COMMANDS:
        return _run_live(parsed, banner)
    outcome = _dispatch(parsed)
    footer = _bubble_footer(banner, parsed.command, outcome, style_name != "box")
    return _RunResult(outcome, footer, False)


def _run(parser: argparse.ArgumentParser, argv: Sequence[str] | None) -> _RunResult:
    """Run the parsed command with its TTY card or plain strip lifecycle."""
    parsed = _parse(parser, argv)
    if isinstance(parsed, Outcome):
        return _RunResult(parsed, None, True)
    banner = _banner(parsed)
    if banner is None:
        return _RunResult(_dispatch(parsed), None, True)
    return _run_branded(parsed, banner)


def _dispatch(parsed: argparse.Namespace) -> Outcome:
    try:
        return _BUILT[parsed.command](parsed)
    except UsageError as error:
        live_card.emit(f"{PROG}: {error}", stream=sys.stderr)
        return Outcome(EXIT_USAGE, error.next_step)
    except Exception as error:
        live_card.emit(
            f"{PROG}: internal error ({type(error).__name__}): {error}", stream=sys.stderr
        )
        return Outcome(EXIT_USAGE, "report this internal error to the user and stop")


class _Terminated(BaseException):
    def __init__(self, sig: int) -> None:
        super().__init__(sig)
        self.sig = sig


def _handled_signals() -> list[signal.Signals]:
    found: list[signal.Signals] = []
    for name in ("SIGTERM", "SIGINT", "SIGHUP"):
        sig = getattr(signal, name, None)
        if sig is not None:
            found.append(sig)
    return found


def _restore_signals(previous: Sequence[tuple[signal.Signals, object]]) -> None:
    for sig, prev in previous:
        signal.signal(sig, prev)  # type: ignore[arg-type]


@contextmanager
def _handle_signals() -> Generator[None]:
    sigs = _handled_signals()

    def _stop(sig: int, _frame: object) -> None:
        for handled in sigs:
            signal.signal(handled, signal.SIG_IGN)
        raise _Terminated(sig)

    previous: list[tuple[signal.Signals, object]] = []
    try:
        for sig in sigs:
            previous.append((sig, signal.signal(sig, _stop)))
    except ValueError:
        _restore_signals(previous)
        yield
        return
    try:
        yield
    finally:
        _restore_signals(previous)


def main(argv: Sequence[str] | None = None) -> int:
    with _handle_signals():
        try:
            ran = _run(build_parser(), argv)
        except _Terminated as stop:
            print(
                f"next: interrupted by signal {stop.sig}; run {PROG} again if needed",
                file=sys.stderr,
            )
            return 128 + stop.sig
    if ran.footer is not None:
        print(ran.footer, file=sys.stderr)
    if ran.show_next:
        print(f"next: {ran.outcome.next_step}", file=sys.stderr)
    return ran.outcome.code
