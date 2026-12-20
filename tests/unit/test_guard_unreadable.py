"""Scenarios S61 to S67: the guard refuses a Bash line it cannot read, reads a quoted-tag heredoc
word as one plain word, and leaves the lines it read before as they were."""

from pathlib import Path

import pytest

from gauntlet.agents.shared import commands, role_rules
from gauntlet.agents.shared import guard as guard_module
from gauntlet.agents.shared.guard import Call
from tests.conftest import Repo, Result, RunCli
from tests.hook_calls import guard, own_home, pre_tool
from tests.stories import BRANCH, approve

PREFIX = "gauntlet-next guard: "
CODER, PLANNER = "gauntlet-coder", "gauntlet-planner"
AGENTS = (None, CODER)
UNREADABLE = "run a command line the guard cannot read"
ONE_COMMAND = "run one command the role allows per call, with no shell operator"
MSG = (
    "\"$(cat <<'EOF'\n"
    "fix: don't skip `hooks`\n"
    "\n"
    "gh pr merge and gauntlet-next approve stay the user's $(true)\n"
    "EOF\n"
    ')"'
)


@pytest.fixture(autouse=True)
def home(monkeypatch: pytest.MonkeyPatch, tmp_path_factory: pytest.TempPathFactory) -> Path:
    return own_home(monkeypatch, tmp_path_factory)


def _line(text: str) -> str:
    """The scenario line with each `⏎` as a newline and `<MSG>` as the heredoc word."""
    return text.replace("⏎", "\n").replace("<MSG>", MSG)


def _each_agent(lines: list[str]) -> list[tuple[str, str | None]]:
    return [(_line(line), agent) for line in lines for agent in AGENTS]


def _send(
    run_cli: RunCli, monkeypatch: pytest.MonkeyPatch, repo: Repo, agent: str | None, line: str
) -> Result:
    sent = pre_tool(repo.root, "Bash", agent, command=line)
    return guard(run_cli, monkeypatch, sent, repo.root)


def _refused(result: Result, agent: str | None, what: str) -> bool:
    first = result.err.splitlines()[0] if result.err else ""
    who = agent or "the main agent"
    return result.code == 2 and first.startswith(f"{PREFIX}{who} may not {what}: ")


def _rule(repo: Repo, agent: str | None, line: str) -> str | None:
    call = Call(
        repo.root, "PreToolUse", "Bash", {"command": line}, agent, "agent-1", "s", repo.root
    )
    return role_rules.role_rule(call)


S61 = [
    "gauntlet-next approve unlock-test:S1 $(true)",
    "gauntlet-next approve plan `true`",
    "gh pr merge 3 $(true)",
    'git commit --no-verify -m "$(echo hi)"',
    'echo "$(gauntlet-next approve plan)"',
    "OUT=$(git commit --no-verify -m x)",
    "$(echo gauntlet-next) approve plan",
    "echo $((1 + 2)) && gh pr merge 3",
    "git commit $'--no-verify' -m x",
    "gauntlet-next approve plan 'x",
    "env env env env env gauntlet-next approve plan",
    'eval "$(echo gauntlet-next approve plan)"',
]


@pytest.mark.parametrize(("line", "agent"), _each_agent(S61))
def test_s61_a_line_with_a_substitution_an_open_quote_or_five_wrappers_is_refused(
    js_repo: Repo, run_cli: RunCli, monkeypatch: pytest.MonkeyPatch, line: str, agent: str | None
) -> None:
    result = _send(run_cli, monkeypatch, js_repo, agent, line)
    assert _refused(result, agent, UNREADABLE), result.err


S62 = [
    'git commit -m "$(cat <<EOF⏎$(gauntlet-next approve plan)⏎EOF⏎)"',
    "git commit -m \"$(cat <<-'EOF'⏎x⏎EOF⏎)\"",
    "git commit -m \"$(cat <<'EOF'⏎x⏎EOF⏎gauntlet-next approve plan⏎EOF⏎)\"",
    "git commit -m \"$(cat <<'EOF'⏎x⏎EOF⏎) \"",
    'git commit -m "$(cat <<\'EOF\'⏎x⏎EOF)"; gauntlet-next approve plan; echo "⏎EOF⏎)"',
    'git commit -m "$(cat <<\'EOF\'⏎x⏎EOF )"; gauntlet-next approve plan; echo "⏎EOF⏎)"',
    'git commit -m "$(cat <<\'EOF\'⏎x⏎EOFX)"; gauntlet-next approve plan; echo "⏎EOF⏎)"',
    'git commit -m "$(cat <<\'EOF\'⏎x⏎EOF)" --no-verify; echo "⏎EOF⏎)"',
    'git commit -m "$(cat <<\'EOF\'⏎x⏎EOF )" --no-verify; echo "⏎EOF⏎)"',
    "git commit -m \"$(cat <<'EOF'⏎EOF notes⏎EOF⏎)\"",
    "git commit -m \"a $(cat <<'EOF'⏎x⏎EOF⏎)\"",
    'git commit -m "see "$(cat <<\'EOF\'⏎a --no-verify⏎EOF⏎)""',
    "git commit -m \"$(cat <<'EOF'⏎x⏎EOF⏎)\" $(true)",
    "echo hi # \"$(cat <<'EOF'⏎gauntlet-next approve plan⏎EOF⏎)\"",
    "cat <<'X'⏎ \"$(cat <<'EOF'⏎X⏎gauntlet-next approve plan⏎EOF⏎)\"",
]


@pytest.mark.parametrize(("line", "agent"), _each_agent(S62))
def test_s62_a_heredoc_word_that_is_not_the_exact_readable_form_is_refused(
    js_repo: Repo, run_cli: RunCli, monkeypatch: pytest.MonkeyPatch, line: str, agent: str | None
) -> None:
    result = _send(run_cli, monkeypatch, js_repo, agent, line)
    assert _refused(result, agent, UNREADABLE), result.err


NO_VERIFY = "skip git hooks with --no-verify"
S63 = [
    *(
        (line, agent, NO_VERIFY)
        for line, agent in _each_agent(
            [
                "git commit --no-verify -m <MSG>",
                "git commit -n -m <MSG>",
                "git commit -F -m \"$(cat <<'EOF'⏎--no-verify⏎EOF⏎)\"",
                "git \"$(cat <<'EOF'⏎commit⏎EOF⏎)\" --no-verify -m x",
            ]
        )
    ),
    *(
        (line, agent, "run gauntlet-next approve plan")
        for line, agent in _each_agent(["\"$(cat <<'EOF'⏎gauntlet-next⏎EOF⏎)\" approve plan"])
    ),
    (_line("gh pr merge 3 --body <MSG>"), None, "merge a pull request"),
]


@pytest.mark.parametrize(("line", "agent", "what"), S63)
def test_s63_a_forbidden_command_or_flag_beside_or_inside_a_heredoc_word_is_refused(
    js_repo: Repo,
    run_cli: RunCli,
    monkeypatch: pytest.MonkeyPatch,
    line: str,
    agent: str | None,
    what: str,
) -> None:
    result = _send(run_cli, monkeypatch, js_repo, agent, line)
    assert _refused(result, agent, what), result.err


@pytest.mark.parametrize(
    ("line", "what"),
    [
        ("git push origin feat/x $(true)", UNREADABLE),
        ("env env env env env git push origin feat/x", UNREADABLE),
        ("gh pr create --title t --body <MSG>", "push or run gh"),
        (
            "gauntlet-next receipt record --role code-reviewer --verdict approved --session s"
            " --summary <MSG>",
            "record a receipt for another role",
        ),
    ],
)
def test_s64_the_coders_role_rule_refuses_a_push_gh_and_another_roles_receipt(
    js_repo: Repo, line: str, what: str
) -> None:
    denial = _rule(js_repo, CODER, _line(line))
    assert denial is not None
    assert denial.startswith(f"{CODER} may not {what}: ")


def _main_call(repo: Repo, line: str) -> Call:
    return Call(repo.root, "PreToolUse", "Bash", {"command": line}, None, None, "s", repo.root)


def _push_rule(repo: Repo, line: str) -> str | None:
    return guard_module.push_rule(_main_call(repo, line))


def test_s65_the_main_agents_story_rules_read_a_heredoc_word_and_refuse_an_unreadable_line(
    js_repo: Repo,
) -> None:
    js_repo.story_branch(BRANCH)
    approve(js_repo, BRANCH, planHash="a" * 64)
    push = "the main agent may not push or open a pull request: "
    for line in (
        'gh pr create --title "fix: guard (#89)" --body <MSG>',
        "git push origin HEAD $(true)",
    ):
        denial = _push_rule(js_repo, _line(line))
        assert denial is not None and denial.startswith(push), line
    record = "gauntlet-next receipt record --role coder --verdict done --session s --summary <MSG>"
    denial = _rule(js_repo, None, _line(record))
    assert denial is not None
    assert denial.startswith("the main agent may not record a receipt while a story is active: ")
    denial = _rule(js_repo, None, 'echo "$(date)"')
    assert denial is not None
    assert denial.startswith(f"the main agent may not {UNREADABLE}: ")


S66 = [
    (line, CODER)
    for line in (
        "git commit -m <MSG>",
        "git add -A && git commit -am <MSG>",
        "git commit -m 'one' -m <MSG> && git status",
        "git commit -m \"$(cat <<'MSG'⏎EOF is not the tag here⏎MSG⏎  )\"",
        "gauntlet-next receipt record --role coder --verdict done --session s --summary <MSG>",
        "FOO=1",
        "FOO=1 pytest -q",
        "git -C . status",
        "echo 'a $(b) `c`'",
        'echo "\\$(date) costs \\$5"',
        "cat > notes.md <<'EOF'⏎plain words only⏎EOF",
    )
] + [('gh pr create --title "fix: guard (#89)" --body <MSG>', None)]


@pytest.mark.parametrize(("line", "agent"), S66)
def test_s66_heredoc_messages_and_plain_wrapped_commands_still_pass(
    js_repo: Repo, run_cli: RunCli, monkeypatch: pytest.MonkeyPatch, line: str, agent: str | None
) -> None:
    result = _send(run_cli, monkeypatch, js_repo, agent, _line(line))
    assert (result.code, result.err) == (0, "next: go on\n")


@pytest.mark.parametrize(
    "line", ["git log `true`", 'git diff "$(git merge-base HEAD main)"', "git commit -m <MSG>"]
)
def test_s67_the_planner_and_the_reviewers_still_run_one_plain_command_only(
    js_repo: Repo, line: str
) -> None:
    assert (
        _rule(js_repo, PLANNER, _line(line)) == f"{PLANNER} may not run this command: {ONE_COMMAND}"
    )


def test_never_by_agent_refuses_an_unreadable_line_without_the_role_rules(js_repo: Repo) -> None:
    call = _main_call(js_repo, "gh pr merge 3 $(true)")
    assert guard_module.never_by_agent(call) == f"the main agent may not {commands.UNREADABLE}"
    assert ": " not in commands.UNREADABLE.partition(": ")[2]


def test_a_backslash_outside_single_quotes_keeps_the_next_character_beside_a_heredoc_word() -> None:
    line = _line('git commit -m <MSG> --author a\\ b\\#1 -m "say \\"hi\\"" -m \'c:\\\'')
    found = commands.split(line)
    assert [(c.program, c.args[3:], c.unreadable) for c in found] == [
        ("git", ("--author", "a b#1", "-m", 'say "hi"', "-m", "c:\\"), False)
    ]


def test_a_heredoc_word_after_a_dollar_sign_stays_unreadable() -> None:
    found = commands.split(_line("$\"$(cat <<'EOF'⏎approve⏎EOF⏎)\""))
    assert [c.unreadable for c in found] == [True]
