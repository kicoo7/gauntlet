from collections.abc import Mapping
from pathlib import Path

import pytest
import yaml

from gauntlet.scan_hooks import Hook, pre_commit


def _write(root: Path, files: Mapping[str, str]) -> set[str]:
    for name, text in files.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    return set(files)


PRE_COMMIT = """\
repos:
  - repo: https://github.com/astral-sh/ruff-pre-commit
    hooks:
      - id: ruff
      - id: ruff-format
        entry: not used
  - repo: local
    hooks:
      - id: pyright
        entry: uv run pyright
      - id: no-entry
      - entry: 7
        id: number-entry
  - repo: https://example.com/hooks
    hooks: not a list
  - just a string
"""


def test_husky_keeps_the_commands_without_comments_blanks_or_the_husky_sh_line(
    tmp_path: Path,
) -> None:
    text = (
        '#!/usr/bin/env sh\n. "$(dirname -- "$0")/_/husky.sh"\n\n'
        "  # lint first\n  npx lint-staged  \nnpm test\n"
    )
    tracked = _write(tmp_path, {".husky/pre-commit": text})

    assert pre_commit(tmp_path, tracked) == (
        Hook("npx lint-staged", ".husky/pre-commit"),
        Hook("npm test", ".husky/pre-commit"),
    )


def test_husky_skips_a_byte_order_mark(tmp_path: Path) -> None:
    tracked = _write(tmp_path, {".husky/pre-commit": "\ufeffnpm test\n"})

    assert pre_commit(tmp_path, tracked) == (Hook("npm test", ".husky/pre-commit"),)


def test_a_husky_hook_that_is_not_utf8_or_missing_gives_nothing(tmp_path: Path) -> None:
    (tmp_path / ".husky").mkdir()
    (tmp_path / ".husky" / "pre-commit").write_bytes(b"npm test \xff\n")

    assert pre_commit(tmp_path, {".husky/pre-commit"}) == ()
    assert pre_commit(tmp_path / "missing", {".husky/pre-commit"}) == ()


def test_pre_commit_config_keeps_ids_and_the_entries_of_local_hooks(tmp_path: Path) -> None:
    tracked = _write(tmp_path, {".pre-commit-config.yaml": PRE_COMMIT})

    assert [hook.run for hook in pre_commit(tmp_path, tracked)] == [
        "ruff",
        "ruff-format",
        "uv run pyright",
        "no-entry",
        "number-entry",
    ]


def test_lefthook_keeps_the_run_of_each_pre_commit_command(tmp_path: Path) -> None:
    text = (
        "pre-push:\n  commands:\n    audit:\n      run: npm audit\n"
        "pre-commit:\n  commands:\n"
        "    lint:\n      run: npx eslint {staged_files}\n"
        "    skipped:\n      glob: '*.ts'\n"
        "    odd: just a string\n"
        "    test:\n      run: npm test\n"
    )
    tracked = _write(tmp_path, {"lefthook.yaml": text})

    assert pre_commit(tmp_path, tracked) == (
        Hook("npx eslint {staged_files}", "lefthook.yaml"),
        Hook("npm test", "lefthook.yaml"),
    )


def test_the_hooks_come_in_the_order_husky_pre_commit_lefthook(tmp_path: Path) -> None:
    tracked = _write(
        tmp_path,
        {
            "lefthook.yml": "pre-commit:\n  commands:\n    a:\n      run: one\n",
            "lefthook.yaml": "pre-commit:\n  commands:\n    b:\n      run: two\n",
            ".pre-commit-config.yaml": "repos:\n  - repo: x\n    hooks:\n      - id: three\n",
            ".husky/pre-commit": "four\n",
        },
    )

    assert pre_commit(tmp_path, tracked) == (
        Hook("four", ".husky/pre-commit"),
        Hook("three", ".pre-commit-config.yaml"),
        Hook("one", "lefthook.yml"),
        Hook("two", "lefthook.yaml"),
    )


@pytest.mark.parametrize(
    "files",
    [
        {".pre-commit-config.yaml": "repos: [\n"},
        {".pre-commit-config.yaml": "- not an object\n"},
        {"lefthook.yml": "pre-commit: {\n"},
        {"lefthook.yml": "pre-commit:\n  commands: [run]\n"},
        {"web/.husky/pre-commit": "npm test\n"},
        {".husky/pre-push": "npm test\n"},
    ],
)
def test_a_config_that_does_not_parse_or_is_elsewhere_gives_nothing(
    tmp_path: Path, files: Mapping[str, str]
) -> None:
    tracked = _write(tmp_path, files)

    assert pre_commit(tmp_path, tracked) == ()


def test_an_untracked_config_gives_nothing(tmp_path: Path) -> None:
    _write(tmp_path, {".husky/pre-commit": "npm test\n", "lefthook.yml": "pre-commit: {}\n"})

    assert pre_commit(tmp_path, set()) == ()


def test_husky_joins_a_command_continued_with_a_trailing_backslash(tmp_path: Path) -> None:
    text = "npx tsc \\\n  --noEmit\nnpm test\t\\\r\n\t-- --run \\\n  --bail\n"
    tracked = _write(tmp_path, {".husky/pre-commit": text})

    assert pre_commit(tmp_path, tracked) == (
        Hook("npx tsc --noEmit", ".husky/pre-commit"),
        Hook("npm test -- --run --bail", ".husky/pre-commit"),
    )


STAGED = """\
repos:
  - repo: local
    hooks:
      - id: unset
      - id: commit
        stages: [commit]
      - id: pre-commit
        stages: [pre-push, pre-commit]
      - id: commit-msg
        stages: [commit-msg]
      - id: pre-push
        stages: [pre-push]
      - id: manual
        stages: [manual]
      - id: empty
        stages: []
"""


def test_pre_commit_config_keeps_only_the_hooks_of_the_pre_commit_stage(tmp_path: Path) -> None:
    tracked = _write(tmp_path, {".pre-commit-config.yaml": STAGED})

    assert [hook.run for hook in pre_commit(tmp_path, tracked)] == [
        "unset",
        "commit",
        "pre-commit",
        "empty",
    ]


@pytest.mark.parametrize(
    ("default", "runs"),
    [
        ("[pre-push]", ["commit", "pre-commit"]),
        ("[commit-msg, commit]", ["unset", "commit", "pre-commit", "empty"]),
        ("[]", ["unset", "commit", "pre-commit", "empty"]),
        ("pre-push", ["unset", "commit", "pre-commit", "empty"]),
    ],
)
def test_a_hook_without_stages_runs_at_the_default_stages(
    tmp_path: Path, default: str, runs: list[str]
) -> None:
    text = f"default_stages: {default}\n{STAGED}"
    tracked = _write(tmp_path, {".pre-commit-config.yaml": text})

    assert [hook.run for hook in pre_commit(tmp_path, tracked)] == runs


def test_a_multi_line_lefthook_run_gives_a_hook_per_line(tmp_path: Path) -> None:
    text = (
        "pre-commit:\n  commands:\n    lint:\n      run: |\n"
        "        npx eslint {staged_files}\n\n        npx prettier --check {staged_files}\n"
    )
    tracked = _write(tmp_path, {"lefthook.yaml": text})

    assert pre_commit(tmp_path, tracked) == (
        Hook("npx eslint {staged_files}", "lefthook.yaml"),
        Hook("npx prettier --check {staged_files}", "lefthook.yaml"),
    )


def test_a_lefthook_run_drops_its_comment_lines(tmp_path: Path) -> None:
    text = (
        "pre-commit:\n  commands:\n    multi:\n      run: |\n"
        "        npm run lint\n        # a comment\n        npm test\n"
    )
    tracked = _write(tmp_path, {"lefthook.yml": text})

    assert pre_commit(tmp_path, tracked) == (
        Hook("npm run lint", "lefthook.yml"),
        Hook("npm test", "lefthook.yml"),
    )


@pytest.mark.parametrize("name", [".husky/pre-commit", "lefthook.yml"])
def test_a_comment_ending_in_a_backslash_does_not_swallow_the_next_command(
    tmp_path: Path, name: str
) -> None:
    script = "# note: slow \\\nnpm run typecheck\n"
    text = script if name.startswith(".husky") else yaml.safe_dump(_lefthook(script))
    tracked = _write(tmp_path, {name: text})

    assert pre_commit(tmp_path, tracked) == (Hook("npm run typecheck", name),)


def test_a_comment_or_blank_line_after_a_continued_line_ends_the_command(tmp_path: Path) -> None:
    text = "npm test \\\n  # a comment \\\nnpm run lint \\\n\nnpm run build \\"
    tracked = _write(tmp_path, {".husky/pre-commit": text})

    assert pre_commit(tmp_path, tracked) == (
        Hook("npm test", ".husky/pre-commit"),
        Hook("npm run lint", ".husky/pre-commit"),
        Hook("npm run build", ".husky/pre-commit"),
    )


def test_a_lefthook_command_skipped_with_true_is_left_out(tmp_path: Path) -> None:
    commands = {
        "skipped": {"skip": True, "run": "npm run never"},
        "conditional": {"skip": ["merge", "rebase"], "run": "npm test"},
        "not-skipped": {"skip": False, "run": "npm run lint"},
    }
    text = yaml.safe_dump({"pre-commit": {"commands": commands}}, sort_keys=False)
    tracked = _write(tmp_path, {"lefthook.yml": text})

    assert pre_commit(tmp_path, tracked) == (
        Hook("npm test", "lefthook.yml"),
        Hook("npm run lint", "lefthook.yml"),
    )


def _lefthook(run: str) -> dict[str, object]:
    return {"pre-commit": {"commands": {"only": {"run": run}}}}
