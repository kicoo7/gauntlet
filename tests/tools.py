"""The command lines of the stand-in tools, and the settings file of a repository under test."""

import json
import shlex
import sys
from pathlib import Path

PYTHON = shlex.quote(sys.executable)
SAMPLES = Path(__file__).parent / "samples"


def tool(name: str) -> str:
    """The command line that runs the stand-in tool `tests/<name>`."""
    return f"{PYTHON} {shlex.quote(str(Path(__file__).parent / name))}"


RUNNER = tool("fake_runner.py")
COVERAGE = tool("fake_coverage.py")
TYPE_CHECKER = tool("fake_type_checker.py")
ENV = tool("fake_env.py")


def settings(**keys: object) -> dict[str, str]:
    """The `.gauntlet.json` that holds these keys, as a file to publish or to write."""
    return {".gauntlet.json": json.dumps(keys)}


def lines(path: Path) -> list[str]:
    return path.read_text(encoding="utf-8").splitlines() if path.exists() else []
