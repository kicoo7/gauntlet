import io
import os
import re
import shutil
import sys
import threading
import types
from pathlib import Path

import pytest

from gauntlet.core import brand, live_card
from gauntlet.gate import ast_engine

ROOT = Path(__file__).parents[2]
ANSI_SGR = re.compile(r"\x1b\[[0-9;]*m")
CURSOR_UP = re.compile(r"\x1b\[\d+A\x1b\[J")
TRUECOLOR_ENV = {"COLORTERM": "truecolor", "TERM": "xterm-256color"}


class _RecordingStream(io.TextIOWrapper):
    """Thread-safe fake stream that records writes and flushes with an optional event log."""

    def __init__(
        self,
        *,
        tty: bool = True,
        enc: str = "utf-8",
        label: str = "stderr",
        log: list[tuple[str, str]] | None = None,
        redraw_target: int = 0,
    ) -> None:
        self._buf = io.BytesIO()
        super().__init__(self._buf, encoding=enc)
        self._tty = tty
        self._label = label
        self._log = log
        self._lock = threading.Lock()
        self._redraw_target = redraw_target
        self._redraws = 0
        self.redraw_reached = threading.Event()

    def isatty(self) -> bool:
        return self._tty

    def write(self, s: str) -> int:
        with self._lock:
            written = super().write(s)
            if self._log is not None:
                self._log.append((f"{self._label}:write", s))
            if CURSOR_UP.search(s):
                self._redraws += 1
                if self._redraw_target and self._redraws >= self._redraw_target:
                    self.redraw_reached.set()
            return written

    def flush(self) -> None:
        with self._lock:
            super().flush()
            if self._log is not None:
                self._log.append((f"{self._label}:flush", ""))

    def text(self) -> str:
        with self._lock:
            super().flush()
            return self._buf.getvalue().decode(self.encoding)


def _strip_sgr(text: str) -> str:
    return ANSI_SGR.sub("", text)


def _imported_module_roots(module: types.ModuleType) -> set[str]:
    return {
        value.__name__ for value in vars(module).values() if isinstance(value, types.ModuleType)
    }


def test_s1_speech_bubble_and_cat_knight_render_three_tier_hierarchy_and_poses() -> None:
    edges = [
        (edge.source, edge.target)
        for edge in ast_engine.resolve_imports(
            ROOT,
            ["src/gauntlet/core/brand.py", "src/gauntlet/core/live_card.py"],
        )
    ]
    assert [edge for edge in edges if edge[0] == "src/gauntlet/core/brand.py"] == []
    assert [edge for edge in edges if edge[0] == "src/gauntlet/core/live_card.py"] == [
        ("src/gauntlet/core/live_card.py", "src/gauntlet/core/brand.py")
    ]
    assert all(
        name.split(".")[0] in sys.stdlib_module_names for name in _imported_module_roots(brand)
    )
    for name in _imported_module_roots(live_card):
        assert name == "gauntlet.core.brand" or name.split(".")[0] in sys.stdlib_module_names

    setup_ok = brand.speech_bubble(
        "Setup",
        "feat/x · Part 1/2",
        verdict="OK",
        message="run gauntlet-next check-freshness",
        body=("✓ 3 manifests detected",),
        on=True,
        env=TRUECOLOR_ENV,
    )
    setup_lines = setup_ok.splitlines()
    assert brand.VERMILION_TRUECOLOR in setup_lines[0]
    assert brand.DIM in setup_lines[0]
    assert _strip_sgr(setup_lines[0]) == "╭─ 🛠️  GAUNTLET · SETUP ── feat/x · Part 1/2"
    assert "OK" not in _strip_sgr(setup_lines[0])
    assert brand.DIM in setup_lines[1]
    assert "✓ 3 manifests detected" in _strip_sgr(setup_lines[1])
    assert "\x1b[1;97m" in setup_lines[2]
    assert "├─ 👉 NEXT: run gauntlet-next check-freshness" in _strip_sgr(setup_lines[2])
    assert "/[^_^]\\  ,^" in _strip_sgr(setup_ok)
    assert "~/|=====|_/ )" in _strip_sgr(setup_ok)
    assert "| |   | |" in _strip_sgr(setup_ok)

    gate_pass = brand.speech_bubble(
        "Gate",
        "feat/x · Part 1/2",
        verdict="PASS",
        message="continue to review",
        on=True,
        env=TRUECOLOR_ENV,
    )
    assert (
        _strip_sgr(gate_pass.splitlines()[0]) == "╭─ 🛡️  GAUNTLET · GATE PASS ── feat/x · Part 1/2"
    )
    assert "\x1b[1;97m" in gate_pass
    assert "├─ 👉 NEXT: continue to review" in _strip_sgr(gate_pass)
    assert "/[^_^]\\  ,^" in _strip_sgr(gate_pass)
    assert "| |   | |" in _strip_sgr(gate_pass)

    work0 = brand.speech_bubble(
        "Gate",
        "feat/x · Part 1/2",
        verdict="WORKING",
        message="running lint",
        body=("✓ 2 passed · 0 failed",),
        elapsed=1.2,
        frame=0,
        on=True,
        env=TRUECOLOR_ENV,
    )
    work1 = brand.speech_bubble(
        "Gate",
        "feat/x · Part 1/2",
        verdict="WORKING",
        message="running lint",
        body=("✓ 2 passed · 0 failed",),
        elapsed=1.4,
        frame=1,
        on=True,
        env=TRUECOLOR_ENV,
    )
    assert "\x1b[1;96m" in work0
    assert "├─ ⠋ WORKING: running lint (1.2s)..." in _strip_sgr(work0)
    assert "├─ ⠙ WORKING: running lint (1.4s)..." in _strip_sgr(work1)
    assert "/[•_•]\\  ,^" in _strip_sgr(work0)
    assert "~/|=====|_/ )" in _strip_sgr(work0)
    assert "/ \\   / \\" in _strip_sgr(work0)
    assert "/  \\   \\  \\" in _strip_sgr(work1)
    assert len(work0.splitlines()) in (7, 8)

    ask_bubble = brand.speech_bubble(
        "Gate",
        "feat/x · Part 1/2",
        verdict="ASK",
        message="approve protected path",
        on=True,
        env=TRUECOLOR_ENV,
    )
    assert (
        _strip_sgr(ask_bubble.splitlines()[0]) == "╭─ ✋  GAUNTLET · GATE ASK ── feat/x · Part 1/2"
    )
    assert "\x1b[1;93m" in ask_bubble
    assert "╠═ 👉 YOUR ACTION: approve protected path" in _strip_sgr(ask_bubble)
    assert "/[o_o]\\  ,^" in _strip_sgr(ask_bubble)
    assert "| |   | |" in _strip_sgr(ask_bubble)

    fail_bubble = brand.speech_bubble(
        "Gate",
        "feat/x · Part 1/2",
        verdict="FAIL",
        message="fix lint errors",
        on=True,
        env=TRUECOLOR_ENV,
    )
    error_bubble = brand.speech_bubble(
        "Gate",
        "feat/x · Part 1/2",
        verdict="ERROR",
        message="check setup",
        on=True,
        env=TRUECOLOR_ENV,
    )
    assert (
        _strip_sgr(fail_bubble.splitlines()[0])
        == "╭─ 🚨  GAUNTLET · GATE FAIL ── feat/x · Part 1/2"
    )
    assert _strip_sgr(error_bubble.splitlines()[0]) == (
        "╭─ 🚨  GAUNTLET · GATE ERROR ── feat/x · Part 1/2"
    )
    assert "/[>_<]\\  ,^" in _strip_sgr(fail_bubble)
    assert "/[>_<]\\  ,^" in _strip_sgr(error_bubble)

    box_only = brand.speech_bubble(
        "Gate",
        "feat/x · Part 1/2",
        verdict="PASS",
        message="continue to review",
        with_mascot=False,
        on=True,
        env=TRUECOLOR_ENV,
    )
    assert _strip_sgr(box_only.splitlines()[-1]) == "╰───"
    assert "/\\_/\\" not in box_only
    assert "| |   | |" not in box_only

    for rendered in (
        setup_ok,
        gate_pass,
        work0,
        work1,
        ask_bubble,
        fail_bubble,
        error_bubble,
        box_only,
    ):
        assert "⚔️" not in rendered
        assert "\u2694" not in rendered


def test_s2_signature_emojis_setup_cli_phases_and_vermilion_accent() -> None:
    assert brand.CLI_PHASES["init-scan"] == "Setup"
    assert brand.CLI_PHASES["check-freshness"] == "Setup"
    assert brand.CLI_PHASES["record-scan"] == "Setup"

    assert brand.phase_emoji("Setup") == "🛠️"
    assert brand.phase_emoji("Plan") == "🧠"
    assert brand.phase_emoji("Spike") == "🔬"
    assert brand.phase_emoji("Plan Review") == "🧐"
    assert brand.phase_emoji("Approve") == "✋"
    assert brand.phase_emoji("Gate", "ASK") == "✋"
    assert brand.phase_emoji("Build") == "⚒️"
    assert brand.phase_emoji("Gate", "PASS") == "🛡️"
    assert brand.phase_emoji("Gate: plan", "PASS") == "🛡️"
    assert brand.phase_emoji("Gate", "FAIL") == "🚨"
    assert brand.phase_emoji("Code Review") == "🔍"
    assert brand.phase_emoji("Retro") == "📜"
    assert brand.phase_emoji("Trophy") == "🏆"
    assert brand.phase_emoji("Lock") == "🔒"
    for phase in ("Memory", "Caps", "Sabotage"):
        glyph = brand.phase_emoji(phase)
        assert glyph and glyph != "⚔️" and "\u2694" not in glyph

    assert brand.role_emoji("Setup") == "🛠️"
    assert brand.role_emoji("Planner") == "🧠"
    assert brand.role_emoji("planner") == "🧠"
    assert brand.role_emoji("Spike") == "🔬"
    assert brand.role_emoji("Plan Reviewer") == "🧐"
    assert brand.role_emoji("plan-reviewer") == "🧐"
    assert brand.role_emoji("Coder") == "⚒️"
    assert brand.role_emoji("coder") == "⚒️"
    assert brand.role_emoji("Code Reviewer") == "🔍"
    assert brand.role_emoji("code-reviewer") == "🔍"
    assert brand.role_emoji("Retro") == "📜"

    assert brand.accent_vermilion({"COLORTERM": "truecolor"}) == "\x1b[1;38;2;238;90;54m"
    assert brand.accent_vermilion({"COLORTERM": "24bit"}) == "\x1b[1;38;2;238;90;54m"
    assert brand.accent_vermilion({"COLORTERM": "TRUECOLOR"}) == "\x1b[1;38;2;238;90;54m"
    assert brand.accent_vermilion({"COLORTERM": "24BIT"}) == "\x1b[1;38;2;238;90;54m"
    assert brand.accent_vermilion({}) == "\x1b[1;91m"
    assert brand.accent_vermilion({"COLORTERM": ""}) == "\x1b[1;91m"
    assert brand.accent_vermilion({"COLORTERM": "xterm-256color"}) == "\x1b[1;91m"


def test_s3_ascii_fallback_strips_fe0f_and_maps_all_glyphs_without_encode_error() -> None:
    samples = [
        brand.speech_bubble("Setup", "feat/x", verdict="OK", message="next", on=False),
        brand.speech_bubble("Gate", "feat/x", verdict="PASS", message="next", on=False),
        brand.speech_bubble("Gate", "feat/x", verdict="FAIL", message="fix", on=False),
        brand.speech_bubble("Gate", "feat/x", verdict="ASK", message="confirm", on=False),
        brand.speech_bubble(
            "Gate", "feat/x", verdict="WORKING", message="lint", elapsed=0.5, frame=0, on=False
        ),
        brand.cat_knight("PASS", on=False),
        brand.cat_knight("WORKING", frame=1, on=False),
        brand.banner("Coder", "feat/x", 1, 2, "Build"),
        "Mixed \ufe0f unmapped 🚀 café 日本語",
    ]
    streams = (
        _RecordingStream(enc="ascii"),
        _RecordingStream(enc="latin-1"),
        io.StringIO(),
    )
    for stream in streams:
        enc = stream.encoding or "ascii"
        for sample in samples:
            fitted = brand.fit(sample, stream)
            fitted.encode(enc)
            assert "\ufe0f" not in fitted

    ascii_stream = _RecordingStream(enc="ascii")
    setup_ascii = brand.fit(samples[0], ascii_stream)
    pass_ascii = brand.fit(samples[1], ascii_stream)
    fail_ascii = brand.fit(samples[2], ascii_stream)
    ask_ascii = brand.fit(samples[3], ascii_stream)
    banner_ascii = brand.fit(samples[7], ascii_stream)

    assert "[SETUP]" in setup_ascii
    assert "[NEXT]" in setup_ascii
    assert "+-" in setup_ascii
    assert "/\\_/\\" in setup_ascii
    assert "/[^_^]\\  ,^" in setup_ascii
    assert "~/|=====|_/ )" in setup_ascii
    assert "| |   | |" in setup_ascii
    assert "[PASS]" in pass_ascii
    assert "[FAIL]" in fail_ascii
    assert "[ASK]" in ask_ascii
    assert banner_ascii == "[GAUNTLET | Coder | feat/x - Part 1/2 - Build]"


def test_s4_live_card_animates_clamps_synchronizes_morphs_and_cleans_up(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def _narrow_size(fallback: tuple[int, int] = (80, 24)) -> os.terminal_size:
        return os.terminal_size((40, 24))

    monkeypatch.setattr(shutil, "get_terminal_size", _narrow_size)
    log: list[tuple[str, str]] = []
    err = _RecordingStream(tty=True, enc="utf-8", label="stderr", log=log, redraw_target=2)
    out = _RecordingStream(tty=True, enc="utf-8", label="stdout", log=log)

    assert 0.10 <= live_card.INTERVAL <= 0.20

    with live_card.LiveCard(
        "Gate",
        "feat/very-long-story-branch-name · Part 1/2",
        message="running a very long gate check step name",
        body=("✓ 12 passed · 0 failed",),
        stream=err,
        env=TRUECOLOR_ENV,
    ) as card:
        assert live_card.current() is card
        assert err.redraw_reached.wait(timeout=2.5), "daemon thread did not redraw twice"
        live_card.update("running tests", body=("✓ 13 passed · 0 failed",))

        before_emit = len(log)
        live_card.emit("PASS lint: clean", stream=out)
        emit_events = log[before_emit:]
        erase_idx = next(
            i
            for i, (ev, data) in enumerate(emit_events)
            if ev == "stderr:write" and CURSOR_UP.search(data)
        )
        erase_flush_idx = next(
            i
            for i, (ev, _) in enumerate(emit_events[erase_idx + 1 :], start=erase_idx + 1)
            if ev == "stderr:flush"
        )
        out_write_idx = next(
            i
            for i, (ev, data) in enumerate(emit_events)
            if ev == "stdout:write" and "PASS lint: clean" in data
        )
        out_flush_idx = next(
            i
            for i, (ev, _) in enumerate(emit_events[out_write_idx + 1 :], start=out_write_idx + 1)
            if ev == "stdout:flush"
        )
        redraw_idx = next(
            i
            for i, (ev, data) in enumerate(
                emit_events[out_flush_idx + 1 :], start=out_flush_idx + 1
            )
            if ev == "stderr:write" and "WORKING:" in _strip_sgr(data)
        )
        redraw_flush_idx = next(
            i
            for i, (ev, _) in enumerate(emit_events[redraw_idx + 1 :], start=redraw_idx + 1)
            if ev == "stderr:flush"
        )
        assert (
            erase_idx
            < erase_flush_idx
            < out_write_idx
            < out_flush_idx
            < redraw_idx
            < redraw_flush_idx
        )

        with live_card.paused():
            live_card.emit("nested line", stream=out)

        with pytest.raises(RuntimeError, match="boom"), live_card.paused():
            raise RuntimeError("boom")

        card.finish("PASS", message="continue to review", body=("✓ 14 passed · 0 failed",))

    assert live_card.current() is None
    assert out.text() == "PASS lint: clean\nnested line\n"
    err_text = err.text()
    assert CURSOR_UP.search(err_text)
    assert "/[^_^]\\  ,^" in _strip_sgr(err_text)
    assert "| |   | |" in _strip_sgr(err_text)
    assert "/ \\   / \\" in _strip_sgr(err_text)
    assert "/  \\   \\  \\" in _strip_sgr(err_text)
    for raw_line in err_text.splitlines():
        cleaned = CURSOR_UP.sub("", raw_line)
        assert live_card.visible_width(cleaned) <= 40

    ascii_err = _RecordingStream(tty=True, enc="ascii", label="stderr")
    with live_card.LiveCard(
        "Setup",
        "feat/very-long-ascii-branch",
        message="scanning repository manifests and scripts",
        stream=ascii_err,
        env=TRUECOLOR_ENV,
        interval=0.05,
    ) as ascii_card:
        ascii_card.finish("OK", message="run check-freshness")
    ascii_text = ascii_err.text()
    ascii_text.encode("ascii")
    for raw_line in ascii_text.splitlines():
        assert live_card.visible_width(CURSOR_UP.sub("", raw_line)) <= 40

    for exc_cls in (ValueError, KeyboardInterrupt):
        abort_err = _RecordingStream(tty=True, enc="utf-8", label="stderr")
        worker_ref: threading.Thread | None = None
        with (
            pytest.raises(exc_cls),
            live_card.LiveCard(
                "Gate",
                "feat/x",
                message="aborting",
                stream=abort_err,
                env=TRUECOLOR_ENV,
                interval=0.05,
            ),
        ):
            worker_ref = next(
                (t for t in threading.enumerate() if t.name == "gauntlet-live-card"), None
            )
            assert worker_ref is not None
            raise exc_cls("stop")
        assert live_card.current() is None
        assert worker_ref is not None
        assert not worker_ref.is_alive()
        assert CURSOR_UP.search(abort_err.text())


def test_s5_live_card_activates_only_for_hybrid_and_box_coloured_ttys() -> None:
    tty = _RecordingStream(tty=True)
    pipe = _RecordingStream(tty=False)

    assert live_card.active(tty, env={"TERM": "xterm"}) is True
    assert live_card.active(tty, env={"TERM": "xterm", "GAUNTLET_STYLE": "hybrid"}) is True
    assert live_card.active(tty, env={"TERM": "xterm", "GAUNTLET_STYLE": "box"}) is True
    assert live_card.active(tty, env={"TERM": "xterm", "GAUNTLET_STYLE": "mascot"}) is False
    assert live_card.active(tty, env={"TERM": "xterm", "GAUNTLET_STYLE": "plain"}) is False
    assert live_card.active(tty, as_json=True, env={"TERM": "xterm"}) is False
    assert live_card.active(tty, env={"TERM": "xterm", "NO_COLOR": "1"}) is False
    assert live_card.active(tty, env={"TERM": "dumb"}) is False
    assert live_card.active(pipe, env={"TERM": "xterm"}) is False

    inactive_cases = (
        (pipe, False, {"TERM": "xterm"}),
        (tty, True, {"TERM": "xterm"}),
        (tty, False, {"TERM": "xterm", "NO_COLOR": "1"}),
        (tty, False, {"TERM": "dumb"}),
        (tty, False, {"TERM": "xterm", "GAUNTLET_STYLE": "plain"}),
        (tty, False, {"TERM": "xterm", "GAUNTLET_STYLE": "mascot"}),
    )
    for stream, as_json, env in inactive_cases:
        err = _RecordingStream(tty=stream.isatty(), enc="utf-8", label="stderr")
        out = _RecordingStream(tty=False, enc="utf-8", label="stdout")
        with live_card.LiveCard(
            "Gate", "feat/x", stream=err, as_json=as_json, env=env, interval=0.05
        ) as card:
            assert card.is_active is False
            assert live_card.current() is None
            assert not any(t.name == "gauntlet-live-card" for t in threading.enumerate())
            live_card.update("still inactive")
            live_card.emit("plain output", stream=out)
            card.finish("PASS", message="done")
        assert err.text() == ""
        assert "\x1b[" not in out.text()
        assert out.text() == "plain output\n"
