import argparse
import importlib.resources
import re
import sys
from collections.abc import Iterator
from pathlib import Path
from typing import cast

import pytest

from gauntlet import cli
from gauntlet.agents.shared import roles
from gauntlet.core import models
from gauntlet.core.errors import UsageError
from tests.conftest import Repo, RunCli

ROOT = Path(__file__).parents[2]
README_PATH = ROOT / "README.md"
SKILLS_DIR = ROOT / "skills"
RUN_SKILL_PATH = SKILLS_DIR / "gauntlet-run" / "SKILL.md"
AGENTS = importlib.resources.files("gauntlet.agents")
ROLE_KEYS = ("planner", "plan-reviewer", "coder", "code-reviewer")


def _packaged_prompt(role_key: str) -> str:
    return AGENTS.joinpath(role_key.replace("-", "_"), "prompt.md").read_text(encoding="utf-8")


def _parsers(parser: argparse.ArgumentParser) -> Iterator[argparse.ArgumentParser]:
    yield parser
    for action in cast(list[argparse.Action], vars(parser)["_actions"]):
        choices: object = action.choices
        if isinstance(choices, dict):
            for child in cast(dict[str, argparse.ArgumentParser], choices).values():
                yield from _parsers(child)


def _enable_tty(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sys.stdout, "isatty", lambda: True)
    monkeypatch.setattr(sys.stderr, "isatty", lambda: True)
    monkeypatch.setenv("TERM", "xterm-256color")
    monkeypatch.setenv("COLORTERM", "truecolor")
    monkeypatch.setenv("GAUNTLET_STYLE", "hybrid")
    monkeypatch.delenv("NO_COLOR", raising=False)


def _section(text: str, heading: str) -> str:
    lines = text.splitlines()
    start = lines.index(heading) + 1
    end = next(
        (idx for idx in range(start, len(lines)) if lines[idx].startswith("## ")),
        len(lines),
    )
    return "\n".join(lines[start:end])


def _model_prefixes() -> set[str]:
    return {
        value.lower()
        for key, value in models.load().values.items()
        if key[0] == "families" and key[-1] == "prefix" and isinstance(value, str)
    }


def _load_prompts_and_skills() -> tuple[dict[str, str], dict[str, str]]:
    prompts = {key: _packaged_prompt(key) for key in ROLE_KEYS}
    skills = {
        path.parent.name: path.read_text(encoding="utf-8") for path in SKILLS_DIR.glob("*/SKILL.md")
    }
    return prompts, skills


def _assert_caps_and_no_prefixes(prompts: dict[str, str], skills: dict[str, str]) -> None:
    prompt_lengths = [len(text.splitlines()) for text in prompts.values()]
    assert sum(prompt_lengths) <= 240
    assert max(prompt_lengths) <= 80

    skill_lengths = [len(text.splitlines()) for text in skills.values()]
    assert max(skill_lengths) <= 60

    prefixes = _model_prefixes()
    assert "claude-" in prefixes
    for name, text in (*prompts.items(), *skills.items()):
        found = [prefix for prefix in prefixes if prefix in text.lower()]
        assert found == [], (name, found)


@pytest.mark.parametrize("role_key", ROLE_KEYS)
def test_s36_prompt_command_prints_exact_packaged_markdown_with_zero_ansi(
    role_key: str,
    js_repo: Repo,
    tmp_path: Path,
    run_cli: RunCli,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    assert roles.ROLE_KEYS == ROLE_KEYS
    assert "ROLE_KEYS" in roles.__all__
    assert "read_prompt" in roles.__all__

    expected = _packaged_prompt(role_key)
    assert roles.read_prompt(role_key) == expected

    outside = tmp_path / "outside"
    outside.mkdir()
    for cwd in (outside, js_repo.root):
        res = run_cli("prompt", role_key, cwd=cwd)
        assert res.code == 0, res.err
        assert res.out == expected
        assert "\x1b" not in res.out
        assert "\x1b" not in res.err
        assert len(res.next_lines) == 1
        assert res.err.splitlines() == res.next_lines

    _enable_tty(monkeypatch)
    tty_res = run_cli("prompt", role_key, cwd=outside)
    assert tty_res.code == 0, tty_res.err
    assert tty_res.out == expected
    assert "\x1b" not in tty_res.out
    assert "\x1b" not in tty_res.err
    assert len(tty_res.next_lines) == 1
    assert tty_res.err.splitlines() == tty_res.next_lines


@pytest.mark.parametrize(
    "bad_role",
    [
        "",
        "unknown",
        "PLANNER",
        "gauntlet-coder",
        "../core/models.toml",
        "coder/../planner",
        "planner/prompt.md",
        "..\\core\\models.toml",
    ],
)
def test_s36_read_prompt_rejects_unknown_and_path_traversal_keys(bad_role: str) -> None:
    with pytest.raises(UsageError) as exc_info:
        roles.read_prompt(bad_role)
    message = str(exc_info.value)
    for valid in ROLE_KEYS:
        assert valid in message


def test_s36_prompt_command_rejects_missing_unknown_and_abbreviated_arguments(
    tmp_path: Path, run_cli: RunCli
) -> None:
    for argv in ((), ("unknown",), ("../core/models.toml",)):
        res = run_cli("prompt", *argv, cwd=tmp_path)
        assert res.code == 2
        assert res.out == ""
        for valid in ROLE_KEYS:
            assert valid in res.err
        assert len(res.next_lines) == 1

    abbreviated = run_cli("prompt", "--hel", cwd=tmp_path)
    assert abbreviated.code == 2
    by_prog = {parser.prog: parser for parser in _parsers(cli.build_parser())}
    assert f"{cli.PROG} prompt" in by_prog
    assert by_prog[f"{cli.PROG} prompt"].allow_abbrev is False


def test_s37_coder_prompt_is_host_neutral_and_gauntlet_run_references_prompt_command() -> None:
    coder_text = _packaged_prompt("coder")
    coder_lines = coder_text.splitlines()
    assert coder_lines[0] == "You are Gauntlet's Coder. Follow the gauntlet-code skill."
    assert "which is loaded for you" not in coder_text.lower()

    run_text = RUN_SKILL_PATH.read_text(encoding="utf-8")
    run_lines = run_text.splitlines()
    assert 0 < len(run_lines) <= 60
    other_host = next(line for line in run_lines if line.startswith("- On any other host"))
    assert "gauntlet prompt <role>" in other_host
    assert "gauntlet-next prompt <role>" in other_host
    assert "gauntlet-next receipt record" in other_host

    prompts, skills = _load_prompts_and_skills()
    _assert_caps_and_no_prefixes(prompts, skills)


def test_s38_readme_documents_dual_cli_prompt_claude_only_install_and_inherit_defaults() -> None:
    readme = README_PATH.read_text(encoding="utf-8")
    what_works = _section(readme, "## What works today")
    roles_guard = _section(readme, "## Role subagents and the guard")
    models_sec = _section(readme, "## Models for each role")
    onboarding = _section(readme, "## Onboarding with gauntlet-setup")

    assert "gauntlet-loop" in readme
    assert "`gauntlet`" in what_works and "`gauntlet-next`" in what_works
    assert "gauntlet-next prompt <role>" in what_works
    assert "gauntlet prompt <role>" in what_works

    assert "claude code only" in roles_guard.lower()
    assert "gauntlet-next receipt record" in roles_guard
    assert "agent`-mode" in roles_guard or "agent-mode" in roles_guard.lower()
    assert "prompt <role>" in roles_guard

    assert "claude code only" in onboarding.lower()
    assert "gauntlet-next receipt record" in onboarding
    assert "`gauntlet-next install-agents`," not in onboarding
    assert "--model" in onboarding and "--family" in onboarding

    assert re.search(r"default.*`inherit`|`inherit`.*default", models_sec, re.IGNORECASE)
    assert "~/.gauntlet/models.toml" in models_sec
    assert "claude-code" in models_sec and "claude" in models_sec


def test_s616_prompt_parser_defines_with_context_and_repeatable_path_without_abbrev() -> None:
    parser = cli.build_parser()
    parsed = parser.parse_args(
        ["prompt", "coder", "--with-context", "--path", "src/a.py", "--path", "src/b.py"]
    )
    assert parsed.role == "coder"
    assert parsed.with_context is True
    assert parsed.paths == ["src/a.py", "src/b.py"]

    by_prog = {sub.prog: sub for sub in _parsers(parser)}
    assert by_prog[f"{cli.PROG} prompt"].allow_abbrev is False
