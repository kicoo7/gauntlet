import json
from collections.abc import Mapping
from pathlib import Path

from tests.conftest import RunCli, run_git

SHOP_FILES = {
    "src/shop/cart.py": "def total(prices: list[float]) -> float:\n    return sum(prices)\n",
    "src/shop/tax.py": "RATE = 0.2\n",
    "web/app.ts": "export const name = 'shop';\n",
    "package.json": '{"name": "shop", "private": true, "workspaces": ["packages/*"]}\n',
    "packages/ui/package.json": '{"name": "ui", "version": "1.0.0"}\n',
    "pyproject.toml": '[project]\nname = "shop"\nversion = "0.1.0"\n',
}

AGENT_FILES = {
    "CLAUDE.md": "".join(f"Rule {number}.\n" for number in range(1, 13)),
    "AGENTS.md": "# Agents\n\nFollow CLAUDE.md.\n",
}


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


def _shop_with_agent_files(folder: Path) -> Path:
    root = _repository(folder, {**SHOP_FILES, **AGENT_FILES})
    (root / "GEMINI.md").write_text("# Gemini\n", encoding="utf-8")
    return root


def _every_file(root: Path) -> dict[str, tuple[int, int]]:
    """{path: (size, modification time)} of every file in the checkout, .git included."""
    return {
        str(path.relative_to(root)): (path.stat().st_size, path.stat().st_mtime_ns)
        for path in sorted(root.rglob("*"))
        if path.is_file()
    }


def test_s1_init_scan_prints_languages_manifests_and_workspaces(
    tmp_path: Path, run_cli: RunCli
) -> None:
    root = _repository(tmp_path, SHOP_FILES)

    result = run_cli("init-scan", cwd=root)

    lines = result.out.splitlines()
    assert result.code == 0
    assert "languages: Python (2 files), TypeScript (1 file)" in lines
    assert "manifests: package.json, packages/ui/package.json, pyproject.toml" in lines
    assert "workspaces: packages/* (package.json workspaces)" in lines
    assert result.err.splitlines()[-1].startswith("next: ")


def test_s2_init_scan_lists_tracked_agent_files_with_line_counts(
    tmp_path: Path, run_cli: RunCli
) -> None:
    root = _shop_with_agent_files(tmp_path)

    result = run_cli("init-scan", cwd=root)

    assert result.code == 0
    assert "agent files: CLAUDE.md (12 lines), AGENTS.md (3 lines)" in result.out.splitlines()


def test_s3_init_scan_json_prints_the_same_facts_as_one_object(
    tmp_path: Path, run_cli: RunCli
) -> None:
    root = _shop_with_agent_files(tmp_path)

    result = run_cli("init-scan", "--json", cwd=root)

    assert result.code == 0
    found = json.loads(result.out)
    assert isinstance(found, dict)
    assert found["languages"] == [
        {"name": "Python", "files": 2},
        {"name": "TypeScript", "files": 1},
    ]
    assert found["manifests"] == ["package.json", "packages/ui/package.json", "pyproject.toml"]
    assert found["workspaces"] == [{"pattern": "packages/*", "source": "package.json workspaces"}]
    assert found["agentFiles"] == [
        {"path": "CLAUDE.md", "lines": 12},
        {"path": "AGENTS.md", "lines": 3},
    ]


def test_s4_init_scan_writes_no_file_in_the_checkout_or_the_git_folder(
    tmp_path: Path, run_cli: RunCli
) -> None:
    root = _shop_with_agent_files(tmp_path)
    (root / "notes.txt").write_text("untracked notes\n", encoding="utf-8")
    before = _every_file(root)
    assert any(name.startswith(".git/") for name in before)

    text = run_cli("init-scan", cwd=root)
    as_json = run_cli("init-scan", "--json", cwd=root)

    assert (text.code, as_json.code) == (0, 0)
    assert _every_file(root) == before
