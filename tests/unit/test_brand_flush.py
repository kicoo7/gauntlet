import io
import sys
from argparse import Namespace

import pytest

from gauntlet import cli
from gauntlet.core import brand, config
from gauntlet.gate import gate
from gauntlet.memory import commands as memory_commands
from tests.conftest import Repo
from tests.stories import plan_text, write_plan

BRANCH = "feat/x"
SCENARIO = "  Scenario: S1 — adds discount\n    Given a cart\n    When total runs\n    Then 2\n"


class Flushes(io.StringIO):
    """A stream that keeps what it held each time it was flushed; `tty` says whether it
    claims to be a terminal."""

    def __init__(self, tty: bool = False) -> None:
        super().__init__()
        self.tty = tty
        self.flushed: list[str] = []

    def isatty(self) -> bool:
        return self.tty

    def flush(self) -> None:
        self.flushed.append(self.getvalue())


def _through(stream: Flushes, line: str) -> str:
    """Everything the stream got up to the end of `line`."""
    text = stream.getvalue()
    return text[: text.index(line) + len(line)]


def _planned(repo: Repo, monkeypatch: pytest.MonkeyPatch) -> None:
    repo.story_branch(BRANCH)
    plan = plan_text(SCENARIO, ["src/cart.test.ts"], ["src/cart.ts"], branch=BRANCH)
    write_plan(repo, plan.replace("Part 1 of 1", "Part 1 of 2"))
    monkeypatch.chdir(repo.root)


def test_each_check_line_reaches_a_pipe_as_soon_as_the_check_ends(
    js_repo: Repo, monkeypatch: pytest.MonkeyPatch
) -> None:
    _planned(js_repo, monkeypatch)
    out = Flushes()
    monkeypatch.setattr(sys, "stdout", out)

    gate.run(js_repo.root, config.load(js_repo.root), gate.Options(only="clean-tree"))

    line = "PASS clean-tree: nothing uncommitted or untracked\n"
    assert _through(out, line) in out.flushed


def test_the_receipt_line_is_flushed_and_a_whole_plan_role_names_no_part(
    js_repo: Repo, monkeypatch: pytest.MonkeyPatch
) -> None:
    _planned(js_repo, monkeypatch)
    out = Flushes()
    monkeypatch.setattr(sys, "stdout", out)
    record = Namespace(
        part=None, role="planner", verdict="done", session="planner-1", summary="one line"
    )

    code, _ = memory_commands.run_receipt(record)

    assert code == 0
    assert out.flushed == ["[GAUNTLET | Planner | feat/x - Plan] receipt recorded: done\n"]


def test_the_phase_strip_reaches_the_terminal_before_the_command_runs(
    monkeypatch: pytest.MonkeyPatch, tmp_path_factory: pytest.TempPathFactory
) -> None:
    monkeypatch.chdir(tmp_path_factory.mktemp("no-checkout"))
    monkeypatch.setenv("TERM", "xterm")
    monkeypatch.delenv("NO_COLOR", raising=False)
    monkeypatch.delenv("GAUNTLET_STYLE", raising=False)
    err = Flushes(tty=True)
    monkeypatch.setattr(sys, "stderr", err)

    code = cli.main(["gate", "--only", "plan"])

    assert code == 2
    first = err.flushed[0]
    assert "GAUNTLET - GATE: PLAN" in first
    assert "-- no branch" in first
    assert brand.BOLD_CYAN in first
    assert "WORKING:" in first
    assert err.getvalue().startswith(first)
