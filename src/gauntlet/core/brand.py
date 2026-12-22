"""The Gauntlet banner, `[GAUNTLET | <role> | <branch> · Part n/total · <phase>]`, which
names who wrote the text that follows it, and the colours of the words the CLI prints on a
terminal. It writes the ANSI codes by hand and imports nothing from gauntlet."""

import os
from collections.abc import Mapping
from typing import NamedTuple, TextIO

SEPARATOR = " · "
GREEN = "\x1b[32m"
RED = "\x1b[31m"
YELLOW = "\x1b[33m"
CYAN = "\x1b[36m"
MAGENTA = "\x1b[35m"
BLUE = "\x1b[34m"
DIM_YELLOW = "\x1b[2;33m"
RESET = "\x1b[0m"

ROLE_COLOURS: dict[str, str] = {
    "Planner": CYAN,
    "Plan Reviewer": MAGENTA,
    "Coder": GREEN,
    "Code Reviewer": YELLOW,
    "CLI": BLUE,
}

STYLES = ("hybrid", "box", "mascot", "plain")
MASCOT_COMMANDS = ("gate", "retro")

_ASCII_MAP = str.maketrans(
    {
        "·": "-",
        "╭": "+",
        "╮": "+",
        "╰": "+",
        "╯": "+",
        "┬": "+",
        "─": "-",
        "│": "|",
        "╲": "\\",
    }
)


class Role(NamedTuple):
    """How the banner names a role: its name, its phase, and whether it works on one part of
    the plan (True) or on the whole plan (False)."""

    name: str
    phase: str
    per_part: bool


ROLES: dict[str, Role] = {
    "planner": Role("Planner", "Plan", False),
    "plan-reviewer": Role("Plan Reviewer", "Plan Review", False),
    "coder": Role("Coder", "Build", True),
    "code-reviewer": Role("Code Reviewer", "Code Review", True),
}

CLI_PHASES: dict[str, str] = {
    "gate": "Gate",
    "approve": "Approve",
    "lock": "Lock",
    "episode": "Memory",
    "attempt": "Caps",
    "clock": "Caps",
    "sabotage": "Sabotage",
    "retro": "Retro",
    "spike": "Spike",
}

VERDICT_COMMANDS = ("gate", "lock", "sabotage", "retro")

_FAILED = {1: ("FAIL", RED), 3: ("ASK", YELLOW)}


def role(slug: str) -> Role:
    """The role a `receipt record --role` slug names; an unknown slug is its words
    title-cased, works on one part and hands off."""
    return ROLES.get(slug) or Role(slug.replace("-", " ").title(), "Handoff", True)


def banner(role: str, branch: str | None, part: int, total: int | None, phase: str) -> str:
    """The banner line; it leaves the Part segment out when `total` is None."""
    segments = [branch or "no branch"]
    if total is not None:
        segments.append(f"Part {part}/{total}")
    return f"[GAUNTLET | {role} | {SEPARATOR.join([*segments, phase])}]"


def style(env: Mapping[str, str] = os.environ) -> str:
    """The terminal rendering style from GAUNTLET_STYLE; unknown or empty values use hybrid."""
    raw = env.get("GAUNTLET_STYLE", "").strip().lower()
    return raw if raw in STYLES else "hybrid"


def role_colour(name: str) -> str:
    """The ANSI accent colour for a banner role; unknown roles fall back to blue."""
    return ROLE_COLOURS.get(name, BLUE)


def styled(stream: TextIO, as_json: bool) -> bool:
    """Whether the CLI may print its strip on `stream`: a terminal, and not JSON output."""
    return stream.isatty() and not as_json


def coloured(stream: TextIO, as_json: bool, env: Mapping[str, str] = os.environ) -> bool:
    """Whether the CLI may colour what it prints on `stream`: styled, GAUNTLET_STYLE not
    plain, NO_COLOR unset or empty (no-color.org), and a terminal that is not dumb."""
    return (
        styled(stream, as_json)
        and style(env) != "plain"
        and not env.get("NO_COLOR")
        and env.get("TERM") != "dumb"
    )


def paint(word: str, colour: str, on: bool) -> str:
    return f"{colour}{word}{RESET}" if on else word


def header_box(text: str, role_name: str = "CLI", on: bool = True) -> str:
    """A 3-line Unicode box around `text`, accented with `role_name`'s colour when `on`."""
    bar = "─" * (len(text) + 2)
    accent = role_colour(role_name)
    lines = (f"╭{bar}╮", f"│ {text} │", f"╰{bar}╯")
    return "\n".join(paint(line, accent, on) for line in lines)


def open_header(text: str, role_name: str, style_name: str, on: bool) -> str:
    """The opening TTY header: a role-coloured box in hybrid and box styles when colour is on,
    else the single-line banner."""
    if on and style_name in ("hybrid", "box"):
        return header_box(text, role_name, on)
    return text


def mascot(speech: str, word: str, colour: str, on: bool = True) -> str:
    """A compact (4-line) cowsay-style Gauntlet knight speech bubble for milestone verdicts."""
    face = "(^.^)/#" if word == "PASS" else "(!_!)#"
    bar = "─" * (len(speech) + 2)
    top = paint(f"  ╭{bar}╮", colour, on)
    mid = paint(f"  │ {speech} │", colour, on)
    tail = "─" * len(speech)
    bot = paint(f"  ╰─┬{tail}╯", colour, on)
    knight = f"    ╲ {paint(face, colour, on)}"
    return "\n".join((top, mid, bot, knight))


def shows_mascot(command: str, only: str | None, style_name: str, on: bool) -> bool:
    """Whether a TTY run appends the knight mascot: full gate or retro, colour on, and
    hybrid or mascot style."""
    return on and style_name in ("hybrid", "mascot") and command in MASCOT_COMMANDS and not only


def verdict_word(command: str, code: int) -> tuple[str, str]:
    """The word and colour of the result strip. Exit 0 is PASS for a command that checks
    something and OK for one that only records something."""
    if code == 0:
        return ("PASS" if command in VERDICT_COMMANDS else "OK"), GREEN
    return _FAILED.get(code, ("ERROR", RED))


def fit(text: str, stream: TextIO) -> str:
    """`text` with Unicode banner, box, and mascot glyphs swapped for ASCII when `stream`
    cannot encode it."""
    try:
        text.encode(stream.encoding or "ascii")
    except (UnicodeEncodeError, LookupError):
        return text.translate(_ASCII_MAP)
    return text
