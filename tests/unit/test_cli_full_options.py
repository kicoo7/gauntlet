"""Scenario S72: the CLI takes every option by its full name only, so the role rules read the
same options the command acts on."""

import argparse
import json
from collections.abc import Iterator
from typing import cast

from gauntlet import cli
from tests.conftest import Repo, RunCli
from tests.stories import BRANCH


def _receipts(run_cli: RunCli, repo: Repo) -> list[object]:
    listed = run_cli("episode", "list", "--json", cwd=repo.root)
    assert listed.code == 0, listed.err
    return json.loads(listed.out)["items"]


def _parsers(parser: argparse.ArgumentParser) -> Iterator[argparse.ArgumentParser]:
    yield parser
    for action in cast(list[argparse.Action], vars(parser)["_actions"]):
        choices: object = action.choices
        if isinstance(choices, dict):
            for child in cast(dict[str, argparse.ArgumentParser], choices).values():
                yield from _parsers(child)


def test_s72_the_cli_refuses_a_shortened_option_on_every_command(
    js_repo: Repo, run_cli: RunCli
) -> None:
    js_repo.story_branch(BRANCH)

    shortened = run_cli(
        "receipt",
        "record",
        "--role",
        "coder",
        "--rol",
        "code-reviewer",
        "--verdict",
        "approved",
        "--session",
        "s1",
        "--summary",
        "ok",
        cwd=js_repo.root,
    )
    only = run_cli("gate", "--only", "plan", "--o", "test", cwd=js_repo.root)
    host = run_cli("gate", "--ho", cwd=js_repo.root)

    assert shortened.code == 2
    assert _receipts(run_cli, js_repo) == []
    assert only.code == 2
    assert host.code == 2
    parsers = list(_parsers(cli.build_parser()))
    assert len(parsers) > 30
    assert [p.prog for p in parsers if p.allow_abbrev] == []
