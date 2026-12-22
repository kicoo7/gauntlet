"""Live-updating Armored Cat-Knight card on stderr (stdlib + `gauntlet.core.brand` only)."""

import os
import re
import shutil
import sys
import threading
import time
import unicodedata
from collections.abc import Generator, Mapping, Sequence
from contextlib import contextmanager
from contextvars import ContextVar, Token
from typing import TextIO

from gauntlet.core import brand

LIVE_STYLES = ("hybrid", "box")
INTERVAL = 0.15
_ANSI_RE = re.compile(r"(\x1b\[[0-9;]*m)")
_CURRENT: ContextVar["LiveCard | None"] = ContextVar("gauntlet_live_card", default=None)


def active(
    stream: TextIO | None = None, *, as_json: bool = False, env: Mapping[str, str] = os.environ
) -> bool:
    """True only for coloured TTYs in `hybrid` or `box` style."""
    return (
        brand.coloured(sys.stderr if stream is None else stream, as_json, env)
        and brand.style(env) in LIVE_STYLES
    )


def _char_width(ch: str) -> int:
    if unicodedata.category(ch) in ("Mn", "Me", "Cf"):
        return 0
    return 2 if unicodedata.east_asian_width(ch) in ("W", "F") or ord(ch) >= 0x1F300 else 1


def visible_width(text: str) -> int:
    """Display column width of `text`, excluding ANSI SGR escape sequences."""
    return sum(_char_width(ch) for ch in _ANSI_RE.sub("", text))


def _take_visible(chunk: str, remaining: int) -> tuple[str, int]:
    out: list[str] = []
    for ch in chunk:
        width = _char_width(ch)
        if width > remaining:
            return "".join(out), 0
        out.append(ch)
        remaining -= width
    return "".join(out), remaining


def _clamp_tokens(line: str, limit: int) -> str:
    parts: list[str] = []
    remaining, ansi_open = limit, False
    for idx, token in enumerate(_ANSI_RE.split(line)):
        if idx % 2 == 1:
            ansi_open = token != brand.RESET
            parts.append(token)
        else:
            piece, remaining = _take_visible(token, remaining)
            parts.append(piece)
            if remaining == 0:
                break
    return "".join((*parts, brand.RESET)) if ansi_open else "".join(parts)


def clamp_line(line: str, width: int) -> str:
    """Clamp `line` to at most `width` visible columns, preserving ANSI SGR and closing reset."""
    limit = max(1, width)
    return line if visible_width(line) <= limit else _clamp_tokens(line, limit)


class LiveCard:
    """Fixed-height galloping Cat-Knight card on stderr that morphs in place on finish."""

    def __init__(
        self,
        phase: str,
        place: str = "",
        *,
        message: str = "Working",
        body: Sequence[str] = (),
        stream: TextIO | None = None,
        as_json: bool = False,
        env: Mapping[str, str] = os.environ,
        interval: float = INTERVAL,
    ) -> None:
        self._phase, self._place, self._message = phase, place, message
        self._body: tuple[str, ...] = tuple(body)
        self._stream = sys.stderr if stream is None else stream
        self._env, self._interval = env, interval
        self._active = active(self._stream, as_json=as_json, env=env)
        self._with_mascot = brand.style(env) != "box"
        self._lock, self._stop = threading.RLock(), threading.Event()
        self._thread: threading.Thread | None = None
        self._token: Token[LiveCard | None] | None = None
        self._started, self._frame, self._drawn_lines, self._pause_depth = 0.0, 0, 0, 0
        self._finished = False

    @property
    def is_active(self) -> bool:
        return self._active

    def __enter__(self) -> "LiveCard":
        if self._active:
            self._started, self._token = time.monotonic(), _CURRENT.set(self)
            with self._lock:
                self._draw_working_locked()
            self._thread = threading.Thread(
                target=self._loop, name="gauntlet-live-card", daemon=True
            )
            self._thread.start()
        return self

    def __exit__(
        self, exc_type: type[BaseException] | None, exc: BaseException | None, tb: object
    ) -> None:
        if not self._active:
            return
        try:
            self._stop_worker()
            with self._lock:
                if not self._finished:
                    self._finished = True
                    self._erase_locked()
        finally:
            if self._token is not None:
                _CURRENT.reset(self._token)
                self._token = None

    def _stop_worker(self) -> None:
        self._stop.set()
        thread = self._thread
        if thread is not None:
            thread.join(timeout=1.0)
            self._thread = None

    def _loop(self) -> None:
        while not self._stop.wait(self._interval):
            with self._lock:
                if not self._finished and self._pause_depth == 0:
                    self._frame += 1
                    self._draw_working_locked()

    def _erase_locked(self) -> None:
        if self._drawn_lines > 0:
            self._stream.write(f"\x1b[{self._drawn_lines}A\x1b[J")
            self._stream.flush()
            self._drawn_lines = 0

    def _render_locked(
        self, verdict: str, msg: str, body: Sequence[str], elapsed: float | None, phase: str | None
    ) -> None:
        block = brand.speech_bubble(
            self._phase if phase is None else phase,
            self._place,
            verdict=verdict,
            message=msg,
            body=body,
            elapsed=elapsed,
            frame=self._frame,
            with_mascot=self._with_mascot,
            on=True,
            env=self._env,
        )
        cols = shutil.get_terminal_size((80, 24)).columns
        lines = [clamp_line(line, cols) for line in brand.fit(block, self._stream).splitlines()]
        prefix = f"\x1b[{self._drawn_lines}A\x1b[J" if self._drawn_lines > 0 else ""
        self._stream.write(prefix + "\n".join(lines) + "\n")
        self._stream.flush()
        self._drawn_lines = len(lines)

    def _draw_working_locked(self) -> None:
        elapsed = max(0.0, time.monotonic() - self._started)
        self._render_locked("WORKING", self._message, self._body, elapsed, None)

    def _apply_update(self, message: str | None, body: Sequence[str] | None) -> None:
        if message is not None:
            self._message = message
        if body is not None:
            self._body = tuple(body)
        if self._pause_depth == 0:
            self._draw_working_locked()

    def update(self, message: str | None = None, *, body: Sequence[str] | None = None) -> None:
        if self._active:
            with self._lock:
                if not self._finished:
                    self._apply_update(message, body)

    def _should_toggle(self) -> bool:
        return self._pause_depth == 0 and not self._finished

    @contextmanager
    def paused(self) -> Generator[None]:
        if not self._active:
            yield
            return
        with self._lock:
            if self._should_toggle():
                self._erase_locked()
            self._pause_depth += 1
            try:
                yield
            finally:
                self._pause_depth -= 1
                if self._should_toggle():
                    self._draw_working_locked()

    def finish(
        self,
        verdict: str,
        *,
        message: str = "",
        body: Sequence[str] | None = None,
        phase: str | None = None,
    ) -> None:
        if not self._active:
            return
        self._stop_worker()
        with self._lock:
            if not self._finished:
                self._finished = True
                final_body = self._body if body is None else tuple(body)
                self._render_locked(verdict, message, final_body, None, phase)


def current() -> LiveCard | None:
    return _CURRENT.get()


def update(message: str | None = None, *, body: Sequence[str] | None = None) -> None:
    if (card := _CURRENT.get()) is not None:
        card.update(message, body=body)


@contextmanager
def paused() -> Generator[None]:
    if (card := _CURRENT.get()) is None:
        yield
        return
    with card.paused():
        yield


def emit(text: str, *, stream: TextIO | None = None, end: str = "\n") -> None:
    target = sys.stdout if stream is None else stream
    with paused():
        target.write(f"{text}{end}")
        target.flush()
