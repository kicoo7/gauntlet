import importlib.resources
import importlib.util
import io
import json
import re
import sys

import pytest

from gauntlet.core import brand
from tests.conftest import Repo, Result, RunCli
from tests.stories import plan_text, write_plan

BRANCH = "feat/x"
SCENARIO = "  Scenario: S1 — adds discount\n    Given a cart\n    When total runs\n    Then 2\n"
ESC = "\x1b["
ANSI_SGR = re.compile(r"\x1b\[[0-9;]*m")
PASS_IN_GREEN = "\x1b[32mPASS\x1b[0m"
GATE_STRIP = "[GAUNTLET | CLI | feat/x · Part 1/1 · Gate: plan]"
MEMORY_STRIP = "[GAUNTLET | CLI | feat/x · Part 1/1 · Memory]"
AGENTS = importlib.resources.files("gauntlet.agents")


def _one_part() -> str:
    return plan_text(SCENARIO, ["src/cart.test.ts"], ["src/cart.ts"], branch=BRANCH)


def _two_parts() -> str:
    return _one_part().replace("Part 1 of 1", "Part 1 of 2") + (
        "\n### Part 2 of 2 · Follow up · [S1]\n\n"
        "<details>\n<summary><strong>TASK-03</strong> · [S1] · Follow up</summary>\n\n"
        "- **Read:** `src/cart.ts`\n- **Change:** `src/cart.ts`\n"
        "- **Steps:**\n  1. Finish.\n\n</details>\n"
    )


def _story(repo: Repo, plan: str) -> None:
    repo.story_branch(BRANCH)
    write_plan(repo, plan)


def _tty(monkeypatch: pytest.MonkeyPatch, term: str = "xterm", no_color: str | None = None) -> None:
    monkeypatch.setattr(sys.stdout, "isatty", lambda: True)
    monkeypatch.setattr(sys.stderr, "isatty", lambda: True)
    monkeypatch.setenv("TERM", term)
    monkeypatch.delenv("GAUNTLET_STYLE", raising=False)
    if no_color is None:
        monkeypatch.delenv("NO_COLOR", raising=False)
    else:
        monkeypatch.setenv("NO_COLOR", no_color)


def _receipt(run_cli: RunCli, repo: Repo, role: str, verdict: str, *part: str) -> Result:
    return run_cli(
        "receipt",
        "record",
        "--role",
        role,
        *part,
        "--verdict",
        verdict,
        "--session",
        f"{role}-1",
        "--summary",
        "one line",
        cwd=repo.root,
    )


def _episode(run_cli: RunCli, repo: Repo) -> Result:
    return run_cli(
        "episode",
        "add",
        "--role",
        "coder",
        "--task",
        "TASK-02",
        "--tried",
        "retry the parse with a regex",
        "--outcome",
        "fail",
        cwd=repo.root,
    )


def _strip_sgr(text: str) -> str:
    return ANSI_SGR.sub("", text)


def _before_next(result: Result) -> str:
    lines = result.err.splitlines()
    assert len(lines) >= 2, result.err
    assert lines[-1].startswith("next: ")
    return lines[-2]


def test_s1_the_banner_names_role_branch_part_of_total_and_phase() -> None:
    assert importlib.util.find_spec("gauntlet.core.brand") is not None, (
        "gauntlet.core.brand is missing"
    )
    assert brand.banner("Coder", "feat/x", 2, 3, "Build") == (
        "[GAUNTLET | Coder | feat/x · Part 2/3 · Build]"
    )
    assert brand.banner("Coder", "feat/x", 1, 1, "Build") == (
        "[GAUNTLET | Coder | feat/x · Part 1/1 · Build]"
    )
    assert (
        brand.banner("Planner", "feat/x", 1, None, "Plan") == "[GAUNTLET | Planner | feat/x · Plan]"
    )
    assert brand.banner("CLI", None, 1, None, "Gate") == "[GAUNTLET | CLI | no branch · Gate]"

    assert not brand.role("planner").per_part
    assert not brand.role("plan-reviewer").per_part
    assert brand.role("coder").per_part
    assert brand.role("code-reviewer").per_part
    assert tuple(brand.role("qa-bot")) == ("Qa Bot", "Handoff", True)

    words = [
        brand.verdict_word(command, code)[0]
        for command, code in (("gate", 0), ("approve", 0), ("gate", 1), ("episode", 3), ("gate", 2))
    ]
    assert words == ["PASS", "OK", "FAIL", "ASK", "ERROR"]

    text = "[GAUNTLET | Coder | feat/x · Part 2/3 · Build]"
    ascii_out = io.TextIOWrapper(io.BytesIO(), encoding="ascii")
    utf8_out = io.TextIOWrapper(io.BytesIO(), encoding="utf-8")
    assert brand.fit(text, ascii_out) == "[GAUNTLET | Coder | feat/x - Part 2/3 - Build]"
    assert brand.fit(text, io.StringIO()) == "[GAUNTLET | Coder | feat/x - Part 2/3 - Build]"
    assert brand.fit(text, utf8_out) == text


def test_s2_receipt_record_prints_the_role_banner_as_its_handoff_line(
    js_repo: Repo, run_cli: RunCli, monkeypatch: pytest.MonkeyPatch
) -> None:
    _story(js_repo, _two_parts())

    coder = _receipt(run_cli, js_repo, "coder", "done", "--part", "2")
    assert coder.code == 0
    assert coder.out == "[GAUNTLET | Coder | feat/x · Part 2/2 · Build] receipt recorded: done\n"
    assert ESC not in coder.out
    assert coder.err == "next: run gauntlet-next gate on this part\n"

    reviewer = _receipt(run_cli, js_repo, "plan-reviewer", "changes")
    assert reviewer.code == 0
    assert reviewer.out == (
        "[GAUNTLET | Plan Reviewer | feat/x · Plan Review] receipt recorded: changes\n"
    )

    planner = _receipt(run_cli, js_repo, "planner", "done", "--part", "2")
    assert planner.code == 0
    assert planner.out == "[GAUNTLET | Planner | feat/x · Plan] receipt recorded: done\n"

    _tty(monkeypatch)
    on_tty = _receipt(run_cli, js_repo, "coder", "done", "--part", "2")
    assert on_tty.code == 0
    assert on_tty.out == "[GAUNTLET | Coder | feat/x · Part 2/2 · Build] receipt recorded: done\n"
    assert "[GAUNTLET" not in on_tty.err

    (js_repo.root / ".gauntlet" / "plan.md").unlink()
    no_plan = _receipt(run_cli, js_repo, "coder", "done")
    assert no_plan.code == 0
    assert no_plan.out == "[GAUNTLET | Coder | feat/x · Build] receipt recorded: done\n"


def test_s3_every_role_prompt_names_its_own_banner() -> None:
    texts = {
        role: AGENTS.joinpath(role, "prompt.md").read_text(encoding="utf-8")
        for role in ("planner", "plan_reviewer", "coder", "code_reviewer")
    }
    assert "[GAUNTLET | Planner | <branch> · Plan]" in texts["planner"]
    assert "[GAUNTLET | Plan Reviewer | <branch> · Plan Review]" in texts["plan_reviewer"]
    assert "Part <n>/<total>" not in texts["planner"]
    assert "Part <n>/<total>" not in texts["plan_reviewer"]
    assert "[GAUNTLET | Coder | <branch> · Part <n>/<total> · Build]" in texts["coder"]
    assert (
        "[GAUNTLET | Code Reviewer | <branch> · Part <n>/<total> · Code Review]"
        in texts["code_reviewer"]
    )
    assert all(len(text.splitlines()) <= 80 for text in texts.values())


def test_s4_piped_output_carries_no_strip_and_no_colour(
    js_repo: Repo, run_cli: RunCli, monkeypatch: pytest.MonkeyPatch
) -> None:
    _story(js_repo, _one_part())
    monkeypatch.setenv("TERM", "xterm")
    monkeypatch.delenv("NO_COLOR", raising=False)

    result = run_cli("gate", "--only", "plan", cwd=js_repo.root)

    assert result.code == 0
    assert len(result.out.splitlines()) == 1
    assert result.out.startswith("PASS plan: ")
    assert "[GAUNTLET" not in result.out + result.err
    assert ESC not in result.out + result.err
    assert result.err.splitlines() == result.next_lines
    assert len(result.next_lines) == 1


def test_s5_on_a_tty_the_cli_prints_a_phase_strip_and_a_coloured_result_strip(
    js_repo: Repo, run_cli: RunCli, monkeypatch: pytest.MonkeyPatch
) -> None:
    _story(js_repo, _one_part())
    plain = run_cli("gate", "--only", "plan", cwd=js_repo.root)
    _tty(monkeypatch)

    passed = run_cli("gate", "--only", "plan", cwd=js_repo.root)
    assert passed.code == 0
    assert "GAUNTLET · GATE: PLAN PASS ── feat/x · Part 1/1" in _strip_sgr(passed.err)
    assert "/[^_^]\\  ,^" in _strip_sgr(passed.err)
    assert passed.out == plain.out.replace("PASS", PASS_IN_GREEN, 1)

    write_plan(js_repo, "# Plan: broken\n\n- **Branch:** `feat/x` · **Base:** `origin/main`\n")
    failed = run_cli("gate", "--only", "plan", cwd=js_repo.root)
    assert failed.code == 1
    assert failed.err.startswith(f"{brand.DIM}╭─ ")
    assert "GAUNTLET · GATE: PLAN FAIL ── feat/x" in _strip_sgr(failed.err)
    assert "/[>_<]\\  ,^" in _strip_sgr(failed.err)

    write_plan(js_repo, _one_part())
    added = _episode(run_cli, js_repo)
    assert added.code == 0
    assert "GAUNTLET · MEMORY ── feat/x · Part 1/1" in _strip_sgr(added.err)
    assert "PASS" not in added.err

    again = _episode(run_cli, js_repo)
    while again.code == 0:
        again = _episode(run_cli, js_repo)
    assert again.code == 3
    assert "GAUNTLET · MEMORY ASK ── feat/x · Part 1/1" in _strip_sgr(again.err)


@pytest.mark.parametrize(("term", "no_color"), [("xterm", "1"), ("dumb", None)])
def test_s6_no_color_and_term_dumb_keep_the_strip_but_drop_every_ansi_escape(
    js_repo: Repo,
    run_cli: RunCli,
    monkeypatch: pytest.MonkeyPatch,
    term: str,
    no_color: str | None,
) -> None:
    _story(js_repo, _one_part())
    _tty(monkeypatch, term, no_color)

    result = run_cli("gate", "--only", "plan", cwd=js_repo.root)

    assert result.code == 0
    assert result.err.startswith(GATE_STRIP + "\n")
    assert _before_next(result) == f"{GATE_STRIP} PASS"
    assert ESC not in result.out + result.err


def test_s6_an_empty_no_color_keeps_the_colour_on(
    js_repo: Repo, run_cli: RunCli, monkeypatch: pytest.MonkeyPatch
) -> None:
    _story(js_repo, _one_part())
    _tty(monkeypatch, "xterm", "")

    result = run_cli("gate", "--only", "plan", cwd=js_repo.root)

    assert result.code == 0
    assert "GAUNTLET · GATE: PLAN PASS ── feat/x · Part 1/1" in _strip_sgr(result.err)
    assert brand.BOLD_WHITE in result.err
    assert result.out.startswith(PASS_IN_GREEN)


def test_s7_json_and_hook_switch_the_strip_off_on_a_tty(
    js_repo: Repo, run_cli: RunCli, monkeypatch: pytest.MonkeyPatch
) -> None:
    _story(js_repo, _one_part())
    _tty(monkeypatch)

    shown = run_cli("gate", "--only", "plan", cwd=js_repo.root)
    assert "GAUNTLET · GATE: PLAN PASS" in _strip_sgr(shown.err)

    as_json = run_cli("gate", "--only", "plan", "--json", cwd=js_repo.root)
    assert as_json.code == 0
    assert "[GAUNTLET" not in as_json.err
    assert as_json.err.splitlines() == as_json.next_lines
    assert isinstance(json.loads(as_json.out), dict)
    assert ESC not in as_json.out + as_json.err

    hook = run_cli("gate", "--hook", cwd=js_repo.root)
    assert hook.code == 0
    assert "[GAUNTLET" not in hook.out + hook.err
    assert ESC not in hook.out + hook.err


def test_header_box_and_mascot_defaults_and_exact_bar_widths() -> None:
    box = brand.header_box("hello")
    assert box.splitlines() == [
        f"{brand.BLUE}╭───────╮{brand.RESET}",
        f"{brand.BLUE}│ hello │{brand.RESET}",
        f"{brand.BLUE}╰───────╯{brand.RESET}",
    ]

    art = brand.mascot("Gate PASS", "PASS", brand.GREEN)
    assert art.splitlines() == [
        f"{brand.GREEN}  ╭───────────╮{brand.RESET}",
        f"{brand.GREEN}  │ Gate PASS │{brand.RESET}",
        f"{brand.GREEN}  ╰─┬─────────╯{brand.RESET}",
        f"    ╲ {brand.GREEN}(^.^)/#{brand.RESET}",
    ]
