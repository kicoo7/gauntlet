import os
import re
import shlex
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

from gauntlet import git_ops

_OPS = frozenset(";&|<>")
_WRAP = {"env", "command", "exec", "nice", "nohup", "time", "xargs", "sudo"}
_SH = {"sh", "bash", "zsh", "dash"}
_GIT_VAL = {"-c", "-C", "--git-dir", "--work-tree", "--exec-path", "--namespace", "--config-env"}
_GADGETS = {"--output", "--exec", "-x", "--ext-diff", "--textconv"}
_UNSAFE = re.compile(r"'[^']*'|\\.|(`|\$\(|\n)")


@dataclass(frozen=True)
class Command:
    program: str
    args: tuple[str, ...]
    git_sub: str | None
    unknown: bool


def _lex(line: str) -> list[str] | None:
    if any(m.group(1) for m in _UNSAFE.finditer(line)):
        return None
    lex = shlex.shlex(line, posix=True, punctuation_chars=";&|<>")
    lex.whitespace_split = True
    try:
        return list(lex)
    except ValueError:
        return None


def _is_op(tok: str) -> bool:
    return bool(tok) and set(tok) <= _OPS


def _step_git(tok: str) -> tuple[bool, int]:
    is_val = tok.split("=", 1)[0] in _GIT_VAL
    return is_val, (2 if is_val and "=" not in tok else 1)


def _parse_git(args: Sequence[str]) -> tuple[str | None, bool]:
    i, unk = 0, False
    while i < len(args) and args[i].startswith("-"):
        is_val, step = _step_git(args[i])
        unk, i = unk or is_val, i + step
    return (args[i] if i < len(args) else None), unk


def _unwrap_env(rest: list[str], depth: int) -> list[Command]:
    i = 0
    while i < len(rest) and "=" in rest[i] and not rest[i].startswith("-"):
        i += 1
    if i < len(rest) and not rest[i].startswith("-"):
        return _build(rest[i:], depth + 1)
    return [Command("env", tuple(rest), None, True)]


def _unwrap_sh(prog: str, rest: list[str], depth: int) -> list[Command]:
    if len(rest) >= 2 and rest[0] == "-c":
        return split(rest[1], depth + 1)
    return [Command(prog, tuple(rest), None, True)]


def _unwrap_wrap(prog: str, rest: list[str], depth: int) -> list[Command]:
    if rest and not rest[0].startswith("-"):
        return _build(rest, depth + 1)
    return [Command(prog, tuple(rest), None, True)]


def _unwrap(prog: str, rest: list[str], depth: int) -> list[Command] | None:
    if prog == "env":
        return _unwrap_env(rest, depth)
    if prog in _SH:
        return _unwrap_sh(prog, rest, depth)
    if prog in _WRAP:
        return _unwrap_wrap(prog, rest, depth)
    return None


def _build(tokens: Sequence[str], depth: int) -> list[Command]:
    if not tokens or depth > 4:
        return [Command("", (), None, True)]
    p, r = Path(tokens[0]).name, list(tokens[1:])
    if (inner := _unwrap(p, r, depth)) is not None:
        return inner
    sub, g = _parse_git(r) if p == "git" else (None, False)
    return [Command(p, tuple(r), sub, g)]


def _groups(tokens: Sequence[str]) -> list[list[str]]:
    groups: list[list[str]] = [[]]
    for tok in tokens:
        if _is_op(tok):
            groups.append([])
        else:
            groups[-1].append(tok)
    return [g for g in groups if g]


def split(line: str, _depth: int = 0) -> list[Command]:
    tokens = _lex(line)
    if tokens is None:
        return [Command("", (), None, True)]
    return [c for g in _groups(tokens) for c in _build(g, _depth)]


def one_command(line: str) -> Command | None:
    t = _lex(line)
    if not t or any(_is_op(x) for x in t):
        return None
    b = _build(t, 0)
    return b[0] if len(b) == 1 else None


def flag(args: Sequence[str], name: str) -> str | None:
    k = name if name.startswith("--") else f"--{name}"
    for i, t in enumerate(args):
        if t == k and i + 1 < len(args):
            return args[i + 1]
        if t.startswith(f"{k}="):
            return t[len(k) + 1 :]
    return None


def is_push(command: Command, root: Path) -> bool:
    if command.program != "git" or not command.git_sub:
        return False
    if command.git_sub == "push":
        return True
    alias = git_ops.try_git("config", "--get", f"alias.{command.git_sub}", cwd=root)
    return bool(alias and (alias.strip().startswith("!") or "push" in alias.split()))


def _is_gadget(tok: str, git_sub: str | None) -> bool:
    if tok in _GADGETS or tok.startswith(("--output=", "--exec=")):
        return True
    return tok == "-o" and git_sub in ("log", "show")


def gadget(command: Command) -> str | None:
    if command.program != "git":
        return None
    return next((t for t in command.args if _is_gadget(t, command.git_sub)), None)


def names_path(line: str, paths: Sequence[str]) -> str | None:
    exp = os.path.expanduser(line)
    for p in paths:
        if p in line or (e := os.path.expanduser(p)) in line or e in exp:
            return p
    return None
