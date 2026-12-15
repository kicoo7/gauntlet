import argparse
import secrets
import shlex
import signal
import sys
from collections.abc import Callable, Generator, Sequence
from contextlib import contextmanager
from typing import NamedTuple

from gauntlet import __version__, config, gate, git_ops, locks, rules
from gauntlet.errors import EXIT_CHECK_FAILED, EXIT_OK, EXIT_USAGE, UsageError

PROG = "gauntlet-next"
HOOK_API = 1
NOT_BUILT = (
    "sabotage",
    "approve",
    "attempt",
    "clock",
    "init-scan",
    "check-freshness",
    "checks",
    "guard",
    "stats",
    "models",
)


class Outcome(NamedTuple):
    code: int
    next_step: str


def _not_built(command: str) -> Outcome:
    print(f"{PROG}: '{command}' is not built yet", file=sys.stderr)
    return Outcome(EXIT_USAGE, f"skip '{PROG} {command}' and tell the user this version lacks it")


def _gate(args: argparse.Namespace) -> Outcome:
    root = config.repo_root()
    settings = config.load(root)
    if git_ops.current_branch(root) == settings.default_branch:
        raise UsageError(
            f"HEAD is on the default branch '{settings.default_branch}', and the gate checks a "
            "story branch against it",
            "create a story branch (git switch -c <branch-name>), commit the work there, then "
            f"run {PROG} gate again",
        )
    options = gate.Options(
        args.base, args.only, args.json, args.no_baseline_cache, args.part, args.fast
    )
    verdict = gate.run(root, settings, options)
    return Outcome(EXIT_OK if verdict.ok else EXIT_CHECK_FAILED, verdict.next_step)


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


def _hook_api(args: argparse.Namespace) -> Outcome:
    print(HOOK_API)
    return Outcome(EXIT_OK, f"install only hooks written for hook API {HOOK_API}")


def _version(args: argparse.Namespace) -> Outcome:
    print(f"{PROG} {__version__}")
    return Outcome(EXIT_OK, f"run {PROG} --help to list the commands")


_BUILT: dict[str, Callable[[argparse.Namespace], Outcome]] = {
    "gate": _gate,
    "tree": _tree,
    "rule": _rule,
    "lock": _lock,
    "exclude-local": _exclude_local,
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


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog=PROG, description="Model-free checks for the work of a coding agent."
    )
    commands = parser.add_subparsers(dest="command", required=True, metavar="<command>")
    _add_gate_options(
        commands.add_parser("gate", help="check the story branch against its base commit")
    )
    _add_tree_actions(commands.add_parser("tree", help="create or remove a throwaway git worktree"))
    _add_rule_actions(commands.add_parser("rule", help="verify or retire a custom ast-grep rule"))
    _add_lock_actions(
        commands.add_parser("lock", help="lock the scenario tests before the product code")
    )
    commands.add_parser(
        "exclude-local", help="add Gauntlet's local .gauntlet/ paths to git's info/exclude"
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


def _run(parser: argparse.ArgumentParser, argv: Sequence[str] | None) -> Outcome:
    parsed = _parse(parser, argv)
    if isinstance(parsed, Outcome):
        return parsed
    try:
        return _BUILT[parsed.command](parsed)
    except UsageError as error:
        print(f"{PROG}: {error}", file=sys.stderr)
        return Outcome(EXIT_USAGE, error.next_step)
    except Exception as error:
        print(f"{PROG}: internal error ({type(error).__name__}): {error}", file=sys.stderr)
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
            outcome = _run(build_parser(), argv)
        except _Terminated as stop:
            print(
                f"next: interrupted by signal {stop.sig}; run {PROG} again if needed",
                file=sys.stderr,
            )
            return 128 + stop.sig
    print(f"next: {outcome.next_step}", file=sys.stderr)
    return outcome.code
