"""Claude Code hook payloads for the tests of `gauntlet-next guard`, made from the documented
examples in samples/hooks."""

import io
import json
import sys
from pathlib import Path

import pytest

from tests.conftest import Result, RunCli

SAMPLES = Path(__file__).parent / "samples" / "hooks"


def own_home(monkeypatch: pytest.MonkeyPatch, tmp_path_factory: pytest.TempPathFactory) -> Path:
    """Give the test a home folder of its own, so that Gauntlet's hook records and Claude Code's
    user settings never touch the developer's."""
    folder = tmp_path_factory.mktemp("home").resolve()
    monkeypatch.setenv("HOME", str(folder))
    return folder


def payload(sample: str, cwd: Path, **fields: object) -> dict[str, object]:
    """The sample payload, sent from `cwd`, with `fields` in place of its own."""
    found = json.loads((SAMPLES / f"{sample}.json").read_text(encoding="utf-8"))
    return {**found, "cwd": str(cwd), **fields}


def as_main_agent(sent: dict[str, object]) -> dict[str, object]:
    """The payload without the fields Claude Code adds inside a subagent."""
    return {key: value for key, value in sent.items() if key not in ("agent_id", "agent_type")}


def guard(
    run_cli: RunCli, monkeypatch: pytest.MonkeyPatch, sent: dict[str, object] | bytes, cwd: Path
) -> Result:
    """Run `gauntlet-next guard` with the payload on stdin, as Claude Code runs a hook."""
    data = sent if isinstance(sent, bytes) else json.dumps(sent).encode()
    monkeypatch.setattr(sys, "stdin", io.TextIOWrapper(io.BytesIO(data)))
    return run_cli("guard", cwd=cwd)


def pre_tool(
    cwd: Path, tool: str, agent_type: str | None = None, **tool_input: object
) -> dict[str, object]:
    """A PreToolUse payload of the main agent, or of a subagent of `agent_type`."""
    sent = payload("pre-tool-use", cwd, tool_name=tool, tool_input=tool_input)
    return {**sent, "agent_id": "agent-1", "agent_type": agent_type} if agent_type else sent
