import io
import json
import os
import re
import shlex
import signal
import sys
from collections.abc import Generator, Sequence
from contextlib import contextmanager
from pathlib import Path

import pytest

from gauntlet import cli
from gauntlet.core import brand, config, live_card
from gauntlet.core.approvals import Given
from gauntlet.core.caps import GateCaps
from gauntlet.core.config import Config
from gauntlet.gate import gate
from gauntlet.setup import setup_scan
from tests.conftest import Repo, RunCli

ANSI_SGR = re.compile(r"\x1b\[[0-9;]*m")
CURSOR_UP = re.compile(r"\x1b\[\d+A\x1b\[J")


def _strip(text: str) -> str:
    return CURSOR_UP.sub("", ANSI_SGR.sub("", text))


def _tty(monkeypatch: pytest.MonkeyPatch, *, style: str = "hybrid") -> None:
    monkeypatch.setattr(sys.stdout, "isatty", lambda: True)
    monkeypatch.setattr(sys.stderr, "isatty", lambda: True)
    monkeypatch.setenv("TERM", "xterm-256color")
    monkeypatch.setenv("COLORTERM", "truecolor")
    monkeypatch.delenv("NO_COLOR", raising=False)
    monkeypatch.setenv("GAUNTLET_STYLE", style)


class _LiveSpy:
    def __init__(self, monkeypatch: pytest.MonkeyPatch, *, echo: bool = True) -> None:
        self.updates: list[tuple[str | None, tuple[str, ...] | None]] = []
        self.emitted: list[str] = []
        self.pauses = 0
        self._echo = echo
        monkeypatch.setattr(live_card, "update", self.update)
        monkeypatch.setattr(live_card, "emit", self.emit)
        monkeypatch.setattr(live_card, "paused", self.paused)

    def update(self, message: str | None = None, *, body: Sequence[str] | None = None) -> None:
        self.updates.append((message, None if body is None else tuple(body)))

    def emit(self, text: str, *, stream: io.TextIOBase | None = None, end: str = "\n") -> None:
        self.emitted.append(text)
        if self._echo:
            target = sys.stdout if stream is None else stream
            target.write(f"{text}{end}")
            target.flush()

    @contextmanager
    def paused(self) -> Generator[None]:
        self.pauses += 1
        yield

    def messages(self) -> list[str]:
        return [msg for msg, _ in self.updates if msg is not None]

    def bodies(self) -> list[tuple[str, ...]]:
        return [body for _, body in self.updates if body is not None]

    def reset(self) -> None:
        self.updates.clear()
        self.emitted.clear()
        self.pauses = 0


def test_cli_live_card_handles_internal_error_signal_and_fast_box_mode(
    js_repo: Repo, run_cli: RunCli, monkeypatch: pytest.MonkeyPatch
) -> None:
    _tty(monkeypatch, style="hybrid")

    def boom(_root: Path, _as_json: bool, _timeout: float) -> str:
        raise RuntimeError("boom-scan")

    monkeypatch.setattr(setup_scan, "run", boom)
    err_res = run_cli("init-scan", cwd=js_repo.root)
    assert err_res.code == 2
    plain_err = _strip(err_res.err)
    assert "gauntlet-next: internal error (RuntimeError): boom-scan" in plain_err
    assert "Running setup" in plain_err
    assert "╭─ 🚨  GAUNTLET · SETUP ERROR ── main" in plain_err
    assert "report this internal error to the user and stop" in plain_err
    assert err_res.next_lines == []

    def interrupted(_root: Path, _as_json: bool, _timeout: float) -> str:
        os.kill(os.getpid(), signal.SIGINT)
        return "unreachable"

    monkeypatch.setattr(setup_scan, "run", interrupted)
    sig_res = run_cli("init-scan", cwd=js_repo.root)
    assert sig_res.code == 128 + int(signal.SIGINT)
    assert live_card.current() is None
    assert CURSOR_UP.search(sig_res.err)
    assert _strip(sig_res.err).splitlines()[-1] == (
        f"next: interrupted by signal {int(signal.SIGINT)}; run gauntlet-next again if needed"
    )

    _tty(monkeypatch, style="box")
    fast_box = run_cli("check-freshness", cwd=js_repo.root)
    assert fast_box.code == 0
    fast_box_plain = _strip(fast_box.err)
    assert "╭─ 🛠️  GAUNTLET · SETUP ── main" in fast_box_plain
    assert fast_box_plain.splitlines()[-1] == "╰───"
    assert "~/|=====|_/ )" not in fast_box_plain
    assert fast_box.next_lines == []
    assert cli.PROG == "gauntlet-next"


def test_gate_live_card_hooks_emit_progress_approvals_notes_stops_and_sabotage_fail(
    js_repo: Repo, monkeypatch: pytest.MonkeyPatch
) -> None:
    spy = _LiveSpy(monkeypatch)
    js_repo.story_branch("feat/live-hooks")
    js_repo.write("src/cart.ts", "export const total = 2;\n")
    js_repo.commit("Update cart")
    settings = config.load(js_repo.root)

    fail_proof = gate.sabotage.Proof(
        ok=False,
        cached=False,
        seconds=0.1,
        proved=("clean-tree",),
        unproved={},
        failed=("secrets",),
        slow_checked=False,
    )

    def fail_prove(
        _root: Path, _settings: Config, *, force: bool = False, include_slow: bool = True
    ) -> gate.sabotage.Proof:
        return fail_proof

    monkeypatch.setattr(gate.sabotage, "prove", fail_prove)
    verdict = gate.run(js_repo.root, settings, gate.Options(fast=True))
    assert verdict.ok is False
    assert "Measuring baseline" in spy.messages()
    assert "Running sabotage proofs" in spy.messages()
    assert "FAIL sabotage: planted violations were not caught: secrets" in spy.emitted

    ok_proof = gate.sabotage.Proof(
        ok=True,
        cached=True,
        seconds=0.0,
        proved=("clean-tree",),
        unproved={},
        failed=(),
        slow_checked=False,
    )

    def ok_prove(
        _root: Path, _settings: Config, *, force: bool = False, include_slow: bool = True
    ) -> gate.sabotage.Proof:
        return ok_proof

    def fake_caps(_root: Path, _branch: str | None, _part: int | None) -> GateCaps:
        return GateCaps(
            over=("step cap reached",),
            notice="caps notice",
            extensions=(Given("extend-caps", "abc123456789"),),
            source="caps from test",
        )

    monkeypatch.setattr(gate.sabotage, "prove", ok_prove)
    monkeypatch.setattr(gate.caps, "for_gate", fake_caps)
    spy.reset()

    pass_verdict = gate.run(js_repo.root, settings, gate.Options(fast=True))
    assert pass_verdict.ok is True
    assert spy.pauses > 0
    assert "Running clean-tree" in spy.messages()
    assert "Running lint, rules, types, deps, deps-audit" in spy.messages()
    assert ("✓ 0 passed · 0 failed",) in spy.bodies()
    assert "· 0 failed" in spy.bodies()[-1][0]
    joined = "\n".join(spy.emitted)
    assert "baseline " in joined
    assert "tier " in joined
    assert "caps from test" in spy.emitted
    assert "note: caps notice" in spy.emitted
    assert "Approvals used:" in joined
    assert "note: step cap reached, but every check passed" in spy.emitted

    spy.reset()
    js_repo.write("dirty.txt", "x\n")
    stop_verdict = gate.run(js_repo.root, settings, gate.Options(fast=True))
    assert stop_verdict.stop is True
    assert "STOP: step cap reached" in spy.emitted
    assert "· 1 failed" in spy.bodies()[-1][0]


def test_setup_scan_and_sabotage_emit_all_live_card_progress_updates(
    js_repo: Repo, monkeypatch: pytest.MonkeyPatch, tmp_path_factory: pytest.TempPathFactory
) -> None:
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path_factory.mktemp("xdg")))
    spy = _LiveSpy(monkeypatch, echo=False)

    setup_scan.run(js_repo.root, as_json=False, probe_seconds=5.0)
    assert spy.messages() == [
        "Reading tracked files",
        "Scanning manifests and workspaces",
        "Running lint probes",
        "Finding scripts and git facts",
    ]
    assert len(spy.emitted) == 1 and "head: " in spy.emitted[0]

    spy.reset()
    setup_scan.run(js_repo.root, as_json=True, probe_seconds=5.0)
    assert isinstance(json.loads(spy.emitted[0]), dict)

    spy.reset()
    settings = config.load(js_repo.root)
    verdict = gate.sabotage.run_sabotage(js_repo.root, settings, force=True, as_json=False)
    assert verdict.ok is True
    assert spy.pauses == 1
    assert spy.messages() == [
        "Running sabotage probes",
        "Probing core sabotage checks",
        "Probing sabotage: test-count",
        "Probing sabotage: assertions-kept",
        "Probing sabotage: linters",
        "Probing slow sabotage checks",
    ]
    assert brand.CLI_PHASES["init-scan"] == "Setup"


class _Flushes(io.StringIO):
    def __init__(self, *, tty: bool = False) -> None:
        super().__init__()
        self._tty = tty
        self.flushed: list[str] = []

    def isatty(self) -> bool:
        return self._tty

    def flush(self) -> None:
        self.flushed.append(self.getvalue())


def test_flushes_opening_banners_check_output_and_exact_progress_counts(
    js_repo: Repo, monkeypatch: pytest.MonkeyPatch, tmp_path_factory: pytest.TempPathFactory
) -> None:
    folder = tmp_path_factory.mktemp("no-checkout-flush")
    monkeypatch.chdir(folder)
    monkeypatch.setenv("TERM", "xterm-256color")
    monkeypatch.delenv("NO_COLOR", raising=False)

    expected_open = "[GAUNTLET | CLI | no branch - Gate: plan]\n"
    for style_name in ("plain", "mascot"):
        monkeypatch.setenv("GAUNTLET_STYLE", style_name)
        err = _Flushes(tty=True)
        monkeypatch.setattr(sys, "stderr", err)
        assert cli.main(["gate", "--only", "plan"]) == 2
        assert err.flushed[0] == expected_open

    lint_cmd = f"{shlex.quote(sys.executable)} -c " + shlex.quote(
        "print('lint-flush-detail'); raise SystemExit(1)"
    )
    js_repo.write(".gauntlet.json", json.dumps({"commands": {"lint": lint_cmd}}))
    js_repo.commit("Configure failing lint")
    js_repo.git("push", "origin", "main")
    js_repo.story_branch("feat/flush-mutants")
    monkeypatch.chdir(js_repo.root)
    settings = config.load(js_repo.root)

    out = _Flushes(tty=False)
    monkeypatch.setattr(sys, "stdout", out)
    spy = _LiveSpy(monkeypatch, echo=False)
    verdict = gate.run(js_repo.root, settings, gate.Options(only="lint"))
    assert verdict.ok is False
    assert any("lint-flush-detail\n" in chunk for chunk in out.flushed)
    assert spy.bodies()[-1] == ("✓ 0 passed · 1 failed",)

    spy.reset()
    pass_verdict = gate.run(js_repo.root, settings, gate.Options(only="clean-tree"))
    assert pass_verdict.ok is True
    assert spy.bodies()[-1] == ("✓ 1 passed · 0 failed",)
