import os
import re
import selectors
import shlex
import signal
import subprocess
import tempfile
import threading
import time
from collections.abc import Callable, Generator, Mapping, Sequence
from contextlib import contextmanager, suppress
from contextvars import ContextVar
from dataclasses import dataclass, field
from fnmatch import fnmatchcase
from functools import partial
from pathlib import Path, PurePosixPath
from subprocess import Popen
from typing import IO, Literal, NamedTuple

from gauntlet.core import git_ops, spike
from gauntlet.core.config import Config
from gauntlet.core.errors import UsageError

TAIL_LINES = 40
NAMED_FILES = 5
_SUPPORT_DIRS = frozenset(
    {
        "test",
        "tests",
        "spec",
        "specs",
        "e2e",
        "cypress",
        "fixtures",
        "__tests__",
        "__fixtures__",
        "__mocks__",
    }
)
_ANY_DEPTH_SUPPORT_DIRS = frozenset({"__tests__", "__mocks__", "__fixtures__"})
_SUPPORT_FILES = frozenset({"conftest.py"})
_IMPLICIT_FILES = ("conftest.py", "__init__.py")
_WORKSPACE_ROOTS = frozenset({"packages", "apps", "libs", "modules", "services"})


def is_test_support(path: str) -> bool:
    """Whether `path` is a test-support file: `conftest.py`, inside `__tests__`/`__mocks__`/
    `__fixtures__` at any depth, or under a top-level (or workspace-package) test root. Paths
    such as `src/fixtures/pricing.ts` or `app/spec/page.tsx` are False."""
    parts = PurePosixPath(path).parts
    if not parts:
        return False
    if parts[-1] in _SUPPORT_FILES:
        return True
    if any(part.lower() in _ANY_DEPTH_SUPPORT_DIRS for part in parts[:-1]):
        return True
    if len(parts) >= 2 and parts[0].lower() in _SUPPORT_DIRS:
        return True
    return (
        len(parts) >= 4
        and parts[0].lower() in _WORKSPACE_ROOTS
        and parts[2].lower() in _SUPPORT_DIRS
    )


_STORY_FILE = re.compile(r"\.stor(?:y|ies)\.[^./]+$", re.IGNORECASE)


def _is_story_file(path: str) -> bool:
    return _STORY_FILE.search(PurePosixPath(path).name) is not None


def _edges_quiet(root: Path, files: Sequence[str], nearest: bool = False) -> list[str]:
    from gauntlet.gate import ast_engine

    targets: list[str] = []
    for path in files:
        try:
            edges = ast_engine.resolve_imports(root, [path], nearest=nearest)
            targets.extend(edge.target for edge in edges)
        except (ast_engine.SyntaxEngineError, UsageError):
            continue
    return targets


def product_support_files(root: Path, settings: Config, changed: Sequence[str]) -> frozenset[str]:
    """Test-support files reachable via imports/re-exports from any changed non-test file
    (excluding Storybook `*.stories.*`/`*.story.*` files). These count as product code, never as
    test support."""
    from gauntlet.gate import ast_engine

    is_test = matches_any(settings.test_globs)
    queue = [
        path
        for path in changed
        if not is_test(path)
        and not is_test_support(path)
        and not _is_story_file(path)
        and ast_engine.supported(path)
        and (root / path).is_file()
    ]
    visited: set[str] = set(queue)
    promoted: set[str] = set()
    while queue:
        next_queue: list[str] = []
        for target in _edges_quiet(root, queue):
            if target in visited or is_test(target):
                continue
            visited.add(target)
            if is_test_support(target):
                promoted.add(target)
            if ast_engine.supported(target) and (root / target).is_file():
                next_queue.append(target)
        queue = next_queue
    return frozenset(promoted)


def _resolvable(root: Path, files: Sequence[str]) -> list[str]:
    from gauntlet.gate import ast_engine

    return [path for path in files if ast_engine.supported(path) and (root / path).is_file()]


def _step_support(
    root: Path,
    queue: Sequence[str],
    is_test: Callable[[str], bool],
    visited: set[str],
    found: set[str],
) -> list[str]:
    next_queue: list[str] = []
    for target in _edges_quiet(root, queue, nearest=True):
        if target in visited:
            continue
        visited.add(target)
        if is_test_support(target):
            found.add(target)
            next_queue.append(target)
        elif is_test(target):
            next_queue.append(target)
    return next_queue


def _implicit_support(test_files: Sequence[str]) -> list[str]:
    """`conftest.py` and `__init__.py` of every folder from each `.py` file of `test_files` up
    to the root, without repeats, whether they exist or not: pytest loads them unimported."""
    return list(
        dict.fromkeys(
            str(folder / name)
            for path in test_files
            if path.endswith(".py")
            for folder in PurePosixPath(path).parents
            for name in _IMPLICIT_FILES
        )
    )


def test_support_imports(root: Path, settings: Config, test_files: Sequence[str]) -> frozenset[str]:
    """Test-support files reachable via imports/re-exports from `test_files` through test or
    test-support files, without traversing product code. The `conftest.py` and `__init__.py`
    of every folder from a `.py` test file up to the root count too, existing or not, and the
    traversal starts from those that exist; `pytest_plugins` targets are not followed."""
    is_test = matches_any(settings.test_globs)
    implicit = _implicit_support(test_files)
    queue = _resolvable(root, [*test_files, *implicit])
    visited = set(queue)
    found = set(implicit)
    while queue:
        queue = _resolvable(root, _step_support(root, queue, is_test, visited, found))
    return frozenset(found)


ENV_DENY = (
    "AWS_*",
    "AZURE_*",
    "GOOGLE_APPLICATION_CREDENTIALS",
    "GCP_*",
    "NPM_TOKEN",
    "NODE_AUTH_TOKEN",
    "GITHUB_TOKEN",
    "GH_TOKEN",
    "GITLAB_TOKEN",
    "VERCEL_TOKEN",
    "NETLIFY_AUTH_TOKEN",
    "SSH_AUTH_SOCK",
    "*_API_KEY",
    "*_SECRET",
    "*_SECRET_KEY",
    "*_TOKEN",
    "*_PASSWORD",
    "DATABASE_URL",
)

_PLACEHOLDER = re.compile(r"\{(files|tests|out)\}")
_GLOB_TOKEN = re.compile(r"\*\*/|\*\*|\*|\?|[^*?]+")
_GLOB_PART = {"**/": "(?:.*/)?", "**": ".*", "*": "[^/]*", "?": "[^/]"}


@dataclass(frozen=True)
class Result:
    """What one check found. `approvals` holds the ids of the approved exceptions the check
    let through, and `facts` what the check adds to its entry in the JSON output."""

    name: str
    status: Literal["pass", "fail", "skip"]
    detail: str
    output: str | None = None
    approvals: tuple[str, ...] = ()
    facts: Mapping[str, object] = field(default_factory=dict[str, object])


_MEMO_LOCK = threading.Lock()


@dataclass(frozen=True)
class Context:
    """What every check of one gate run works with. `changed` holds every changed file that
    still exists, `files` and `tests` the source and test files among them, and `scratch` is a
    folder for the reports of this run."""

    root: Path
    settings: Config
    base: str
    changed: tuple[str, ...]
    files: tuple[str, ...]
    tests: tuple[str, ...]
    scratch: Path
    _memo: dict[str, frozenset[str]] = field(
        default_factory=dict[str, frozenset[str]], init=False, repr=False, compare=False
    )

    def remembered(self, key: str, build: Callable[[], frozenset[str]]) -> frozenset[str]:
        """What `build` returns, worked out once per `Context` under a lock shared by every
        thread. A copy made with `dataclasses.replace` starts with nothing remembered."""
        with _MEMO_LOCK:
            found = self._memo.get(key)
            if found is None:
                found = build()
                self._memo[key] = found
            return found


def promoted_support(context: Context) -> frozenset[str]:
    """`product_support_files` of the context's changed files, worked out once for the
    `Context` of one gate run and shared by every check that asks for it."""
    return context.remembered(
        "promoted",
        lambda: product_support_files(context.root, context.settings, context.changed),
    )


class Ran(NamedTuple):
    code: int
    output: str


class Timed(NamedTuple):
    """One run of a command with a time limit: its exit code, None when it ran out of time and
    was stopped, what it printed and how long it took."""

    code: int | None
    output: str
    seconds: float


class RanApart(NamedTuple):
    code: int
    stdout: str
    stderr: str


def glob_pattern(glob: str) -> re.Pattern[str]:
    """`glob` as a pattern for a whole path: `*` and `?` stay inside one folder, `**` crosses
    folders and `**/` also matches no folder at all."""
    parts = (_GLOB_PART.get(token) or re.escape(token) for token in _GLOB_TOKEN.findall(glob))
    return re.compile("".join(parts))


def matches_any(globs: Sequence[str]) -> Callable[[str], bool]:
    """A test that tells whether a whole path matches one of the globs."""
    patterns = [glob_pattern(glob) for glob in globs]
    return lambda path: any(pattern.fullmatch(path) for pattern in patterns)


def context(root: Path, settings: Config, base: str, scratch: Path) -> Context:
    present, _ = git_ops.changed_files(root, base)
    here = [name for name in present if (root / name).is_file()]
    is_test = matches_any(settings.test_globs)
    return Context(
        root=root,
        settings=settings,
        base=base,
        changed=tuple(here),
        files=tuple(name for name in here if PurePosixPath(name).suffix in settings.source_exts),
        tests=tuple(name for name in here if is_test(name)),
        scratch=scratch,
    )


def placeholders(line: str) -> set[str]:
    """The placeholders the command line names: `files`, `tests` and `out`."""
    return set(_PLACEHOLDER.findall(line))


def empty_list(line: str, context: Context) -> str | None:
    """Why the command line has nothing to run on: it names a list of files that is empty."""
    used = placeholders(line)
    if "files" in used and not context.files:
        return "no changed source file"
    if "tests" in used and not context.tests:
        return "no changed test file"
    return None


def _safe_path(path: str) -> str:
    return f"./{path}" if path.startswith("-") else path


def expand(line: str, context: Context, out: Path) -> str:
    values = {
        "files": shlex.join(_safe_path(path) for path in context.files),
        "tests": shlex.join(_safe_path(path) for path in context.tests),
        "out": shlex.quote(str(out)),
    }
    return _PLACEHOLDER.sub(lambda found: values[found[1]], line)


def scrubbed(environ: Mapping[str, str], keep: Sequence[str]) -> list[str]:
    """The names of the variables in `environ` that no child command gets: the ones that match
    a pattern of `ENV_DENY` and that `keep` does not name."""
    return sorted(
        name
        for name in environ
        if name not in keep and any(fnmatchcase(name, pattern) for pattern in ENV_DENY)
    )


def child_env(keep: Sequence[str], extra: Mapping[str, str] | None = None) -> dict[str, str]:
    """The environment a child command runs in: this process's own without the variables that
    hold cloud, deploy and token credentials, or inherited git hook variables. `keep` names the
    credential ones to pass on all the same."""
    gone = set(scrubbed(os.environ, keep)) | set(git_ops.SCRUBBED_GIT_ENV)
    clean = {name: value for name, value in os.environ.items() if name not in gone}
    if extra:
        clean.update(extra)
    return clean


def _signal_group(proc: subprocess.Popen[bytes], sig: int) -> None:
    with suppress(OSError):
        if os.name == "posix":
            os.killpg(proc.pid, sig)
        elif sig == signal.SIGTERM:
            proc.terminate()
        else:
            proc.kill()


def _stop_group(proc: subprocess.Popen[bytes]) -> None:
    """Terminate the entire process group of `proc`, even when `proc` itself has already exited
    (so background descendants holding stdout/stderr cannot survive)."""
    _signal_group(proc, signal.SIGTERM)
    if proc.poll() is None:
        with suppress(subprocess.TimeoutExpired):
            proc.wait(timeout=2)
    _signal_group(proc, getattr(signal, "SIGKILL", signal.SIGTERM))
    if proc.poll() is None:
        with suppress(OSError, subprocess.TimeoutExpired):
            proc.wait(timeout=2)


_PIPE_QUIET_GRACE_S = 2.0


def _read_ready(sel: selectors.BaseSelector, buffers: dict[int, bytearray]) -> bool:
    got_data = False
    for key, _ in sel.select(timeout=0.05):
        chunk = os.read(key.fd, 65536)
        if chunk:
            buffers[key.fd].extend(chunk)
            got_data = True
        else:
            sel.unregister(key.fileobj)
    return got_data


def _drain_pipes(proc: subprocess.Popen[bytes]) -> tuple[bytes, bytes]:
    """Read stdout/stderr until EOF; if `proc` exits while a background child still holds a pipe
    open, restart a quiet grace timer whenever new bytes arrive and stop the child process group
    once the pipes stay quiet past the grace window."""
    streams = [s for s in (proc.stdout, proc.stderr) if s is not None]
    buffers: dict[int, bytearray] = {s.fileno(): bytearray() for s in streams}
    sel = selectors.DefaultSelector()
    for stream in streams:
        sel.register(stream, selectors.EVENT_READ)
    quiet_since: float | None = None
    try:
        while sel.get_map():
            got_data = _read_ready(sel, buffers)
            if proc.poll() is not None:
                now = time.monotonic()
                if got_data or quiet_since is None:
                    quiet_since = now
                elif now - quiet_since >= _PIPE_QUIET_GRACE_S:
                    _stop_group(proc)
                    break
    finally:
        sel.close()
    proc.wait()
    out = bytes(buffers[proc.stdout.fileno()]) if proc.stdout is not None else b""
    err = bytes(buffers[proc.stderr.fileno()]) if proc.stderr is not None else b""
    return out, err


def _popen(
    line: str,
    cwd: Path,
    keep: Sequence[str],
    stderr: int,
    env: Mapping[str, str] | None,
    piped: bool,
) -> Popen[bytes]:
    try:
        return subprocess.Popen(
            line,
            shell=True,
            cwd=cwd,
            env=child_env(keep, env),
            stdin=subprocess.PIPE if piped else subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=stderr,
            start_new_session=os.name == "posix",
        )
    except OSError as error:
        raise UsageError(f"the shell could not start in {cwd}: {error}") from error


def _shell(
    line: str,
    cwd: Path,
    keep: Sequence[str],
    stderr: int,
    env: Mapping[str, str] | None = None,
    stdin_bytes: bytes | None = None,
    groups: "Groups | None" = None,
) -> subprocess.CompletedProcess[bytes]:
    held = groups or _GROUPS.get()
    proc = _started(held, partial(_popen, line, cwd, keep, stderr, env, stdin_bytes is not None))
    with proc:
        try:
            stdout, err = _collect(proc, stdin_bytes)
        except BaseException:
            _stop_group(proc)
            raise
        finally:
            _release(held, proc)
    return subprocess.CompletedProcess(line, proc.returncode, stdout, err)


def _started(held: "Groups | None", begin: Callable[[], Popen[bytes]]) -> Popen[bytes]:
    return held.launch(begin) if held is not None else begin()


def _collect(proc: Popen[bytes], stdin_bytes: bytes | None) -> tuple[bytes, bytes]:
    if stdin_bytes is None:
        return _drain_pipes(proc)
    raw_out, raw_err = proc.communicate(stdin_bytes)
    return raw_out or b"", raw_err or b""


def _release(held: "Groups | None", proc: Popen[bytes]) -> None:
    if held is not None:
        held.forget(proc.pid)


def run_shell(
    line: str,
    cwd: Path,
    keep: Sequence[str],
    env: Mapping[str, str] | None = None,
    groups: "Groups | None" = None,
) -> Ran:
    """Run the command line with the shell in `cwd` and return its exit code with everything it
    wrote to stdout and stderr, in the order it was written. The command gets the environment
    of `child_env`, where `keep` is the `envKeep` setting. `groups`, or else the one
    `with_groups` set, tracks the run so that it can be stopped."""
    done = _shell(line, cwd, keep, subprocess.STDOUT, env, groups=groups)
    return Ran(done.returncode, done.stdout.decode("utf-8", errors="replace"))


def run_shell_apart(
    line: str,
    cwd: Path,
    keep: Sequence[str],
    env: Mapping[str, str] | None = None,
    stdin_bytes: bytes | None = None,
    groups: "Groups | None" = None,
) -> RanApart:
    """Like `run_shell`, with what the command wrote to stderr kept apart from its stdout."""
    done = _shell(line, cwd, keep, subprocess.PIPE, env, stdin_bytes, groups)
    return RanApart(
        done.returncode,
        done.stdout.decode("utf-8", errors="replace"),
        done.stderr.decode("utf-8", errors="replace"),
    )


def _signal_pgid(group: int, number: signal.Signals) -> None:
    with suppress(OSError):
        os.killpg(group, number)


def _alive(group: int) -> bool:
    try:
        os.killpg(group, 0)
    except ProcessLookupError:
        return False
    except OSError:
        return True
    return True


class Groups:
    """The process groups of the timed runs going on, so that the thread that is interrupted
    can stop every one of them, also those other threads started. Once stopped, no new run
    starts."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._running: set[int] = set()
        self._stopped = False

    def start(self, line: str, cwd: Path, env: Mapping[str, str], out: IO[bytes]) -> Popen[bytes]:
        with self.held() as going:
            if not going:
                raise UsageError("the timed runs were stopped")
            try:
                process = subprocess.Popen(
                    line,
                    shell=True,
                    cwd=cwd,
                    env=env,
                    stdin=subprocess.DEVNULL,
                    stdout=out,
                    stderr=subprocess.STDOUT,
                    start_new_session=True,
                )
            except OSError as error:
                raise UsageError(f"the shell could not start in {cwd}: {error}") from error
            self._running.add(process.pid)
            return process

    def launch(self, begin: Callable[[], Popen[bytes]]) -> Popen[bytes]:
        """Start a process with `begin` and track its group, unless the runs were stopped,
        when it raises UsageError and starts nothing."""
        with self.held() as going:
            if not going:
                raise UsageError("the timed runs were stopped")
            process = begin()
            self._running.add(process.pid)
            return process

    def forget(self, group: int) -> None:
        with self._lock:
            self._running.discard(group)

    @contextmanager
    def held(self) -> Generator[bool]:
        """Hold off `stop` while the block runs, which learns whether the runs still go on."""
        with self._lock:
            yield not self._stopped

    def stop(self, grace: float) -> None:
        """Ask every running group to end, and kill what is left after `grace` seconds."""
        with self._lock:
            self._stopped = True
            running = sorted(self._running)
        for group in running:
            _signal_pgid(group, signal.SIGTERM)
        ends = time.monotonic() + grace
        while any(_alive(group) for group in running) and time.monotonic() < ends:
            time.sleep(0.05)
        for group in running:
            _signal_pgid(group, signal.SIGKILL)


_GROUPS: ContextVar[Groups | None] = ContextVar("gauntlet_groups", default=None)


@contextmanager
def with_groups(groups: Groups) -> Generator[None]:
    """Track every shell run of this context in `groups`, for code that runs the shell
    without passing a `Groups` of its own."""
    token = _GROUPS.set(groups)
    try:
        yield
    finally:
        _GROUPS.reset(token)


def _wait(process: Popen[bytes], timeout: float) -> int | None:
    try:
        return process.wait(timeout=max(timeout, 0.0))
    except subprocess.TimeoutExpired:
        return None


def run_shell_timed(
    line: str,
    cwd: Path,
    keep: Sequence[str],
    timeout: float,
    extra: Mapping[str, str],
    groups: Groups | None = None,
) -> Timed:
    """Like `run_shell`, stopped when it runs longer than `timeout` seconds or when this
    thread is interrupted. Whatever the command left running in its process group is killed
    when it ends, and its output goes to a file, so a process that leaves its group with the
    output open cannot hold the run. `extra` holds variables to add to the environment and
    `groups` tracks the run while it goes on. Raises UsageError when the shell cannot start or
    `groups` was stopped."""
    started = time.monotonic()
    with tempfile.TemporaryFile() as out:
        process = (groups or Groups()).start(line, cwd, {**child_env(keep), **extra}, out)
        try:
            code = _wait(process, timeout)
        finally:
            _signal_pgid(process.pid, signal.SIGKILL)
            process.wait()
            if groups is not None:
                groups.forget(process.pid)
        out.seek(0)
        output = out.read().decode("utf-8", errors="replace")
    return Timed(code, output, time.monotonic() - started)


def tail(output: str, lines: int = TAIL_LINES) -> str:
    return "\n".join(output.splitlines()[-lines:])


OPEN_SPIKE_PREFIX = "open discovery spike on this branch:"


def _named_list(paths: Sequence[str]) -> str:
    more = f", and {len(paths) - NAMED_FILES} more" if len(paths) > NAMED_FILES else ""
    return f"{', '.join(paths[:NAMED_FILES])}{more}"


def _tracked_local_failure(tracked: Sequence[str]) -> Result:
    cmd_paths = " ".join(shlex.quote(p) for p in tracked[:NAMED_FILES])
    return Result(
        "clean-tree",
        "fail",
        f"local Gauntlet path is tracked by git: {_named_list(tracked)}: "
        f"run git rm --cached {cmd_paths} and commit that",
    )


def _open_spike_failure(active: Sequence[spike.SpikeRecord]) -> Result:
    slugs = ", ".join(r.slug for r in active)
    return Result(
        "clean-tree",
        "fail",
        f"{OPEN_SPIKE_PREFIX} {slugs}; "
        f"run gauntlet-next spike finish {active[0].slug} --summary <findings> (or --abort)",
    )


def clean_tree(context: Context) -> Result:
    names = git_ops.uncommitted(context.root)
    if names:
        return Result("clean-tree", "fail", f"uncommitted or untracked: {_named_list(names)}")
    tracked = git_ops.tracked_local_paths(context.root)
    if tracked:
        return _tracked_local_failure(tracked)
    active = spike.active_for_branch(context.root, git_ops.current_branch(context.root))
    if active:
        return _open_spike_failure(active)
    return Result("clean-tree", "pass", "nothing uncommitted or untracked")


def command(context: Context, name: str, line: str | None) -> Result:
    """Run one configured command line: it passes when the command exits with 0."""
    if not line:
        return Result(name, "skip", "no command configured")
    nothing = empty_list(line, context)
    if nothing:
        return Result(name, "skip", nothing)
    expanded = expand(line, context, context.scratch / f"{name}.json")
    ran = run_shell(expanded, context.root, context.settings.env_keep)
    shown = " ".join(line.split())
    if ran.code == 0:
        return Result(name, "pass", shown)
    return Result(name, "fail", f"exit code {ran.code}: {shown}", tail(ran.output))
