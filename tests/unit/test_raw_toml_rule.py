import json
import os
import subprocess
import sys
from pathlib import Path
from typing import cast

import pytest

from gauntlet.gate.static import rules

ROOT = Path(__file__).parents[2]
RULE = "gauntlet-no-raw-toml-parse"

SAMPLE = """\
import re
import tomllib
from pathlib import Path

found = re.findall(r'"([A-Z]+)"', (root / "ruff.toml").read_text(encoding="utf-8"))
lines = (root / "ruff.toml").read_text().splitlines()
has_ruff = "[tool.ruff]" in Path("pyproject.toml").read_text()
rows = open(root / "Cargo.toml", encoding="utf-8").read().split("\\n")
data = tomllib.loads((root / "ruff.toml").read_text(encoding="utf-8"))
notes = (root / "notes.md").read_text().splitlines()
listed = "ruff.toml" in names


def selectors(root):
    text = (root / "ruff.toml").read_text(encoding="utf-8")
    return SELECTOR.findall(text)


def parsed(root):
    text = (root / "ruff.toml").read_text(encoding="utf-8")
    notes = (root / "notes.md").read_text(encoding="utf-8")
    return tomllib.loads(text), notes.splitlines()
"""
HITS = [5, 6, 7, 8, 16]


@pytest.fixture(autouse=True)
def ast_grep_on_path(monkeypatch: pytest.MonkeyPatch) -> None:
    """Puts the ast-grep of this project's environment first on the PATH."""
    folder = Path(sys.executable).parent
    monkeypatch.setenv("PATH", f"{folder}{os.pathsep}{os.environ['PATH']}")


def hit_lines(folder: Path, *paths: str) -> list[int]:
    """The 1-based start lines of the hits of the rule in `paths` below `folder`."""
    rule = ROOT / "rules" / f"{RULE}.yml"
    assert rule.is_file(), f"{rule} does not exist"
    done = subprocess.run(
        ["ast-grep", "scan", "--rule", str(rule), "--json", *paths],
        cwd=folder,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        check=False,
    )
    hits = cast(list[dict[str, dict[str, dict[str, int]]]], json.loads(done.stdout))
    return sorted(hit["range"]["start"]["line"] + 1 for hit in hits)


def test_s5_rule_verify_accepts_the_raw_toml_parse_rule() -> None:
    assert rules.verify(ROOT, RULE).ok


def test_s6_the_rule_reports_only_hand_parsing_of_toml_text(tmp_path: Path) -> None:
    (tmp_path / "sample.py").write_text(SAMPLE, encoding="utf-8")
    assert hit_lines(tmp_path, "sample.py") == HITS


def test_s7_the_code_of_this_repository_has_no_hit_of_the_rule() -> None:
    assert hit_lines(ROOT, "src", "tests") == []
