"""Failure log sanitization, secret redaction, and error-prioritized bounded excerpting."""

import re
from collections.abc import Sequence

from gauntlet.core.errors import UsageError
from gauntlet.gate.static import secret_scan

DEFAULT_MAX_LINES = 60
MAX_LINE_CHARS = 500

_OSC_RE = re.compile(r"\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)")
_CSI_RE = re.compile(r"\x1b\[[0-?]*[ -/]*[@-~]")
_PEM_BEGIN_RE = re.compile(r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY(?: BLOCK)?-----")
_PEM_END_RE = re.compile(r"-----END [A-Z0-9 ]*PRIVATE KEY(?: BLOCK)?-----")
_EMBEDDED_GH_RE = re.compile(r"gh[pousr]_[A-Za-z0-9]{36}|github_pat_[A-Za-z0-9_]{60,}")
_ERROR_LINE_RE = re.compile(
    r"(?:^|\t|\dZ\s+)E\s+"
    r"|##\[error\]"
    r"|\b(?:FAIL|ERROR|Traceback|AssertionError|SyntaxError|TypeError)"
    r"|Exception\b"
    r"|\bpanic:"
)


def _collapse_cr(line: str) -> str:
    parts = [part for part in line.split("\r") if part]
    return parts[-1] if parts else ""


def strip_ansi(text: str) -> str:
    """Remove leading UTF-8 BOM, ANSI OSC/CSI escapes, and inline carriage-return overwrites."""
    cleaned = text.removeprefix("\ufeff")
    cleaned = _OSC_RE.sub("", cleaned)
    cleaned = _CSI_RE.sub("", cleaned)
    cleaned = cleaned.replace("\r\n", "\n")
    return "\n".join(_collapse_cr(line) for line in cleaned.split("\n"))


def _cap_line(line: str) -> str:
    if len(line) <= MAX_LINE_CHARS:
        return line
    return line[: MAX_LINE_CHARS - 3] + "..."


def _pem_stays_open(line: str) -> bool:
    ends = list(_PEM_END_RE.finditer(line))
    if not ends:
        return True
    return _PEM_BEGIN_RE.search(line, ends[-1].end()) is not None


def _redact_line(line: str, in_pem: bool) -> tuple[str, bool]:
    if in_pem or _PEM_BEGIN_RE.search(line) is not None:
        return secret_scan.REDACTED, _pem_stays_open(line)
    redacted = _EMBEDDED_GH_RE.sub(secret_scan.REDACTED, secret_scan.redact_secrets(line))
    return _cap_line(redacted), False


def redact_lines(lines: Sequence[str]) -> list[str]:
    """Redact secrets and PEM blocks fail-closed, then cap each line to MAX_LINE_CHARS."""
    out: list[str] = []
    in_pem = False
    for line in lines:
        cleaned, in_pem = _redact_line(line, in_pem)
        out.append(cleaned)
    return out


def sanitize_text(text: str) -> str:
    """Strip BOM/ANSI/CR and redact secrets and PEM blocks from arbitrary text or stderr."""
    return "\n".join(redact_lines(strip_ansi(text).split("\n")))


def _validate_max_lines(max_lines: int) -> None:
    if isinstance(max_lines, bool) or max_lines < 1:
        raise UsageError(
            f"max_lines must be a positive integer, got {max_lines!r}",
            "pass a positive integer such as --max-lines 60",
        )


def _fill_preceding(selected: set[int], start: int, limit: int) -> None:
    idx = start - 1
    while idx >= 0 and len(selected) < limit:
        selected.add(idx)
        idx -= 1


def _select_indices(lines: Sequence[str], max_lines: int) -> list[int]:
    total = len(lines)
    tail_budget = max(1, max_lines // 3)
    tail_start = total - tail_budget
    selected = set(range(tail_start, total))
    remaining = max_lines - tail_budget
    if remaining > 0:
        errors = [i for i in range(tail_start) if _ERROR_LINE_RE.search(lines[i])]
        picked = errors[-remaining:]
        selected.update(picked)
        if picked:
            _fill_preceding(selected, picked[-1], max_lines)
        _fill_preceding(selected, tail_start, max_lines)
    return sorted(selected)


def excerpt_log(raw: str, max_lines: int = DEFAULT_MAX_LINES) -> tuple[tuple[str, ...], bool, int]:
    """Sanitize raw CI logs and bound them to max_lines in chronological order."""
    _validate_max_lines(max_lines)
    sanitized = redact_lines(strip_ansi(raw).splitlines())
    total = len(sanitized)
    if total <= max_lines:
        return tuple(sanitized), False, total
    chosen = _select_indices(sanitized, max_lines)
    return tuple(sanitized[i] for i in chosen), True, total
