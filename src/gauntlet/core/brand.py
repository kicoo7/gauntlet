"""The Gauntlet banner, `[GAUNTLET | <role> | <branch> · Part n/total · <phase>]`, which
names who wrote the text that follows it, and the colours of the words the CLI prints on a
terminal. It writes the ANSI codes by hand and imports nothing from gauntlet."""

import os
from collections.abc import Mapping, Sequence
from functools import cache
from typing import NamedTuple, TextIO

SEPARATOR = " · "
GREEN = "\x1b[32m"
RED = "\x1b[31m"
YELLOW = "\x1b[33m"
CYAN = "\x1b[36m"
MAGENTA = "\x1b[35m"
BLUE = "\x1b[34m"
DIM_YELLOW = "\x1b[2;33m"
VERMILION_TRUECOLOR = "\x1b[1;38;2;238;90;54m"
VERMILION_ANSI = "\x1b[1;91m"
BOLD_CYAN = "\x1b[1;96m"
BOLD_WHITE = "\x1b[1;97m"
BOLD_YELLOW = "\x1b[1;93m"
DIM = "\x1b[2m"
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
_EMOJI_SPEC = (
    "\u2014=-- 🛠=[SETUP] 🛡=[PASS] 🚨=[FAIL] ✋=[ASK] 👉=[NEXT] 🧠=[PLAN] 🔬=[SPIKE] "
    "🧐=[REVIEW] ⚒=[CODE] 🔍=[REVIEW] 📜=[RETRO] 🏆=[TROPHY] 🔒=[LOCK] 📝=[MEM] "
    "⏱=[CAPS] 🧪=[SABOTAGE] 📡=[CI]"
)

ROLE_EMOJIS: dict[str, str] = {
    "Setup": "🛠️",
    "Planner": "🧠",
    "Spike": "🔬",
    "Plan Reviewer": "🧐",
    "Approve": "✋",
    "Coder": "⚒️",
    "Code Reviewer": "🔍",
    "Retro": "📜",
    "CLI": "🛡️",
}
PHASE_EMOJIS: dict[str, str] = {
    **ROLE_EMOJIS,
    "Plan": "🧠",
    "Plan Review": "🧐",
    "Build": "⚒️",
    "Gate": "🛡️",
    "Code Review": "🔍",
    "Trophy": "🏆",
    "Lock": "🔒",
    "Memory": "📝",
    "Caps": "⏱️",
    "Sabotage": "🧪",
    "CI": "📡",
}
_VERDICT_EMOJIS: dict[str, str] = {"FAIL": "🚨", "ERROR": "🚨", "ASK": "✋"}
SPINNER_FRAMES = ("⠋", "⠙", "⠹", "⠸", "⠼", "⠴", "⠦", "⠧", "⠇", "⠏")
_HEADER_VERDICTS = frozenset({"PASS", "FAIL", "ASK", "ERROR"})
_GALLOP_LEGS = ("    / \\   / \\", "    /  \\   \\  \\")
_STAND_LEGS = "    | |   | |"
_CAT_POSES: dict[str, tuple[str, str]] = {
    "WORKING": ("/[•_•]\\  ,^", CYAN),
    "PASS": ("/[^_^]\\  ,^", GREEN),
    "OK": ("/[^_^]\\  ,^", GREEN),
    "ASK": ("/[o_o]\\  ,^", YELLOW),
    "FAIL": ("/[>_<]\\  ,^", RED),
    "ERROR": ("/[>_<]\\  ,^", RED),
}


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
    "init-scan": "Setup",
    "check-freshness": "Setup",
    "record-scan": "Setup",
    "ci": "CI",
}

VERDICT_COMMANDS = ("gate", "lock", "sabotage", "retro", "ci")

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


def accent_vermilion(env: Mapping[str, str] = os.environ) -> str:
    """Bold truecolor Vermilion (#EE5A36) on truecolor/24bit terminals, else bold bright red."""
    colorterm = env.get("COLORTERM", "").strip().lower()
    return VERMILION_TRUECOLOR if colorterm in ("truecolor", "24bit") else VERMILION_ANSI


def role_colour(name: str) -> str:
    """The ANSI accent colour for a banner role; unknown roles fall back to blue."""
    return ROLE_COLOURS.get(name, BLUE)


def role_emoji(name: str) -> str:
    """Signature emoji for a Gauntlet role name or slug; falls back to the shield."""
    return ROLE_EMOJIS.get(name) or ROLE_EMOJIS.get(role(name).name, "🛡️")


def phase_emoji(phase: str, verdict: str = "") -> str:
    """Signature emoji for a phase (or `<Phase>: <only>`) and optional verdict."""
    override = _VERDICT_EMOJIS.get(verdict.upper())
    if override is not None:
        return override
    base = phase.split(":", 1)[0].strip()
    return PHASE_EMOJIS.get(base) or PHASE_EMOJIS.get(base.title(), "🛡️")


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


def cat_knight(
    state: str = "PASS", *, frame: int = 0, on: bool = True, colour: str | None = None
) -> str:
    """4-line Armored Cat-Knight on horseback: 2-frame gallop when WORKING, standing otherwise."""
    key = state.upper()
    face, default_colour = _CAT_POSES.get(key, ("/[>_<]\\  ,^", RED))
    legs = _GALLOP_LEGS[frame % 2] if key == "WORKING" else _STAND_LEGS
    tint = default_colour if colour is None else colour
    lines = ("    /\\_/\\", f"   {face}", "  ~/|=====|_/ )", legs)
    return "\n".join(paint(line, tint, on) for line in lines)


def _bubble_header(phase: str, place: str, state: str, on: bool, env: Mapping[str, str]) -> str:
    emoji = phase_emoji(phase, state)
    title = f"{phase.upper()} {state}" if state in _HEADER_VERDICTS else phase.upper()
    core = paint(f"{emoji}  GAUNTLET · {title}", accent_vermilion(env), on)
    tail = paint(f" ── {place}", DIM, on) if place else ""
    return f"{paint('╭─ ', DIM, on)}{core}{tail}"


def _bubble_divider(state: str, message: str, elapsed: float | None, frame: int, on: bool) -> str:
    if state == "WORKING":
        spin = SPINNER_FRAMES[frame % len(SPINNER_FRAMES)]
        secs = f" ({elapsed:.1f}s)" if elapsed is not None else ""
        return paint(f"├─ {spin} WORKING: {message}{secs}...", BOLD_CYAN, on)
    suffix = f" {message}" if message else ""
    if state == "ASK":
        return paint(f"╠═ 👉 YOUR ACTION:{suffix}", BOLD_YELLOW, on)
    return paint(f"├─ 👉 NEXT:{suffix}", BOLD_WHITE, on)


def speech_bubble(
    phase: str,
    place: str = "",
    *,
    verdict: str = "WORKING",
    message: str = "",
    body: Sequence[str] = (),
    elapsed: float | None = None,
    frame: int = 0,
    with_mascot: bool = True,
    on: bool = True,
    env: Mapping[str, str] = os.environ,
) -> str:
    """Open-right Armored Cat-Knight speech bubble with 3-tier visual hierarchy."""
    state = verdict.upper() or "WORKING"
    lines = [_bubble_header(phase, place, state, on, env)]
    lines.extend(paint(f"│ {item}", DIM, on) for item in body if item)
    lines.append(_bubble_divider(state, message, elapsed, frame, on))
    if not with_mascot:
        return "\n".join((*lines, paint("╰───", DIM, on)))
    return "\n".join((*lines, paint("╰─┬───", DIM, on), cat_knight(state, frame=frame, on=on)))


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


@cache
def _ascii_table() -> dict[int, int | str | None]:
    extra = {k: v for k, _, v in (p.partition("=") for p in _EMOJI_SPEC.split())}
    return (
        _ASCII_MAP
        | str.maketrans("├╠═•✓✗\u2013⠋⠙⠹⠸⠼⠴⠦⠧⠇⠏", "++=*+x-|/-\\|/-\\|/", "\ufe0f")
        | str.maketrans(extra)
    )


def _safe_ascii(text: str, encoding: str) -> str:
    mapped = text.translate(_ascii_table())
    try:
        return mapped.encode(encoding, errors="replace").decode(encoding)
    except LookupError:
        return mapped.encode("ascii", errors="replace").decode("ascii")


def fit(text: str, stream: TextIO) -> str:
    """`text` with Unicode banner, box, and mascot glyphs swapped for ASCII when `stream`
    cannot encode it."""
    encoding = stream.encoding or "ascii"
    try:
        text.encode(encoding)
    except (UnicodeEncodeError, LookupError):
        return _safe_ascii(text, encoding)
    return text
