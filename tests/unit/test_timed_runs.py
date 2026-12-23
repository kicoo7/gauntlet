import os
import shlex
import threading
import time
from collections.abc import Iterator
from contextlib import suppress
from pathlib import Path

import pytest

from gauntlet.core.errors import UsageError
from gauntlet.gate import gate_checks
from gauntlet.gate.gate_checks import Groups, Timed
from tests.tools import PYTHON

DETACH = (
    "import subprocess, sys; "
    "child = subprocess.Popen(['sleep', '30'], start_new_session=True); "
    "open(sys.argv[1], 'w').write(str(child.pid))"
)


def ended(pid: int) -> bool:
    ends = time.monotonic() + 5
    while time.monotonic() < ends:
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return True
        time.sleep(0.05)
    return False


@pytest.fixture
def detached(tmp_path: Path) -> Iterator[Path]:
    """The file a detached child writes its process id to; the child is stopped afterwards."""
    pid_file = tmp_path / "detached.pid"
    yield pid_file
    if pid_file.exists():
        with suppress(ProcessLookupError):
            os.kill(int(pid_file.read_text(encoding="utf-8")), 9)


def test_a_timed_run_stops_everything_it_started(tmp_path: Path) -> None:
    pid_file = tmp_path / "pid"
    line = f"sleep 30 & echo $! > {shlex.quote(str(pid_file))}; wait"

    timed = gate_checks.run_shell_timed(line, tmp_path, (), 0.5, {})

    assert timed.code is None
    assert 0.4 < timed.seconds < 10
    assert ended(int(pid_file.read_text(encoding="utf-8")))


def test_what_a_run_leaves_behind_in_its_group_is_stopped_when_it_ends(tmp_path: Path) -> None:
    pid_file = tmp_path / "pid"
    line = f"sleep 30 & echo $! > {shlex.quote(str(pid_file))}; echo done"

    timed = gate_checks.run_shell_timed(line, tmp_path, (), 10, {})

    assert (timed.code, timed.output) == (0, "done\n")
    assert ended(int(pid_file.read_text(encoding="utf-8")))


def test_a_process_that_leaves_the_group_with_the_output_open_cannot_hold_the_run(
    tmp_path: Path, detached: Path
) -> None:
    line = f"{PYTHON} -c {shlex.quote(DETACH)} {shlex.quote(str(detached))}; echo done"

    started = time.monotonic()
    timed = gate_checks.run_shell_timed(line, tmp_path, (), 20, {})

    assert time.monotonic() - started < 10
    assert (timed.code, timed.output) == (0, "done\n")


def test_a_process_that_leaves_the_group_cannot_hold_a_run_past_its_time_limit(
    tmp_path: Path, detached: Path
) -> None:
    line = f"{PYTHON} -c {shlex.quote(DETACH)} {shlex.quote(str(detached))}; sleep 30"

    started = time.monotonic()
    timed = gate_checks.run_shell_timed(line, tmp_path, (), 0.5, {})

    assert time.monotonic() - started < 10
    assert timed.code is None


def test_a_timed_run_gets_the_scrubbed_environment_and_the_extra_variables(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("SHOP_TOKEN", "t0k3n")
    monkeypatch.setenv("SHOP_COLOUR", "blue")
    line = 'echo "${SHOP_TOKEN:-none} $SHOP_COLOUR $EXTRA"; exit 4'

    timed = gate_checks.run_shell_timed(line, tmp_path, (), 10, {"EXTRA": "more"})

    assert (timed.code, timed.output) == (4, "none blue more\n")


def test_a_timed_run_that_cannot_start_is_a_usage_error(tmp_path: Path) -> None:
    with pytest.raises(UsageError, match="the shell could not start"):
        gate_checks.run_shell_timed("true", tmp_path / "missing", (), 10, {})


def test_stopping_ends_every_run_and_kills_one_that_ignores_the_request(tmp_path: Path) -> None:
    groups = Groups()
    lines = [
        f"echo $$ > {tmp_path}/first.pid; sleep 30",
        f"trap '' TERM; echo $$ > {tmp_path}/second.pid; sleep 30",
    ]
    done: list[Timed] = []

    def run(line: str) -> None:
        done.append(gate_checks.run_shell_timed(line, tmp_path, (), 60, {}, groups))

    threads = [threading.Thread(target=run, args=(line,)) for line in lines]
    for thread in threads:
        thread.start()
    ends = time.monotonic() + 10
    while len(list(tmp_path.glob("*.pid"))) < 2 and time.monotonic() < ends:
        time.sleep(0.02)
    time.sleep(0.2)

    started = time.monotonic()
    groups.stop(0.5)
    for thread in threads:
        thread.join(10)

    assert time.monotonic() - started < 5
    assert sorted(timed.code for timed in done if timed.code is not None) == [-15, -9]
    groups_left = [int(path.read_text(encoding="utf-8")) for path in tmp_path.glob("*.pid")]
    assert all(ended(group) for group in groups_left)


def test_no_run_starts_once_the_runs_are_stopped(tmp_path: Path) -> None:
    groups = Groups()
    groups.stop(0.1)

    with pytest.raises(UsageError, match="the timed runs were stopped"):
        gate_checks.run_shell_timed("touch made", tmp_path, (), 10, {}, groups)

    assert not (tmp_path / "made").exists()


def test_stopping_runs_that_end_on_the_request_does_not_wait_out_the_grace(tmp_path: Path) -> None:
    groups = Groups()
    done: list[Timed] = []
    line = f"echo $$ > {tmp_path}/run.pid; sleep 30"
    thread = threading.Thread(
        target=lambda: done.append(gate_checks.run_shell_timed(line, tmp_path, (), 60, {}, groups))
    )
    thread.start()
    ends = time.monotonic() + 10
    while not (tmp_path / "run.pid").exists() and time.monotonic() < ends:
        time.sleep(0.02)
    time.sleep(0.2)

    started = time.monotonic()
    groups.stop(20)
    thread.join(10)

    assert time.monotonic() - started < 5
    assert [timed.code for timed in done] == [-15]
