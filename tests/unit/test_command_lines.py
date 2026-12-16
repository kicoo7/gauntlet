import os

from gauntlet.agents.shared import commands
from tests.conftest import Repo


def test_s11_push_detection_wrappers_aliases_and_global_git_options(js_repo: Repo) -> None:
    for line in (
        "/usr/bin/git push",
        "git -C . push",
        "git -c x=y push",
        "git --git-dir=/tmp/repo push",
        "sh -c 'git push'",
        "env FOO=1 git push",
        "sudo git push",
    ):
        parsed = commands.split(line)
        assert parsed, line
        assert any(commands.is_push(cmd, js_repo.root) for cmd in parsed), line

    global_opt = commands.one_command("git -C . push")
    assert global_opt is not None
    assert global_opt.unknown is True
    assert global_opt.git_sub == "push"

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
        "git show -o x",
        "git rebase --exec ls",
        "git rebase --exec=ls",
        "git rebase -x ls",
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

    two = commands.split("git diff; rm -rf src")
    assert [c.program for c in two] == ["git", "rm"]
    assert commands.one_command("") is None
    assert commands.one_command("git diff; rm -rf src") is None
    assert commands.one_command("cat src/a.ts > /tmp/x") is None
    assert commands.one_command('git diff "$(rm -rf /)"') is None
    assert commands.one_command("git diff 'unclosed") is None
    assert commands.split("git diff 'unclosed")[0].unknown is True

    for unknown_wrapper in ("env -u FOO git push", "sh script.sh", "sudo -u root git push"):
        wrapped = commands.one_command(unknown_wrapper)
        assert wrapped is not None
        assert wrapped.unknown is True

    depth_four = commands.one_command("sudo sudo sudo sudo git status")
    assert depth_four is not None
    assert depth_four.unknown is False
    assert depth_four.program == "git"

    deep = commands.one_command("sudo sudo sudo sudo sudo git status")
    assert deep is not None
    assert deep.unknown is True

    receipt = commands.one_command(
        "/opt/bin/gauntlet-next receipt record --verdict=approved --role plan-reviewer"
    )
    assert receipt is not None
    assert receipt.program == "gauntlet-next"
    assert commands.flag(receipt.args, "role") == "plan-reviewer"
    assert commands.flag(receipt.args, "--verdict") == "approved"
    assert commands.flag(receipt.args, "missing") is None
    assert commands.flag(("--role",), "role") is None

    assert (
        commands.names_path(
            "echo x >> ~/.gauntlet/records/abc/events.jsonl", ["~/.gauntlet/records"]
        )
        == "~/.gauntlet/records"
    )
    expanded = os.path.expanduser("~/.gauntlet/records")
    assert (
        commands.names_path(f"cat {expanded}/x", ["~/.gauntlet/records"]) == "~/.gauntlet/records"
    )
    assert commands.names_path("pytest -q", ["~/.gauntlet/records"]) is None
