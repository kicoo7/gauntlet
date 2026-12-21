"""How many CPUs the gate may use, how many workers a test runner starts, and how to start it
with fewer.

Jest and Vitest take `--maxWorkers`, pytest-xdist `-n`, each put after the command's own
arguments, where the last one counts, and Vitest's pool also takes its count from its
environment. A command that runs its tests in one process (`--runInBand`, Vitest without file
parallelism, pytest without xdist) keeps doing so. A command the gate cannot read (no runner
it knows, more than one command) it cannot cap either."""

import configparser
import math
import os
import re
import shlex
import tomllib
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import NamedTuple, cast

RUNNERS = ("jest", "vitest", "pytest")
# The section of pytest's options in each INI file it reads them from.
PYTEST_INIS = {"pytest.ini": "pytest", "tox.ini": "pytest", "setup.cfg": "tool:pytest"}
NPM_RUNS = frozenset({"run", "run-script", "rum", "urn", "test", "t", "tst", "start"})
_OPERATORS = frozenset("();<>|&")
_BUN_BINS = frozenset({"bun", "bun.exe"})
_PYTEST_SHORT_X = re.compile(r"^-[^-\s_kmopWcn]*x[a-zA-Z]*$")
_BAIL_ARGS: dict[str, tuple[str, ...]] = {
    "pytest": ("-x",),
    "jest": ("--bail",),
    "vitest": ("--bail=1",),
    "bun": ("--bail=1",),
}


class Runner(NamedTuple):
    """What the gate reads of a test command line. `name` is the runner it starts, None for
    one the gate does not know; `tokens` its words, None when the line holds more than one
    command; `own` the number of workers the line sets itself, "1" for a run in one process
    and None when it leaves the number to the runner. For pytest it is the line's own last
    `-n` / `--numprocesses` number, "1" for `-n 0`."""

    name: str | None
    tokens: tuple[str, ...] | None = None
    own: str | None = None


def usable_cpus() -> int:
    """The CPUs this process may use: those it may run on (its affinity, which `taskset` and a
    cpuset narrow), else the machine's, and no more than its cgroup's CPU quota allows."""
    # macOS has no affinity call.
    affinity: Callable[[int], set[int]] | None = getattr(os, "sched_getaffinity", None)
    try:
        count = len(affinity(0)) if affinity else 0
    except OSError:
        count = 0
    count = count or os.cpu_count() or 1
    quota = quota_cpus()
    return max(1, min(count, quota)) if quota else count


def _read(path: Path) -> list[str] | None:
    try:
        return path.read_text(encoding="ascii", errors="replace").split()
    except OSError:
        return None


def _cpus(quota: Sequence[str] | None) -> float | None:
    """The CPUs a quota and its period allow, None for no quota."""
    if not quota or len(quota) != 2 or quota[0] in ("max", "-1"):
        return None
    try:
        allowed, period = int(quota[0]), int(quota[1])
    except ValueError:
        return None
    return allowed / period if allowed > 0 and period > 0 else None


def _quota_at(folder: Path, version_one: bool) -> float | None:
    if not version_one:
        return _cpus(_read(folder / "cpu.max"))
    quota, period = _read(folder / "cpu.cfs_quota_us"), _read(folder / "cpu.cfs_period_us")
    return _cpus([quota[0], period[0]] if quota and period else None)


def _controller_base(root: Path, controllers: str) -> Path | None:
    """The folder of the CPU controller of one line of /proc/self/cgroup: the root for cgroup
    v2, the controller's own folder for v1, None for a line about other controllers."""
    if not controllers:
        return root
    if "cpu" not in controllers.split(","):
        return None
    folders = (root / name for name in (controllers, "cpu,cpuacct", "cpu"))
    return next((folder for folder in folders if folder.is_dir()), None)


def _tightest(base: Path, path: str, version_one: bool) -> float | None:
    """The smallest quota from the cgroup `path` up to the root."""
    found: list[float] = []
    for part in [path, *map(str, Path(path).parents)]:
        cpus = _quota_at(base / part.lstrip("/"), version_one)
        if cpus:
            found.append(cpus)
    return min(found, default=None)


def quota_cpus() -> int | None:
    """The CPUs the cgroup quotas over this process allow, rounded up (cgroup v2's cpu.max,
    v1's cpu.cfs_quota_us over cpu.cfs_period_us; the tightest from its own cgroup up to the
    root), or None for no quota. `GAUNTLET_CGROUP_ROOT` stands in for /sys/fs/cgroup in a
    test, and `GAUNTLET_PROC_CGROUP` for /proc/self/cgroup."""
    root = Path(os.environ.get("GAUNTLET_CGROUP_ROOT") or "/sys/fs/cgroup")
    listing = Path(os.environ.get("GAUNTLET_PROC_CGROUP") or "/proc/self/cgroup")
    try:
        lines = listing.read_text(encoding="ascii", errors="replace").splitlines()
    except OSError:
        return None
    found: list[float] = []
    for parts in (line.split(":", 2) for line in lines):
        base = _controller_base(root, parts[1]) if len(parts) == 3 else None
        cpus = _tightest(base, parts[2], bool(parts[1])) if base else None
        if cpus:
            found.append(cpus)
    return max(1, math.ceil(min(found))) if found else None


def _value(tokens: Sequence[str], index: int, name: str) -> str | None:
    """The value the word at `index` gives the flag `name` (`--x=v`, `--x v`, `-xv`), "" for
    the flag without a value, None when the word is not that flag."""
    token = tokens[index]
    if token == name:
        following = tokens[index + 1] if index + 1 < len(tokens) else ""
        return "" if following.startswith("-") or "{" in following else following
    if token.startswith(f"{name}="):
        return token[len(name) + 1 :]
    if len(name) == 2 and token.startswith(name) and not token.startswith("--") and len(token) > 2:
        return token[2:]
    return None


def _flag(tokens: Sequence[str], names: Sequence[str]) -> str | None:
    """The value the last of the flags `names` is given among `tokens`, "" for one given
    without a value, None for none."""
    found: str | None = None
    for index in range(len(tokens)):
        for name in names:
            value = _value(tokens, index, name)
            found = value if value is not None else found
    return found


def _split(text: str) -> list[str]:
    """The words of `text` as a shell reads them, none for one with an unclosed quote."""
    try:
        return shlex.split(text)
    except ValueError:
        return []


def _table(table: Mapping[str, object], key: str) -> Mapping[str, object]:
    """The TOML table `key` of `table`, empty when it is missing or not a table."""
    found = table.get(key)
    return cast(Mapping[str, object], found) if isinstance(found, dict) else {}


def _toml_words(value: object) -> list[str]:
    """The words of a TOML `addopts`: a string split as a shell does, a list of strings as it
    is, and none for any other shape."""
    if isinstance(value, str):
        return _split(value)
    if not isinstance(value, list):
        return []
    words = cast(list[object], value)
    return cast(list[str], words) if all(isinstance(word, str) for word in words) else []


def _pyproject_words(root: Path) -> list[list[str]]:
    """The `addopts` words of [tool.pytest.ini_options] and of [tool.pytest] in pyproject.toml,
    none for a file that is missing or does not parse."""
    try:
        data = tomllib.loads(
            (root / "pyproject.toml").read_text(encoding="utf-8", errors="replace")
        )
    except (OSError, tomllib.TOMLDecodeError, RecursionError):
        return []
    pytest = _table(_table(data, "tool"), "pytest")
    return [
        _toml_words(_table(pytest, "ini_options").get("addopts")),
        _toml_words(pytest.get("addopts")),
    ]


def _ini_words(root: Path, name: str, section: str) -> list[str]:
    """The `addopts` words of `section` in the INI file `name`, none for a file that is missing
    or does not parse."""
    parser = configparser.ConfigParser(interpolation=None)
    try:
        parser.read_string((root / name).read_text(encoding="utf-8", errors="replace"))
    except (OSError, configparser.Error):
        return []
    return _split(parser.get(section, "addopts", fallback=""))


def _xdist(root: Path) -> bool:
    """Whether pytest's options turn pytest-xdist's workers on: `-n` among the words of
    PYTEST_ADDOPTS or of `addopts` in pytest's own section of a configuration file of the
    repository."""
    found = [_split(os.environ.get("PYTEST_ADDOPTS", "")), *_pyproject_words(root)]
    found += [_ini_words(root, name, section) for name, section in PYTEST_INIS.items()]
    return any(_flag(words, ("-n", "--numprocesses")) is not None for words in found)


def _words(line: str) -> list[str] | None:
    try:
        lexer = shlex.shlex(line, posix=True, punctuation_chars=True)
        lexer.whitespace_split = True
        return list(lexer)
    except ValueError:
        return None


def _runner_of(tokens: Sequence[str]) -> str | None:
    names = [os.path.basename(token) for token in tokens]
    return next((name for name in names if name in RUNNERS), None)


def _own(root: Path, runner: str, tokens: Sequence[str]) -> str | None:
    if runner == "jest":
        return "1" if {"--runInBand", "-i"} & set(tokens) else _flag(tokens, ("--maxWorkers", "-w"))
    if runner == "vitest":
        one = "--no-file-parallelism" in tokens or _flag(tokens, ("--fileParallelism",)) == "false"
        return "1" if one else _flag(tokens, ("--maxWorkers",))
    return _pytest_own(root, tokens)


def _pytest_own(root: Path, tokens: Sequence[str]) -> str | None:
    """pytest's number from the line's last `-n` / `--numprocesses`: "1" for 0, the number
    itself for another whole number, None for `auto`, `logical` or no value. Without the flag,
    None when pytest's options turn xdist on, else "1"."""
    value = _flag(tokens, ("-n", "--numprocesses"))
    if value is None:
        return None if _xdist(root) else "1"
    if not value.isdecimal():
        return None
    return "1" if int(value) == 0 else value


def read(line: str, root: Path) -> Runner:
    """What the gate reads of the test command `line` of the repository at `root`: the runner
    it starts, its words and the number of workers it sets itself. pytest without xdist runs in
    one process, so its number is "1"; with its own `-n` number the line sets that number."""
    tokens = _words(line)
    runner = _runner_of(tokens or line.split())
    if runner is None:
        return Runner(None)
    unreadable = "`" in line or "$(" in line
    if tokens is None or unreadable or any(set(token) <= _OPERATORS for token in tokens):
        return Runner(runner)
    return Runner(runner, tuple(tokens), _own(root, runner, tokens))


def cap(runner: str, count: int) -> tuple[list[str], dict[str, str]]:
    """(arguments to put after the command's own, environment) that start `runner` with at
    most `count` workers."""
    if runner == "vitest":
        limit = str(count)
        env = {
            "VITEST_MAX_THREADS": limit,
            "VITEST_MAX_FORKS": limit,
            "VITEST_MIN_THREADS": "1",
            "VITEST_MIN_FORKS": "1",
        }
        return [f"--maxWorkers={count}"], env
    if runner == "jest":
        return [f"--maxWorkers={count}"], {}
    return ["-n", "0" if count == 1 else str(count)], {}


def _unreadable(line: str, tokens: Sequence[str]) -> bool:
    return "`" in line or "$(" in line or any(set(token).issubset(_OPERATORS) for token in tokens)


def _is_npm_run(tokens: Sequence[str]) -> bool:
    return (
        len(tokens) > 1
        and os.path.basename(tokens[0]) in ("npm", "npm.cmd")
        and tokens[1] in NPM_RUNS
    )


def _bun_test(line: str) -> tuple[str, tuple[str, ...]] | None:
    tokens = _words(line)
    if tokens is None or len(tokens) < 2 or _unreadable(line, tokens):
        return None
    if os.path.basename(tokens[0]) in _BUN_BINS and tokens[1] == "test":
        return "bun", tuple(tokens)
    return None


def _pytest_has_bail(tokens: Sequence[str]) -> bool:
    return (
        "--exitfirst" in tokens
        or _flag(tokens, ("--maxfail",)) is not None
        or any(_PYTEST_SHORT_X.fullmatch(token) for token in tokens)
    )


def _fail_fast_args(runner: str, tokens: Sequence[str]) -> list[str]:
    if runner == "pytest":
        return [] if _pytest_has_bail(tokens) else list(_BAIL_ARGS["pytest"])
    names = ("-b", "--bail") if runner == "jest" else ("--bail",)
    return [] if _flag(tokens, names) is not None else list(_BAIL_ARGS[runner])


def _has_runner_sep(tokens: Sequence[str]) -> bool:
    count = tokens.count("--")
    return count > 1 or (count == 1 and not _is_npm_run(tokens))


def _runner_tokens(line: str, root: Path) -> tuple[str, tuple[str, ...]] | None:
    found = read(line, root)
    if found.name and found.tokens:
        return found.name, found.tokens
    return _bun_test(line)


def fail_fast(line: str, root: Path) -> str:
    """The command `line` with its runner's fail-fast flag appended, or `line` unchanged when
    the runner is unknown, the command is compound, it already sets fail-fast, or it has a
    runner-level `--` separator."""
    pair = _runner_tokens(line, root)
    if pair is None or _has_runner_sep(pair[1]):
        return line
    args = _fail_fast_args(pair[0], pair[1])
    return f"{line} {shlex.join(after(pair[1], args))}" if args else line


def after(tokens: Sequence[str], args: Sequence[str]) -> list[str]:
    """`args` as they go after a command's own arguments to reach its runner: npm keeps flags
    it is given after a script's name for itself and passes on what follows `--`, so a command
    run through npm with no `--` of its own gets one first. pnpm, yarn and bun pass them on as
    they are."""
    through_npm = _is_npm_run(tokens) and "--" not in tokens
    return ["--", *args] if args and through_npm else list(args)


def capped(line: str, root: Path, count: int) -> tuple[str, dict[str, str]]:
    """The command `line` with its runner held to at most `count` workers, and the variables to
    add to its environment. A line the gate cannot read, or one that runs in one process or
    sets a number no higher, stays as it is."""
    found = read(line, root)
    if found.name is None or found.tokens is None or found.own == "1":
        return line, {}
    own = found.own or ""
    if own.isdecimal() and int(own) <= count:
        return line, {}
    args, env = cap(found.name, count)
    return f"{line} {shlex.join(after(found.tokens, args))}", env
