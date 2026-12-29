import ast
import errno
import hashlib
import os
import re
import shutil
import stat
import subprocess
import tempfile
import time
from collections.abc import Generator, Mapping, Sequence
from contextlib import contextmanager, suppress
from pathlib import Path, PurePosixPath
from typing import NamedTuple, cast

try:
    import fcntl
except ImportError:  # pragma: no cover - non-POSIX
    fcntl = None  # type: ignore[assignment]

from gauntlet.core import atomic
from gauntlet.core.errors import UsageError

LOCAL_PATHS = (
    "/.gauntlet/approvals.json",
    "/.gauntlet/review.json",
    "/.gauntlet/pr.md",
    "/.gauntlet/qa/",
)
RETIRED_LOCAL_PATHS = ("/.gauntlet/plan.md", ".gauntlet/plan.md")
GAUNTLET_ARTIFACTS = frozenset(
    {".gauntlet/plan.md", ".gauntlet/memory/episodes.jsonl", ".gauntlet/memory/lessons.md"}
)
SCRUBBED_GIT_ENV = (
    "GIT_ALTERNATE_OBJECT_DIRECTORIES",
    "GIT_COMMON_DIR",
    "GIT_DIR",
    "GIT_INDEX_FILE",
    "GIT_OBJECT_DIRECTORY",
    "GIT_PREFIX",
    "GIT_QUARANTINE_PATH",
    "GIT_WORK_TREE",
)

_TREE_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}")
_HUNK = re.compile(r"^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@")
_ESCAPE = re.compile(rb"\\([0-7]{3}|.)")
_ESCAPED = {
    b"a": b"\a",
    b"b": b"\b",
    b"f": b"\f",
    b"n": b"\n",
    b"r": b"\r",
    b"t": b"\t",
    b"v": b"\v",
}
_FILE_MODES = ("100644", "100755")
_DIFF = ("--literal-pathspecs", "diff", "--no-color", "--no-ext-diff", "--no-textconv", "-M")
# Added and removed lines get their own markers, so a line of content can never be read as a
# "+++ b/<file>" or "@@" header, and the prefixes hold whatever diff.noprefix and
# diff.mnemonicPrefix say.
_PATCH = (
    "-U0",
    "--text",
    "--src-prefix=a/",
    "--dst-prefix=b/",
    "--output-indicator-new=>",
    "--output-indicator-old=<",
)


def _run(
    args: Sequence[str], cwd: Path, env: Mapping[str, str] | None, stdin: str | None
) -> subprocess.CompletedProcess[bytes]:
    clean = {name: value for name, value in os.environ.items() if name not in SCRUBBED_GIT_ENV}
    try:
        return subprocess.run(
            ["git", "-c", "core.quotepath=off", *args],
            cwd=cwd,
            input=os.fsencode(stdin or ""),
            capture_output=True,
            env={**clean, **env} if env else clean,
            check=False,
        )
    except OSError as error:
        raise UsageError(f"git could not start in {cwd}: {error}") from error


def git(
    *args: str, cwd: Path, env: Mapping[str, str] | None = None, stdin: str | None = None
) -> str:
    done = _run(args, cwd, env, stdin)
    if done.returncode != 0:
        reason = os.fsdecode(done.stderr).strip()[-600:]
        raise UsageError(f"git {' '.join(args)} failed: {reason}")
    return os.fsdecode(done.stdout)


def try_git(*args: str, cwd: Path) -> str | None:
    done = _run(args, cwd, None, None)
    return os.fsdecode(done.stdout) if done.returncode == 0 else None


def common_dir(root: Path) -> Path:
    return (root / git("rev-parse", "--git-common-dir", cwd=root).rstrip("\n")).resolve()


def state_dir(root: Path, *, create: bool = True) -> Path:
    """The clone's local state folder, shared by every worktree of the clone and created on
    first use."""
    path = common_dir(root) / "gauntlet"
    if create:
        path.mkdir(parents=True, exist_ok=True)
    return path


def is_local_path(path: str) -> bool:
    """Whether `path` is one of Gauntlet's local `.gauntlet/` files or lies inside one of its
    local folders (matched case-insensitively)."""
    low = path.lstrip("/").lower()
    for local in LOCAL_PATHS:
        clean = local.lstrip("/").lower()
        if clean.endswith("/"):
            if low.startswith(clean) or low == clean.rstrip("/"):
                return True
        elif low == clean:
            return True
    return False


def is_gauntlet_artifact(path: str) -> bool:
    """Whether `path` is a committed Gauntlet workflow artifact exempt from product-code checks."""
    return path in GAUNTLET_ARTIFACTS


def _prune_retired(lines: Sequence[str]) -> list[str]:
    return [line for line in lines if line.strip() not in RETIRED_LOCAL_PATHS]


def _missing_excludes(kept: Sequence[str], paths: Sequence[str]) -> list[str]:
    listed = {line.strip() for line in kept}
    return [path for path in paths if path not in listed]


def _updated_exclude(text: str, paths: Sequence[str]) -> str | None:
    raw = text.splitlines()
    kept = _prune_retired(raw)
    missing = _missing_excludes(kept, paths)
    if len(kept) == len(raw) and not missing:
        return None
    out = [*kept, *missing]
    return "\n".join(out) + "\n" if out else ""


def _read_exclude(path: Path) -> str:
    return path.read_text(encoding="utf-8") if path.exists() else ""


def _ensure_writable(path: Path) -> None:
    if path.exists() and not os.access(path, os.W_OK):
        raise PermissionError(path)


def _write_exclude(exclude: Path, updated: str) -> None:
    target = exclude.resolve()
    _ensure_writable(target)
    mode = stat.S_IMODE(target.stat().st_mode) if target.exists() else 0o644
    atomic.write(target, updated)
    os.chmod(target, mode)


def exclude_local_paths(root: Path, paths: Sequence[str] = LOCAL_PATHS) -> None:
    """List the checkout's local `.gauntlet/` paths (or `paths`) in the clone's `info/exclude`,
    once, and prune retired local paths. Call it before the first write to any of them."""
    exclude = common_dir(root) / "info" / "exclude"
    try:
        if _updated_exclude(_read_exclude(exclude), paths) is None:
            return
        with atomic.exclusive(exclude.with_name("exclude.lock")):
            if (updated := _updated_exclude(_read_exclude(exclude), paths)) is not None:
                _write_exclude(exclude, updated)
    except OSError as error:
        raise UsageError(
            f"{exclude} could not be updated: {error}",
            f"make {exclude} writable, then run the same command again",
        ) from error


def tracked_local_paths(root: Path) -> list[str]:
    """Any of Gauntlet's local `.gauntlet/` paths that git currently tracks in the index."""
    out = git("--literal-pathspecs", "ls-files", "-z", cwd=root)
    return sorted(name for name in out.split("\0") if name and is_local_path(name))


def current_branch(root: Path) -> str | None:
    out = try_git("symbolic-ref", "--quiet", "--short", "HEAD", cwd=root)
    return out.strip() if out else None


def origin_default_branch(root: Path) -> str | None:
    out = try_git("symbolic-ref", "--quiet", "refs/remotes/origin/HEAD", cwd=root)
    return (out or "").strip().removeprefix("refs/remotes/origin/") or None


def resolve_commit(root: Path, ref: str) -> str:
    out = (
        None
        if ref.startswith("-")
        else try_git("rev-parse", "--verify", "--quiet", f"{ref}^{{commit}}", cwd=root)
    )
    if not out:
        raise UsageError(
            f"'{ref}' does not name a commit in this repository",
            "pass a branch, tag or commit that exists here (git fetch origin gets missing ones)",
        )
    return out.strip()


def base_commit(root: Path, default_branch: str, ref: str | None = None) -> str:
    """The commit the work is compared with: where HEAD left `ref`, or `origin/<default_branch>`
    when no ref is given."""
    target = resolve_commit(root, ref) if ref else f"refs/remotes/origin/{default_branch}"
    out = try_git("merge-base", "HEAD", target, cwd=root)
    if out:
        return out.strip()
    if ref:
        raise UsageError(
            f"HEAD has no commit in common with '{ref}'",
            "pass a --base <ref> that shares history with this branch, then run again",
        )
    raise UsageError(
        f"HEAD has no commit in common with origin/{default_branch}",
        f"run git fetch origin {default_branch}, or pass --base <ref>, then run again",
    )


def uncommitted(root: Path) -> list[str]:
    """The files with uncommitted changes and the untracked files git does not ignore."""
    out = git(
        "--no-optional-locks", "status", "--porcelain=v1", "-z", "--untracked-files=all", cwd=root
    )
    fields = iter(out.split("\0"))
    names: list[str] = []
    for entry in fields:
        if entry:
            names.append(entry[3:])
            if entry[0] in "RC" or entry[1] in "RC":
                # The old name of a renamed or copied file follows in a field of its own.
                next(fields, "")
    return names


def status_records(root: Path) -> tuple[str, ...]:
    """The raw records of `git status --porcelain=v1 -z --untracked-files=all`: two status
    letters, a space and the name, with the old name of a renamed or copied file after a NUL
    in the same record. Ignored files have none."""
    out = git(
        "--no-optional-locks", "status", "--porcelain=v1", "-z", "--untracked-files=all", cwd=root
    )
    fields = iter(out.split("\0"))
    records: list[str] = []
    for entry in fields:
        if entry and (entry[0] in "RC" or entry[1] in "RC"):
            records.append(f"{entry}\0{next(fields, '')}")
        elif entry:
            records.append(entry)
    return tuple(records)


def _untracked(root: Path) -> list[str]:
    out = git("ls-files", "-z", "--others", "--exclude-standard", cwd=root)
    return [name for name in out.split("\0") if name and not name.endswith("/")]


def present_files(root: Path) -> list[str]:
    """The files of the checkout that git tracks, and the untracked ones it does not ignore."""
    out = git("ls-files", "-z", "--cached", "--others", "--exclude-standard", cwd=root)
    return list(dict.fromkeys(name for name in out.split("\0") if name))


@contextmanager
def _index_with(root: Path, untracked: Sequence[str]) -> Generator[dict[str, str]]:
    # `git diff` reads only files the index knows. The untracked ones go into a throwaway copy of
    # the index as intent-to-add, so they show up as added files and the real index stays as it is.
    handle, scratch = tempfile.mkstemp(prefix="gauntlet-index-")
    os.close(handle)
    env = {"GIT_INDEX_FILE": scratch}
    try:
        real = root / git("rev-parse", "--git-path", "index", cwd=root).rstrip("\n")
        if real.exists():
            shutil.copyfile(real, scratch)
        else:
            os.unlink(scratch)
        git(
            "--literal-pathspecs",
            "add",
            "-N",
            "--pathspec-from-file=-",
            "--pathspec-file-nul",
            cwd=root,
            env=env,
            stdin="\0".join(untracked),
        )
        yield env
    finally:
        for leftover in (scratch, scratch + ".lock"):
            if os.path.exists(leftover):
                os.unlink(leftover)


def _worktree_diff(root: Path, base: str, options: Sequence[str], paths: Sequence[str] = ()) -> str:
    command = (*_DIFF, *options, base, "--", *paths)
    untracked = _untracked(root)
    if not untracked:
        return git(*command, cwd=root)
    with _index_with(root, untracked) as env:
        return git(*command, cwd=root, env=env)


def _name_status(root: Path, base: str) -> list[tuple[str, str, str]]:
    fields = iter(_worktree_diff(root, base, ("--name-status", "-z")).split("\0"))
    entries: list[tuple[str, str, str]] = []
    for status in fields:
        if status:
            old = next(fields, "")
            new = next(fields, "") if status[0] in "RC" else old
            entries.append((status[0], old, new))
    return entries


def changed_files(root: Path, base: str) -> tuple[list[str], list[str]]:
    """(files added, modified or renamed since `base`; files deleted since `base`), counting
    uncommitted and untracked work. A renamed file is listed once, under its new name."""
    entries = _name_status(root, base)
    present = sorted(new for status, _, new in entries if status != "D")
    deleted = sorted(old for status, old, _ in entries if status == "D")
    return present, deleted


def renamed(root: Path, base: str) -> dict[str, str]:
    """{old path: new path} for the files git sees as renamed since `base`, counting uncommitted
    and untracked work."""
    return {old: new for status, old, new in _name_status(root, base) if status == "R"}


def tracked(root: Path, paths: Sequence[str]) -> set[str]:
    """The files among `paths` that git tracks."""
    if not paths:
        return set()
    out = git("--literal-pathspecs", "ls-files", "-z", "--", *paths, cwd=root)
    return {name for name in out.split("\0") if name}


def _unquote(name: str) -> str:
    if not name.startswith('"'):
        return name
    raw = _ESCAPE.sub(
        lambda found: (
            bytes([int(found[1], 8)]) if len(found[1]) == 3 else _ESCAPED.get(found[1], found[1])
        ),
        os.fsencode(name[1:-1]),
    )
    return os.fsdecode(raw)


def _new_name(header: str) -> str | None:
    # git ends the header with a tab when the name holds a space
    name = _unquote(header.removesuffix("\t"))
    return name[2:] if name.startswith("b/") else None


def _hunk_span(line: str) -> tuple[int, int] | None:
    found = _HUNK.match(line)
    if not found:
        return None
    start, count = int(found[3]), int(found[4] or "1")
    return (start, start + count - 1) if count else None


def diff_hunks(
    root: Path, base: str, files: Sequence[str]
) -> dict[str, list[tuple[int, int, int, int]]]:
    """{file: [(old_start, old_count, new_start, new_count), ...]} for `files` against `base`."""
    wanted = set(files)
    hunks: dict[str, list[tuple[int, int, int, int]]] = {}
    current: str | None = None
    for line in _worktree_diff(root, base, _PATCH).split("\n"):
        if line.startswith("+++ "):
            name = _new_name(line[4:])
            current = name if name in wanted else None
        elif current and line.startswith("@@ ") and (found := _HUNK.match(line)):
            hunks.setdefault(current, []).append(
                (int(found[1]), int(found[2] or "1"), int(found[3]), int(found[4] or "1"))
            )
    return hunks


def changed_lines(
    root: Path, base: str, files: Sequence[str] | None = None
) -> dict[str, list[tuple[int, int]]]:
    """{file: [(first, last), ...]} of the lines added or modified since `base`, in the file's
    present line numbers, counting uncommitted and untracked work."""
    ranges: dict[str, list[tuple[int, int]]] = {}
    current: str | None = None
    for line in _worktree_diff(root, base, _PATCH, files or ()).split("\n"):
        if line.startswith("+++ "):
            current = _new_name(line[4:])
        elif current and (span := _hunk_span(line)):
            ranges.setdefault(current, []).append(span)
    return ranges


def line_counts(root: Path, base: str) -> dict[str, int]:
    """{file: the lines added plus the lines removed since `base`}, counting uncommitted and
    untracked work. A renamed file stands under its new name with the lines that differ, a
    deleted file with every line it had and a binary file with 0."""
    fields = iter(_worktree_diff(root, base, ("--numstat", "-z")).split("\0"))
    counts: dict[str, int] = {}
    for entry in fields:
        if not entry:
            continue
        added, removed, name = entry.split("\t", 2)
        if not name:
            # A renamed file has no name here: its old and its new name follow in two fields.
            next(fields, "")
            name = next(fields, "")
        counts[name] = sum(int(count) for count in (added, removed) if count.isdigit())
    return counts


class Commit(NamedTuple):
    """One commit with the files it changes against its first parent: `files` holds the blob
    id of each, and None for a file the commit deletes or leaves as anything but a regular
    file."""

    sha: str
    files: dict[str, str | None]


def commits_since(root: Path, base: str, end: str = "HEAD") -> list[Commit]:
    """The commits that lead from `base` to `end` along first parents, oldest first. A merge
    commit holds what the merge brought into the branch."""
    out = git(
        "log",
        "--reverse",
        "--first-parent",
        "--diff-merges=first-parent",
        "--no-renames",
        "--no-abbrev",
        "--raw",
        "-z",
        "--format=%x01%H",
        f"{base}..{end}",
        cwd=root,
    )
    found: list[Commit] = []
    fields = iter(out.split("\0"))
    for field in fields:
        if field.startswith("\x01"):
            found.append(Commit(field[1:], {}))
        elif field.strip():
            # ":<old mode> <new mode> <old blob> <new blob> <status>", then the path in a
            # field of its own.
            about = field.split()
            found[-1].files[next(fields, "")] = about[3] if about[1] in _FILE_MODES else None
    return found


def files_at(root: Path, commit: str) -> dict[str, str]:
    """{path: blob id} of every regular file `commit` holds. Links and submodules are left
    out."""
    files: dict[str, str] = {}
    for entry in git("ls-tree", "-r", "-z", commit, cwd=root).split("\0"):
        about, _, path = entry.partition("\t")
        fields = about.split(" ")
        if len(fields) == 3 and fields[0] in _FILE_MODES:
            files[path] = fields[2]
    return files


def read_blobs(root: Path, blobs: Sequence[str]) -> list[bytes]:
    """The content of each blob, in the order given, read with one git process."""
    args = ("cat-file", "--batch")
    done = _run(args, root, None, "".join(f"{blob}\n" for blob in blobs))
    if done.returncode != 0:
        reason = os.fsdecode(done.stderr).strip()[-600:]
        raise UsageError(f"git {' '.join(args)} failed: {reason}")
    contents: list[bytes] = []
    position = 0
    for blob in blobs:
        # Each answer is "<id> blob <size>", a line feed, the content and one more line feed.
        end = done.stdout.find(b"\n", position)
        header = done.stdout[position : max(end, position)].split()
        if header[1:2] != [b"blob"]:
            raise UsageError(f"git cat-file found no file content under {blob}")
        position = end + 1 + int(header[2]) + 1
        contents.append(done.stdout[end + 1 : position - 1])
    return contents


def _cache_dir() -> Path:
    given = os.environ.get("XDG_CACHE_HOME", "")
    return Path(given) if os.path.isabs(given) else Path.home() / ".cache"


def trees_dir(root: Path) -> Path:
    """The folder that holds the throwaway trees of the clone `root` belongs to, one folder per
    clone. It lies outside the git directory because test runners such as Jest skip every file
    below a `.git` folder."""
    key = hashlib.sha256(os.fsencode(common_dir(root))).hexdigest()[:12]
    return (_cache_dir() / "gauntlet" / "trees" / key).resolve()


def tree_path(root: Path, name: str) -> Path:
    if not _TREE_NAME.fullmatch(name):
        raise UsageError(
            f"'{name}' is not a usable tree name",
            "use letters, digits, '.', '_' and '-', starting with a letter or digit",
        )
    return trees_dir(root) / name


def existing_parent(path: Path) -> Path:
    while not os.path.lexists(path):
        path = path.parent
    return path


def _can_link(source: Path, target: Path, inside: Path) -> bool:
    if not existing_parent(target.parent).resolve().is_relative_to(inside):
        return False
    return source.exists() and not os.path.lexists(target)


def link_deps(root: Path, tree: Path, dep_dirs: Sequence[str]) -> list[str]:
    """Symlink each dependency folder the checkout at `root` has into the throwaway tree, and
    return the ones that are links there."""
    linked: list[str] = []
    inside = tree.resolve()
    for name in dep_dirs:
        source, target = root / name, tree / name
        if _can_link(source, target, inside):
            target.parent.mkdir(parents=True, exist_ok=True)
            target.symlink_to(source.resolve())
        if target.is_symlink() and existing_parent(target.parent).resolve().is_relative_to(inside):
            linked.append(name)
    return linked


def _tracked_deps(tree: Path, names: set[str]) -> set[str]:
    # A leftover folder that is no worktree tracks nothing, and there git would answer for
    # whatever repository happens to lie around the folder.
    listed = try_git("ls-files", "-z", cwd=tree) if os.path.lexists(tree / ".git") else None
    tracked: set[str] = set()
    for path in (listed or "").split("\0"):
        parts = path.split("/")
        tracked.update("/".join(parts[: i + 1]) for i, part in enumerate(parts) if part in names)
    return tracked


def _untracked_deps(tree: Path, names: set[str], tracked: set[str]) -> list[Path]:
    found: list[Path] = []
    for folder, dirs, files in os.walk(tree):
        here = Path(folder)
        entries = [here / name for name in dirs + files if name in names]
        found += [entry for entry in entries if entry.relative_to(tree).as_posix() not in tracked]
        dirs[:] = [name for name in dirs if name not in names]
    return found


def _remove_entry(path: Path) -> None:
    if path.is_dir() and not path.is_symlink():
        shutil.rmtree(path, ignore_errors=True)
        return
    with suppress(OSError):
        path.unlink()


def clear_deps(root: Path, tree: Path, dep_dirs: Sequence[str]) -> list[Path]:
    """Remove every dependency folder the commit does not track from the throwaway tree, and
    return what could not go. A link goes as a link: the folder it leads to belongs to another
    checkout and is never emptied. A real folder is what an install in the tree left."""
    if trees_dir(root).resolve() not in tree.resolve().parents:
        raise UsageError(f"{tree} is not a throwaway tree of this clone")
    if not tree.is_dir():
        return []
    names = {PurePosixPath(name).name for name in dep_dirs}
    tracked = _tracked_deps(tree, names)
    for entry in _untracked_deps(tree, names, tracked):
        _remove_entry(entry)
    return _untracked_deps(tree, names, tracked)


def _recorded_paths(root: Path) -> list[str]:
    lines = git("worktree", "list", "--porcelain", cwd=root).split("\n")
    return [line.removeprefix("worktree ") for line in lines if line.startswith("worktree ")]


def _has_record(root: Path, tree: Path) -> bool:
    return os.path.realpath(tree) in {os.path.realpath(path) for path in _recorded_paths(root)}


MANAGED_TREE_PREFIXES = ("gate-", "baseline-")
_UNLOCKED_STALE_SECONDS = 60.0
_HELD_LOCKS: dict[Path, int] = {}


def _pid_file(tree: Path) -> Path:
    return tree.parent / f".{tree.name}.pid"


def _lock_file(tree: Path) -> Path:
    return tree.parent / f".{tree.name}.lock"


_RETRYABLE_LOCK_ERRNOS = frozenset(
    {errno.ENOENT, errno.EINVAL, errno.EEXIST, errno.EAGAIN, errno.EWOULDBLOCK}
)


def _try_acquire_once(tree: Path, lock: Path) -> int | None:
    tree.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(lock, os.O_CREAT | os.O_RDWR, 0o600)
    try:
        if fcntl is not None:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        st_path = lock.stat()
        st_fd = os.fstat(fd)
        if (st_fd.st_dev, st_fd.st_ino) != (st_path.st_dev, st_path.st_ino):
            os.close(fd)
            return None
        os.ftruncate(fd, 0)
        os.write(fd, str(os.getpid()).encode("ascii"))
    except BaseException:
        os.close(fd)
        raise
    return fd


def _acquire_lock(tree: Path) -> None:
    lock = _lock_file(tree)
    for attempt in range(8):
        try:
            fd = _try_acquire_once(tree, lock)
        except OSError as error:
            if attempt == 7 or error.errno not in _RETRYABLE_LOCK_ERRNOS:
                raise
            time.sleep(0.02)
            continue
        if fd is not None:
            _HELD_LOCKS[lock] = fd
            return
        time.sleep(0.01)
    raise BlockingIOError(f"could not acquire lock for {tree.name}")


def _release_lock(tree: Path) -> None:
    lock = _lock_file(tree)
    fd = _HELD_LOCKS.pop(lock, None)
    with suppress(OSError):
        lock.unlink(missing_ok=True)
    if fd is not None:
        if fcntl is not None:
            with suppress(OSError):
                fcntl.flock(fd, fcntl.LOCK_UN)
        with suppress(OSError):
            os.close(fd)


def _lock_is_held(lock: Path) -> bool:
    if lock in _HELD_LOCKS:
        return True
    try:
        fd = os.open(lock, os.O_RDWR)
    except OSError:
        return False
    try:
        if fcntl is not None:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            fcntl.flock(fd, fcntl.LOCK_UN)
        return False
    except BlockingIOError:
        return True
    except OSError:
        return False
    finally:
        os.close(fd)


def _tree_is_active(tree: Path, min_age: float = _UNLOCKED_STALE_SECONDS) -> bool:
    """Whether `tree` is owned by a live process or was just created without a lock file."""
    lock = _lock_file(tree)
    if lock.is_file() and fcntl is not None:
        return _lock_is_held(lock)
    if _pid_file(tree).is_file():
        return _owner_alive(tree)
    with suppress(OSError):
        return (time.time() - tree.stat().st_mtime) < min_age
    return False


def _pid_alive(pid: int) -> bool:
    if pid <= 0:
        return False
    try:
        os.kill(pid, 0)
    except PermissionError:
        return True
    except OSError:
        return False
    return True


def _owner_alive(tree: Path) -> bool:
    marker = _pid_file(tree)
    if not marker.is_file():
        return False
    with suppress(OSError, ValueError):
        pid = int(marker.read_text(encoding="utf-8").strip())
        return pid != os.getpid() and _pid_alive(pid)
    return False


def _merge_dir(source: Path, target: Path) -> bool:
    """Copy entries from `source` into existing folder `target` without overwriting anything
    `target` already holds. Returns whether anything was copied."""
    changed = False
    for entry in source.iterdir():
        dest = target / entry.name
        if entry.is_dir() and not entry.is_symlink():
            if dest.is_dir() and not dest.is_symlink():
                changed |= _merge_dir(entry, dest)
            elif not os.path.lexists(dest):
                shutil.copytree(entry, dest, symlinks=True)
                changed = True
        elif not os.path.lexists(dest):
            shutil.copy2(entry, dest, follow_symlinks=False)
            changed = True
    return changed


def main_worktree(root: Path) -> Path:
    """The main worktree of the clone the checkout at `root` belongs to, or `root` itself when
    the clone has none (a bare clone) or git cannot say."""
    listed = try_git("worktree", "list", "--porcelain", cwd=root) or ""
    first = listed.split("\n\n", 1)[0].splitlines()
    if not first or "bare" in first or not first[0].startswith("worktree "):
        return root.resolve()
    return Path(first[0].removeprefix("worktree ")).resolve()


def _readable(root: Path, name: str, homes: Sequence[Path]) -> bool:
    """Whether the local path `name` exists and lies inside the checkout, read without
    following links so a "../" never leaves it, and any link on the way leads into `homes`."""
    home = homes[0]
    if not Path(os.path.normpath(home / name)).is_relative_to(home) or not (root / name).exists():
        return False
    return any((root / name).resolve().is_relative_to(folder) for folder in homes)


def _into_existing(source: Path, target: Path) -> bool:
    # Only a folder merges into a folder the tree already has; anything else is kept as it is.
    merges = source.is_dir() and target.is_dir() and not target.is_symlink()
    return merges and _merge_dir(source, target)


def _copy_one(source: Path, target: Path, inside: Path) -> bool:
    if not existing_parent(target.parent).resolve().is_relative_to(inside):
        return False
    if os.path.lexists(target):
        return _into_existing(source, target)
    target.parent.mkdir(parents=True, exist_ok=True)
    if source.is_dir():
        shutil.copytree(source, target, symlinks=True)
    else:
        shutil.copy2(source, target)
    return True


def copy_local(root: Path, tree: Path, link_paths: Sequence[str]) -> list[str]:
    """Copy each local file or folder of `link_paths` that the checkout at `root` has into the
    throwaway tree, and return the ones copied. Existing folders are merge-copied without
    overwriting tracked files. A path must lie inside the checkout, and a link there is
    followed only into the checkout or the clone's main worktree (where a linked worktree
    often links its local files from); nothing is written through a link outside the tree."""
    homes, inside = (root.resolve(), main_worktree(root)), tree.resolve()
    return [
        name
        for name in link_paths
        if _readable(root, name, homes) and _copy_one(root / name, tree / name, inside)
    ]


def create_tree(
    root: Path, commit: str, name: str, dep_dirs: Sequence[str], link_paths: Sequence[str]
) -> Path:
    """Check `commit` out, detached, as the throwaway worktree `name`, with the checkout's
    dependency folders linked in and its local files and folders of `link_paths` copied in."""
    path = tree_path(root, name)
    if os.path.lexists(path):
        raise UsageError(
            f"a tree named '{name}' already exists at {path}",
            f"pick another --name, or run gauntlet-next tree remove {name} first",
        )
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
    except OSError as error:
        raise UsageError(
            f"the folder for throwaway trees could not be created: {error}",
            "set XDG_CACHE_HOME to a folder you can write to, then run the same command again",
        ) from error
    # Acquire the per-tree flock BEFORE `git worktree add` so a concurrent sweep never touches
    # a tree that is still being created.
    try:
        _acquire_lock(path)
    except BlockingIOError as error:
        raise UsageError(
            f"a tree named '{name}' is already being created",
            f"pick another --name, or run gauntlet-next tree remove {name} first",
        ) from error
    # No hooks: a post-checkout hook of the repository must not run for a throwaway tree.
    hooks_off = f"core.hooksPath={os.devnull}"
    try:
        git("-c", hooks_off, "worktree", "add", "--detach", str(path), commit, cwd=root)
        _populate_tree(root, path, name, dep_dirs, link_paths)
    except BaseException:
        _release_lock(path)
        raise
    return path


def _populate_tree(
    root: Path, path: Path, name: str, dep_dirs: Sequence[str], link_paths: Sequence[str]
) -> None:
    try:
        link_deps(root, path, dep_dirs)
    except OSError as error:
        remove_tree(root, name, dep_dirs)
        raise UsageError(
            f"a path of 'depDirs' could not be linked into the tree '{name}': {error}",
            "check 'depDirs' in .gauntlet.json so no entry lies under a file on the base commit",
        ) from error
    try:
        copy_local(root, path, link_paths)
    except OSError as error:
        remove_tree(root, name, dep_dirs)
        raise UsageError(
            f"a path of 'linkPaths' could not be copied into the tree '{name}': {error}",
            "make the path readable or take it out of 'linkPaths' in .gauntlet.json, then run "
            "the same command again",
        ) from error


def rewind_files(tree: Path, commit: str, gone: Sequence[str], wanted: Sequence[str]) -> list[str]:
    """In the throwaway tree, delete the files `gone` and then give each file of `wanted` the
    content it has in `commit`. Returns the files of `wanted` the commit has: the others are
    not there afterwards."""
    if gone:
        git(
            "--literal-pathspecs",
            "rm",
            "-r",
            "--force",
            "--quiet",
            "--ignore-unmatch",
            "--",
            *gone,
            cwd=tree,
        )
    if not wanted:
        return []
    listed = set(
        git(
            "--literal-pathspecs",
            "ls-tree",
            "-r",
            "-z",
            "--name-only",
            commit,
            "--",
            *wanted,
            cwd=tree,
        ).split("\0")
    )
    found = [path for path in wanted if path in listed]
    if found:
        # No hooks, as in create_tree.
        hooks_off = f"core.hooksPath={os.devnull}"
        git("-c", hooks_off, "--literal-pathspecs", "checkout", commit, "--", *found, cwd=tree)
    return found


def remove_tree(root: Path, name: str, dep_dirs: Sequence[str]) -> None:
    """Delete the throwaway worktree `name` and its git worktree record. Dependency links are
    unlinked first, so nothing they lead to is ever deleted."""
    path = tree_path(root, name)
    recorded = _has_record(root, path)
    if not recorded and not os.path.lexists(path):
        raise UsageError(
            f"there is no tree named '{name}'",
            f"list the trees with ls {trees_dir(root)}, then pass one of those names",
        )
    left = clear_deps(root, path, dep_dirs)
    if left:
        raise UsageError(f"{left[0]} could not be removed, so the tree '{name}' is kept")
    _drop_worktree(root, path, recorded)
    _release_lock(path)
    with suppress(OSError):
        _pid_file(path).unlink(missing_ok=True)
    shutil.rmtree(_py_shim_dir(path), ignore_errors=True)
    with suppress(OSError):
        path.parent.rmdir()


def _drop_worktree(root: Path, path: Path, recorded: bool) -> None:
    if recorded and os.path.lexists(path):
        git("worktree", "remove", "--force", "--force", str(path), cwd=root)
    elif recorded:
        git("worktree", "prune", cwd=root)
    if os.path.lexists(path):
        shutil.rmtree(path)


def _stale_names(root: Path, folder: Path, prefixes: Sequence[str]) -> list[str]:
    names: set[str] = set()
    if folder.is_dir():
        with suppress(FileNotFoundError):
            for entry in folder.iterdir():
                if not entry.name.startswith(".") and any(
                    entry.name.startswith(p) for p in prefixes
                ):
                    names.add(entry.name)
    for recorded in _recorded_paths(root):
        path = Path(os.path.realpath(recorded))
        if path.parent == folder and any(path.name.startswith(p) for p in prefixes):
            names.add(path.name)
    return sorted(names)


def _try_unlink_orphan_lock(folder: Path, entry: Path, tree_name: str) -> None:
    if entry in _HELD_LOCKS or os.path.lexists(folder / tree_name):
        return
    try:
        fd = os.open(entry, os.O_RDWR)
    except OSError:
        return
    try:
        if fcntl is not None:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        if not os.path.lexists(folder / tree_name):
            with suppress(OSError):
                entry.unlink(missing_ok=True)
    except (BlockingIOError, OSError):
        return
    finally:
        with suppress(OSError):
            os.close(fd)


def _prune_marker(folder: Path, entry: Path) -> None:
    if entry.name.startswith(".") and entry.name.endswith(".lock"):
        _try_unlink_orphan_lock(folder, entry, entry.name[1:-5])
    elif (
        entry.name.startswith(".")
        and entry.name.endswith(".pid")
        and not os.path.lexists(folder / entry.name[1:-4])
    ):
        with suppress(OSError):
            entry.unlink()
    elif (
        entry.name.startswith(".")
        and entry.name.endswith(".py")
        and entry.is_dir()
        and not os.path.lexists(folder / entry.name[1:-3])
    ):
        shutil.rmtree(entry, ignore_errors=True)


def _prune_orphan_markers(folder: Path) -> None:
    if not folder.is_dir():
        return
    try:
        entries = list(folder.iterdir())
    except FileNotFoundError:
        return
    for entry in entries:
        _prune_marker(folder, entry)
    try:
        has_lock = any(e.name.endswith(".lock") for e in folder.iterdir())
    except FileNotFoundError:
        return
    if not has_lock:
        with suppress(OSError):
            folder.rmdir()


def sweep_stale_trees(
    root: Path,
    dep_dirs: Sequence[str],
    prefixes: Sequence[str] = MANAGED_TREE_PREFIXES,
    *,
    min_age: float = _UNLOCKED_STALE_SECONDS,
) -> list[str]:
    """Remove leftover throwaway trees from earlier crashed gate runs whose owning process is no
    longer running, and return the names removed."""
    folder = trees_dir(root)
    removed: list[str] = []
    for name in _stale_names(root, folder, prefixes):
        tree = folder / name
        if _tree_is_active(tree, min_age):
            continue
        with suppress(UsageError, OSError):
            remove_tree(root, name, dep_dirs)
            removed.append(name)
    _prune_orphan_markers(folder)
    return removed


def _py_shim_dir(tree: Path) -> Path:
    return tree.parent / f".{tree.name}.py"


def _linked_venvs(tree: Path, dep_dirs: Sequence[str]) -> list[Path]:
    venvs: list[Path] = []
    for rel in dep_dirs:
        candidate = tree / rel
        if candidate.is_symlink() and (candidate / "pyvenv.cfg").is_file():
            venvs.append(candidate)
    return venvs


def _site_packages(venv: Path) -> list[Path]:
    found = [*venv.glob("lib/python*/site-packages"), *venv.glob("Lib/site-packages")]
    return [path for path in found if path.is_dir()]


def _is_under_any(path: Path, roots: Sequence[Path]) -> bool:
    return any(path.is_relative_to(base) for base in roots)


def _mapped_pth_entry(
    line: str, site_dir: Path, root_real: Path, tree_real: Path, venv_reals: Sequence[Path]
) -> str | None:
    raw = Path(line)
    target = (raw if raw.is_absolute() else site_dir / raw).resolve()
    if _is_under_any(target, venv_reals) or not target.is_relative_to(root_real):
        return None
    rel = target.relative_to(root_real)
    if any("__editable__." in part for part in rel.parts):
        raise UsageError(
            f"editable install path '{rel}' uses setuptools strict mode, which links into a "
            "checkout-only build folder and cannot be isolated in a throwaway tree",
            "remove editable_mode=strict (for example from [tool.uv] config-settings) and run "
            "uv sync --reinstall-package <name>, then run again",
        )
    return str(tree_real / rel)


def _import_modules(line: str) -> list[str]:
    try:
        parsed = ast.parse(line)
    except SyntaxError:
        return []
    names = [
        alias.name.split(".")[0]
        for node in parsed.body
        if isinstance(node, ast.Import)
        for alias in node.names
    ]
    return list(dict.fromkeys(names))


def _mapping_value(node: ast.stmt) -> ast.expr | None:
    names = ("MAPPING", "NAMESPACES")
    if isinstance(node, ast.Assign) and any(
        isinstance(t, ast.Name) and t.id in names for t in node.targets
    ):
        return node.value
    if (
        isinstance(node, ast.AnnAssign)
        and isinstance(node.target, ast.Name)
        and node.target.id in names
    ):
        return node.value
    return None


def _extract_dict_paths(value: object) -> list[str]:
    if not isinstance(value, dict):
        return []
    found: list[str] = []
    for item in cast(dict[object, object], value).values():
        if isinstance(item, str):
            found.append(item)
        elif isinstance(item, list):
            found.extend(p for p in cast(list[object], item) if isinstance(p, str))
    return found


def _mapping_dict_paths(parsed: ast.Module) -> list[str]:
    found: list[str] = []
    for node in parsed.body:
        expr = _mapping_value(node)
        if expr is None:
            continue
        try:
            value = ast.literal_eval(expr)
        except (ValueError, SyntaxError):
            continue
        found.extend(_extract_dict_paths(value))
    return found


def _editables_call_paths(parsed: ast.Module) -> list[str]:
    found: list[str] = []
    for node in ast.walk(parsed):
        if not isinstance(node, ast.Call) or not isinstance(node.func, ast.Attribute):
            continue
        if node.func.attr not in ("map_module", "map_package") or len(node.args) < 2:
            continue
        arg = node.args[1]
        if isinstance(arg, ast.Constant) and isinstance(arg.value, str):
            found.append(arg.value)
    return found


def _check_finder_module(mod_file: Path, root_real: Path) -> None:
    try:
        source = mod_file.read_text(encoding="utf-8", errors="ignore")
        parsed = ast.parse(source)
    except (OSError, SyntaxError):
        return
    raw_paths = [*_mapping_dict_paths(parsed), *_editables_call_paths(parsed)]
    if not raw_paths and str(root_real) in source:
        raise UsageError(
            f"editable finder '{mod_file.name}' references the checkout and cannot be "
            "redirected to the throwaway tree",
            "reinstall the project with a standard editable install so the throwaway tree "
            "can isolate imports",
        )


def _pth_line_entries(
    line: str, site_dir: Path, root_real: Path, tree_real: Path, venv_reals: Sequence[Path]
) -> list[str]:
    stripped = line.strip()
    if not stripped or stripped.startswith("#"):
        return []
    if stripped.startswith(("import ", "import\t")):
        for mod_name in _import_modules(stripped):
            mod_file = site_dir / f"{mod_name}.py"
            if mod_file.is_file():
                _check_finder_module(mod_file, root_real)
        return []
    entry = _mapped_pth_entry(stripped, site_dir, root_real, tree_real, venv_reals)
    return [entry] if entry is not None else []


def _pth_entries(
    pth: Path, site_dir: Path, root_real: Path, tree_real: Path, venv_reals: Sequence[Path]
) -> list[str]:
    try:
        lines = pth.read_text(encoding="utf-8", errors="ignore").splitlines()
    except OSError:
        return []
    return [
        entry
        for line in lines
        for entry in _pth_line_entries(line, site_dir, root_real, tree_real, venv_reals)
    ]


def _editable_tree_paths(
    venvs: Sequence[Path], root_real: Path, tree_real: Path, venv_reals: Sequence[Path]
) -> list[str]:
    mapped = [
        entry
        for venv in venvs
        for site_dir in _site_packages(venv)
        for pth in sorted(site_dir.glob("*.pth"))
        for entry in _pth_entries(pth, site_dir, root_real, tree_real, venv_reals)
    ]
    return list(dict.fromkeys(mapped))


_SITECUSTOMIZE_TEMPLATE = """\
import importlib.machinery as _im
import importlib.util as _iu
import os as _os
import sys as _sys

_ROOT = {root!r}
_TREE = {tree!r}
_VENVS = {venvs!r}
_SHIM = {shim!r}


def _in_dir(path, base):
    return path == base or path.startswith(base + _os.sep)


def _rewrite(raw):
    if not raw:
        return raw
    real = _os.path.realpath(raw)
    if any(_in_dir(real, v) for v in _VENVS) or not _in_dir(real, _ROOT):
        return raw
    rel = _os.path.relpath(real, _ROOT)
    mapped = _TREE if rel == "." else _os.path.join(_TREE, rel)
    return mapped if _os.path.exists(mapped) else None


def _rewrite_mapping(mapping):
    if not isinstance(mapping, dict):
        return
    for key, val in list(mapping.items()):
        if isinstance(val, str):
            new_val = _rewrite(val)
            if new_val is None:
                mapping.pop(key, None)
            elif new_val != val:
                mapping[key] = new_val
        elif isinstance(val, list):
            rewritten = [
                m for item in val if isinstance(item, str) and (m := _rewrite(item)) is not None
            ]
            if rewritten:
                mapping[key] = rewritten
            else:
                mapping.pop(key, None)


_new_path = []
_seen = set()
for _entry in _sys.path:
    if _entry and _os.path.realpath(_entry) == _SHIM:
        continue
    _mapped = _rewrite(_entry)
    if _mapped is not None and _mapped not in _seen:
        _new_path.append(_mapped)
        _seen.add(_mapped)
_sys.path[:] = _new_path

for _finder in list(_sys.meta_path):
    _mod_name = _finder.__module__ if isinstance(_finder, type) else type(_finder).__module__
    _mod = _sys.modules.get(_mod_name)
    if _mod is not None:
        _rewrite_mapping(getattr(_mod, "MAPPING", None))
        _rewrite_mapping(getattr(_mod, "NAMESPACES", None))
    _rewrite_mapping(getattr(_finder, "_redirections", None))
    _rewrite_mapping(getattr(_finder, "redirections", None))

_spec = _im.PathFinder.find_spec("sitecustomize", _sys.path)
if _spec is not None and _spec.loader is not None and _spec.origin != __file__:
    _chained = _iu.module_from_spec(_spec)
    _sys.modules["sitecustomize"] = _chained
    _spec.loader.exec_module(_chained)
"""


def _write_sitecustomize(
    tree: Path, root_real: Path, tree_real: Path, venv_reals: Sequence[Path]
) -> Path:
    shim_dir = _py_shim_dir(tree)
    shim_dir.mkdir(parents=True, exist_ok=True)
    shim_real = str(shim_dir.resolve())
    code = _SITECUSTOMIZE_TEMPLATE.format(
        root=str(root_real),
        tree=str(tree_real),
        venvs=tuple(str(v) for v in venv_reals),
        shim=shim_real,
    )
    (shim_dir / "sitecustomize.py").write_text(code, encoding="utf-8")
    return shim_dir.resolve()


def tree_env(root: Path, tree: Path, dep_dirs: Sequence[str] = (".venv",)) -> dict[str, str]:
    """Extra environment variables for running commands inside a throwaway `tree`.

    Checks each configured `dep_dirs` entry linked into `tree` for a Python virtual environment
    (`pyvenv.cfg`). When found, sets `UV_NO_SYNC=1` and prepends a generated `sitecustomize.py`
    shim plus `tree`'s copies of any editable install paths onto `PYTHONPATH` so imports resolve
    from `tree` rather than the checkout.
    """
    venvs = _linked_venvs(tree, dep_dirs)
    if not venvs:
        return {}
    root_real = root.resolve()
    tree_real = tree.resolve()
    venv_reals = [v.resolve() for v in venvs]
    mapped = _editable_tree_paths(venvs, root_real, tree_real, venv_reals)
    shim = _write_sitecustomize(tree, root_real, tree_real, venv_reals)
    existing = os.environ.get("PYTHONPATH", "")
    parts = [str(shim), *mapped, *([existing] if existing else [])]
    return {"UV_NO_SYNC": "1", "PYTHONPATH": os.pathsep.join(dict.fromkeys(parts))}
