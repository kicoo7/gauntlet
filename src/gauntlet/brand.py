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
RESET = "\x1b[0m"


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
}

VERDICT_COMMANDS = ("gate", "lock", "sabotage")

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


def styled(stream: TextIO, as_json: bool) -> bool:
    """Whether the CLI may print its strip on `stream`: a terminal, and not JSON output."""
    return stream.isatty() and not as_json


def coloured(stream: TextIO, as_json: bool, env: Mapping[str, str] = os.environ) -> bool:
    """Whether the CLI may colour what it prints on `stream`: styled, NO_COLOR unset or empty
    (no-color.org), and a terminal that is not dumb."""
    return styled(stream, as_json) and not env.get("NO_COLOR") and env.get("TERM") != "dumb"


def paint(word: str, colour: str, on: bool) -> str:
    return f"{colour}{word}{RESET}" if on else word


def verdict_word(command: str, code: int) -> tuple[str, str]:
    """The word and colour of the result strip. Exit 0 is PASS for a command that checks
    something and OK for one that only records something."""
    if code == 0:
        return ("PASS" if command in VERDICT_COMMANDS else "OK"), GREEN
    return _FAILED.get(code, ("ERROR", RED))


def fit(text: str, stream: TextIO) -> str:
    """`text` with each `·` swapped for `-` when `stream` cannot encode it."""
    try:
        "·".encode(stream.encoding or "ascii")
    except (UnicodeEncodeError, LookupError):
        return text.replace("·", "-")
    return text
