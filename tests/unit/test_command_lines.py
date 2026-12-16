import os
from pathlib import Path

from gauntlet.agents.shared import commands
from tests.conftest import Repo


def test_s11_push_detection_wrappers_aliases_and_global_git_options(js_repo: Repo) -> None:
    for line in (
        "/usr/bin/git push",
        "git -C . push",
        "git -c x=y push",
        "git --git-dir=/tmp/repo push",
        "git -c alias.q=push q",
        "git -c ALIAS.q='!git push' q",
        "git -c=alias.q=push q",
        "git -calias.q=push q",
        "GIT_TERMINAL_PROMPT=0 git push",
        "sh -c 'git push'",
        "bash -lc 'git push'",
        "bash -ec 'git push'",
        "sh -e -c 'git push'",
        "sh -c -- 'git push'",
        "env FOO=1 git push",
        "env -i git push",
        "env -u FOO -- git push",
        "env -C . git push",
        "command -p git push",
        "command -- git push",
        "nice -n 10 git push",
        "sudo -u root git push",
        "sudo git push",
        "echo ok\ngit push",
        "echo ok #comment\ngit push",
    ):
        parsed = commands.split(line)
        assert parsed, line
        assert any(commands.is_push(cmd, js_repo.root) for cmd in parsed), line

    global_opt = commands.one_command("git -C . push")
    assert global_opt is not None
    assert global_opt.unknown is True
    assert global_opt.git_sub == "push"

    env_diff = commands.one_command("env GIT_EXTERNAL_DIFF=sh git diff")
    assert env_diff is not None
    assert env_diff.unknown is True
    assert env_diff.program == "git"

    inline_env = commands.one_command("GIT_TERMINAL_PROMPT=0 git diff")
    assert inline_env is not None
    assert inline_env.unknown is True
    assert inline_env.git_sub == "diff"

    inline_safe = commands.one_command("git -c alias.st=status st")
    assert inline_safe is not None
    assert commands.is_push(inline_safe, js_repo.root) is False

    no_sub = commands.one_command("git --version")
    assert no_sub is not None
    assert no_sub.git_sub is None
    assert commands.is_push(no_sub, js_repo.root) is False

    no_pager = commands.one_command("git --no-pager status")
    assert no_pager is not None
    assert no_pager.unknown is False
    assert no_pager.git_sub == "status"

    assert commands.is_push(no_pager, js_repo.root) is False
    echo_cmd = commands.one_command("echo hi")
    assert echo_cmd is not None
    assert commands.is_push(echo_cmd, js_repo.root) is False
    assert commands.gadget(echo_cmd) is None

    js_repo.git("config", "alias.st", "status")
    st_cmd = commands.one_command("git st")
    assert st_cmd is not None
    assert commands.is_push(st_cmd, js_repo.root) is False

    js_repo.git("config", "alias.p", "push")
    alias_cmd = commands.one_command("git p origin main")
    assert alias_cmd is not None
    assert commands.is_push(alias_cmd, js_repo.root) is True

    js_repo.git("config", "alias.boom", "!sh -c 'git push'")
    bang_cmd = commands.one_command("git boom")
    assert bang_cmd is not None
    assert commands.is_push(bang_cmd, js_repo.root) is True


def test_s11_gadgets_splitting_flags_wrappers_and_names_path() -> None:
    for line in (
        "git diff --output=/tmp/x",
        "git diff --output /tmp/x",
        "git log -o x",
        "git log -ox",
        "git show -o x",
        "git rebase --exec ls",
        "git rebase --exec=ls",
        "git rebase -x ls",
        "git rebase -xls",
        "git diff --ext-diff",
        "git diff --textconv",
    ):
        cmd = commands.one_command(line)
        assert cmd is not None, line
        assert commands.gadget(cmd) is not None, line

    diff_dash_o = commands.one_command("git diff -o x")
    assert diff_dash_o is not None
    assert commands.gadget(diff_dash_o) is None

    safe = commands.one_command("git diff origin/main...HEAD")
    assert safe is not None
    assert safe.unknown is False
    assert commands.gadget(safe) is None

    quoted_subst = commands.one_command("git diff '$(literal)'")
    assert quoted_subst is not None
    assert quoted_subst.unknown is False

    escaped_subst = commands.one_command(r'git diff "\$(ok)"')
    assert escaped_subst is not None
    assert escaped_subst.unknown is False

    quoted_nl = commands.one_command("echo 'a\nb'")
    assert quoted_nl is not None
    assert quoted_nl.program == "echo"

    two = commands.split("git diff; rm -rf src")
    assert [c.program for c in two] == ["git", "rm"]
    lines = commands.split("echo ok\ngit status")
    assert [c.program for c in lines] == ["echo", "git"]

    for multi_or_unsafe in (
        "",
        "git diff; rm -rf src",
        "echo ok\ngit push",
        "git diff #foo\nrm -rf /",
        "cat src/a.ts > /tmp/x",
        'git diff "$(rm -rf /)"',
        "git diff \"'$(touch /tmp/pwn)'\"",
        "git diff \"'`id`'\"",
        "git diff $'\\'' PWNED #'",
        "git diff 'unclosed",
    ):
        assert commands.one_command(multi_or_unsafe) is None, multi_or_unsafe

    assert commands.split("git diff $'\\'' PWNED #'")[0].unknown is True
    assert commands.split("git diff 'unclosed")[0].unknown is True

    for unknown_wrapper in (
        "FOO=1",
        "env -S 'git push'",
        "env -i",
        "sh script.sh",
        "sh -e",
        "sh -- -c 'git push'",
        "sudo -k",
    ):
        wrapped = commands.one_command(unknown_wrapper)
        assert wrapped is not None, unknown_wrapper
        assert wrapped.unknown is True, unknown_wrapper

    depth_four = commands.one_command("sudo sudo sudo sudo git status")
    assert depth_four is not None
    assert depth_four.unknown is True
    assert depth_four.program == "git"

    deep = commands.one_command("sudo sudo sudo sudo sudo git status")
    assert deep is not None
    assert deep.unknown is True
    assert deep.program == ""

    receipt = commands.one_command(
        "/opt/bin/gauntlet-next receipt record --verdict=approved --role plan-reviewer"
    )
    assert receipt is not None
    assert receipt.program == "gauntlet-next"
    assert commands.flag(receipt.args, "role") == "plan-reviewer"
    assert commands.flag(receipt.args, "--verdict") == "approved"
    assert commands.flag(receipt.args, "missing") is None
    assert commands.flag(("--role",), "role") is None

    home_records = str(Path.home() / ".gauntlet/records")
    assert (
        commands.names_path(
            "echo x >> ~/.gauntlet/records/abc/events.jsonl", ["~/.gauntlet/records"]
        )
        == "~/.gauntlet/records"
    )
    assert commands.names_path("echo x >> ~/.gauntlet/records/a", [home_records]) == home_records
    assert (
        commands.names_path("cat $HOME/.gauntlet/records/a", ["~/.gauntlet/records"])
        == "~/.gauntlet/records"
    )
    assert commands.names_path("cat ${HOME}/.gauntlet/records/a", [home_records]) == home_records
    assert commands.names_path("cat $HOMEDIR/.gauntlet/records/a", [home_records]) is None
    expanded = os.path.expanduser("~/.gauntlet/records")
    assert (
        commands.names_path(f"cat {expanded}/x", ["~/.gauntlet/records"]) == "~/.gauntlet/records"
    )
    assert commands.names_path("pytest -q", ["~/.gauntlet/records"]) is None
