import io
import json
import re
import sys
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any

import pytest

from gauntlet import cli
from gauntlet.ci import output as ci_output
from gauntlet.ci import reader as ci_reader
from gauntlet.core import brand
from tests.conftest import Repo, RunCli

# Assemble fake credentials from parts so no literal line looks like a real secret.
_GH_TOKEN = "ghp_" + "a1B2c3D4e5F6g7H8i9J0k1L2m3N4o5P6q7R8"
_ESC = "\x1b["
_ANSI_SGR = re.compile(r"\x1b\[[0-9;]*m")


class _Stream(io.TextIOWrapper):
    """Fake stream with explicit TTY flag and encoding."""

    def __init__(self, *, tty: bool = True, enc: str = "utf-8") -> None:
        self._buf = io.BytesIO()
        super().__init__(self._buf, encoding=enc)
        self._tty = tty

    def isatty(self) -> bool:
        return self._tty

    def text(self) -> str:
        self.flush()
        return self._buf.getvalue().decode(self.encoding)


def _strip_sgr(text: str) -> str:
    return _ANSI_SGR.sub("", text)


def _tty(
    monkeypatch: pytest.MonkeyPatch,
    *,
    term: str = "xterm-256color",
    colorterm: str | None = "truecolor",
    no_color: str | None = None,
    style: str | None = None,
) -> None:
    monkeypatch.setattr(sys.stdout, "isatty", lambda: True)
    monkeypatch.setattr(sys.stderr, "isatty", lambda: True)
    monkeypatch.setenv("TERM", term)
    if colorterm is None:
        monkeypatch.delenv("COLORTERM", raising=False)
    else:
        monkeypatch.setenv("COLORTERM", colorterm)
    if no_color is None:
        monkeypatch.delenv("NO_COLOR", raising=False)
    else:
        monkeypatch.setenv("NO_COLOR", no_color)
    if style is None:
        monkeypatch.delenv("GAUNTLET_STYLE", raising=False)
    else:
        monkeypatch.setenv("GAUNTLET_STYLE", style)


def _piped(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sys.stdout, "isatty", lambda: False)
    monkeypatch.setattr(sys.stderr, "isatty", lambda: False)
    monkeypatch.setenv("TERM", "xterm-256color")
    monkeypatch.delenv("NO_COLOR", raising=False)
    monkeypatch.delenv("GAUNTLET_STYLE", raising=False)


def _pr_payload(
    number: int,
    rollup: object,
    *,
    branch: str = "feat/demo",
    sha: str = "abcdef1234567890",
    title: str = "Demo PR",
) -> str:
    return json.dumps(
        {
            "number": number,
            "title": title,
            "url": f"https://github.com/org/repo/pull/{number}",
            "headRefName": branch,
            "headRefOid": sha,
            "state": "OPEN",
            "statusCheckRollup": rollup,
        }
    )


def _check_run(
    name: str,
    status: str,
    conclusion: str,
    *,
    workflow: str = "CI",
    run_id: int = 501,
    job_id: int = 601,
) -> dict[str, object]:
    return {
        "__typename": "CheckRun",
        "name": name,
        "workflowName": workflow,
        "status": status,
        "conclusion": conclusion,
        "startedAt": "2026-01-01T00:00:00Z",
        "completedAt": "2026-01-01T00:01:00Z" if status == "COMPLETED" else "",
        "detailsUrl": f"https://github.com/org/repo/actions/runs/{run_id}/job/{job_id}",
    }


def _patch_runner(
    monkeypatch: pytest.MonkeyPatch,
    handler: Callable[[tuple[str, ...]], ci_reader.GhResult],
) -> list[tuple[str, ...]]:
    calls: list[tuple[str, ...]] = []

    def _fake(args: Sequence[str], _cwd: Path, _timeout: float = 30.0) -> ci_reader.GhResult:
        argv = tuple(args)
        calls.append(argv)
        return handler(argv)

    monkeypatch.setattr(ci_reader, "default_runner", _fake)
    return calls


def test_s17_ci_cli_flags_validation_and_exit_codes(
    js_repo: Repo, run_cli: RunCli, monkeypatch: pytest.MonkeyPatch
) -> None:
    js_repo.story_branch("feat/demo")
    _piped(monkeypatch)

    # 1. Passing PR -> exit 0
    calls = _patch_runner(
        monkeypatch,
        lambda _argv: ci_reader.GhResult(
            0, _pr_payload(12, [_check_run("test", "COMPLETED", "SUCCESS")]), ""
        ),
    )
    passed = run_cli("ci", cwd=js_repo.root)
    assert passed.code == 0, passed.err
    assert "PASS" in passed.out
    assert "CI / test" in passed.out
    assert calls[-1][-2:] == ("--", "feat/demo")
    assert passed.next_lines

    # 2. Empty rollup (none) -> exit 0
    _patch_runner(
        monkeypatch,
        lambda _argv: ci_reader.GhResult(0, _pr_payload(12, []), ""),
    )
    none_res = run_cli("ci", cwd=js_repo.root)
    assert none_res.code == 0, none_res.err
    assert "NONE" in none_res.out
    assert none_res.next_lines

    # 3. Failing PR with default --logs, explicit --logs + --max-lines, and --no-logs -> exit 1
    long_log = "\n".join(
        [f"2026-01-01T00:00:{i:02d}Z step {i}" for i in range(1, 12)]
        + ["2026-01-01T00:00:20Z E   AssertionError: expected 1 == 2"]
        + ["2026-01-01T00:00:21Z FAILED tests/test_app.py::test_x"]
    )

    def _fail_handler(argv: tuple[str, ...]) -> ci_reader.GhResult:
        if argv[:2] == ("pr", "view"):
            return ci_reader.GhResult(
                0,
                _pr_payload(12, [_check_run("pytest", "COMPLETED", "FAILURE", run_id=501)]),
                "",
            )
        if argv == ("run", "view", "501", "--log-failed"):
            return ci_reader.GhResult(0, long_log, "")
        raise AssertionError(f"unexpected gh call: {argv}")

    fail_calls = _patch_runner(monkeypatch, _fail_handler)
    failed = run_cli("ci", cwd=js_repo.root)
    assert failed.code == 1, failed.err
    assert "FAIL" in failed.out
    assert "AssertionError" in failed.out
    assert ("run", "view", "501", "--log-failed") in fail_calls

    bounded = run_cli("ci", "--logs", "--max-lines", "3", cwd=js_repo.root)
    assert bounded.code == 1, bounded.err
    assert "3 of 13" in bounded.out

    fail_calls.clear()
    no_logs = run_cli("ci", "--no-logs", cwd=js_repo.root)
    assert no_logs.code == 1, no_logs.err
    assert "FAIL" in no_logs.out
    assert "AssertionError" not in no_logs.out
    assert not any(argv[:2] == ("run", "view") for argv in fail_calls)

    # 4. Pending PR -> exit 3 (EXIT_ASK_USER)
    _patch_runner(
        monkeypatch,
        lambda _argv: ci_reader.GhResult(
            0, _pr_payload(12, [_check_run("build", "IN_PROGRESS", "")]), ""
        ),
    )
    pending = run_cli("ci", cwd=js_repo.root)
    assert pending.code == 3, pending.err
    assert "PENDING" in pending.out
    assert pending.next_lines

    # 5. Explicit --pr and --branch targets
    target_calls = _patch_runner(
        monkeypatch,
        lambda argv: ci_reader.GhResult(
            0,
            _pr_payload(
                42,
                [_check_run("lint", "COMPLETED", "SUCCESS")],
                branch="release/1.0" if argv[-1] == "release/1.0" else "feat/pr42",
            ),
            "",
        ),
    )
    by_pr = run_cli("ci", "--pr", "42", cwd=js_repo.root)
    assert by_pr.code == 0, by_pr.err
    assert "PR #42" in by_pr.out
    assert target_calls[-1][-2:] == ("--", "42")

    by_branch = run_cli("ci", "--branch", "release/1.0", cwd=js_repo.root)
    assert by_branch.code == 0, by_branch.err
    assert target_calls[-1][-2:] == ("--", "release/1.0")

    # 6. Invalid flags, non-ASCII digits, abbreviated flags, conflicting flags, and UsageError -> 2
    invalid_cases: tuple[tuple[str, ...], ...] = (
        ("ci", "--pr", "0"),
        ("ci", "--pr", "-5"),
        ("ci", "--pr", "abc"),
        ("ci", "--pr", "\u0662"),
        ("ci", "--max-lines", "0"),
        ("ci", "--max-lines", "\u0662"),
        ("ci", "--logs", "--no-logs"),
        ("ci", "--pr", "42", "--branch", "feat/demo"),
        ("ci", "--no-lo"),
        ("ci", "--max-l", "10"),
        ("ci", "--bra", "feat/demo"),
        ("ci", "--js"),
    )
    for argv in invalid_cases:
        bad = run_cli(*argv, cwd=js_repo.root)
        assert bad.code == 2, f"expected exit 2 for {argv}, got {bad}"

    _patch_runner(
        monkeypatch,
        lambda _argv: ci_reader.GhResult(1, "", f"auth failed with token {_GH_TOKEN}"),
    )
    usage_err = run_cli("ci", cwd=js_repo.root)
    assert usage_err.code == 2
    assert _GH_TOKEN not in usage_err.out + usage_err.err
    assert "[redacted]" in usage_err.err


def test_s18_ci_json_emits_pure_secret_redacted_json_with_zero_banners_or_ansi(
    js_repo: Repo, run_cli: RunCli, monkeypatch: pytest.MonkeyPatch
) -> None:
    js_repo.story_branch("feat/demo")
    _tty(monkeypatch)

    raw_log = (
        "\ufeff"
        "\x1b[31m2026-01-01T00:00:01Z FAIL tests/test_auth.py\x1b[0m\r\n"
        f"2026-01-01T00:00:02Z leaked token={_GH_TOKEN}\r\n"
        "2026-01-01T00:00:03Z E   AssertionError: boom\r\n"
    )

    def _handler(argv: tuple[str, ...]) -> ci_reader.GhResult:
        if argv[:2] == ("pr", "view"):
            return ci_reader.GhResult(
                0,
                _pr_payload(77, [_check_run("pytest", "COMPLETED", "FAILURE", run_id=900)]),
                "",
            )
        if argv == ("run", "view", "900", "--log-failed"):
            return ci_reader.GhResult(0, raw_log, "")
        raise AssertionError(f"unexpected gh call: {argv}")

    _patch_runner(monkeypatch, _handler)
    res = run_cli("ci", "--json", cwd=js_repo.root)

    assert res.code == 1
    data: dict[str, Any] = json.loads(res.out)
    assert isinstance(data, dict)
    assert data["status"] == "fail"
    assert data["counts"] == {"pass": 0, "fail": 1, "pending": 0, "skipped": 0, "total": 1}
    assert len(data["checks"]) == 1
    assert len(data["failure_logs"]) == 1
    joined_lines = "\n".join(data["failure_logs"][0]["lines"])
    assert "[redacted]" in joined_lines
    assert "AssertionError: boom" in joined_lines

    combined = res.out + res.err
    assert _GH_TOKEN not in combined
    assert _ESC not in combined
    assert "[GAUNTLET" not in res.err
    assert "GAUNTLET ·" not in res.err
    assert "╭" not in res.err
    assert "/\\_/\\" not in res.err
    assert "📡" not in res.err
    assert "🚨" not in res.err
    assert res.err.splitlines() == res.next_lines


def test_s19_interactive_tty_renders_cat_knight_live_card_and_non_tty_emits_zero_ansi(
    js_repo: Repo, run_cli: RunCli, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert brand.CLI_PHASES["ci"] == "CI"
    assert brand.PHASE_EMOJIS["CI"] == "📡"
    assert "ci" in brand.VERDICT_COMMANDS
    assert brand.MASCOT_COMMANDS == ("gate", "retro")
    assert brand.verdict_word("ci", 0) == ("PASS", brand.GREEN)
    assert brand.verdict_word("ci", 1) == ("FAIL", brand.RED)
    assert brand.verdict_word("ci", 3) == ("ASK", brand.YELLOW)
    assert brand.verdict_word("ci", 2) == ("ERROR", brand.RED)

    ascii_fit = brand.fit("📡  GAUNTLET · CI PASS", _Stream(tty=True, enc="ascii"))
    assert "[CI]" in ascii_fit
    ascii_fit.encode("ascii")

    js_repo.story_branch("feat/demo")

    # Colour TTY renders Cat-Knight LiveCard + closing bubble for PASS, FAIL, ASK, and ERROR
    _tty(monkeypatch)
    _patch_runner(
        monkeypatch,
        lambda _argv: ci_reader.GhResult(
            0, _pr_payload(5, [_check_run("test", "COMPLETED", "SUCCESS")]), ""
        ),
    )
    tty_pass = run_cli("ci", cwd=js_repo.root)
    assert tty_pass.code == 0, tty_pass.err
    plain_pass_err = _strip_sgr(tty_pass.err)
    assert "GAUNTLET · CI PASS ── feat/demo" in plain_pass_err
    assert "📡" in plain_pass_err
    assert "/[^_^]\\  ,^" in plain_pass_err
    assert _ESC not in tty_pass.out

    _patch_runner(
        monkeypatch,
        lambda _argv: ci_reader.GhResult(
            0, _pr_payload(5, [_check_run("test", "COMPLETED", "FAILURE")]), ""
        ),
    )
    tty_fail = run_cli("ci", "--no-logs", cwd=js_repo.root)
    assert tty_fail.code == 1
    plain_fail_err = _strip_sgr(tty_fail.err)
    assert "GAUNTLET · CI FAIL ── feat/demo" in plain_fail_err
    assert "/[>_<]\\  ,^" in plain_fail_err

    _patch_runner(
        monkeypatch,
        lambda _argv: ci_reader.GhResult(0, _pr_payload(5, [_check_run("test", "QUEUED", "")]), ""),
    )
    tty_ask = run_cli("ci", cwd=js_repo.root)
    assert tty_ask.code == 3
    plain_ask_err = _strip_sgr(tty_ask.err)
    assert "GAUNTLET · CI ASK ── feat/demo" in plain_ask_err
    assert "/[o_o]\\  ,^" in plain_ask_err

    _patch_runner(
        monkeypatch,
        lambda _argv: ci_reader.GhResult(1, "", "gh auth error"),
    )
    tty_err = run_cli("ci", cwd=js_repo.root)
    assert tty_err.code == 2
    plain_err_err = _strip_sgr(tty_err.err)
    assert "GAUNTLET · CI ERROR ── feat/demo" in plain_err_err
    assert "/[>_<]\\  ,^" in plain_err_err

    # ASCII TTY stream falls back to [CI] and remains pure ASCII
    _patch_runner(
        monkeypatch,
        lambda _argv: ci_reader.GhResult(
            0, _pr_payload(5, [_check_run("test", "COMPLETED", "SUCCESS")]), ""
        ),
    )
    with monkeypatch.context() as mp:
        mp.chdir(js_repo.root)
        ascii_err = _Stream(tty=True, enc="ascii")
        ascii_out = _Stream(tty=True, enc="ascii")
        mp.setattr(sys, "stderr", ascii_err)
        mp.setattr(sys, "stdout", ascii_out)
        mp.setenv("TERM", "xterm-256color")
        mp.delenv("NO_COLOR", raising=False)
        mp.setenv("GAUNTLET_STYLE", "hybrid")
        assert cli.main(["ci"]) == 0
        ascii_text = ascii_err.text()
    assert "[CI]" in ascii_text
    assert "📡" not in ascii_text
    ascii_text.encode("ascii")

    # Non-TTY stream emits zero ANSI on stdout and stderr
    _piped(monkeypatch)
    piped = run_cli("ci", cwd=js_repo.root)
    assert piped.code == 0
    assert _ESC not in piped.out + piped.err
    assert "╭" not in piped.out + piped.err
    assert "/\\_/\\" not in piped.out + piped.err
    assert "📡" not in piped.out + piped.err
    assert "PASS" in piped.out

    # Direct ci_output.format_report helper smoke check
    sample = ci_reader.CiReport("branch", "pass", "feat/demo", "abc1234567890")
    assert "PASS" in ci_output.format_report(sample)
