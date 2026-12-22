import io
import re
import sys
import time

import pytest

from gauntlet.core import brand, live_card

ANSI_SGR = re.compile(r"\x1b\[[0-9;]*m")


class _FakeTTY(io.TextIOWrapper):
    def __init__(self, *, tty: bool = True, enc: str = "utf-8") -> None:
        self._buf = io.BytesIO()
        super().__init__(self._buf, encoding=enc)
        self._tty = tty

    def isatty(self) -> bool:
        return self._tty

    def text(self) -> str:
        self.flush()
        return self._buf.getvalue().decode(self.encoding)


class _BogusEncodingStream(io.StringIO):
    encoding: str = "no-such-codec-xyz"


def test_brand_emoji_fallbacks_custom_poses_and_lookup_error_fit() -> None:
    assert brand.role_emoji("unknown-slug") == "🛡️"
    assert brand.role_emoji("qa-bot") == "🛡️"
    assert brand.phase_emoji("setup") == "🛠️"
    assert brand.phase_emoji("unknown-phase") == "🛡️"
    assert brand.phase_emoji("Gate", "ERROR") == "🚨"

    unknown_pose = brand.cat_knight("UNKNOWN", on=True)
    assert brand.RED in unknown_pose
    assert "/[>_<]\\  ,^" in ANSI_SGR.sub("", unknown_pose)
    assert "| |   | |" in ANSI_SGR.sub("", unknown_pose)

    custom_tint = brand.cat_knight("PASS", colour=brand.CYAN, on=True)
    assert brand.CYAN in custom_tint
    assert brand.GREEN not in custom_tint

    assert brand.cat_knight("WORKING", frame=2, on=False) == brand.cat_knight(
        "WORKING", frame=0, on=False
    )
    assert brand.cat_knight("WORKING", frame=3, on=False) == brand.cat_knight(
        "WORKING", frame=1, on=False
    )

    minimal = brand.speech_bubble(
        "Gate", place="", verdict="", message="", body=("", "stat line"), elapsed=None, on=False
    )
    min_lines = minimal.splitlines()
    assert "──" not in min_lines[0]
    assert min_lines[1] == "│ stat line"
    assert min_lines[2] == "├─ ⠋ WORKING: ..."

    pass_empty = brand.speech_bubble("Gate", verdict="PASS", message="", on=False)
    ask_empty = brand.speech_bubble("Gate", verdict="ASK", message="", on=False)
    assert "├─ 👉 NEXT:" in pass_empty.splitlines()
    assert "╠═ 👉 YOUR ACTION:" in ask_empty.splitlines()

    bogus = _BogusEncodingStream()
    fitted = brand.fit("╭─ 🛠️  rocket 🚀", bogus)
    fitted.encode("ascii")
    assert "+- [SETUP]" in fitted
    assert "\ufe0f" not in fitted

    utf8 = _FakeTTY(enc="utf-8")
    assert brand.fit("plain text", utf8) == "plain text"


def test_live_card_visible_width_and_clamp_edge_cases() -> None:
    assert live_card.visible_width("") == 0
    assert live_card.visible_width("abc") == 3
    assert live_card.visible_width("\x1b[1;96mhello\x1b[0m") == 5
    assert live_card.visible_width("e\u0301") == 1
    assert live_card.visible_width("🛠️") == 2
    assert live_card.visible_width("漢") == 2

    assert live_card.clamp_line("short", 10) == "short"
    assert live_card.clamp_line("abcdef", 0) == "a"
    assert live_card.clamp_line("a👉b", 2) == "a"
    assert (
        live_card.clamp_line(f"{brand.BOLD_CYAN}abcdef{brand.RESET}", 3)
        == f"{brand.BOLD_CYAN}abc{brand.RESET}"
    )
    assert (
        live_card.clamp_line(f"{brand.BOLD_CYAN}ab{brand.RESET}cdef", 4)
        == f"{brand.BOLD_CYAN}ab{brand.RESET}cd"
    )
    assert (
        live_card.clamp_line(f"{brand.DIM}ab{brand.RESET}{brand.BOLD_CYAN}cdef{brand.RESET}", 4)
        == f"{brand.DIM}ab{brand.RESET}{brand.BOLD_CYAN}cd{brand.RESET}"
    )


def test_live_card_box_mode_pause_freeze_double_finish_and_defaults(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    box_err = _FakeTTY(tty=True, enc="utf-8")
    box_env = {"TERM": "xterm-256color", "GAUNTLET_STYLE": "box"}
    with live_card.LiveCard(
        "Gate", "feat/x", message="init", stream=box_err, env=box_env, interval=0.02
    ) as card:
        assert card.is_active is True
        with card.paused():
            snapshot = box_err.text()
            card.update("updated while paused", body=("✓ 1 passed",))
            time.sleep(0.07)
            assert box_err.text() == snapshot
        after_resume = ANSI_SGR.sub("", box_err.text())
        assert "updated while paused" in after_resume
        assert "✓ 1 passed" in after_resume

        card.finish("PASS", message="first done", phase="Setup")
        finished_snapshot = box_err.text()
        card.finish("FAIL", message="second ignored")
        card.update("ignored after finish")
        with card.paused():
            pass
        assert box_err.text() == finished_snapshot

    plain_box = ANSI_SGR.sub("", box_err.text())
    assert "╰───" in plain_box
    assert "/\\_/\\" not in plain_box
    assert "GAUNTLET · SETUP PASS" in plain_box
    assert "first done" in plain_box
    assert "second ignored" not in plain_box

    inactive = live_card.LiveCard("Gate", stream=_FakeTTY(tty=False), env={"TERM": "xterm"})
    with inactive:
        with inactive.paused():
            pass
        inactive.update("noop")
        inactive.finish("PASS", message="noop")

    with live_card.paused():
        pass
    live_card.update("no active card")

    default_err = _FakeTTY(tty=True, enc="utf-8")
    default_out = _FakeTTY(tty=True, enc="utf-8")
    monkeypatch.setattr(sys, "stderr", default_err)
    monkeypatch.setattr(sys, "stdout", default_out)
    monkeypatch.setenv("TERM", "xterm")
    monkeypatch.delenv("NO_COLOR", raising=False)
    monkeypatch.delenv("GAUNTLET_STYLE", raising=False)
    assert live_card.active() is True
    with live_card.LiveCard("Setup", "feat/x", interval=0.05) as default_card:
        live_card.emit("hello", end="")
        default_card.finish("OK", message="done")
    assert default_out.text() == "hello"
    assert "GAUNTLET · SETUP" in ANSI_SGR.sub("", default_err.text())
