import json
from collections.abc import Mapping
from pathlib import Path

from tests.conftest import RunCli, run_git

SCRIPTS = {
    "test": "vitest run",
    "lint": "eslint .",
    "lint:fix": "eslint . --fix",
    "typecheck": "tsc --noEmit",
    "test:coverage": "vitest run --coverage",
    "bench": "vitest bench",
    "dev": "vite",
}

PYPROJECT_TOOLS = (
    "[project]\n"
    'name = "shop"\n'
    'version = "0.1.0"\n'
    "\n"
    "[tool.pytest.ini_options]\n"
    'testpaths = ["tests"]\n'
    "\n"
    "[tool.ruff]\n"
    "line-length = 100\n"
    "\n"
    "[tool.mypy]\n"
    "strict = true\n"
    "\n"
    "[tool.coverage.run]\n"
    "branch = true\n"
)

HUSKY_PRE_COMMIT = '#!/usr/bin/env sh\n. "$(dirname -- "$0")/_/husky.sh"\n\nnpx lint-staged\n'

PRE_COMMIT_CONFIG = (
    "repos:\n"
    "  - repo: https://github.com/astral-sh/ruff-pre-commit\n"
    "    rev: v0.6.0\n"
    "    hooks:\n"
    "      - id: ruff\n"
)

LEFTHOOK = "pre-commit:\n  commands:\n    tests:\n      run: npm test\n"


def _repository(folder: Path, files: Mapping[str, str]) -> Path:
    """A checkout made with git init that tracks exactly `files`, committed on main."""
    root = folder.resolve() / "checkout"
    run_git(folder, "init", str(root))
    run_git(root, "config", "user.name", "Test Author")
    run_git(root, "config", "user.email", "author@example.com")
    for name, text in files.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    run_git(root, "add", "--all")
    run_git(root, "commit", "--message", "Start the shop")
    return root


def _starting(lines: list[str], start: str) -> list[str]:
    return [line for line in lines if line.startswith(start)]


def test_s5_package_json_scripts_become_candidate_commands_named_by_their_script(
    tmp_path: Path, run_cli: RunCli
) -> None:
    package = {"name": "shop", "private": True, "scripts": SCRIPTS}
    root = _repository(
        tmp_path,
        {"package.json": json.dumps(package) + "\n", "pnpm-lock.yaml": "lockfileVersion: '9.0'\n"},
    )

    result = run_cli("init-scan", cwd=root)

    lines = result.out.splitlines()
    assert result.code == 0
    assert _starting(lines, "command") == [
        "command test: pnpm run test (package.json script test)",
        "command lint: pnpm run lint (package.json script lint)",
        "command types: pnpm run typecheck (package.json script typecheck)",
        "command coverage: pnpm run test:coverage (package.json script test:coverage)",
        "command bench: pnpm run bench (package.json script bench)",
    ]
    assert not [line for line in lines if "lint:fix" in line or "script dev" in line]


def test_s6_pyproject_tool_tables_become_candidate_commands_named_by_their_table(
    tmp_path: Path, run_cli: RunCli
) -> None:
    root = _repository(tmp_path, {"pyproject.toml": PYPROJECT_TOOLS, "uv.lock": "version = 1\n"})

    result = run_cli("init-scan", cwd=root)

    lines = result.out.splitlines()
    assert result.code == 0
    assert _starting(lines, "command") == [
        "command test: uv run pytest (pyproject.toml [tool.pytest])",
        "command lint: uv run ruff check (pyproject.toml [tool.ruff])",
        "command types: uv run mypy (pyproject.toml [tool.mypy])",
        "command coverage: uv run coverage run -m pytest (pyproject.toml [tool.coverage])",
    ]


def test_s7_init_scan_lists_what_the_pre_commit_hook_runs(tmp_path: Path, run_cli: RunCli) -> None:
    root = _repository(
        tmp_path,
        {
            ".husky/pre-commit": HUSKY_PRE_COMMIT,
            ".pre-commit-config.yaml": PRE_COMMIT_CONFIG,
            "lefthook.yml": LEFTHOOK,
        },
    )

    result = run_cli("init-scan", cwd=root)

    assert result.code == 0
    assert _starting(result.out.splitlines(), "pre-commit") == [
        "pre-commit: npx lint-staged (.husky/pre-commit)",
        "pre-commit: ruff (.pre-commit-config.yaml)",
        "pre-commit: npm test (lefthook.yml)",
    ]


def test_s8_a_repository_without_candidate_commands_or_hooks_says_none(
    tmp_path: Path, run_cli: RunCli
) -> None:
    root = _repository(
        tmp_path,
        {
            "package.json": '{"name": "shop", "private": true}\n',
            "pyproject.toml": '[project]\nname = "shop"\nversion = "0.1.0"\n',
            "src/shop/cart.py": "RATE = 0.2\n",
        },
    )

    text = run_cli("init-scan", cwd=root)
    as_json = run_cli("init-scan", "--json", cwd=root)

    assert (text.code, as_json.code) == (0, 0)
    lines = text.out.splitlines()
    assert "commands: none" in lines
    assert "pre-commit: none" in lines
    found = json.loads(as_json.out)
    assert isinstance(found, dict)
    assert found.get("commands") == []
    assert found.get("preCommit") == []
