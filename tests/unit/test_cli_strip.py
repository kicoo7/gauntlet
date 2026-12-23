import re
import sys
from pathlib import Path

import pytest

from tests.conftest import Repo, Result, RunCli
from tests.stories import plan_text, write_plan

SCENARIO = "  Scenario: S1 — adds discount\n    Given a cart\n    When total runs\n    Then 2\n"
_ANSI_SGR = re.compile(r"\x1b\[[0-9;]*m")
_CURSOR_UP = re.compile(r"\x1b\[\d+A\x1b\[J")


def _tty(monkeypatch: pytest.MonkeyPatch, run_cli: RunCli) -> RunCli:
    monkeypatch.setattr(sys.stdout, "isatty", lambda: True)
    monkeypatch.setattr(sys.stderr, "isatty", lambda: True)
    monkeypatch.setenv("TERM", "xterm")
    monkeypatch.delenv("NO_COLOR", raising=False)
    monkeypatch.delenv("GAUNTLET_STYLE", raising=False)
    return run_cli


def _two_parts() -> str:
    one = plan_text(SCENARIO, ["src/cart.test.ts"], ["src/cart.ts"], branch="feat/x")
    return one.replace("Part 1 of 1", "Part 1 of 2") + (
        "\n### Part 2 of 2 · Follow up · [S1]\n\n"
        "<details>\n<summary><strong>TASK-03</strong> · [S1] · Follow up</summary>\n\n"
        "- **Read:** `src/cart.ts`\n- **Change:** `src/cart.ts`\n"
        "- **Steps:**\n  1. Finish.\n\n</details>\n"
    )


def _episode(run: RunCli, repo: Repo, *part: str) -> Result:
    return run(
        "episode",
        "add",
        "--role",
        "coder",
        *part,
        "--tried",
        "x",
        "--outcome",
        "pass",
        cwd=repo.root,
    )


def _headers(result: Result) -> list[str]:
    plain = _CURSOR_UP.sub("", _ANSI_SGR.sub("", result.err))
    headers = [line for line in plain.splitlines() if line.startswith("╭─ ")]
    assert headers, result.err
    assert "👉 NEXT:" in plain
    return headers


def test_outside_a_checkout_the_strip_names_no_branch_and_ends_with_error(
    run_cli: RunCli, monkeypatch: pytest.MonkeyPatch, tmp_path_factory: pytest.TempPathFactory
) -> None:
    tty = _tty(monkeypatch, run_cli)
    folder = tmp_path_factory.mktemp("no-checkout")

    result = tty("gate", "--only", "plan", cwd=folder)

    assert result.code == 2
    headers = _headers(result)
    assert headers[0] == "╭─ 🛡️  GAUNTLET · GATE: PLAN ── no branch"
    assert headers[-1] == "╭─ 🚨  GAUNTLET · GATE: PLAN ERROR ── no branch"


def test_a_branch_without_a_plan_gets_no_part_segment(
    js_repo: Repo, run_cli: RunCli, monkeypatch: pytest.MonkeyPatch
) -> None:
    tty = _tty(monkeypatch, run_cli)
    js_repo.story_branch("feat/x")

    result = _episode(tty, js_repo)

    assert result.code == 0
    assert _headers(result) == ["╭─ 📝  GAUNTLET · MEMORY ── feat/x"]


def test_the_strip_names_the_part_given_else_the_first_part(
    js_repo: Repo, run_cli: RunCli, monkeypatch: pytest.MonkeyPatch
) -> None:
    tty = _tty(monkeypatch, run_cli)
    js_repo.story_branch("feat/x")
    write_plan(js_repo, _two_parts())

    second = _episode(tty, js_repo, "--part", "2")
    first = _episode(tty, js_repo)

    assert _headers(second)[-1] == "╭─ 📝  GAUNTLET · MEMORY ── feat/x · Part 2/2"
    assert _headers(first)[-1] == "╭─ 📝  GAUNTLET · MEMORY ── feat/x · Part 1/2"


def test_a_detached_head_names_no_branch(
    js_repo: Repo, run_cli: RunCli, monkeypatch: pytest.MonkeyPatch
) -> None:
    tty = _tty(monkeypatch, run_cli)
    js_repo.story_branch("feat/x")
    write_plan(js_repo, _two_parts())
    js_repo.git("switch", "--detach")

    result = tty("episode", "list", cwd=js_repo.root)

    assert result.code == 2
    assert _headers(result) == ["╭─ 🚨  GAUNTLET · MEMORY ERROR ── no branch"]


def test_resolving_the_strip_never_raises(
    js_repo: Repo, run_cli: RunCli, monkeypatch: pytest.MonkeyPatch
) -> None:
    tty = _tty(monkeypatch, run_cli)

    def gone() -> Path:
        raise FileNotFoundError("the working folder is gone")

    monkeypatch.setattr(Path, "cwd", gone)

    result = tty("lock", "tests", cwd=js_repo.root)

    assert result.code == 2
    assert _headers(result) == ["╭─ 🚨  GAUNTLET · LOCK ERROR ── no branch"]
