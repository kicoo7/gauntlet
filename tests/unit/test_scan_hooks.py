import json
from pathlib import Path
from typing import Any

import pytest

from tests.conftest import Repo, RunCli


@pytest.fixture(autouse=True)
def only_git_on_path(bin_dir: Path) -> Path:
    return bin_dir


def scan(run_cli: RunCli, repo: Repo, files: dict[str, str]) -> dict[str, Any]:
    for name, text in files.items():
        repo.write(name, text)
    if files:
        repo.commit("Add the hooks")
    result = run_cli("init-scan", "--json", cwd=repo.root)
    assert result.code == 0, result.err
    return json.loads(result.out)


def hooks(run_cli: RunCli, repo: Repo, files: dict[str, str]) -> list[dict[str, Any]]:
    return scan(run_cli, repo, files)["hooks"]


def package(**keys: object) -> str:
    return json.dumps({"name": "shop", **keys})


def test_a_repository_without_a_pre_commit_hook_lists_none(repo: Repo, run_cli: RunCli) -> None:
    found = scan(run_cli, repo, {})

    assert found["hooks"] == []
    assert found["git"]["hooksPath"] is None


def test_a_husky_hook_that_runs_tests_and_types_shows_the_lines(
    js_repo: Repo, run_cli: RunCli
) -> None:
    hook = (
        '#!/usr/bin/env sh\n. "$(dirname -- "$0")/_/husky.sh"\n\nnpx vitest run\nnpx tsc --noEmit\n'
    )

    assert hooks(run_cli, js_repo, {".husky/pre-commit": hook}) == [
        {
            "kind": "husky",
            "path": ".husky/pre-commit",
            "runsTests": True,
            "runsTypes": True,
            "evidence": [
                {"runs": "tests", "line": "npx vitest run", "lineNumber": 4},
                {"runs": "types", "line": "npx tsc --noEmit", "lineNumber": 5},
            ],
        }
    ]


def test_a_husky_hook_that_only_lints_runs_neither(js_repo: Repo, run_cli: RunCli) -> None:
    hook = "# npm test would be too slow here\nnpx eslint .\nnpx prettier --check .\n"

    assert hooks(run_cli, js_repo, {".husky/pre-commit": hook}) == [
        {
            "kind": "husky",
            "path": ".husky/pre-commit",
            "runsTests": False,
            "runsTypes": False,
            "evidence": [],
        }
    ]


def test_a_hook_line_that_starts_a_package_script_is_judged_by_that_script(
    js_repo: Repo, run_cli: RunCli
) -> None:
    files = {
        ".husky/pre-commit": "pnpm run verify\nnpm test\nyarn build\n",
        "package.json": package(
            scripts={"verify": "tsc --noEmit && vitest run", "test": "jest", "build": "vite build"}
        ),
    }

    found = hooks(run_cli, js_repo, files)

    via = "package.json script verify: tsc --noEmit && vitest run"
    assert (found[0]["runsTests"], found[0]["runsTypes"]) == (True, True)
    assert found[0]["evidence"] == [
        {"runs": "tests", "line": "pnpm run verify", "lineNumber": 1, "via": via},
        {"runs": "types", "line": "pnpm run verify", "lineNumber": 1, "via": via},
        {"runs": "tests", "line": "npm test", "lineNumber": 2},
    ]


def test_a_hook_that_runs_lint_staged_is_judged_by_the_lint_staged_commands(
    js_repo: Repo, run_cli: RunCli
) -> None:
    files = {
        ".husky/pre-commit": "npx lint-staged\n",
        "package.json": package(
            **{
                "lint-staged": {
                    "*.ts": ["eslint --fix", "vitest related --run"],
                    "*.md": "prettier",
                }
            }
        ),
    }

    assert hooks(run_cli, js_repo, files) == [
        {
            "kind": "husky",
            "path": ".husky/pre-commit",
            "runsTests": True,
            "runsTypes": False,
            "evidence": [
                {
                    "runs": "tests",
                    "line": "npx lint-staged",
                    "lineNumber": 1,
                    "via": "lint-staged *.ts: vitest related --run",
                }
            ],
        }
    ]


@pytest.mark.parametrize(
    ("name", "text"),
    [
        (".lintstagedrc", '{"*.py": "mypy"}'),
        (".lintstagedrc.json", '{"*.py": ["ruff check", "mypy"]}'),
        (".lintstagedrc.yaml", "'*.py':\n  - mypy\n"),
        (".lintstagedrc.yml", "'*.py': mypy\n"),
    ],
)
def test_lint_staged_commands_are_read_from_its_own_configuration_file(
    js_repo: Repo, run_cli: RunCli, name: str, text: str
) -> None:
    found = hooks(run_cli, js_repo, {".husky/pre-commit": "npx lint-staged\n", name: text})

    assert (found[0]["runsTests"], found[0]["runsTypes"]) == (False, True)
    assert found[0]["evidence"] == [
        {
            "runs": "types",
            "line": "npx lint-staged",
            "lineNumber": 1,
            "via": "lint-staged *.py: mypy",
        }
    ]


def test_lint_staged_without_a_hook_line_that_runs_it_shows_nothing(
    js_repo: Repo, run_cli: RunCli
) -> None:
    files = {
        ".husky/pre-commit": "npx eslint .\n",
        "package.json": package(**{"lint-staged": {"*.ts": "vitest related --run"}}),
    }

    found = hooks(run_cli, js_repo, files)

    assert (found[0]["runsTests"], found[0]["evidence"]) == (False, [])


@pytest.mark.parametrize("name", ["lint-staged.config.js", ".lintstagedrc.mjs"])
def test_a_lint_staged_configuration_that_is_a_script_leaves_the_answer_unknown(
    js_repo: Repo, run_cli: RunCli, name: str
) -> None:
    files = {".husky/pre-commit": "npx lint-staged\n", name: "export default {};\n"}

    assert hooks(run_cli, js_repo, files) == [
        {
            "kind": "husky",
            "path": ".husky/pre-commit",
            "runsTests": None,
            "runsTypes": None,
            "evidence": [],
            "unknown": (
                f"the hook runs lint-staged, and its configuration {name} is a script: not read"
            ),
        }
    ]


def test_what_a_hook_shows_counts_even_when_the_rest_is_unknown(
    js_repo: Repo, run_cli: RunCli
) -> None:
    files = {
        ".husky/pre-commit": "npx lint-staged\nnpx tsc --noEmit\n",
        "lint-staged.config.js": "export default {};\n",
    }

    found = hooks(run_cli, js_repo, files)

    assert (found[0]["runsTests"], found[0]["runsTypes"]) == (None, True)
    assert "unknown" in found[0]


PRE_COMMIT = """\
default_stages: [pre-commit]
repos:
  - repo: https://github.com/astral-sh/ruff-pre-commit
    rev: v0.6.9
    hooks:
      - id: ruff
      - id: ruff-format
  - repo: https://github.com/pre-commit/mirrors-mypy
    rev: v1.11.2
    hooks:
      - id: mypy
        args: [--strict]
  - repo: local
    hooks:
      - id: unit
        name: unit tests
        entry: uv run pytest
        args: [-q]
        language: system
      - id: slow
        entry: uv run pytest tests/slow
        language: system
        stages: [pre-push]
      - id: types-again
        entry: pyright
        language: system
        stages: [manual]
"""


def test_the_pre_commit_framework_is_judged_by_the_hooks_that_run_at_commit(
    python_repo: Repo, run_cli: RunCli
) -> None:
    assert hooks(run_cli, python_repo, {".pre-commit-config.yaml": PRE_COMMIT}) == [
        {
            "kind": "pre-commit",
            "path": ".pre-commit-config.yaml",
            "runsTests": True,
            "runsTypes": True,
            "evidence": [
                {"runs": "types", "line": "- id: mypy", "lineNumber": 11},
                {"runs": "tests", "line": "- id: unit", "lineNumber": 15},
            ],
        }
    ]


def test_a_pre_commit_hook_is_shown_on_its_own_line_not_on_one_with_a_longer_id(
    python_repo: Repo, run_cli: RunCli
) -> None:
    config = (
        "repos:\n  - repo: local\n    hooks:\n"
        "      - id: mypy-baseline\n        entry: python tools/baseline.py\n"
        "      - id: mypy\n        entry: mypy\n"
        "      - {id: pytest, entry: pytest}\n"
    )

    found = hooks(run_cli, python_repo, {".pre-commit-config.yaml": config})

    assert found[0]["evidence"] == [
        {"runs": "types", "line": "- id: mypy", "lineNumber": 6},
        {"runs": "tests", "line": "- {id: pytest, entry: pytest}", "lineNumber": 8},
    ]


def test_pre_commit_hooks_of_other_stages_do_not_count(python_repo: Repo, run_cli: RunCli) -> None:
    config = (
        "default_stages: [pre-push]\nrepos:\n  - repo: local\n    hooks:\n"
        "      - id: pytest\n        entry: pytest\n        language: system\n"
        "      - id: mypy\n        entry: mypy\n        language: system\n"
        "        stages: [commit]\n"
    )

    found = hooks(run_cli, python_repo, {".pre-commit-config.yaml": config})

    assert (found[0]["runsTests"], found[0]["runsTypes"]) == (False, True)
    assert found[0]["evidence"] == [{"runs": "types", "line": "- id: mypy", "lineNumber": 8}]


def test_a_pre_commit_configuration_that_does_not_parse_leaves_the_answer_unknown(
    python_repo: Repo, run_cli: RunCli
) -> None:
    found = scan(run_cli, python_repo, {".pre-commit-config.yaml": "repos: [\n"})

    hook = found["hooks"][0]
    assert (hook["kind"], hook["runsTests"], hook["runsTypes"]) == ("pre-commit", None, None)
    assert hook["unknown"].startswith(".pre-commit-config.yaml was not read: it does not parse: ")
    assert [entry["path"] for entry in found["unread"]] == [".pre-commit-config.yaml"]


LEFTHOOK = """\
pre-push:
  commands:
    e2e:
      run: npx playwright test
pre-commit:
  parallel: true
  commands:
    lint:
      glob: "*.ts"
      run: npx eslint {staged_files}
    types:
      run: npx tsc --noEmit
  jobs:
    - name: unit
      run: |
        # only the related ones
        npx vitest related --run {staged_files}
"""


def test_lefthook_is_judged_by_the_run_lines_of_its_pre_commit_part(
    js_repo: Repo, run_cli: RunCli
) -> None:
    assert hooks(run_cli, js_repo, {"lefthook.yml": LEFTHOOK}) == [
        {
            "kind": "lefthook",
            "path": "lefthook.yml",
            "runsTests": True,
            "runsTypes": True,
            "evidence": [
                {"runs": "types", "line": "run: npx tsc --noEmit", "lineNumber": 12},
                {
                    "runs": "tests",
                    "line": "npx vitest related --run {staged_files}",
                    "lineNumber": 17,
                },
            ],
        }
    ]


def test_a_lefthook_toml_file_is_read_too(python_repo: Repo, run_cli: RunCli) -> None:
    config = '[pre-commit.commands.tests]\nrun = "uv run pytest -q"\n'

    found = hooks(run_cli, python_repo, {"lefthook.toml": config})

    assert (found[0]["kind"], found[0]["path"]) == ("lefthook", "lefthook.toml")
    assert found[0]["evidence"] == [
        {"runs": "tests", "line": 'run = "uv run pytest -q"', "lineNumber": 2}
    ]
    assert found[0]["runsTypes"] is False


def test_the_hook_in_the_folder_core_hooks_path_names_is_read(
    python_repo: Repo, run_cli: RunCli
) -> None:
    python_repo.git("config", "core.hooksPath", ".githooks")

    found = scan(run_cli, python_repo, {".githooks/pre-commit": "#!/bin/sh\nmake test\nmypy src\n"})

    assert found["git"]["hooksPath"] == ".githooks"
    assert found["hooks"] == [
        {
            "kind": "core.hooksPath",
            "path": ".githooks/pre-commit",
            "runsTests": True,
            "runsTypes": True,
            "evidence": [
                {"runs": "tests", "line": "make test", "lineNumber": 2},
                {"runs": "types", "line": "mypy src", "lineNumber": 3},
            ],
        }
    ]


def test_a_core_hooks_path_inside_the_checkout_may_be_written_in_full(
    python_repo: Repo, run_cli: RunCli
) -> None:
    python_repo.git("config", "core.hooksPath", str(python_repo.root / "tools" / "hooks"))

    found = hooks(run_cli, python_repo, {"tools/hooks/pre-commit": "pytest\n"})

    assert [(hook["path"], hook["runsTests"]) for hook in found] == [
        ("tools/hooks/pre-commit", True)
    ]


def test_a_core_hooks_path_outside_the_checkout_is_not_read_and_the_answer_is_unknown(
    python_repo: Repo, run_cli: RunCli, tmp_path_factory: pytest.TempPathFactory
) -> None:
    outside = tmp_path_factory.mktemp("hooks").resolve()
    (outside / "pre-commit").write_text("pytest\n", encoding="utf-8")
    python_repo.git("config", "core.hooksPath", str(outside))

    found = scan(run_cli, python_repo, {})

    assert found["git"]["hooksPath"] == str(outside)
    assert found["hooks"] == [
        {
            "kind": "core.hooksPath",
            "path": str(outside),
            "runsTests": None,
            "runsTypes": None,
            "evidence": [],
            "unknown": f"core.hooksPath is {outside}, outside the checkout: its hook was not read",
        }
    ]


def test_a_core_hooks_path_without_a_pre_commit_file_lists_no_hook(
    python_repo: Repo, run_cli: RunCli
) -> None:
    python_repo.git("config", "core.hooksPath", ".githooks")

    found = scan(run_cli, python_repo, {".githooks/pre-push": "pytest\n"})

    assert (found["git"]["hooksPath"], found["hooks"]) == (".githooks", [])


def test_the_husky_folder_as_core_hooks_path_lists_the_husky_hook_once(
    js_repo: Repo, run_cli: RunCli
) -> None:
    js_repo.git("config", "core.hooksPath", ".husky/_")
    js_repo.write(".husky/_/pre-commit", '. "$(dirname "$0")/h"\n')

    found = hooks(run_cli, js_repo, {".husky/pre-commit": "npm test\n"})

    assert [(hook["kind"], hook["path"]) for hook in found] == [("husky", ".husky/pre-commit")]


def test_every_kind_of_hook_a_repository_has_is_listed(js_repo: Repo, run_cli: RunCli) -> None:
    js_repo.git("config", "core.hooksPath", "hooks")
    files = {
        ".husky/pre-commit": "npm test\n",
        ".pre-commit-config.yaml": "repos: []\n",
        "lefthook.yml": "pre-commit:\n  commands: {}\n",
        "lefthook.toml": "",
        "hooks/pre-commit": "npx tsc --noEmit\n",
    }

    found = hooks(run_cli, js_repo, files)

    assert [
        (hook["kind"], hook["path"], hook["runsTests"], hook["runsTypes"]) for hook in found
    ] == [
        ("husky", ".husky/pre-commit", True, False),
        ("pre-commit", ".pre-commit-config.yaml", False, False),
        ("lefthook", "lefthook.yml", False, False),
        ("lefthook", "lefthook.toml", False, False),
        ("core.hooksPath", "hooks/pre-commit", False, True),
    ]


def test_a_hook_file_that_cannot_be_read_leaves_the_answer_unknown(
    js_repo: Repo, run_cli: RunCli
) -> None:
    path = js_repo.root / ".husky" / "pre-commit"
    path.parent.mkdir()
    path.write_bytes(b"npm test \xff\xfe\n")
    js_repo.commit("Add a hook")

    found = hooks(run_cli, js_repo, {})

    assert (found[0]["runsTests"], found[0]["runsTypes"], found[0]["evidence"]) == (None, None, [])
    assert found[0]["unknown"].startswith(".husky/pre-commit was not read: ")


def test_a_credential_in_a_hook_line_is_hidden(js_repo: Repo, run_cli: RunCli) -> None:
    token = "ghp_" + "a1B2" * 9
    hook = f"GITHUB_TOKEN={token} npm test\n"

    found = hooks(run_cli, js_repo, {".husky/pre-commit": hook})

    assert found[0]["evidence"] == [
        {"runs": "tests", "line": "GITHUB_TOKEN=[redacted] npm test", "lineNumber": 1}
    ]


def test_a_husky_4_hook_in_package_json_is_judged_like_a_hook_file(
    js_repo: Repo, run_cli: RunCli
) -> None:
    manifest = json.dumps(
        {
            "name": "shop",
            "scripts": {"check": "tsc --noEmit"},
            "husky": {"hooks": {"pre-commit": "npm run check && jest", "pre-push": "npm run e2e"}},
        },
        indent=2,
    )

    assert hooks(run_cli, js_repo, {"package.json": manifest}) == [
        {
            "kind": "husky",
            "path": "package.json",
            "runsTests": True,
            "runsTypes": True,
            "evidence": [
                {"runs": "tests", "line": "npm run check && jest", "lineNumber": 8},
                {
                    "runs": "types",
                    "line": "npm run check && jest",
                    "lineNumber": 8,
                    "via": "package.json script check: tsc --noEmit",
                },
            ],
        }
    ]


@pytest.mark.parametrize(
    "husky",
    [{"hooks": {"pre-push": "npm test"}}, {"hooks": {"pre-commit": ["npm test"]}}, "npm test"],
)
def test_a_husky_key_without_a_pre_commit_command_is_no_hook(
    js_repo: Repo, run_cli: RunCli, husky: object
) -> None:
    assert hooks(run_cli, js_repo, {"package.json": package(husky=husky)}) == []


def test_a_lefthook_file_whose_aliases_repeat_one_command_many_times_shows_it_once(
    js_repo: Repo, run_cli: RunCli
) -> None:
    config = "a0: &a0 [{run: npx vitest run}]\n" + "".join(
        f"a{level}: &a{level} [*a{level - 1}, *a{level - 1}]\n" for level in range(1, 17)
    )

    found = hooks(run_cli, js_repo, {"lefthook.yml": f"{config}pre-commit:\n  commands: *a16\n"})

    assert found[0]["evidence"] == [
        {"runs": "tests", "line": "a0: &a0 [{run: npx vitest run}]", "lineNumber": 1}
    ]


def test_a_lefthook_run_that_is_no_text_is_not_read_as_a_command(
    js_repo: Repo, run_cli: RunCli
) -> None:
    config = "pre-commit:\n  commands:\n    tests:\n      run: [npx, vitest, run]\n"

    found = hooks(run_cli, js_repo, {"lefthook.yml": config})

    assert (found[0]["runsTests"], found[0]["evidence"]) == (False, [])
