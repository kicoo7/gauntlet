import io
import json
import re
import shlex
import sys
from collections.abc import Mapping
from pathlib import Path

import pytest

from gauntlet import cli
from gauntlet.core import brand, config, live_card
from gauntlet.core.config import Memory
from gauntlet.gate import gate, sabotage
from gauntlet.gate.protocol.plan import parse
from gauntlet.memory import episodes
from gauntlet.memory.episodes import Handoff
from gauntlet.setup import setup_scan
from tests.conftest import Repo, Result, RunCli
from tests.hook_calls import own_home
from tests.stories import approve, plan_text, write_plan

ROOT = Path(__file__).parents[2]
BRANCH = "feat/x"
ESC = "\x1b["
ANSI_SGR = re.compile(r"\x1b\[[0-9;]*m")
CURSOR_UP = re.compile(r"\x1b\[\d+A\x1b\[J")
SCENARIO = "  Scenario: S1 — adds discount\n    Given a cart\n    When total runs\n    Then 2\n"


class _Stream(io.TextIOWrapper):
    """Fake stream with explicit TTY flag and encoding."""

    def __init__(self, *, tty: bool = True, enc: str = "utf-8") -> None:
        self._buf = io.BytesIO()
        super().__init__(self._buf, encoding=enc)
        self._tty = tty

    def isatty(self) -> bool:
        return self._tty

    def text(self) -> str:
        self.flush()
        return self._buf.getvalue().decode(self.encoding)


def _strip_sgr(text: str) -> str:
    return ANSI_SGR.sub("", text)


def _tty(
    monkeypatch: pytest.MonkeyPatch,
    *,
    term: str = "xterm-256color",
    colorterm: str | None = "truecolor",
    no_color: str | None = None,
    style: str | None = None,
) -> None:
    monkeypatch.setattr(sys.stdout, "isatty", lambda: True)
    monkeypatch.setattr(sys.stderr, "isatty", lambda: True)
    monkeypatch.setenv("TERM", term)
    if colorterm is None:
        monkeypatch.delenv("COLORTERM", raising=False)
    else:
        monkeypatch.setenv("COLORTERM", colorterm)
    if no_color is None:
        monkeypatch.delenv("NO_COLOR", raising=False)
    else:
        monkeypatch.setenv("NO_COLOR", no_color)
    if style is None:
        monkeypatch.delenv("GAUNTLET_STYLE", raising=False)
    else:
        monkeypatch.setenv("GAUNTLET_STYLE", style)


def _piped(monkeypatch: pytest.MonkeyPatch, *, style: str | None = "hybrid") -> None:
    monkeypatch.setattr(sys.stdout, "isatty", lambda: False)
    monkeypatch.setattr(sys.stderr, "isatty", lambda: False)
    monkeypatch.setenv("TERM", "xterm-256color")
    monkeypatch.delenv("NO_COLOR", raising=False)
    if style is None:
        monkeypatch.delenv("GAUNTLET_STYLE", raising=False)
    else:
        monkeypatch.setenv("GAUNTLET_STYLE", style)


def _one_part() -> str:
    return plan_text(SCENARIO, ["src/cart.test.ts"], ["src/cart.ts"], branch=BRANCH)


def _story(
    repo: Repo,
    *,
    branch: str = BRANCH,
    config_data: Mapping[str, object] | None = None,
) -> None:
    if config_data is not None:
        repo.write(".gauntlet.json", json.dumps(config_data))
        repo.commit("Configure the gate")
        repo.git("push", "origin", "main")
    repo.story_branch(branch)
    repo.write(repo.source, "export const total = 1;\n")
    head = repo.commit("Change the cart")
    plan_body = _one_part().replace(f"`{BRANCH}`", f"`{branch}`")
    write_plan(repo, plan_body)
    plan_hash = parse(plan_body).content_hash
    episodes.add_handoff(
        repo.root,
        Handoff(1.0, branch, 1, "planner", "done", "p1", "plan", head, plan_hash, None),
        Memory(),
    )
    episodes.add_handoff(
        repo.root,
        Handoff(2.0, branch, 1, "plan-reviewer", "approved", "r1", "ok", head, plan_hash, None),
        Memory(),
    )
    approve(repo, branch, planHash=plan_hash)


def _setup_repo(repo: Repo) -> None:
    head = repo.head()
    repo.write(".gauntlet/setup.md", f"<!-- scanned: {head} -->\n\n# Setup\n")
    repo.commit("Record setup")


def _assert_no_decor(result: Result) -> None:
    combined = result.out + result.err
    assert ESC not in combined
    assert "╭" not in combined
    assert "╰" not in combined
    assert "/\\_/\\" not in combined
    assert "~/|=====|_/ )" not in combined
    for emoji in ("🛠️", "🛡️", "🚨", "✋", "👉", "⚔️"):
        assert emoji not in combined


def _assert_no_spinner_or_cursor(text: str) -> None:
    assert not CURSOR_UP.search(text)
    for frame in brand.SPINNER_FRAMES:
        assert frame not in text


def test_s6_interactive_tty_commands_render_cat_knight_card_and_honour_style_modes(
    js_repo: Repo,
    run_cli: RunCli,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path_factory: pytest.TempPathFactory,
) -> None:
    own_home(monkeypatch, tmp_path_factory)
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path_factory.mktemp("xdg")))
    _story(js_repo)

    _tty(monkeypatch, style="hybrid")
    gate_res = run_cli("gate", cwd=js_repo.root)
    assert gate_res.code == 0
    assert brand.VERMILION_TRUECOLOR in gate_res.err
    assert CURSOR_UP.search(gate_res.err)
    gate_plain = _strip_sgr(gate_res.err)
    assert "╭─ 🛡️  GAUNTLET · GATE PASS ── feat/x · Part 1/1" in gate_plain
    assert "├─ 👉 NEXT:" in gate_plain
    assert "/[^_^]\\  ,^" in gate_plain
    assert "| |   | |" in gate_plain
    assert "⚔️" not in gate_plain
    assert gate_res.next_lines == []

    retro_res = run_cli("retro", cwd=js_repo.root)
    assert retro_res.code == 0
    assert not CURSOR_UP.search(retro_res.err)
    retro_plain = _strip_sgr(retro_res.err)
    assert "╭─ 📜  GAUNTLET · RETRO PASS ── feat/x · Part 1/1" in retro_plain
    assert "├─ 👉 NEXT:" in retro_plain
    assert "/[^_^]\\  ,^" in retro_plain
    assert retro_res.next_lines == []

    only_plan = run_cli("gate", "--only", "plan", cwd=js_repo.root)
    assert only_plan.code == 0
    assert "GAUNTLET · GATE: PLAN PASS" in _strip_sgr(only_plan.err)
    assert "├─ 👉 NEXT:" in _strip_sgr(only_plan.err)
    assert only_plan.next_lines == []

    approved = run_cli("approve", "plan", cwd=js_repo.root)
    assert approved.code == 0
    approve_plain = _strip_sgr(approved.err)
    assert "╭─ ✋  GAUNTLET · APPROVE ── feat/x · Part 1/1" in approve_plain
    assert "APPROVE OK" not in approve_plain
    assert "├─ 👉 NEXT:" in approve_plain
    assert approved.next_lines == []

    locked = run_cli("lock", "tests", cwd=js_repo.root)
    assert locked.code == 1
    lock_plain = _strip_sgr(locked.err)
    assert "╭─ 🚨  GAUNTLET · LOCK FAIL ── feat/x · Part 1/1" in lock_plain
    assert "/[>_<]\\  ,^" in lock_plain
    assert locked.next_lines == []

    ep_args = (
        "episode",
        "add",
        "--role",
        "coder",
        "--task",
        "TASK-01",
        "--tried",
        "retry regex",
        "--outcome",
        "fail",
    )
    ep_ok = run_cli(*ep_args, cwd=js_repo.root)
    assert ep_ok.code == 0
    ep_ok_plain = _strip_sgr(ep_ok.err)
    assert "╭─ 📝  GAUNTLET · MEMORY ── feat/x · Part 1/1" in ep_ok_plain
    assert "MEMORY OK" not in ep_ok_plain
    assert ep_ok.next_lines == []

    ep_ask = run_cli(*ep_args, cwd=js_repo.root)
    while ep_ask.code == 0:
        ep_ask = run_cli(*ep_args, cwd=js_repo.root)
    assert ep_ask.code == 3
    assert brand.BOLD_YELLOW in ep_ask.err
    ep_ask_plain = _strip_sgr(ep_ask.err)
    assert "╭─ ✋  GAUNTLET · MEMORY ASK ── feat/x · Part 1/1" in ep_ask_plain
    assert "╠═ 👉 YOUR ACTION:" in ep_ask_plain
    assert "/[o_o]\\  ,^" in ep_ask_plain
    assert ep_ask.next_lines == []

    _tty(monkeypatch, style="box")
    box_gate = run_cli("gate", "--only", "plan", cwd=js_repo.root)
    assert box_gate.code == 0
    assert CURSOR_UP.search(box_gate.err)
    box_plain = _strip_sgr(box_gate.err)
    assert "GAUNTLET · GATE: PLAN PASS" in box_plain
    assert box_plain.splitlines()[-1] == "╰───"
    assert "~/|=====|_/ )" not in box_plain
    assert "/[^_^]\\  ,^" not in box_plain
    assert box_gate.next_lines == []

    _tty(monkeypatch, style="mascot")
    mascot_gate = run_cli("gate", "--only", "plan", cwd=js_repo.root)
    assert mascot_gate.code == 0
    assert not CURSOR_UP.search(mascot_gate.err)
    assert mascot_gate.err.startswith("[GAUNTLET | CLI | feat/x · Part 1/1 · Gate: plan]\n")
    mascot_plain = _strip_sgr(mascot_gate.err)
    assert "╭─ 🛡️  GAUNTLET · GATE: PLAN PASS ── feat/x · Part 1/1" in mascot_plain
    assert "/[^_^]\\  ,^" in mascot_plain
    assert "| |   | |" in mascot_plain
    assert mascot_gate.next_lines == []

    expected_strip = "[GAUNTLET | CLI | feat/x · Part 1/1 · Gate: plan]"
    for kwargs in ({"style": "plain"}, {"no_color": "1"}, {"term": "dumb"}):
        _tty(monkeypatch, **kwargs)
        plain_res = run_cli("gate", "--only", "plan", cwd=js_repo.root)
        assert plain_res.code == 0
        _assert_no_decor(plain_res)
        assert not CURSOR_UP.search(plain_res.err)
        assert plain_res.err.startswith(f"{expected_strip}\n")
        assert plain_res.err.splitlines()[-2] == f"{expected_strip} PASS"
        assert len(plain_res.next_lines) == 1

    monkeypatch.chdir(js_repo.root)
    ascii_err = _Stream(tty=True, enc="ascii")
    ascii_out = _Stream(tty=True, enc="ascii")
    monkeypatch.setattr(sys, "stderr", ascii_err)
    monkeypatch.setattr(sys, "stdout", ascii_out)
    monkeypatch.setenv("TERM", "xterm-256color")
    monkeypatch.setenv("COLORTERM", "truecolor")
    monkeypatch.delenv("NO_COLOR", raising=False)
    monkeypatch.setenv("GAUNTLET_STYLE", "hybrid")
    assert cli.main(["gate", "--only", "plan"]) == 0
    ascii_text = ascii_err.text()
    ascii_text.encode("ascii")
    assert "/[^_^]\\  ,^" in ascii_text
    assert "~/|=====|_/ )" in ascii_text
    assert "[NEXT]" in ascii_text
    assert "╭" not in ascii_text
    assert "\ufe0f" not in ascii_text


def test_s7_setup_commands_render_setup_cat_knight_on_tty_and_stay_pure_in_json(
    js_repo: Repo,
    run_cli: RunCli,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _setup_repo(js_repo)
    assert setup_scan.USE

    _tty(monkeypatch, style="hybrid")
    for argv, expected_stdout in (
        (("init-scan",), "head: "),
        (("check-freshness",), "fresh"),
        (("record-scan",), "recorded scan at "),
    ):
        res = run_cli(*argv, cwd=js_repo.root)
        assert res.code == 0, res.err
        assert expected_stdout in res.out
        assert ESC not in res.out
        _assert_no_spinner_or_cursor(res.out)

        err_plain = _strip_sgr(res.err)
        assert "╭─ 🛠️  GAUNTLET · SETUP ── main" in err_plain
        assert "SETUP OK" not in err_plain
        assert "├─ 👉 NEXT:" in err_plain
        assert "/[^_^]\\  ,^" in err_plain
        assert "| |   | |" in err_plain
        assert res.next_lines == []

    for argv in (
        ("init-scan", "--json"),
        ("check-freshness", "--json"),
        ("record-scan", "--json"),
    ):
        res = run_cli(*argv, cwd=js_repo.root)
        assert res.code == 0, res.err
        assert isinstance(json.loads(res.out), dict)
        _assert_no_decor(res)
        _assert_no_spinner_or_cursor(res.err)
        assert res.err.splitlines() == res.next_lines
        assert len(res.next_lines) == 1


def test_s8_gate_init_scan_and_sabotage_animate_galloping_card_and_keep_stdout_clean(
    js_repo: Repo,
    run_cli: RunCli,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path_factory: pytest.TempPathFactory,
) -> None:
    own_home(monkeypatch, tmp_path_factory)
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path_factory.mktemp("xdg")))
    lint_cmd = f"{shlex.quote(sys.executable)} -c " + shlex.quote(
        "print('lint-boom-detail'); raise SystemExit(1)"
    )
    _story(js_repo, config_data={"commands": {"lint": lint_cmd}})
    assert gate.LINT == "lint"
    assert sabotage.CORE_CHECKS
    assert live_card.INTERVAL > 0

    _tty(monkeypatch, style="hybrid")
    gate_fail = run_cli("gate", "--fast", cwd=js_repo.root)
    assert gate_fail.code == 1
    assert CURSOR_UP.search(gate_fail.err)
    assert brand.BOLD_CYAN in gate_fail.err
    gate_err_plain = _strip_sgr(gate_fail.err)
    assert "WORKING:" in gate_err_plain
    assert "/[•_•]\\  ,^" in gate_err_plain
    assert "✓ " in gate_err_plain and "passed · " in gate_err_plain and "failed" in gate_err_plain
    assert "╭─ 🚨  GAUNTLET · GATE FAIL ── feat/x · Part 1/1" in gate_err_plain
    assert "/[>_<]\\  ,^" in gate_err_plain
    assert "| |   | |" in gate_err_plain
    assert gate_fail.next_lines == []

    _assert_no_spinner_or_cursor(gate_fail.out)
    gate_out_plain = _strip_sgr(gate_fail.out)
    assert "PASS clean-tree:" in gate_out_plain
    assert "FAIL lint:" in gate_out_plain
    assert "lint-boom-detail" in gate_out_plain

    scan_res = run_cli("init-scan", cwd=js_repo.root)
    assert scan_res.code == 0
    assert CURSOR_UP.search(scan_res.err)
    assert brand.BOLD_CYAN in scan_res.err
    scan_err_plain = _strip_sgr(scan_res.err)
    assert "WORKING:" in scan_err_plain
    assert "/[•_•]\\  ,^" in scan_err_plain
    assert "╭─ 🛠️  GAUNTLET · SETUP ── feat/x · Part 1/1" in scan_err_plain
    assert "/[^_^]\\  ,^" in scan_err_plain
    assert ESC not in scan_res.out
    _assert_no_spinner_or_cursor(scan_res.out)
    assert "head: " in scan_res.out

    sab_res = run_cli("sabotage", "--force", cwd=js_repo.root)
    assert sab_res.code == 0
    assert CURSOR_UP.search(sab_res.err)
    assert brand.BOLD_CYAN in sab_res.err
    sab_err_plain = _strip_sgr(sab_res.err)
    assert "WORKING:" in sab_err_plain
    assert "/[•_•]\\  ,^" in sab_err_plain
    assert "╭─ 🧪  GAUNTLET · SABOTAGE PASS ── feat/x · Part 1/1" in sab_err_plain
    assert "/[^_^]\\  ,^" in sab_err_plain
    assert ESC not in sab_res.out
    _assert_no_spinner_or_cursor(sab_res.out)
    assert "PASS sabotage (clean-tree):" in sab_res.out

    _piped(monkeypatch)
    piped_gate = run_cli("gate", "--only", "plan", cwd=js_repo.root)
    assert piped_gate.code == 0
    assert not CURSOR_UP.search(piped_gate.err)
    assert "WORKING:" not in piped_gate.err

    for kwargs in ({"no_color": "1"}, {"term": "dumb"}, {"style": "plain"}):
        _tty(monkeypatch, **kwargs)
        no_live = run_cli("init-scan", cwd=js_repo.root)
        assert no_live.code == 0
        assert not CURSOR_UP.search(no_live.err)
        assert "WORKING:" not in no_live.err

    _tty(monkeypatch, style="hybrid")
    json_gate = run_cli("gate", "--only", "plan", "--json", cwd=js_repo.root)
    assert json_gate.code == 0
    assert not CURSOR_UP.search(json_gate.err)
    assert isinstance(json.loads(json_gate.out), dict)
    assert config.load(js_repo.root).commands.lint == lint_cmd


def test_s9_non_tty_json_hook_and_receipt_stay_plain_and_machine_readable(
    js_repo: Repo,
    run_cli: RunCli,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path_factory: pytest.TempPathFactory,
) -> None:
    own_home(monkeypatch, tmp_path_factory)
    _setup_repo(js_repo)
    _story(js_repo)

    _piped(monkeypatch, style="hybrid")
    for argv in (
        ("gate", "--only", "plan"),
        ("retro",),
        ("init-scan",),
        ("check-freshness",),
        ("record-scan",),
        ("gate", "--hook"),
    ):
        res = run_cli(*argv, cwd=js_repo.root)
        assert res.code == 0, res.err
        _assert_no_decor(res)
        assert res.err.splitlines() == res.next_lines
        assert len(res.next_lines) == 1

    _tty(monkeypatch, style="hybrid")
    for argv in (
        ("gate", "--only", "plan", "--json"),
        ("retro", "--json"),
        ("init-scan", "--json"),
        ("check-freshness", "--json"),
        ("record-scan", "--json"),
    ):
        res = run_cli(*argv, cwd=js_repo.root)
        assert res.code == 0, res.err
        assert isinstance(json.loads(res.out), dict)
        _assert_no_decor(res)
        assert res.err.splitlines() == res.next_lines
        assert len(res.next_lines) == 1

    hook_tty = run_cli("gate", "--hook", cwd=js_repo.root)
    assert hook_tty.code == 0
    _assert_no_decor(hook_tty)
    assert hook_tty.err.splitlines() == hook_tty.next_lines
    assert len(hook_tty.next_lines) == 1

    receipt = run_cli(
        "receipt",
        "record",
        "--role",
        "coder",
        "--part",
        "1",
        "--verdict",
        "done",
        "--session",
        "coder-1",
        "--summary",
        "one line",
        cwd=js_repo.root,
    )
    assert receipt.code == 0
    assert receipt.out == "[GAUNTLET | Coder | feat/x · Part 1/1 · Build] receipt recorded: done\n"
    _assert_no_decor(receipt)
    assert receipt.err.splitlines() == receipt.next_lines
    assert len(receipt.next_lines) == 1


def test_s10_readme_documents_live_cat_knight_styles_fallbacks_and_setup_branding() -> None:
    text = (ROOT / "README.md").read_text(encoding="utf-8")
    heading = "## Console UX & styling"
    assert heading in text
    dev_heading = "## Development"
    assert text.index(heading) < text.index(dev_heading)

    section = text.split(heading, 1)[1].split("\n## ", 1)[0]
    assert "Cat-Knight" in section
    assert "GAUNTLET_STYLE" in section
    for mode in ("hybrid", "box", "mascot", "plain"):
        assert mode in section
    for fallback in ("NO_COLOR", "TERM=dumb", "--json"):
        assert fallback in section
    assert re.search(r"non-TTY|pipe", section, re.IGNORECASE)
    for setup_cmd in ("init-scan", "check-freshness", "record-scan"):
        assert setup_cmd in section
