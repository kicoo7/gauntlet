"""Scenarios S68 to S71: the guard refuses every way to skip git hooks and reads the text that
eval runs."""

from pathlib import Path

import pytest

from gauntlet.agents.shared import commands, role_rules
from gauntlet.agents.shared.guard import Call
from tests.conftest import Repo, Result, RunCli
from tests.hook_calls import guard, own_home, pre_tool

PREFIX = "gauntlet-next guard: "
CODER = "gauntlet-coder"
AGENTS = (None, CODER)
NO_VERIFY = "skip git hooks with --no-verify"
HOOKS_PATH = "skip git hooks with core.hooksPath"


@pytest.fixture(autouse=True)
def home(monkeypatch: pytest.MonkeyPatch, tmp_path_factory: pytest.TempPathFactory) -> Path:
    return own_home(monkeypatch, tmp_path_factory)


def _each_agent(lines: list[str]) -> list[tuple[str, str | None]]:
    return [(line, agent) for line in lines for agent in AGENTS]


def _send(
    run_cli: RunCli, monkeypatch: pytest.MonkeyPatch, repo: Repo, agent: str | None, line: str
) -> Result:
    sent = pre_tool(repo.root, "Bash", agent, command=line)
    return guard(run_cli, monkeypatch, sent, repo.root)


def _refused(result: Result, agent: str | None, what: str) -> bool:
    first = result.err.splitlines()[0] if result.err else ""
    who = agent or "the main agent"
    return result.code == 2 and first.startswith(f"{PREFIX}{who} may not {what}: ")


S68 = [
    *_each_agent(
        [
            "git commit -nm msg",
            "git commit -anm msg",
            "git commit -qnm msg",
            "git commit --no-verif -m msg",
            "git commit --no-veri -m msg",
            "git commit --no-ver -m msg",
            "git commit --no-v -m msg",
            "git merge --no-verif topic",
        ]
    ),
    ("git push --no-verif origin feat/x", None),
]


@pytest.mark.parametrize(("line", "agent"), S68)
def test_s68_combined_short_flags_and_shortened_no_verify_are_refused(
    js_repo: Repo, run_cli: RunCli, monkeypatch: pytest.MonkeyPatch, line: str, agent: str | None
) -> None:
    result = _send(run_cli, monkeypatch, js_repo, agent, line)
    assert _refused(result, agent, NO_VERIFY), result.err


S69 = [
    "git -c core.hooksPath=/dev/null commit -m x",
    "git -ccore.hookspath=/dev/null commit -m x",
    "git -c CORE.HOOKSPATH=/x commit -m x",
    "git --config-env=core.hooksPath=HP commit -m x",
    "git --config-env core.hooksPath=HP commit -m x",
    "git -C commit -c core.hooksPath=/x commit -m x",
    "git config core.hooksPath /dev/null",
    "git config --local core.hookspath .nohooks",
]


@pytest.mark.parametrize(("line", "agent"), _each_agent(S69))
def test_s69_pointing_core_hookspath_elsewhere_is_refused(
    js_repo: Repo, run_cli: RunCli, monkeypatch: pytest.MonkeyPatch, line: str, agent: str | None
) -> None:
    result = _send(run_cli, monkeypatch, js_repo, agent, line)
    assert _refused(result, agent, HOOKS_PATH), result.err


S70 = [
    "git commit -mnote",
    "git commit -uno -m x",
    "git commit -m 'fix -n and --no-verify handling'",
    "git commit -m 'core.hooksPath=/x is refused'",
    "git commit --no-verbose -m x",
    "git merge -n topic",
    "git log -n 5",
    "git config user.name x",
    "git -c user.name=x commit -m y",
    "eval",
]


@pytest.mark.parametrize(("line", "agent"), _each_agent(S70))
def test_s70_commands_that_only_look_like_a_hook_skip_still_pass(
    js_repo: Repo, run_cli: RunCli, monkeypatch: pytest.MonkeyPatch, line: str, agent: str | None
) -> None:
    result = _send(run_cli, monkeypatch, js_repo, agent, line)
    assert (result.code, result.err) == (0, "next: go on\n")


APPROVE = "run gauntlet-next approve plan"
S71 = [
    *(
        (line, agent, what)
        for line, what in (
            ("eval 'gauntlet-next approve plan'", APPROVE),
            ('eval "git commit --no-verify -m x"', NO_VERIFY),
            ("eval -- gauntlet-next approve plan", APPROVE),
        )
        for agent in AGENTS
    ),
    ("eval gh pr merge 3", None, "merge a pull request"),
    ("eval eval gh pr merge 3", None, "merge a pull request"),
]


@pytest.mark.parametrize(("line", "agent", "what"), S71)
def test_s71_a_forbidden_command_given_to_eval_is_refused(
    js_repo: Repo,
    run_cli: RunCli,
    monkeypatch: pytest.MonkeyPatch,
    line: str,
    agent: str | None,
    what: str,
) -> None:
    result = _send(run_cli, monkeypatch, js_repo, agent, line)
    assert _refused(result, agent, what), result.err


def test_eval_reads_four_nested_evals_and_marks_a_fifth_unreadable() -> None:
    four = commands.split("eval eval eval eval gh pr merge 3")
    assert [(c.program, c.args, c.unreadable) for c in four] == [
        ("gh", ("pr", "merge", "3"), False)
    ]
    assert [c.unreadable for c in commands.split("eval eval eval eval eval gh pr merge 3")] == [
        True
    ]


def test_a_reviewer_may_not_wrap_a_listed_command_in_eval(js_repo: Repo) -> None:
    reviewer = "gauntlet-code-reviewer"
    call = Call(
        js_repo.root,
        "PreToolUse",
        "Bash",
        {"command": "eval git diff"},
        reviewer,
        "a",
        "s",
        js_repo.root,
    )
    assert role_rules.role_rule(call) == (
        f"{reviewer} may not run this command: run one command the role allows per call, with no"
        " shell operator"
    )
