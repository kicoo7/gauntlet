import pytest

from gauntlet.ci import logs
from gauntlet.core.errors import UsageError

# Assemble test credentials from parts so no literal line looks like a real secret.
_GH_TOKEN = "ghp_" + "a1B2c3D4e5F6g7H8i9J0k1L2m3N4o5P6q7R8"
_BEARER_SECRET = "9z8y7x6w" + "5v4u3t2s1r0q9p8o7n6m"
_PEM_RSA_BEGIN = "-----BEGIN " + "RSA PRIVATE KEY-----"
_PEM_RSA_END = "-----END " + "RSA PRIVATE KEY-----"
_PEM_OPENSSH_BEGIN = "-----BEGIN " + "OPENSSH PRIVATE KEY-----"
_PEM_OPENSSH_END = "-----END " + "OPENSSH PRIVATE KEY-----"
_PEM_GENERIC_BEGIN = "-----BEGIN " + "PRIVATE KEY-----"
_PEM_BODY = "MIIEvQIBADANBgkqhkiG9w0" + "BAQEFAASCBKcwggSj"


def test_s10_log_sanitizer_strips_bom_ansi_cr_and_redacts_secrets_and_pem_fail_closed() -> None:
    straddle_line = "a" * 485 + _GH_TOKEN + "z" * 175
    tail_secret_line = "b" * 650 + _GH_TOKEN + "y" * 10
    assert len(straddle_line) == 700
    assert len(tail_secret_line) == 700

    raw = (
        "\ufeff"
        "\x1b[31m2026-01-01T00:00:01Z step start\x1b[0m\r\n"
        "\x1b]8;;https://ci.invalid/run/1\x07bel-link\x1b]8;;\x07 and "
        "\x1b]8;;https://ci.invalid/run/2\x1b\\st-link\x1b]8;;\x1b\\\r\n"
        "downloading 10%\rdownloading 50%\rdownloading 100%\r\n"
        f"token line: {_GH_TOKEN}\r\n"
        f"Authorization: Bearer {_BEARER_SECRET}\r\n"
        f"job\t2026-01-01T00:00:02Z {_PEM_RSA_BEGIN} {_PEM_BODY} {_PEM_RSA_END}\r\n"
        "after-single-line-pem stays visible\r\n"
        f"{straddle_line}\r\n"
        f"{tail_secret_line}\r\n"
        f"job\t2026-01-01T00:00:03Z {_PEM_GENERIC_BEGIN}\r\n"
        f"job\t2026-01-01T00:00:04Z {_PEM_BODY}\r\n"
        "job\t2026-01-01T00:00:05Z trailing line inside unterminated pem\r\n"
    )

    lines, truncated, total = logs.excerpt_log(raw, max_lines=60)

    assert truncated is False
    assert total == 12
    assert len(lines) == 12
    assert lines[0] == "2026-01-01T00:00:01Z step start"
    assert not lines[0].startswith("\ufeff")
    assert lines[1] == "bel-link and st-link"
    assert lines[2] == "downloading 100%"
    assert lines[3] == "token line: [redacted]"
    assert lines[4] == "Authorization: Bearer [redacted]"
    assert lines[5] == "[redacted]"
    assert lines[6] == "after-single-line-pem stays visible"
    assert len(lines[7]) == logs.MAX_LINE_CHARS
    assert "[redacted]" in lines[7]
    assert len(lines[8]) == logs.MAX_LINE_CHARS
    assert lines[9] == "[redacted]"
    assert lines[10] == "[redacted]"
    assert lines[11] == "[redacted]"

    joined = "\n".join(lines)
    assert "\x1b" not in joined
    assert "\x07" not in joined
    assert "\r" not in joined
    assert _GH_TOKEN not in joined
    assert _GH_TOKEN[:12] not in joined
    assert _BEARER_SECRET not in joined
    assert _PEM_BODY not in joined
    assert "trailing line inside unterminated pem" not in joined

    sanitized = logs.sanitize_text(
        "\ufeff\x1b[33mgh: failed with "
        f"Bearer {_BEARER_SECRET}\x1b[0m\r\n"
        f"{_PEM_OPENSSH_BEGIN}\r\n"
        f"{_PEM_BODY}\r\n"
        f"{_PEM_OPENSSH_END}\r\n"
        "done"
    )
    assert sanitized == (
        "gh: failed with Bearer [redacted]\n[redacted]\n[redacted]\n[redacted]\ndone"
    )
    assert _BEARER_SECRET not in sanitized
    assert _PEM_BODY not in sanitized


def test_s11_bounded_log_excerpting_preserves_pytest_errors_and_tail_in_order() -> None:
    raw_lines = [f"job\t2026-01-01T00:00:{i:02d}.0000000Z info line {i}" for i in range(120)]
    raw_lines[34] = "job\t2026-01-01T00:00:34.1234567Z E   AssertionError: expected 42"
    raw_lines[35] = "job\t2026-01-01T00:00:35.1234567Z FAILED tests/unit/test_demo.py::test_val"
    raw_lines[118] = "job\t2026-01-01T00:01:58.0000000Z summary: 1 failed, 99 passed"
    raw_lines[119] = "job\t2026-01-01T00:01:59.0000000Z exit status 1"
    raw = "\n".join(raw_lines) + "\n"

    lines, truncated, total = logs.excerpt_log(raw, max_lines=20)

    assert truncated is True
    assert total == 120
    assert len(lines) == 20
    assert raw_lines[34] in lines
    assert raw_lines[35] in lines
    for tail_line in raw_lines[-6:]:
        assert tail_line in lines

    positions = [raw_lines.index(line) for line in lines]
    assert positions == sorted(positions)
    assert len(set(positions)) == len(positions)

    for bad_limit in (0, -1, True, False):
        with pytest.raises(UsageError):
            logs.excerpt_log(raw, max_lines=bad_limit)


def test_strip_ansi_handles_empty_cr_trailing_cr_and_plain_text() -> None:
    assert logs.strip_ansi("") == ""
    assert logs.strip_ansi("plain\nline") == "plain\nline"
    assert logs.strip_ansi("progress 80%\r") == "progress 80%"
    assert logs.strip_ansi("\r\r") == ""
    assert logs.strip_ansi("10%\r\x1b[0m") == "10%"


def test_redact_lines_handles_closed_multiline_pem_malformed_end_before_begin_and_exact_cap() -> (
    None
):
    exact_500 = "x" * logs.MAX_LINE_CHARS
    over_500 = "x" * (logs.MAX_LINE_CHARS + 1)
    result = logs.redact_lines(
        [
            exact_500,
            over_500,
            f"2026-01-01T00:00:00Z {_PEM_OPENSSH_BEGIN}",
            f"2026-01-01T00:00:01Z {_PEM_BODY}",
            f"2026-01-01T00:00:02Z {_PEM_OPENSSH_END}",
            "visible after closed multiline pem",
            f"{_PEM_RSA_END} {_PEM_RSA_BEGIN}",
            "masked because begin came after end",
        ]
    )
    assert result[0] == exact_500
    assert len(result[1]) == logs.MAX_LINE_CHARS
    assert result[1].endswith("...")
    assert result[2] == "[redacted]"
    assert result[3] == "[redacted]"
    assert result[4] == "[redacted]"
    assert result[5] == "visible after closed multiline pem"
    assert result[6] == "[redacted]"
    assert result[7] == "[redacted]"


def test_excerpt_log_constants_and_boundary_cases() -> None:
    assert logs.DEFAULT_MAX_LINES == 60
    assert logs.MAX_LINE_CHARS == 500
    assert logs.excerpt_log("") == ((), False, 0)

    short = "line 0\nline 1\nline 2"
    assert logs.excerpt_log(short, max_lines=3) == (("line 0", "line 1", "line 2"), False, 3)

    # max_lines=1 keeps only the final line.
    lines_one, trunc_one, total_one = logs.excerpt_log(short, max_lines=1)
    assert (lines_one, trunc_one, total_one) == (("line 2",), True, 3)

    # No error lines falls back to the last max_lines lines in order.
    plain = [f"info {i}" for i in range(30)]
    no_err_lines, no_err_trunc, no_err_total = logs.excerpt_log("\n".join(plain), max_lines=10)
    assert no_err_trunc is True
    assert no_err_total == 30
    assert no_err_lines == tuple(plain[-10:])

    # Error near line 1 fills preceding context down to index 0, then fills before tail.
    early = [f"info {i}" for i in range(30)]
    early[1] = "ERROR: boom early"
    early_lines, early_trunc, early_total = logs.excerpt_log("\n".join(early), max_lines=9)
    assert early_trunc is True
    assert early_total == 30
    assert len(early_lines) == 9
    assert early[0] in early_lines
    assert early[1] in early_lines
    assert early[-3:] == list(early_lines[-3:])

    # More error lines than remaining budget keeps the latest error lines plus tail.
    many_err = [f"ERROR: item {i}" for i in range(25)] + [f"tail {i}" for i in range(5)]
    many_lines, many_trunc, many_total = logs.excerpt_log("\n".join(many_err), max_lines=9)
    assert many_trunc is True
    assert many_total == 30
    assert len(many_lines) == 9
    # tail_budget = max(1, 9 // 3) = 3 -> last 3 lines; remaining = 6 -> latest 6 errors.
    assert many_lines == tuple(many_err[19:25] + many_err[-3:])


@pytest.mark.parametrize(
    "error_line",
    [
        "E   assert 1 == 2",
        "job\tE   assert 1 == 2",
        "2026-01-01T00:00:00Z E   assert 1 == 2",
        "FAIL: test_x",
        "ERROR: failed",
        "Traceback (most recent call last):",
        "AssertionError: bad",
        "Exception: boom",
        "SyntaxError: invalid",
        "TypeError: wrong type",
        "panic: runtime error",
        "##[error]Process completed with exit code 1.",
    ],
)
def test_excerpt_log_prioritizes_all_supported_error_markers(error_line: str) -> None:
    raw_lines = [f"info {i}" for i in range(40)]
    raw_lines[5] = error_line
    # Mid-line "E " should not outrank the real error or count as a pytest E line.
    raw_lines[20] = "step E completed successfully"

    lines, truncated, total = logs.excerpt_log("\n".join(raw_lines), max_lines=6)

    assert truncated is True
    assert total == 40
    assert error_line in lines
    assert raw_lines[20] not in lines
