import fcntl
import os
import tempfile
from collections.abc import Generator
from contextlib import contextmanager, suppress
from pathlib import Path


def write(path: Path, text: str) -> None:
    """Give the file this text in one step: the text goes to a file of its own beside it first
    and then takes its place, so that a reader never finds half of it."""
    path.parent.mkdir(parents=True, exist_ok=True)
    handle, scratch = tempfile.mkstemp(dir=path.parent, prefix=f"{path.name}.", suffix=".tmp")
    try:
        with os.fdopen(handle, "w", encoding="utf-8") as out:
            out.write(text)
        os.replace(scratch, path)
    finally:
        with suppress(OSError):
            os.unlink(scratch)


@contextmanager
def exclusive(lock: Path) -> Generator[None]:
    """Hold the lock file `lock` (made when missing) until the block ends. Two processes that
    each read a file, change it and write it back inside such a block take turns, so neither
    loses the other's change."""
    lock.parent.mkdir(parents=True, exist_ok=True)
    with lock.open("a", encoding="utf-8") as handle:
        fcntl.flock(handle, fcntl.LOCK_EX)
        yield
