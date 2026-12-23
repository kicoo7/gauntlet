"""The check of a review's findings: a reviewer that reports a bug must quote a line the branch
added, so a bug in a line that does not exist is caught before anyone works on it.

The review is read from `.gauntlet/review.json`, a local file that is never committed:

    {"missingScenarios": ["S2"], "bugs": [{"file": "src/cart.ts", "line": 12, "quote": "..."}]}
"""

import json
from collections.abc import Mapping, Sequence
from typing import cast

from gauntlet.core import git_ops
from gauntlet.gate.gate_checks import Result
from gauntlet.gate.testing import anticheat
from gauntlet.gate.testing.anticheat import Scope, many

NAME = "review-quotes"
REVIEW_FILE = ".gauntlet/review.json"
PART_LENGTH = 20
SHOWN = 80

type _Bug = Mapping[str, object]


def _bugs(text: str) -> list[_Bug]:
    """The bugs of a review. Raises ValueError when the text is no review."""
    review = cast(object, json.loads(text))
    bugs = cast(dict[str, object], review).get("bugs") if isinstance(review, dict) else None
    if not isinstance(bugs, list):
        raise ValueError("it must hold one JSON object with a list 'bugs'")
    found = cast(list[object], bugs)
    if not all(isinstance(bug, dict) for bug in found):
        raise ValueError("every bug must be a JSON object")
    return cast(list[_Bug], found)


def _added_lines(scope: Scope) -> dict[str, list[str]]:
    """{changed file: the lines the branch added to it, each without the space around it}."""
    context = scope.context
    ranges = git_ops.changed_lines(context.root, context.base)
    added: dict[str, list[str]] = {}
    for name in context.changed:
        lines = (anticheat.plain_text(context.root / name) or "").split("\n")
        spans = ranges.get(name, [])
        added[name] = [line.strip() for first, last in spans for line in lines[first - 1 : last]]
    return added


def _quoted(quote: str, lines: Sequence[str]) -> bool:
    if quote in lines:
        return True
    return len(quote) >= PART_LENGTH and any(quote in line for line in lines)


def _problem(bug: _Bug, added: Mapping[str, Sequence[str]]) -> str | None:
    file, quote = bug.get("file"), bug.get("quote")
    if not isinstance(file, str) or not isinstance(quote, str) or not quote.strip():
        return "a bug without a file or a quote"
    name = file.removeprefix("./")
    where = f"{name}:{bug['line']}" if "line" in bug else name
    if name not in added:
        return f"{where}: {name} is not a changed file"
    if _quoted(quote.strip(), added[name]):
        return None
    return f'{where}: "{quote.strip()[:SHOWN]}" is not a line the branch added to {name}'


def check(scope: Scope) -> Result:
    """Every bug of the review quotes a line the branch added to the file it names: the whole
    line without the space around it, or at least 20 characters in a row of one line."""
    path = scope.context.root / REVIEW_FILE
    if not path.is_file():
        return Result(NAME, "fail", f"no {REVIEW_FILE}")
    try:
        bugs = _bugs(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as error:
        return Result(NAME, "fail", f"{REVIEW_FILE} cannot be read as a review: {error}")
    added = _added_lines(scope)
    problems = [problem for bug in bugs if (problem := _problem(bug, added))]
    if problems:
        count, found = f"{len(problems)} of {many(len(bugs), 'bug')}", "; ".join(problems)
        return Result(NAME, "fail", f"{count} without a quote of a changed line: {found}")
    return Result(NAME, "pass", f"{many(len(bugs), 'bug')}, all quote a changed line")
