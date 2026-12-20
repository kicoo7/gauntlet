import os
import re
import shlex
from collections.abc import Callable, Sequence
from dataclasses import dataclass, replace
from pathlib import Path

from gauntlet import git_ops

_OPS = frozenset(";&|<>\n")
_WRAP = {"env", "command", "exec", "nice", "nohup", "time", "xargs", "sudo"}
_SH = {"sh", "bash", "zsh", "dash"}
_GIT_VAL = {"-c", "-C", "--git-dir", "--work-tree", "--exec-path", "--namespace", "--config-env"}
_GADGETS = {"--output", "--exec", "-x", "--ext-diff", "--textconv"}
_ENV_ASSIGN = re.compile(r"[A-Za-z_][A-Za-z0-9_]*=")
_ENV_FLAG = {"-i", "-0", "--ignore-environment", "--null"}
_ENV_VAL = {"-u", "-C", "--unset", "--chdir"}
_WRAP_FLAG = {"-p"}
_WRAP_VAL = {"-n", "-u"}
_HOME_RE = re.compile(r"(?<![A-Za-z0-9_])~(?=/|\s|$)|\$\{HOME\}|\$HOME(?![A-Za-z0-9_])")
_HEREDOC = re.compile(r"\"\$\(cat <<'([A-Za-z_][A-Za-z0-9_]*)'\n(.*?)\n\1\n[ \t]*\)\"", re.S)
UNREADABLE = (
    "run a command line the guard cannot read: run any inner command first and write its output"
    " as plain words; for a message use \"$(cat <<'EOF'\" on one line, the text, EOF alone on a"
    ' line, then )"'
)


@dataclass(frozen=True)
class Command:
    program: str
    args: tuple[str, ...]
    git_sub: str | None
    unknown: bool
    unreadable: bool = False


_UNREADABLE = Command("", (), None, True, unreadable=True)


def _has_subst(line: str, i: int, mode: str) -> bool:
    if line[i] == "`" or line[i : i + 2] == "$(":
        return True
    return not mode and line[i : i + 2] == "$'"


def _step_unquoted(line: str, i: int, mode: str) -> tuple[int, str, bool]:
    ch = line[i]
    if ch == "\\":
        return i + 2, mode, False
    if not mode and ch in ("'", '"'):
        return i + 1, ch, False
    return i + 1, ("" if ch == mode else mode), _has_subst(line, i, mode)


def _has_unsafe(line: str) -> bool:
    mode, i, n = "", 0, len(line)
    while i < n:
        if mode == "'":
            i, mode, bad = i + 1, ("" if line[i] == "'" else "'"), False
        else:
            i, mode, bad = _step_unquoted(line, i, mode)
        if bad:
            return True
    return False


def _lex(line: str) -> list[str] | None:
    if _has_unsafe(line):
        return None
    lex = shlex.shlex(line, posix=True, punctuation_chars=";&|<>\n")
    lex.commenters = ""
    lex.whitespace = " \t\r"
    lex.whitespace_split = True
    try:
        return list(lex)
    except ValueError:
        return None


def _is_op(tok: str) -> bool:
    return bool(tok) and set(tok) <= _OPS


def _step_git(tok: str) -> tuple[bool, int]:
    if tok.startswith(("-c", "-C")) and len(tok) > 2:
        return True, 1
    is_val = tok.split("=", 1)[0] in _GIT_VAL
    return is_val, (2 if is_val and "=" not in tok else 1)


def git_options(args: Sequence[str]) -> tuple[str, ...]:
    """The tokens before the git subcommand, option values included."""
    i = 0
    while i < len(args) and args[i].startswith("-"):
        i += _step_git(args[i])[1]
    return tuple(args[:i])


def _parse_git(args: Sequence[str]) -> tuple[str | None, bool]:
    options = git_options(args)
    i = len(options)
    return (args[i] if i < len(args) else None), any(_step_git(tok)[0] for tok in options)


def _skip_opts(rest: Sequence[str], step_fn: Callable[[str], int]) -> int:
    i = 0
    while i < len(rest):
        if rest[i] == "--":
            return i + 1
        if not (step := step_fn(rest[i])):
            return i
        i += step
    return i


def _env_step(tok: str) -> int:
    if tok in _ENV_VAL:
        return 2
    if tok in _ENV_FLAG or tok.startswith(("--unset=", "--chdir=")) or _ENV_ASSIGN.match(tok):
        return 1
    return 0


def _unwrap_env(rest: list[str], depth: int) -> list[Command]:
    i = _skip_opts(rest, _env_step)
    if i < len(rest) and not rest[i].startswith("-"):
        return _build(rest[i:], depth + 1, True)
    return [Command("env", tuple(rest), None, True)]


def _is_sh_c(tok: str) -> bool:
    return tok.startswith("-") and not tok.startswith("--") and "c" in tok[1:]


def _after_c(rest: list[str], i: int) -> int | None:
    j = i + 1
    if j < len(rest) and rest[j] == "--":
        j += 1
    return j if j < len(rest) else None


def _sh_cmd_index(rest: list[str]) -> int | None:
    for i, tok in enumerate(rest):
        if not tok.startswith("-") or tok == "--":
            return None
        if _is_sh_c(tok):
            return _after_c(rest, i)
    return None


def _unwrap_sh(prog: str, rest: list[str], depth: int) -> list[Command]:
    if (idx := _sh_cmd_index(rest)) is not None:
        return [replace(c, unknown=True) for c in split(rest[idx], depth + 1)]
    return [Command(prog, tuple(rest), None, True)]


def _wrap_step(tok: str) -> int:
    return 2 if tok in _WRAP_VAL else (1 if tok in _WRAP_FLAG else 0)


def _unwrap_wrap(prog: str, rest: list[str], depth: int) -> list[Command]:
    i = _skip_opts(rest, _wrap_step)
    if i < len(rest) and not rest[i].startswith("-"):
        return _build(rest[i:], depth + 1, True)
    return [Command(prog, tuple(rest), None, True)]


def _unwrap_eval(rest: list[str], depth: int) -> list[Command] | None:
    """`eval` with arguments runs them joined by one space, as `sh -c` would."""
    words = rest[1:] if rest[:1] == ["--"] else rest
    if not words:
        return None
    return [replace(c, unknown=True) for c in split(" ".join(words), depth + 1)]


def _unwrap(prog: str, rest: list[str], depth: int) -> list[Command] | None:
    if prog == "eval":
        return _unwrap_eval(rest, depth)
    if prog == "env":
        return _unwrap_env(rest, depth)
    if prog in _SH:
        return _unwrap_sh(prog, rest, depth)
    if prog in _WRAP:
        return _unwrap_wrap(prog, rest, depth)
    return None


def _strip_env(tokens: Sequence[str], wrapped: bool) -> tuple[Sequence[str], bool]:
    i = 0
    while i < len(tokens) and _ENV_ASSIGN.match(tokens[i]):
        i += 1
    return tokens[i:], wrapped or i > 0


def _build(tokens: Sequence[str], depth: int, wrapped: bool = False) -> list[Command]:
    tokens, is_wrapped = _strip_env(tokens, wrapped)
    if depth > 4:
        return [_UNREADABLE]
    if not tokens:
        return [Command("", (), None, True)]
    p, r = Path(tokens[0]).name, list(tokens[1:])
    if (inner := _unwrap(p, r, depth)) is not None:
        return inner
    sub, g = _parse_git(r) if p == "git" else (None, False)
    return [Command(p, tuple(r), sub, g or is_wrapped)]


def _groups(tokens: Sequence[str]) -> list[list[str]]:
    groups: list[list[str]] = [[]]
    for tok in tokens:
        if _is_op(tok):
            groups.append([])
        else:
            groups[-1].append(tok)
    return [g for g in groups if g]


def _heredoc(line: str, i: int) -> tuple[str, int] | None:
    """The quoted-tag heredoc word that opens at `line[i]`, as one single-quoted word, and the
    index after it. No body line may start with the tag: bash would end the body there."""
    found = _HEREDOC.match(line, i)
    if found is None or any(row.startswith(found[1]) for row in found[2].split("\n")):
        return None
    body = found[2].rstrip("\n").replace("'", "'\"'\"'")
    return f"'{body}'", found.end()


def _walk_bare(line: str, i: int) -> tuple[str | None, int, str]:
    ch = line[i]
    if ch in "#<":
        return None, i, ""
    if ch == '"' and (word := _heredoc(line, i)):
        return word[0], word[1], ""
    return ch, i + 1, (ch if ch in "'\"" else "")


def _walk_step(line: str, i: int, mode: str) -> tuple[str | None, int, str]:
    """(text to copy, or None to stop; the next index; the quote mode after it)."""
    ch = line[i]
    if mode == "'":
        return ch, i + 1, ("" if ch == "'" else mode)
    if ch == "\\":
        return line[i : i + 2], i + 2, mode
    if mode:
        return ch, i + 1, ("" if ch == mode else mode)
    return _walk_bare(line, i)


def _read_heredocs(line: str) -> str | None:
    """The line with each quoted-tag heredoc word written as its literal text, or None when a
    `#` or `<` outside quotes could let bash end the line or a body where this walk does not."""
    out, i, mode = [], 0, ""
    while i < len(line):
        text, i, mode = _walk_step(line, i, mode)
        if text is None:
            return None
        out.append(text)
    return "".join(out)


def _tokens(line: str) -> list[str] | None:
    if (tokens := _lex(line)) is not None:
        return tokens
    rewritten = _read_heredocs(line)
    return None if rewritten is None else _lex(rewritten)


def split(line: str, _depth: int = 0) -> list[Command]:
    """The commands of a Bash line; the unreadable command alone when the line cannot be read."""
    tokens = _tokens(line)
    if tokens is None:
        return [_UNREADABLE]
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


def _c_value(args: Sequence[str], i: int) -> str | None:
    tok = args[i]
    if tok == "-c" and i + 1 < len(args):
        return args[i + 1]
    return tok[3:] if tok.startswith("-c=") else (tok[2:] if tok.startswith("-c") else None)


def _inline_alias(args: Sequence[str], sub: str) -> str | None:
    i, target, found = 0, f"alias.{sub.lower()}", None
    while i < len(args) and args[i].startswith("-"):
        if (pair := _c_value(args, i)) and "=" in pair:
            k, v = pair.split("=", 1)
            found = v if k.lower() == target else found
        i += _step_git(args[i])[1]
    return found


def _is_push_alias(val: str | None) -> bool:
    return bool(val and (val.strip().startswith("!") or "push" in val.split()))


def is_push(command: Command, root: Path) -> bool:
    if command.program != "git" or not command.git_sub:
        return False
    if command.git_sub == "push":
        return True
    if _is_push_alias(_inline_alias(command.args, command.git_sub)):
        return True
    alias = git_ops.try_git("config", "--get", f"alias.{command.git_sub}", cwd=root)
    return _is_push_alias(alias)


def _is_gadget(tok: str, git_sub: str | None) -> bool:
    if tok in _GADGETS or tok.startswith(("--output=", "--exec=", "-x")):
        return True
    return tok.startswith("-o") and git_sub in ("log", "show")


def gadget(command: Command) -> str | None:
    if command.program != "git":
        return None
    return next((t for t in command.args if _is_gadget(t, command.git_sub)), None)


def names_path(line: str, paths: Sequence[str]) -> str | None:
    home = str(Path.home())
    exp = _HOME_RE.sub(lambda _: home, line)
    for p in paths:
        e = os.path.expanduser(p)
        if p in line or e in line or e in exp:
            return p
    return None
