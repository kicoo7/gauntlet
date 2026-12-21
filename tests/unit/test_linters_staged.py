import json
import shlex
import sys
from pathlib import Path

import pytest

from gauntlet.core import config
from gauntlet.gate.static import linters
from tests.conftest import Repo

FAKE = Path(__file__).parents[1] / "fake_linter.py"
SKIPPED = (
    "; eslint not checked by the hook: the eslint line does not read stdin; the gate checks it"
)
ONE_PARENT: list[tuple[dict[str, bytes], dict[str, str]]] = [
    ({"src/tax.ts": b"export const x = 1;\n", "tools/build.py": b"x = 1\n"}, {})
]


def fake(tool: str) -> str:
    return f"{shlex.quote(sys.executable)} {shlex.quote(str(FAKE))} {tool}"


def test_s961_new_ruff_hit_fails_the_hook_when_eslint_line_does_not_read_stdin(
    js_repo: Repo,
) -> None:
    result = linters.check_staged(
        js_repo.root,
        config.Config(linters={"eslint": fake("eslint"), "ruff": fake("ruff")}),
        ["src/tax.ts", "tools/build.py"],
        {"src/tax.ts": b"debugger;\n", "tools/build.py": b'console.log("x")\n'},
        parents=ONE_PARENT,
    )
    assert result.status == "fail"
    assert result.detail == (
        "1 files, 0 existing hits kept, 1 new: "
        "tools/build.py: 1 hit of no-console (ruff), 0 at HEAD" + SKIPPED
    )


def test_s962_other_linters_are_measured_and_pass_when_eslint_line_does_not_read_stdin(
    js_repo: Repo,
) -> None:
    result = linters.check_staged(
        js_repo.root,
        config.Config(linters={"eslint": fake("eslint"), "ruff": fake("ruff")}),
        ["src/tax.ts", "tools/build.py"],
        {"src/tax.ts": b"debugger;\n", "tools/build.py": b"x = 2\n"},
        parents=ONE_PARENT,
    )
    assert result.status == "pass"
    assert result.detail == "1 files, 0 existing hits kept, 0 new" + SKIPPED


def test_s963_nested_dep_dirs_entry_does_not_crash_the_hook_rules_check(js_repo: Repo) -> None:
    (js_repo.root / "packages" / "web" / "node_modules").mkdir(parents=True)
    result = linters.check_staged(
        js_repo.root,
        config.Config(linters={"oxlint": fake("oxlint")}, dep_dirs=("packages/web/node_modules",)),
        ["src/new.ts"],
        {"src/new.ts": b"debugger;\n"},
        parents=[],
    )
    assert result.status == "fail"
    assert result.detail == (
        "1 files, 0 existing hits kept, 1 new: "
        "src/new.ts: 1 hit of eslint(no-debugger) (oxlint), 0 at HEAD"
    )


def test_s964_eslint_alone_or_beside_a_missing_linter_keeps_its_result(js_repo: Repo) -> None:
    staged = {"src/tax.ts": b"debugger;\n"}
    alone = linters.check_staged(
        js_repo.root,
        config.Config(linters={"eslint": fake("eslint")}),
        ["src/tax.ts"],
        staged,
        parents=ONE_PARENT,
    )
    assert alone.status == "pass"
    assert alone.detail == (
        "rules not checked by the hook: the eslint line does not read stdin; the gate checks them"
    )

    with_missing = linters.check_staged(
        js_repo.root,
        config.Config(linters={"eslint": fake("eslint"), "ruff": "no-such-linter"}),
        ["src/tax.ts", "tools/build.py"],
        {**staged, "tools/build.py": b"x = 1\n"},
        parents=ONE_PARENT,
    )
    assert with_missing.status == "fail"
    assert with_missing.detail.startswith("configured linter not installed: ruff")


def test_s965_top_level_dep_dirs_entry_still_works(js_repo: Repo) -> None:
    result = linters.check_staged(
        js_repo.root,
        config.Config(linters={"oxlint": fake("oxlint")}, dep_dirs=("node_modules",)),
        ["src/new.ts"],
        {"src/new.ts": b"debugger;\n"},
        parents=[],
    )
    assert result.status == "fail"
    assert result.detail == (
        "1 files, 0 existing hits kept, 1 new: "
        "src/new.ts: 1 hit of eslint(no-debugger) (oxlint), 0 at HEAD"
    )


def test_staged_content_that_matches_the_working_tree_is_linted_in_place(
    js_repo: Repo, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    log = tmp_path / "runs.jsonl"
    monkeypatch.setenv("FAKE_LINTER_LOG", str(log))
    js_repo.write("src/new.ts", "debugger;\n")
    result = linters.check_staged(
        js_repo.root,
        config.Config(linters={"oxlint": fake("oxlint")}),
        ["src/new.ts"],
        {"src/new.ts": b"debugger;\n"},
        parents=[],
    )
    assert result.status == "fail"
    runs = [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines()]
    assert [run["cwd"] for run in runs] == [str(js_repo.root)]
