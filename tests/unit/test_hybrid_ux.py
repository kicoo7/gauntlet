import io
import json
import shlex
import sys
from collections.abc import Mapping
from pathlib import Path

import pytest

from gauntlet import cli
from gauntlet.core import brand
from gauntlet.core.config import Memory
from gauntlet.gate import gate
from gauntlet.gate.protocol.plan import parse
from gauntlet.memory import episodes
from gauntlet.memory.episodes import Handoff
from tests.conftest import Repo, Result, RunCli
from tests.hook_calls import own_home
from tests.stories import approve, plan_text, write_plan

BRANCH = "feat/x"
ESC = "\x1b["
SCENARIO = "  Scenario: S1 — adds discount\n    Given a cart\n    When total runs\n    Then 2\n"
FAKE_LINTER = Path(__file__).parents[1] / "fake_linter.py"
UNCONFIGURED_NEXT = (
    "next: no command is configured in .gauntlet.json; "
    "configure commands before continuing to review"
)
PASS_NEXT = "next: the gate passed, continue to review"


class _Stream(io.TextIOWrapper):
    """A fake stream whose TTY flag and encoding a test controls."""

    def __init__(self, *, tty: bool = True, enc: str = "utf-8") -> None:
        self._buf = io.BytesIO()
        super().__init__(self._buf, encoding=enc)
        self._tty = tty

    def isatty(self) -> bool:
        return self._tty

    def text(self) -> str:
        self.flush()
        return self._buf.getvalue().decode(self.encoding)


def _tty(
    monkeypatch: pytest.MonkeyPatch,
    *,
    term: str = "xterm",
    no_color: str | None = None,
    style: str | None = None,
) -> None:
    monkeypatch.setattr(sys.stdout, "isatty", lambda: True)
    monkeypatch.setattr(sys.stderr, "isatty", lambda: True)
    monkeypatch.setenv("TERM", term)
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
    monkeypatch.setenv("TERM", "xterm")
    monkeypatch.delenv("NO_COLOR", raising=False)
    if style is None:
        monkeypatch.delenv("GAUNTLET_STYLE", raising=False)
    else:
        monkeypatch.setenv("GAUNTLET_STYLE", style)


def _one_part() -> str:
    return plan_text(SCENARIO, ["src/cart.test.ts"], ["src/cart.ts"], branch=BRANCH)


def _configure_base(repo: Repo, config_data: Mapping[str, object]) -> None:
    repo.write(".gauntlet.json", json.dumps(config_data))
    repo.commit("Configure the gate")
    repo.git("push", "origin", "main")


def _story(
    repo: Repo,
    *,
    branch: str = BRANCH,
    with_plan: bool = True,
    config_data: Mapping[str, object] | None = None,
) -> None:
    if config_data is not None:
        _configure_base(repo, config_data)
    repo.story_branch(branch)
    repo.write(repo.source, "export const total = 1;\n")
    head = repo.commit("Change the cart")
    if with_plan:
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


def _assert_plain_output(result: Result) -> None:
    combined = result.out + result.err
    assert ESC not in combined
    assert "╭" not in combined
    assert "(^.^)/#" not in combined
    assert "(!_!)#" not in combined


def _mascot_block(result: Result, closing_prefix: str) -> list[str]:
    lines = result.err.splitlines()
    assert lines[-1].startswith("next: ")
    idx = next(i for i, line in enumerate(lines) if line.startswith(closing_prefix))
    block = lines[idx + 1 : -1]
    assert 1 <= len(block) <= 5
    return block


def test_s1_gauntlet_style_resolves_modes_and_plain_disables_ansi(
    js_repo: Repo, run_cli: RunCli, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert brand.STYLES == ("hybrid", "box", "mascot", "plain")
    for raw, expected in (
        (None, "hybrid"),
        ("", "hybrid"),
        ("   ", "hybrid"),
        ("neon", "hybrid"),
        ("box", "box"),
        ("  BOX ", "box"),
        ("Mascot", "mascot"),
        ("  PLAIN\t", "plain"),
    ):
        env = {} if raw is None else {"GAUNTLET_STYLE": raw}
        assert brand.style(env) == expected

    tty = _Stream(tty=True)
    assert brand.coloured(tty, False, {"TERM": "xterm"}) is True
    assert brand.coloured(tty, False, {"TERM": "xterm", "GAUNTLET_STYLE": ""}) is True
    assert brand.coloured(tty, False, {"TERM": "xterm", "GAUNTLET_STYLE": "neon"}) is True
    assert brand.coloured(tty, False, {"TERM": "xterm", "GAUNTLET_STYLE": "box"}) is True
    assert brand.coloured(tty, False, {"TERM": "xterm", "GAUNTLET_STYLE": "mascot"}) is True
    assert brand.coloured(tty, False, {"TERM": "xterm", "GAUNTLET_STYLE": "PLAIN"}) is False

    _story(js_repo, with_plan=True)
    _tty(monkeypatch, style="PLAIN")
    result = run_cli("gate", cwd=js_repo.root)

    assert result.code == 0
    _assert_plain_output(result)
    assert result.err.startswith("[GAUNTLET | CLI | feat/x · Part 1/1 · Gate]\n")
    assert result.err.splitlines()[-2] == "[GAUNTLET | CLI | feat/x · Part 1/1 · Gate] PASS"


def _assert_header_box_roles_and_fallback() -> None:
    expected_colours = {
        "Planner": "\x1b[36m",
        "Plan Reviewer": "\x1b[35m",
        "Coder": "\x1b[32m",
        "Code Reviewer": "\x1b[33m",
        "CLI": "\x1b[34m",
        "Unknown Role": "\x1b[34m",
    }
    for role_name, accent in expected_colours.items():
        assert brand.role_colour(role_name) == accent
        text = f"[GAUNTLET | {role_name} | feat/x · Phase]"
        box = brand.header_box(text, role_name, True)
        lines = brand.fit(box, _Stream(enc="utf-8")).splitlines()
        assert len(lines) == 3
        assert lines[0].startswith(f"{accent}╭─") and lines[0].endswith(f"─╮{brand.RESET}")
        assert lines[1] == f"{accent}│ {text} │{brand.RESET}"
        assert lines[2].startswith(f"{accent}╰─") and lines[2].endswith(f"─╯{brand.RESET}")

    plain_box = brand.header_box("[GAUNTLET | CLI | feat/x · Gate]", "CLI", False)
    assert ESC not in plain_box and len(plain_box.splitlines()) == 3
    assert brand.open_header("X", "CLI", "hybrid", True) == brand.header_box("X", "CLI", True)
    assert brand.open_header("X", "CLI", "box", True) == brand.header_box("X", "CLI", True)
    assert brand.open_header("X", "CLI", "mascot", True) == "X"
    assert brand.open_header("X", "CLI", "hybrid", False) == "X"

    sample = brand.header_box("[GAUNTLET | Planner | feat/x · Plan]", "Planner", True)
    for stream in (_Stream(enc="ascii"), _Stream(enc="latin-1"), io.StringIO()):
        fitted = brand.fit(sample, stream)
        fitted.encode(stream.encoding or "ascii")
        flines = fitted.splitlines()
        assert flines[0].startswith(f"{brand.CYAN}+-") and flines[0].endswith(f"-+{brand.RESET}")
        assert flines[1] == f"{brand.CYAN}| [GAUNTLET | Planner | feat/x - Plan] |{brand.RESET}"
        assert flines[2].startswith(f"{brand.CYAN}+-") and flines[2].endswith(f"-+{brand.RESET}")


def test_s2_role_coloured_header_box_ascii_fallback_and_box_mode(
    js_repo: Repo,
    run_cli: RunCli,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path_factory: pytest.TempPathFactory,
) -> None:
    own_home(monkeypatch, tmp_path_factory)
    _assert_header_box_roles_and_fallback()

    _story(js_repo, with_plan=True)
    _tty(monkeypatch, style="box")
    gate_res = run_cli("gate", cwd=js_repo.root)
    retro_res = run_cli("retro", cwd=js_repo.root)

    assert gate_res.code == 0 and retro_res.code == 0
    for res, phase in ((gate_res, "Gate"), (retro_res, "Retro")):
        err_lines = res.err.splitlines()
        assert err_lines[0].startswith(f"{brand.BLUE}╭")
        assert f"[GAUNTLET | CLI | feat/x · Part 1/1 · {phase}]" in err_lines[1]
        assert err_lines[2].startswith(f"{brand.BLUE}╰")
        assert "(^.^)/#" not in res.err and "(!_!)#" not in res.err


def test_s3_gate_check_prefixes_use_green_red_and_dim_yellow_on_tty(
    js_repo: Repo, run_cli: RunCli, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert brand.DIM_YELLOW == "\x1b[2;33m"
    assert gate.LINT == "lint"
    _story(js_repo, with_plan=False, config_data={"commands": {"lint": "false"}})

    _tty(monkeypatch)
    tty_res = run_cli("gate", cwd=js_repo.root)
    assert tty_res.code == 1
    lines = tty_res.out.splitlines()
    assert any(line.startswith("\x1b[32mPASS\x1b[0m clean-tree:") for line in lines)
    assert any(line.startswith("\x1b[31mFAIL\x1b[0m lint:") for line in lines)
    assert any(line.startswith("\x1b[2;33mSKIP\x1b[0m types:") for line in lines)

    for kwargs in (
        {"no_color": "1"},
        {"term": "dumb"},
        {"style": "plain"},
    ):
        _tty(monkeypatch, **kwargs)
        plain = run_cli("gate", cwd=js_repo.root)
        assert plain.code == 1
        assert ESC not in plain.out

    _tty(monkeypatch)
    as_json = run_cli("gate", "--json", cwd=js_repo.root)
    assert as_json.code == 1
    assert ESC not in as_json.out + as_json.err

    _piped(monkeypatch)
    piped = run_cli("gate", cwd=js_repo.root)
    assert piped.code == 1
    assert ESC not in piped.out + piped.err


def _assert_mascot_unit_variants() -> None:
    assert brand.MASCOT_COMMANDS == ("gate", "retro")
    assert brand.CLI_PHASES["retro"] == "Retro"
    assert brand.verdict_word("retro", 0) == ("PASS", brand.GREEN)

    pass_art = brand.mascot("Gate PASS", "PASS", brand.GREEN, True)
    assert len(pass_art.splitlines()) <= 5
    assert f"{brand.GREEN}(^.^)/#{brand.RESET}" in pass_art

    for word, colour in (("FAIL", brand.RED), ("ASK", brand.YELLOW), ("ERROR", brand.RED)):
        alert = brand.mascot(f"Gate {word}", word, colour, True)
        assert len(alert.splitlines()) <= 5
        assert f"{colour}(!_!)#{brand.RESET}" in alert

    ascii_art = brand.fit(pass_art, _Stream(enc="ascii"))
    ascii_art.encode("ascii")
    assert "\\" in ascii_art and "(^.^)/#" in ascii_art
    assert "╭" not in ascii_art and "╲" not in ascii_art

    assert brand.shows_mascot("gate", None, "hybrid", True) is True
    assert brand.shows_mascot("retro", None, "mascot", True) is True
    assert brand.shows_mascot("gate", "plan", "hybrid", True) is False
    assert brand.shows_mascot("gate", None, "box", True) is False
    assert brand.shows_mascot("gate", None, "plain", False) is False
    assert brand.shows_mascot("episode", None, "hybrid", True) is False


def _assert_retro_plain_variants(
    repo: Repo, run_cli: RunCli, monkeypatch: pytest.MonkeyPatch
) -> None:
    expected = "[GAUNTLET | CLI | feat/x · Part 1/1 · Retro]"
    for kwargs in ({"no_color": "1"}, {"term": "dumb"}, {"style": "plain"}):
        _tty(monkeypatch, **kwargs)
        res = run_cli("retro", cwd=repo.root)
        assert res.code == 0
        _assert_plain_output(res)
        assert res.err.startswith(f"{expected}\n")
        assert res.err.splitlines()[-2] == f"{expected} PASS"


def _assert_non_milestone_omits_mascot(
    repo: Repo, run_cli: RunCli, monkeypatch: pytest.MonkeyPatch
) -> None:
    _tty(monkeypatch, style="hybrid")
    runs = (
        run_cli("gate", "--only", "plan", cwd=repo.root),
        run_cli("approve", "plan", cwd=repo.root),
        run_cli("lock", "tests", cwd=repo.root),
        run_cli(
            "episode",
            "add",
            "--role",
            "coder",
            "--tried",
            "retry",
            "--outcome",
            "pass",
            cwd=repo.root,
        ),
    )
    for res in runs:
        assert "(^.^)/#" not in res.err and "(!_!)#" not in res.err


def test_s4_compact_knight_mascot_renders_on_full_gate_and_retro(
    js_repo: Repo,
    run_cli: RunCli,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path_factory: pytest.TempPathFactory,
) -> None:
    own_home(monkeypatch, tmp_path_factory)
    _assert_mascot_unit_variants()
    _story(js_repo, with_plan=True)

    _tty(monkeypatch, style="hybrid")
    gate_pass = run_cli("gate", cwd=js_repo.root)
    assert gate_pass.code == 0
    assert gate_pass.err.splitlines()[0].startswith(f"{brand.BLUE}╭")
    pass_block = _mascot_block(gate_pass, "[GAUNTLET | CLI | feat/x · Part 1/1 · Gate] ")
    assert f"{brand.GREEN}(^.^)/#{brand.RESET}" in "\n".join(pass_block)

    js_repo.write("dirty.txt", "temp\n")
    _tty(monkeypatch, style="mascot")
    gate_fail = run_cli("gate", cwd=js_repo.root)
    assert gate_fail.code == 1
    assert gate_fail.err.startswith("[GAUNTLET | CLI | feat/x · Part 1/1 · Gate]\n")
    fail_block = _mascot_block(gate_fail, "[GAUNTLET | CLI | feat/x · Part 1/1 · Gate] ")
    assert f"{brand.RED}(!_!)#{brand.RESET}" in "\n".join(fail_block)
    (js_repo.root / "dirty.txt").unlink()

    _tty(monkeypatch, style="hybrid")
    retro_hybrid = run_cli("retro", cwd=js_repo.root)
    assert retro_hybrid.code == 0
    assert retro_hybrid.err.splitlines()[0].startswith(f"{brand.BLUE}╭")
    assert f"{brand.GREEN}(^.^)/#{brand.RESET}" in "\n".join(
        _mascot_block(retro_hybrid, "[GAUNTLET | CLI | feat/x · Part 1/1 · Retro] ")
    )

    _tty(monkeypatch, style="mascot")
    retro_mascot = run_cli("retro", cwd=js_repo.root)
    assert retro_mascot.code == 0
    assert retro_mascot.err.startswith("[GAUNTLET | CLI | feat/x · Part 1/1 · Retro]\n")
    assert f"{brand.GREEN}(^.^)/#{brand.RESET}" in "\n".join(
        _mascot_block(retro_mascot, "[GAUNTLET | CLI | feat/x · Part 1/1 · Retro] ")
    )

    _assert_retro_plain_variants(js_repo, run_cli, monkeypatch)
    _assert_non_milestone_omits_mascot(js_repo, run_cli, monkeypatch)

    monkeypatch.chdir(js_repo.root)
    ascii_err = _Stream(tty=True, enc="ascii")
    ascii_out = _Stream(tty=True, enc="ascii")
    monkeypatch.setattr(sys, "stderr", ascii_err)
    monkeypatch.setattr(sys, "stdout", ascii_out)
    monkeypatch.setenv("TERM", "xterm")
    monkeypatch.delenv("NO_COLOR", raising=False)
    monkeypatch.setenv("GAUNTLET_STYLE", "hybrid")
    assert cli.main(["retro"]) == 0
    ascii_text = ascii_err.text()
    assert "(^.^)/#" in ascii_text and "╭" not in ascii_text


def test_s5_piped_json_no_color_dumb_hook_and_receipt_stay_plain(
    js_repo: Repo,
    run_cli: RunCli,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path_factory: pytest.TempPathFactory,
) -> None:
    own_home(monkeypatch, tmp_path_factory)
    _story(js_repo, with_plan=True)

    _piped(monkeypatch, style="hybrid")
    for args in (("gate", "--only", "plan"), ("retro",)):
        res = run_cli(*args, cwd=js_repo.root)
        assert res.code == 0
        _assert_plain_output(res)
        assert "[GAUNTLET" not in res.out + res.err

    _tty(monkeypatch, style="hybrid")
    for args in (("gate", "--only", "plan", "--json"), ("retro", "--json")):
        res = run_cli(*args, cwd=js_repo.root)
        assert res.code == 0
        assert isinstance(json.loads(res.out), dict)
        _assert_plain_output(res)
        assert "[GAUNTLET" not in res.out + res.err

    hook = run_cli("gate", "--hook", cwd=js_repo.root)
    assert hook.code == 0
    _assert_plain_output(hook)
    assert "[GAUNTLET" not in hook.out + hook.err

    expected_strip = "[GAUNTLET | CLI | feat/x · Part 1/1 · Gate: plan]"
    for kwargs in ({"no_color": "1"}, {"term": "dumb"}):
        _tty(monkeypatch, style="hybrid", **kwargs)
        plain = run_cli("gate", "--only", "plan", cwd=js_repo.root)
        assert plain.code == 0
        _assert_plain_output(plain)
        assert plain.err.startswith(f"{expected_strip}\n")
        assert plain.err.splitlines()[-2] == f"{expected_strip} PASS"

    _tty(monkeypatch, style="hybrid")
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
    assert ESC not in receipt.out


def test_s6_clean_tree_advises_git_cleanup_and_keeps_tracked_local_advice(
    js_repo: Repo, run_cli: RunCli
) -> None:
    _story(js_repo, with_plan=False)
    js_repo.write("scratch.txt", "temp\n")

    dirty = run_cli("gate", "--only", "clean-tree", cwd=js_repo.root)
    assert dirty.code == 1
    assert "in product code" not in dirty.next_lines[0]
    assert "commit, stash, or remove" in dirty.next_lines[0]
    assert "failing 'clean-tree' check" in dirty.next_lines[0]

    (js_repo.root / "scratch.txt").unlink()
    js_repo.write(".gauntlet/approvals.json", "{}\n")
    js_repo.git("add", "--force", ".gauntlet/approvals.json")
    js_repo.git("commit", "--message", "Track local approvals")

    tracked = run_cli("gate", "--only", "clean-tree", cwd=js_repo.root)
    assert tracked.code == 1
    assert "git rm --cached" in tracked.next_lines[0]


def test_s7_unconfigured_full_gate_advises_configuring_commands(
    js_repo: Repo, run_cli: RunCli
) -> None:
    _story(js_repo, branch="feat/unconfigured", with_plan=False)
    unconfigured = run_cli("gate", cwd=js_repo.root)
    assert unconfigured.code == 0
    assert unconfigured.next_lines == [UNCONFIGURED_NEXT]

    fake_eslint = f"{shlex.quote(sys.executable)} {shlex.quote(str(FAKE_LINTER))} eslint"
    bench_cmd = "echo " + shlex.quote(json.dumps({"bundle": 100}))
    bench_cfg = {
        "command": bench_cmd,
        "metrics": {"bundle": {"max": 200, "unit": "kB"}},
    }
    cases: tuple[tuple[str, dict[str, object]], ...] = (
        ("feat/cmd", {"commands": {"lint": "true"}}),
        ("feat/linter", {"linters": {"eslint": fake_eslint}}),
        ("feat/bench", {"bench": bench_cfg}),
    )
    for branch, cfg in cases:
        js_repo.git("switch", "main")
        _story(js_repo, branch=branch, with_plan=False, config_data=cfg)
        result = run_cli("gate", cwd=js_repo.root)
        assert result.code == 0
        assert result.next_lines == [PASS_NEXT]
