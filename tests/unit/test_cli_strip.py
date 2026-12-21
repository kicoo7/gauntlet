import sys
from pathlib import Path

import pytest

from tests.conftest import Repo, Result, RunCli
from tests.stories import plan_text, write_plan

SCENARIO = "  Scenario: S1 — adds discount\n    Given a cart\n    When total runs\n    Then 2\n"
OK = "\x1b[32mOK\x1b[0m"
ERROR = "\x1b[31mERROR\x1b[0m"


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


def _strips(result: Result) -> tuple[str, str]:
    lines = result.err.splitlines()
    assert lines[0].startswith("\x1b[34m╭") and lines[2].startswith("\x1b[34m╰")
    inner = lines[1].removeprefix("\x1b[34m│ ").removesuffix(" │\x1b[0m")
    return inner, lines[-2]


def test_outside_a_checkout_the_strip_names_no_branch_and_ends_with_error(
    run_cli: RunCli, monkeypatch: pytest.MonkeyPatch, tmp_path_factory: pytest.TempPathFactory
) -> None:
    tty = _tty(monkeypatch, run_cli)
    folder = tmp_path_factory.mktemp("no-checkout")

    result = tty("gate", "--only", "plan", cwd=folder)

    assert result.code == 2
    strip = "[GAUNTLET | CLI | no branch · Gate: plan]"
    assert _strips(result) == (strip, f"{strip} {ERROR}")


def test_a_branch_without_a_plan_gets_no_part_segment(
    js_repo: Repo, run_cli: RunCli, monkeypatch: pytest.MonkeyPatch
) -> None:
    tty = _tty(monkeypatch, run_cli)
    js_repo.story_branch("feat/x")

    result = _episode(tty, js_repo)

    assert result.code == 0
    strip = "[GAUNTLET | CLI | feat/x · Memory]"
    assert _strips(result) == (strip, f"{strip} {OK}")


def test_the_strip_names_the_part_given_else_the_first_part(
    js_repo: Repo, run_cli: RunCli, monkeypatch: pytest.MonkeyPatch
) -> None:
    tty = _tty(monkeypatch, run_cli)
    js_repo.story_branch("feat/x")
    write_plan(js_repo, _two_parts())

    second = _episode(tty, js_repo, "--part", "2")
    first = _episode(tty, js_repo)

    assert _strips(second)[0] == "[GAUNTLET | CLI | feat/x · Part 2/2 · Memory]"
    assert _strips(first)[0] == "[GAUNTLET | CLI | feat/x · Part 1/2 · Memory]"


def test_a_detached_head_names_no_branch(
    js_repo: Repo, run_cli: RunCli, monkeypatch: pytest.MonkeyPatch
) -> None:
    tty = _tty(monkeypatch, run_cli)
    js_repo.story_branch("feat/x")
    write_plan(js_repo, _two_parts())
    js_repo.git("switch", "--detach")

    result = tty("episode", "list", cwd=js_repo.root)

    assert result.code == 2
    strip = "[GAUNTLET | CLI | no branch · Memory]"
    assert _strips(result) == (strip, f"{strip} {ERROR}")


def test_resolving_the_strip_never_raises(
    js_repo: Repo, run_cli: RunCli, monkeypatch: pytest.MonkeyPatch
) -> None:
    tty = _tty(monkeypatch, run_cli)

    def gone() -> Path:
        raise FileNotFoundError("the working folder is gone")

    monkeypatch.setattr(Path, "cwd", gone)

    result = tty("lock", "tests", cwd=js_repo.root)

    assert result.code == 2
    strip = "[GAUNTLET | CLI | no branch · Lock]"
    assert _strips(result) == (strip, f"{strip} {ERROR}")
