import json
import signal
from pathlib import Path

import pytest
from tests.conftest import Repo


def test_sigterm_during_base_run_cleans_up_tree_worktree_and_child_processes(
    python_repo: Repo, tmp_path: Path
) -> None:
    import os
    import subprocess
    import sys
    import time

    repo = python_repo
    repo.story_branch()
    repo.write(
        ".gauntlet/plan.md",
        "```gherkin\nScenario: S1 computes total\n  Given items\n  Then total is 1\n```\n",
    )
    ready = tmp_path / "grandchild.pid"
    runner = tmp_path / "runner.py"
    xml = '<testsuite><testcase classname="tests.test_cart" name="test_s1"/></testsuite>'
    runner.write_text(
        "import os, pathlib, subprocess, sys, time\n"
        f"root = pathlib.Path({str(repo.root)!r}).resolve()\n"
        f"ready = pathlib.Path({str(ready)!r})\n"
        "out = pathlib.Path(sys.argv[1])\n"
        "if pathlib.Path.cwd().resolve() == root:\n"
        f"    out.write_text({xml!r}, encoding='utf-8')\n"
        "    sys.exit(0)\n"
        "child = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(30)'])\n"
        "tmp = ready.with_suffix('.tmp')\n"
        "tmp.write_text(str(child.pid), encoding='utf-8')\n"
        "os.replace(tmp, ready)\n"
        "time.sleep(30)\n",
        encoding="utf-8",
    )
    repo.write(
        ".gauntlet.json",
        json.dumps({"commands": {"scenarioTest": f"{sys.executable} {runner} {{out}}"}}),
    )
    repo.write("tests/test_cart.py", "def test_s1():\n    assert True\n")
    repo.commit("Add scenario test")

    cache = tmp_path / "xdg-cache"
    env = {**os.environ, "XDG_CACHE_HOME": str(cache)}
    proc = subprocess.Popen(
        [
            sys.executable,
            "-c",
            "import sys; from gauntlet.cli import main; sys.exit(main(sys.argv[1:]))",
            "gate",
            "--only",
            "scenarios",
        ],
        cwd=repo.root,
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )
    deadline = time.monotonic() + 10
    while not ready.is_file() and time.monotonic() < deadline:
        assert proc.poll() is None, f"gate exited early: {proc.communicate()}"
        time.sleep(0.05)
    assert ready.is_file(), "base-commit runner never started"
    grandchild_pid = int(ready.read_text(encoding="utf-8").strip())

    proc.send_signal(signal.SIGTERM)
    proc.wait(timeout=10)

    assert proc.returncode == 128 + int(signal.SIGTERM)
    trees_root = cache / "gauntlet" / "trees"
    assert not trees_root.exists() or list(trees_root.iterdir()) == []
    assert "gate-" not in repo.git("worktree", "list", "--porcelain")
    reap_by = time.monotonic() + 3
    while time.monotonic() < reap_by:
        try:
            os.kill(grandchild_pid, 0)
        except ProcessLookupError:
            break
        time.sleep(0.05)
    else:
        with pytest.raises(ProcessLookupError):
            os.kill(grandchild_pid, 0)


@pytest.mark.parametrize(
    "sig", [signal.SIGTERM, signal.SIGINT, signal.SIGHUP], ids=["SIGTERM", "SIGINT", "SIGHUP"]
)
def test_double_signal_sighup_and_sigint_clean_up_and_print_next(
    python_repo: Repo, tmp_path: Path, sig: signal.Signals
) -> None:
    import os
    import subprocess
    import sys
    import time

    repo = python_repo
    repo.story_branch()
    repo.write(
        ".gauntlet/plan.md",
        "```gherkin\nScenario: S1 computes total\n  Given items\n  Then total is 1\n```\n",
    )
    ready = tmp_path / "child.pid"
    runner = tmp_path / "runner.py"
    xml = '<testsuite><testcase classname="tests.test_cart" name="test_s1"/></testsuite>'
    child_code = (
        "import os, pathlib, time; "
        f"p = pathlib.Path({str(ready)!r}); "
        "tmp = p.with_suffix('.tmp'); "
        "tmp.write_text(str(os.getpid()), encoding='utf-8'); "
        "os.replace(tmp, p); time.sleep(30)"
    )
    # Parent spawns a grandchild that holds stdout open while waiting for signals.
    runner.write_text(
        "import pathlib, subprocess, sys, time\n"
        f"root = pathlib.Path({str(repo.root)!r}).resolve()\n"
        "out = pathlib.Path(sys.argv[1])\n"
        "if pathlib.Path.cwd().resolve() == root:\n"
        f"    out.write_text({xml!r}, encoding='utf-8')\n"
        "    sys.exit(0)\n"
        f"subprocess.Popen([sys.executable, '-c', {child_code!r}])\n"
        "time.sleep(30)\n",
        encoding="utf-8",
    )
    repo.write(
        ".gauntlet.json",
        json.dumps({"commands": {"scenarioTest": f"{sys.executable} {runner} {{out}}"}}),
    )
    repo.write("tests/test_cart.py", "def test_s1():\n    assert True\n")
    repo.commit("Add scenario test")

    cache = tmp_path / f"xdg-cache-{sig.name}"
    env = {**os.environ, "XDG_CACHE_HOME": str(cache)}
    proc = subprocess.Popen(
        [
            sys.executable,
            "-c",
            "import sys; from gauntlet.cli import main; sys.exit(main(sys.argv[1:]))",
            "gate",
            "--only",
            "scenarios",
        ],
        cwd=repo.root,
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    from contextlib import suppress

    deadline = time.monotonic() + 30
    while not ready.is_file() and time.monotonic() < deadline:
        assert proc.poll() is None, f"gate exited early: {proc.communicate()}"
        time.sleep(0.05)
    assert ready.is_file()
    grandchild_pid = int(ready.read_text(encoding="utf-8").strip())

    # Send two signals in quick succession: cleanup must not be interrupted.
    proc.send_signal(sig)
    with suppress(ProcessLookupError):
        proc.send_signal(sig)
    _, stderr = proc.communicate(timeout=30)

    assert proc.returncode == 128 + int(sig)
    assert "next: " in stderr
    assert "Traceback" not in stderr
    trees_root = cache / "gauntlet" / "trees"
    assert not trees_root.exists() or list(trees_root.iterdir()) == []
    reap_by = time.monotonic() + 10
    while time.monotonic() < reap_by:
        try:
            os.kill(grandchild_pid, 0)
        except ProcessLookupError:
            break
        time.sleep(0.05)
    else:
        with pytest.raises(ProcessLookupError):
            os.kill(grandchild_pid, 0)


def test_sigterm_ignoring_child_killed_cleanly_under_two_sigterms(
    python_repo: Repo, tmp_path: Path
) -> None:
    import os
    import subprocess
    import sys
    import time

    repo = python_repo
    repo.story_branch()
    repo.write(
        ".gauntlet/plan.md",
        "```gherkin\nScenario: S1 computes total\n  Given items\n  Then total is 1\n```\n",
    )
    ready = tmp_path / "stubborn.pid"
    runner = tmp_path / "runner.py"
    xml = '<testsuite><testcase classname="tests.test_cart" name="test_s1"/></testsuite>'
    child_code = (
        "import os, pathlib, signal, time; "
        "signal.signal(signal.SIGTERM, signal.SIG_IGN); "
        f"p = pathlib.Path({str(ready)!r}); "
        "tmp = p.with_suffix('.tmp'); "
        "tmp.write_text(str(os.getpid()), encoding='utf-8'); "
        "os.replace(tmp, p); time.sleep(30)"
    )
    runner.write_text(
        "import pathlib, signal, subprocess, sys, time\n"
        f"root = pathlib.Path({str(repo.root)!r}).resolve()\n"
        "out = pathlib.Path(sys.argv[1])\n"
        "if pathlib.Path.cwd().resolve() == root:\n"
        f"    out.write_text({xml!r}, encoding='utf-8')\n"
        "    sys.exit(0)\n"
        "signal.signal(signal.SIGTERM, signal.SIG_IGN)\n"
        f"subprocess.Popen([sys.executable, '-c', {child_code!r}])\n"
        "time.sleep(30)\n",
        encoding="utf-8",
    )
    repo.write(
        ".gauntlet.json",
        json.dumps({"commands": {"scenarioTest": f"{sys.executable} {runner} {{out}}"}}),
    )
    repo.write("tests/test_cart.py", "def test_s1():\n    assert True\n")
    repo.commit("Add scenario test")

    cache = tmp_path / "xdg-cache-stubborn"
    env = {**os.environ, "XDG_CACHE_HOME": str(cache)}
    proc = subprocess.Popen(
        [
            sys.executable,
            "-c",
            "import sys; from gauntlet.cli import main; sys.exit(main(sys.argv[1:]))",
            "gate",
            "--only",
            "scenarios",
        ],
        cwd=repo.root,
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    from contextlib import suppress

    deadline = time.monotonic() + 30
    while not ready.is_file() and time.monotonic() < deadline:
        assert proc.poll() is None, f"gate exited early: {proc.communicate()}"
        time.sleep(0.05)
    assert ready.is_file()
    stubborn_pid = int(ready.read_text(encoding="utf-8").strip())

    proc.send_signal(signal.SIGTERM)
    with suppress(ProcessLookupError):
        proc.send_signal(signal.SIGTERM)
    _, stderr = proc.communicate(timeout=30)

    assert proc.returncode == 128 + int(signal.SIGTERM)
    assert "next: " in stderr
    assert "Traceback" not in stderr
    trees_root = cache / "gauntlet" / "trees"
    assert not trees_root.exists() or list(trees_root.iterdir()) == []
    reap_by = time.monotonic() + 10
    while time.monotonic() < reap_by:
        try:
            os.kill(stubborn_pid, 0)
        except ProcessLookupError:
            break
        time.sleep(0.05)
    else:
        with pytest.raises(ProcessLookupError):
            os.kill(stubborn_pid, 0)
