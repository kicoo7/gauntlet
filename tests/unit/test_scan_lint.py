from collections.abc import Mapping
from pathlib import Path

import pytest

from gauntlet import linters, scan_lint
from gauntlet.scan_lint import LintTool


def _files(root: Path, files: Mapping[str, str]) -> list[str]:
    """Write `files` under `root` and return their paths, as git would list them."""
    for name, text in files.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    return list(files)


@pytest.mark.parametrize(
    ("tool", "name", "own"),
    [
        ("eslint", "eslint.config.mjs", True),
        ("eslint", "web/.eslintrc.json", True),
        ("oxlint", ".oxlintrc.json", True),
        ("ruff", "sub/ruff.toml", True),
        ("ruff", "pyproject.toml", True),
        ("eslint", "ruff.toml", False),
        ("ruff", "ruff.toml.bak", False),
        ("ast-grep", "sgconfig.yml", False),
    ],
)
def test_is_own_config_matches_the_file_name_in_any_folder(tool: str, name: str, own: bool) -> None:
    assert linters.is_own_config(tool, name) is own


def test_lint_tools_note_the_configuration_files_in_the_order_of_the_tools(
    tmp_path: Path,
) -> None:
    paths = _files(
        tmp_path,
        {
            "sgconfig.yml": "ruleDirs: [rules]\n",
            "ruff.toml": "line-length = 100\n",
            "web/.eslintrc.json": "{}\n",
            "eslint.config.js": "export default [];\n",
            ".oxlintrc.json": "{}\n",
            "README.md": "# Shop\n",
        },
    )

    assert scan_lint.lint_tools(tmp_path, paths) == (
        LintTool("eslint", ("eslint.config.js", "web/.eslintrc.json")),
        LintTool("oxlint", (".oxlintrc.json",)),
        LintTool("ruff", ("ruff.toml",)),
        LintTool("ast-grep", ("sgconfig.yml",)),
    )


@pytest.mark.parametrize(
    ("text", "tools"),
    [
        ('[project]\nname = "shop"\n\n[tool.ruff]\nline-length = 100\n', ("ruff",)),
        ('[project]\nname = "shop"\n\n[tool.ruff.lint]\nselect = ["F"]\n', ("ruff",)),
        ('[project]\nname = "shop"\n\n[tool.mypy]\nstrict = true\n', ()),
        ("[tool.ruff\n", ()),
    ],
)
def test_lint_tools_count_a_pyproject_for_ruff_only_with_a_ruff_table(
    tmp_path: Path, text: str, tools: tuple[str, ...]
) -> None:
    paths = _files(tmp_path, {"pyproject.toml": text})

    found = scan_lint.lint_tools(tmp_path, paths)

    assert tuple(tool.name for tool in found) == tools


def test_lint_tools_note_the_manifests_that_declare_a_tool(tmp_path: Path) -> None:
    paths = _files(
        tmp_path,
        {
            "package.json": (
                '{"devDependencies": {"eslint": "^9", "@ast-grep/cli": "^0.30", "ruff": "^1"}}'
            ),
            "web/package.json": '{"dependencies": {"oxlint": "^1"}}',
            "pyproject.toml": (
                '[project]\nname = "shop"\n\n[dependency-groups]\ndev = ["Ast_Grep.CLI>=0.30"]\n'
            ),
            "requirements-dev.txt": "ruff==0.8.0\n",
            "notes.txt": "eslint\n",
        },
    )

    assert scan_lint.lint_tools(tmp_path, paths) == (
        LintTool("eslint", ("package.json",)),
        LintTool("oxlint", ("web/package.json",)),
        LintTool("ruff", ("requirements-dev.txt",)),
        LintTool("ast-grep", ("package.json", "pyproject.toml")),
    )


def test_lint_tools_note_a_file_that_configures_and_declares_a_tool_once(tmp_path: Path) -> None:
    text = '[project]\nname = "shop"\ndependencies = ["ruff"]\n\n[tool.ruff]\nfix = false\n'
    paths = _files(tmp_path, {"pyproject.toml": text})

    assert scan_lint.lint_tools(tmp_path, paths) == (LintTool("ruff", ("pyproject.toml",)),)


def test_lint_tools_skip_a_manifest_that_does_not_parse_or_is_missing(tmp_path: Path) -> None:
    paths = _files(tmp_path, {"package.json": '{"devDependencies": {"eslint": '})

    found = scan_lint.lint_tools(tmp_path, [*paths, "web/package.json", "web/pyproject.toml"])

    assert found == ()
