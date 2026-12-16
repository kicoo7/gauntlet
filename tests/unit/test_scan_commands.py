import json
from collections.abc import Mapping
from pathlib import Path

import pytest

from gauntlet import scan
from gauntlet.scan_commands import (
    Candidate,
    loaded,
    package_commands,
    pyproject_commands,
    script_kind,
)
from tests.conftest import run_git


def _write(root: Path, files: Mapping[str, str]) -> set[str]:
    for name, text in files.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    return set(files)


def _package(scripts: Mapping[str, str]) -> str:
    return json.dumps({"name": "shop", "scripts": scripts})


@pytest.mark.parametrize(
    ("name", "kind"),
    [
        ("test", "test"),
        ("test:unit", "test"),
        ("lint", "lint"),
        ("lint:css", "lint"),
        ("typecheck", "types"),
        ("check-types", "types"),
        ("tsc", "types"),
        ("Types", "types"),
        ("coverage", "coverage"),
        ("test:coverage", "coverage"),
        ("bench", "bench"),
        ("benchmark", "bench"),
        ("test:bench", "bench"),
        ("lint:types", "types"),
        ("test:lint", "lint"),
        ("lint:fix", None),
        ("format", None),
        ("test:watch", None),
        ("dev", None),
        ("build", None),
    ],
)
def test_script_kind_reads_the_name(name: str, kind: str | None) -> None:
    assert script_kind(name) == kind


@pytest.mark.parametrize(
    ("lock", "runner"),
    [
        ("pnpm-lock.yaml", "pnpm"),
        ("yarn.lock", "yarn"),
        ("bun.lock", "bun"),
        ("package-lock.json", "npm"),
    ],
)
def test_package_commands_run_with_the_root_lock_files_runner(
    tmp_path: Path, lock: str, runner: str
) -> None:
    tracked = _write(tmp_path, {"package.json": _package({"test": "vitest"}), lock: ""})

    assert package_commands(tmp_path, tracked) == (
        Candidate("test", f"{runner} run test", "package.json script test"),
    )


def test_a_lock_file_in_a_folder_does_not_choose_the_runner(tmp_path: Path) -> None:
    tracked = _write(
        tmp_path, {"package.json": _package({"lint": "eslint"}), "web/pnpm-lock.yaml": ""}
    )

    assert package_commands(tmp_path, tracked)[0].command == "npm run lint"


def test_a_nested_package_json_runs_from_its_folder_after_the_root(tmp_path: Path) -> None:
    tracked = _write(
        tmp_path,
        {
            "apps/web/package.json": _package({"test": "jest", "bench": "vitest bench"}),
            "package.json": _package({"lint": "eslint ."}),
            "packages/my ui/package.json": _package({"test:coverage": "jest --coverage"}),
            "src/notpackage.json": _package({"test": "jest"}),
        },
    )

    assert package_commands(tmp_path, tracked) == (
        Candidate("lint", "npm run lint", "package.json script lint"),
        Candidate("test", "cd apps/web && npm run test", "apps/web/package.json script test"),
        Candidate("bench", "cd apps/web && npm run bench", "apps/web/package.json script bench"),
        Candidate(
            "coverage",
            "cd 'packages/my ui' && npm run test:coverage",
            "packages/my ui/package.json script test:coverage",
        ),
    )


def test_a_script_name_with_a_space_is_quoted(tmp_path: Path) -> None:
    tracked = _write(tmp_path, {"package.json": _package({"test all": "jest"})})

    assert package_commands(tmp_path, tracked)[0].command == "npm run 'test all'"


def test_npm_lifecycle_scripts_around_another_script_are_left_out(tmp_path: Path) -> None:
    scripts = {
        "pretest": "tsc",
        "test": "jest",
        "posttest": "rm -rf tmp",
        "prelint": "echo",
        "lint": "eslint .",
        "postlint:css": "echo",
        "pretypecheck": "echo",
        "posttest:bench": "vitest bench",
    }
    tracked = _write(tmp_path, {"package.json": _package(scripts)})

    assert package_commands(tmp_path, tracked) == (
        Candidate("test", "npm run test", "package.json script test"),
        Candidate("lint", "npm run lint", "package.json script lint"),
        Candidate("lint", "npm run postlint:css", "package.json script postlint:css"),
        Candidate("types", "npm run pretypecheck", "package.json script pretypecheck"),
        Candidate("bench", "npm run posttest:bench", "package.json script posttest:bench"),
    )


def test_a_script_that_is_not_a_string_is_left_out(tmp_path: Path) -> None:
    text = json.dumps(
        {"scripts": {"lint": 7, "test": ["a"], "pretypecheck": "tsc", "typecheck": None}}
    )
    tracked = _write(tmp_path, {"package.json": text})

    assert package_commands(tmp_path, tracked) == (
        Candidate("types", "npm run pretypecheck", "package.json script pretypecheck"),
    )


@pytest.mark.parametrize(
    "text",
    [
        "{not json",
        "[1, 2]",
        '{"scripts": ["test"]}',
        '{"name": "shop"}',
    ],
)
def test_a_package_json_without_readable_scripts_gives_none(tmp_path: Path, text: str) -> None:
    tracked = _write(tmp_path, {"package.json": text})

    assert package_commands(tmp_path, tracked) == ()


def test_an_untracked_package_json_and_a_missing_one_give_none(tmp_path: Path) -> None:
    _write(tmp_path, {"package.json": _package({"test": "jest"})})

    assert package_commands(tmp_path, set()) == ()
    assert package_commands(tmp_path, {"web/package.json"}) == ()


def test_loaded_skips_a_byte_order_mark(tmp_path: Path) -> None:
    path = tmp_path / "package.json"
    path.write_text('﻿{"name": "shop"}', encoding="utf-8")

    assert loaded(path, json.loads) == {"name": "shop"}


def test_loaded_gives_an_empty_object_for_a_file_that_is_not_one(tmp_path: Path) -> None:
    path = tmp_path / "package.json"
    path.write_text("[1]", encoding="utf-8")

    assert loaded(path, json.loads) == {}
    assert loaded(tmp_path / "missing.json", json.loads) == {}


PYPROJECT = (
    '[project]\nname = "shop"\n\n'
    "[tool.ruff]\nline-length = 100\n\n"
    "[tool.black]\nline-length = 100\n\n"
    "[tool.pyright]\nstrict = true\n\n"
    "[tool.pytest.ini_options]\naddopts = '-q'\n"
)


@pytest.mark.parametrize(
    ("lock", "prefix"),
    [("uv.lock", "uv run "), ("poetry.lock", "poetry run "), ("requirements.txt", "")],
)
def test_pyproject_commands_follow_the_tables_with_the_lock_files_runner(
    tmp_path: Path, lock: str, prefix: str
) -> None:
    tracked = _write(tmp_path, {"pyproject.toml": PYPROJECT, lock: ""})

    assert pyproject_commands(tmp_path, tracked) == (
        Candidate("lint", f"{prefix}ruff check", "pyproject.toml [tool.ruff]"),
        Candidate("types", f"{prefix}pyright", "pyproject.toml [tool.pyright]"),
        Candidate("test", f"{prefix}pytest", "pyproject.toml [tool.pytest]"),
    )


def test_uv_lock_wins_over_poetry_lock(tmp_path: Path) -> None:
    tracked = _write(
        tmp_path, {"pyproject.toml": "[tool.mypy]\n", "poetry.lock": "", "uv.lock": ""}
    )

    assert pyproject_commands(tmp_path, tracked) == (
        Candidate("types", "uv run mypy", "pyproject.toml [tool.mypy]"),
    )


@pytest.mark.parametrize(
    "files",
    [
        {"pyproject.toml": "[tool.ruff\n"},
        {"pyproject.toml": "tool = 1\n"},
        {"pyproject.toml": '[project]\nname = "shop"\n'},
        {"web/pyproject.toml": "[tool.ruff]\n"},
    ],
)
def test_a_pyproject_without_readable_tool_tables_gives_none(
    tmp_path: Path, files: Mapping[str, str]
) -> None:
    tracked = _write(tmp_path, files)

    assert pyproject_commands(tmp_path, tracked) == ()


def test_an_untracked_pyproject_gives_none(tmp_path: Path) -> None:
    _write(tmp_path, {"pyproject.toml": "[tool.ruff]\n"})

    assert pyproject_commands(tmp_path, {"uv.lock"}) == ()


def test_the_scan_json_holds_the_commands_and_the_pre_commit_hook(tmp_path: Path) -> None:
    run_git(tmp_path, "init", "--quiet")
    _write(
        tmp_path,
        {
            "package.json": _package({"lint": "eslint ."}),
            "pyproject.toml": "[tool.pytest.ini_options]\n",
            ".husky/pre-commit": "npm run lint\n",
        },
    )
    run_git(tmp_path, "add", "--all")

    found = scan.as_json(scan.scan(tmp_path))

    assert found["commands"] == [
        {"kind": "lint", "command": "npm run lint", "source": "package.json script lint"},
        {"kind": "test", "command": "pytest", "source": "pyproject.toml [tool.pytest]"},
    ]
    assert found["preCommit"] == [{"run": "npm run lint", "source": ".husky/pre-commit"}]
