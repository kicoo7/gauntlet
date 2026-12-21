import json
import os
import subprocess
import sys
from pathlib import Path
from typing import cast

import pytest

from gauntlet.gate.static import rules

ROOT = Path(__file__).parents[2]
ARGPARSE = "gauntlet-no-argparse-abbrev"
RUN_SHELL = "gauntlet-no-unchecked-run-shell"

ARGPARSE_SAMPLE = """\
import argparse
from argparse import ArgumentParser

bare = ArgumentParser()
named = argparse.ArgumentParser(prog="tool")
allowed = argparse.ArgumentParser(allow_abbrev=True)
closed = argparse.ArgumentParser(prog="tool", allow_abbrev=False)
also_closed = ArgumentParser(allow_abbrev=False)
commands = closed.add_subparsers()
gate = commands.add_parser("gate", help="run the checks")
lock = commands.add_parser("lock", allow_abbrev=False)
spread = commands.add_parser(
    "spread",
    allow_abbrev=False,
)
closed.add_argument("--force")
"""
ARGPARSE_HITS = [4, 5, 6, 10]

RUN_SHELL_SAMPLE = """\
from gauntlet.gate import gate_checks
from gauntlet.gate.gate_checks import run_shell

run_shell("make", root, ())
gate_checks.run_shell("make", root, ())
ran = run_shell("make", root, ())


def passes(line):
    gate_checks.run_shell(line, root, ())
    return True


def resolves(program):
    return run_shell(f"command -v {program}", root, ()).code == 0


if run_shell("make", root, ()).code != 0:
    raise SystemExit(1)
checked = gate_checks.run_shell("make", root, ())
"""
RUN_SHELL_HITS = [4, 5, 10]


@pytest.fixture(autouse=True)
def ast_grep_on_path(monkeypatch: pytest.MonkeyPatch) -> None:
    """Puts the ast-grep of this project's environment first on the PATH."""
    folder = Path(sys.executable).parent
    monkeypatch.setenv("PATH", f"{folder}{os.pathsep}{os.environ['PATH']}")


def hit_lines(tmp_path: Path, rule_id: str, sample: str) -> list[int]:
    """The 1-based start lines of the hits of the rule in `sample`, read from the JSON that
    `ast-grep scan` prints: its exit code says only whether there were hits."""
    rule = ROOT / "rules" / f"{rule_id}.yml"
    assert rule.is_file(), f"{rule} does not exist"
    (tmp_path / "sample.py").write_text(sample, encoding="utf-8")
    done = subprocess.run(
        ["ast-grep", "scan", "--rule", str(rule), "--json", "sample.py"],
        cwd=tmp_path,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        check=False,
    )
    try:
        loaded = cast(object, json.loads(done.stdout))
    except ValueError:
        pytest.fail(f"ast-grep printed no JSON (exit code {done.returncode})\n{done.stderr}")
    assert isinstance(loaded, list), done.stdout
    hits = cast(list[dict[str, object]], loaded)
    assert {hit.get("ruleId") for hit in hits} <= {rule_id}, done.stdout
    starts = [cast(dict[str, dict[str, int]], hit["range"])["start"]["line"] for hit in hits]
    return sorted(line + 1 for line in starts)


def test_s1_rule_verify_accepts_the_argparse_abbreviation_rule() -> None:
    assert rules.verify(ROOT, ARGPARSE).ok


def test_s2_the_argparse_rule_reports_only_parsers_without_allow_abbrev_false(
    tmp_path: Path,
) -> None:
    assert hit_lines(tmp_path, ARGPARSE, ARGPARSE_SAMPLE) == ARGPARSE_HITS


def test_s3_rule_verify_accepts_the_unchecked_run_shell_rule() -> None:
    assert rules.verify(ROOT, RUN_SHELL).ok


def test_s4_the_run_shell_rule_reports_only_calls_whose_result_is_discarded(
    tmp_path: Path,
) -> None:
    assert hit_lines(tmp_path, RUN_SHELL, RUN_SHELL_SAMPLE) == RUN_SHELL_HITS
