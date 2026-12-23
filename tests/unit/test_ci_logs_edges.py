import pytest

from gauntlet.ci import logs
from gauntlet.core.errors import UsageError

_PGP_BEGIN = "-----BEGIN " + "PGP PRIVATE KEY BLOCK-----"
_PGP_END = "-----END " + "PGP PRIVATE KEY BLOCK-----"
_RSA_BEGIN = "-----BEGIN " + "RSA PRIVATE KEY-----"
_RSA_END = "-----END " + "RSA PRIVATE KEY-----"
_PEM_BODY = "MIIEvQIBADANBgkqhkiG9w0" + "BAQEFAASCBKcwggSj"
_GH_PAT = "github_" + "pat_" + "a1B2c3D4e5" * 7


def test_excerpt_log_max_lines_one_with_errors_keeps_only_last_line() -> None:
    raw = "ERROR: first\nFAIL: second\nfinal tail"
    lines, truncated, total = logs.excerpt_log(raw, max_lines=1)
    assert lines == ("final tail",)
    assert truncated is True
    assert total == 3


def test_excerpt_log_max_lines_two_keeps_latest_error_and_last_line() -> None:
    raw = "ERROR: older\nERROR: newer\nmiddle\nfinal tail"
    lines, truncated, total = logs.excerpt_log(raw, max_lines=2)
    assert lines == ("ERROR: newer", "final tail")
    assert truncated is True
    assert total == 4


def test_excerpt_log_error_at_index_zero_falls_back_to_pre_tail_context() -> None:
    raw_lines = [f"info {i}" for i in range(20)]
    raw_lines[0] = "ERROR: at start"
    lines, truncated, total = logs.excerpt_log("\n".join(raw_lines), max_lines=6)
    assert truncated is True
    assert total == 20
    assert lines == (raw_lines[0], *raw_lines[-5:])


def test_cap_line_exact_prefix_and_ellipsis() -> None:
    long_line = "q" * 520
    result = logs.redact_lines([long_line])
    assert result == ["q" * (logs.MAX_LINE_CHARS - 3) + "..."]


def test_pgp_pem_block_redacted_and_closed_cleanly() -> None:
    result = logs.redact_lines(
        [
            f"step\t{_PGP_BEGIN}",
            f"step\t{_PEM_BODY}",
            f"step\t{_PGP_END}",
            "after pgp",
        ]
    )
    assert result == ["[redacted]", "[redacted]", "[redacted]", "after pgp"]


def test_pem_in_pem_end_followed_by_begin_keeps_second_key_redacted() -> None:
    result = logs.redact_lines(
        [
            _RSA_BEGIN,
            _PEM_BODY,
            f"{_RSA_END}{_RSA_BEGIN}",
            f"key2 body {_PEM_BODY}",
            _RSA_END,
            "after second key",
        ]
    )
    assert result == [
        "[redacted]",
        "[redacted]",
        "[redacted]",
        "[redacted]",
        "[redacted]",
        "after second key",
    ]


def test_pem_begin_end_begin_on_same_line_keeps_second_key_redacted() -> None:
    result = logs.redact_lines(
        [
            f"{_RSA_BEGIN} {_PEM_BODY} {_RSA_END} {_RSA_BEGIN}",
            f"key2 body {_PEM_BODY}",
            _RSA_END,
            "after reopened key",
        ]
    )
    assert result == ["[redacted]", "[redacted]", "[redacted]", "after reopened key"]


def test_pem_begin_end_begin_end_on_same_line_closes_cleanly() -> None:
    result = logs.redact_lines(
        [
            f"{_RSA_BEGIN} {_PEM_BODY} {_RSA_END} {_RSA_BEGIN} {_PEM_BODY} {_RSA_END}",
            "visible after two inline keys",
        ]
    )
    assert result == ["[redacted]", "visible after two inline keys"]


def test_embedded_fine_grained_github_pat_straddling_cap_is_redacted() -> None:
    concat_line = "a" * 470 + _GH_PAT + "z" * 100
    spaced_line = "a" * 470 + _GH_PAT + " " + "z" * 100
    result = logs.redact_lines([concat_line, spaced_line])

    assert result[0] == "a" * 470 + "[redacted]"
    assert len(result[1]) == logs.MAX_LINE_CHARS
    assert "[redacted]" in result[1]
    for line in result:
        assert _GH_PAT not in line
        assert _GH_PAT[:16] not in line


def test_invalid_max_lines_error_includes_value_and_next_step() -> None:
    with pytest.raises(UsageError, match="0") as exc_info:
        logs.excerpt_log("hello", max_lines=0)
    assert "--max-lines" in exc_info.value.next_step
