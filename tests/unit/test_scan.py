import os
import subprocess
from collections.abc import Mapping
from pathlib import Path

import pytest

from gauntlet import scan
from gauntlet.scan import AgentFile, Language, Scan, Workspace
from gauntlet.scan_commands import Candidate
from gauntlet.scan_git import Conventions, Style
from gauntlet.scan_hooks import Hook
from gauntlet.scan_lint import Probe
from tests.conftest import GIT_OPTIONS, run_git


def _checkout(folder: Path, files: Mapping[str, str]) -> Path:
    """A checkout made with git init that tracks exactly `files`."""
    root = folder.resolve() / "checkout"
    run_git(folder, "init", str(root))
    for name, text in files.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    if files:
        run_git(root, "add", "--all")
    return root


def test_tracked_paths_leaves_out_untracked_files(tmp_path: Path) -> None:
    root = _checkout(tmp_path, {"src/app.py": "", "a b.py": ""})
    (root / "notes.py").write_text("", encoding="utf-8")

    assert scan.tracked_paths(root) == ["a b.py", "src/app.py"]


def test_tracked_paths_of_an_empty_repository_is_empty(tmp_path: Path) -> None:
    assert scan.tracked_paths(_checkout(tmp_path, {})) == []


def test_tracked_paths_name_a_conflicted_path_once_during_a_merge(tmp_path: Path) -> None:
    root = _checkout(tmp_path, {"b.py": "", "a.py": "base\n", "package.json": "{}"})
    run_git(root, "config", "user.name", "Test Author")
    run_git(root, "config", "user.email", "author@example.com")
    run_git(root, "commit", "--message", "base")
    run_git(root, "switch", "--create", "other")
    for text in ("other", "main"):
        (root / "a.py").write_text(f"{text}\n", encoding="utf-8")
        (root / "package.json").write_text(f'{{"name": "{text}"}}', encoding="utf-8")
        run_git(root, "commit", "--all", "--message", text)
        run_git(root, "switch", "main")
    merge = subprocess.run(
        ["git", *GIT_OPTIONS, "merge", "other"], cwd=root, capture_output=True, check=False
    )

    assert merge.returncode == 1
    assert scan.tracked_paths(root) == ["a.py", "b.py", "package.json"]


def _mtimes(folder: Path) -> dict[Path, int]:
    return {path: path.stat().st_mtime_ns for path in folder.rglob("*")}


def test_tracked_paths_of_a_sparse_index_list_every_path_and_touch_no_file(
    tmp_path: Path,
) -> None:
    source = _checkout(
        tmp_path, {"src/app.py": "", "docs/x/a.md": "", "docs/package.json": "{}", "top.txt": ""}
    )
    run_git(source, "-c", "user.name=T", "-c", "user.email=t@example.com", "commit", "-m", "a")
    root = tmp_path / "sparse"
    run_git(tmp_path, "clone", "--no-local", str(source), str(root))
    run_git(root, "sparse-checkout", "set", "--cone", "--sparse-index", "src")
    for path in (root / ".git").rglob("*"):
        os.utime(path, ns=(1_000_000_000_000_000_000, 1_000_000_000_000_000_000))
    before = _mtimes(root / ".git")

    paths = scan.tracked_paths(root)

    assert paths == ["docs/package.json", "docs/x/a.md", "src/app.py", "top.txt"]
    assert _mtimes(root / ".git") == before


def test_languages_are_counted_most_used_first_then_by_name() -> None:
    paths = ["b.rs", "a.go", "x.py", "y.PY", "z.pyi", "web/app.tsx", "README.md", "Makefile"]

    assert scan.languages(paths) == (
        Language("Python", 3),
        Language("Go", 1),
        Language("Rust", 1),
        Language("TypeScript", 1),
    )


def test_languages_of_no_source_file_are_none() -> None:
    assert scan.languages(["README.md", "LICENSE"]) == ()


def test_manifests_are_the_tracked_manifest_files_sorted() -> None:
    paths = ["pyproject.toml", "src/app.py", "packages/ui/package.json", "package.json"]

    assert scan.manifest_paths(paths) == (
        "package.json",
        "packages/ui/package.json",
        "pyproject.toml",
    )


_SOURCES = {
    "package.json": "package.json workspaces",
    "pnpm-workspace.yaml": "pnpm-workspace.yaml packages",
    "pyproject.toml": "pyproject.toml [tool.uv.workspace]",
}


@pytest.mark.parametrize(
    ("name", "text", "expected"),
    [
        ("package.json", '{"workspaces": ["apps/*", 3, "libs/*"]}', ["apps/*", "libs/*"]),
        ("package.json", '{"workspaces": {"packages": ["apps/*"]}}', ["apps/*"]),
        ("package.json", '{"workspaces": "apps/*"}', []),
        ("package.json", '{"name": "shop"}', []),
        ("package.json", "[1, 2]", []),
        ("package.json", "{broken", []),
        ("pnpm-workspace.yaml", "packages:\n  - 'apps/*'\n  - libs/*\n", ["apps/*", "libs/*"]),
        ("pnpm-workspace.yaml", "packages: [unclosed\n", []),
        ("pyproject.toml", '[tool.uv.workspace]\nmembers = ["libs/*"]\n', ["libs/*"]),
        ("pyproject.toml", '[tool.uv]\nworkspace = "libs"\n', []),
        ("pyproject.toml", "[tool\n", []),
    ],
)
def test_workspaces_are_read_from_each_root_file(
    tmp_path: Path, name: str, text: str, expected: list[str]
) -> None:
    root = _checkout(tmp_path, {name: text})

    found = scan.workspaces(root, {name})

    assert found == tuple(Workspace(pattern, _SOURCES[name]) for pattern in expected)


@pytest.mark.parametrize(
    ("name", "text"),
    [
        ("package.json", '{"workspaces": ["bom/*"]}'),
        ("pnpm-workspace.yaml", "packages: [bom/*]\n"),
        ("pyproject.toml", '[tool.uv.workspace]\nmembers = ["bom/*"]\n'),
    ],
)
def test_workspaces_skip_a_byte_order_mark(tmp_path: Path, name: str, text: str) -> None:
    root = _checkout(tmp_path, {name: "\ufeff" + text})

    assert scan.workspaces(root, {name}) == (Workspace("bom/*", _SOURCES[name]),)


def test_workspaces_come_in_the_order_of_their_files(tmp_path: Path) -> None:
    files = {
        "pyproject.toml": '[tool.uv.workspace]\nmembers = ["py/*"]\n',
        "pnpm-workspace.yaml": "packages: [pnpm/*]\n",
        "package.json": '{"workspaces": ["npm/*"]}',
    }
    root = _checkout(tmp_path, files)

    found = scan.workspaces(root, set(files))

    assert found == (
        Workspace("npm/*", "package.json workspaces"),
        Workspace("pnpm/*", "pnpm-workspace.yaml packages"),
        Workspace("py/*", "pyproject.toml [tool.uv.workspace]"),
    )


def test_workspaces_of_an_untracked_or_missing_file_are_none(tmp_path: Path) -> None:
    root = _checkout(tmp_path, {"package.json": '{"workspaces": ["apps/*"]}'})

    assert scan.workspaces(root, set()) == ()
    assert scan.workspaces(root, {"pyproject.toml"}) == ()


def test_workspaces_of_a_nested_file_do_not_count(tmp_path: Path) -> None:
    root = _checkout(tmp_path, {"apps/web/package.json": '{"workspaces": ["apps/*"]}'})

    assert scan.workspaces(root, {"apps/web/package.json"}) == ()


def test_agent_files_are_the_tracked_ones_in_their_order_with_line_counts(tmp_path: Path) -> None:
    files = {"GEMINI.md": "one\ntwo", "AGENTS.md": "", "CLAUDE.md": "a\r\nb\nc\n"}
    root = _checkout(tmp_path, files)

    assert scan.agent_files(root, set(files)) == (
        AgentFile("CLAUDE.md", 3),
        AgentFile("AGENTS.md", 0),
        AgentFile("GEMINI.md", 2),
    )


def test_agent_files_leave_out_untracked_and_missing_files(tmp_path: Path) -> None:
    root = _checkout(tmp_path, {"AGENTS.md": "one\n", "docs/CLAUDE.md": "one\n"})
    (root / "GEMINI.md").write_text("one\n", encoding="utf-8")

    found = scan.agent_files(root, {"AGENTS.md", "CLAUDE.md", "docs/CLAUDE.md"})

    assert found == (AgentFile("AGENTS.md", 1),)


_NO_CONVENTIONS = Conventions(
    (), 0, "HEAD", (Style("conventional", 0), Style("ticket", 0), Style("sentence", 0))
)

_FOUND = Scan(
    (Language("Python", 2), Language("Go", 1)),
    ("package.json", "pyproject.toml"),
    (Workspace("apps/*", "package.json workspaces"),),
    (AgentFile("CLAUDE.md", 1), AgentFile("AGENTS.md", 4)),
    (),
    (),
    _NO_CONVENTIONS,
    (),
    (),
    (),
)


def test_scan_reads_every_fact_of_the_checkout(tmp_path: Path, bin_dir: Path) -> None:
    files = {
        "app.py": "",
        "package.json": '{"workspaces": ["apps/*"]}',
        "AGENTS.md": "one\n",
    }
    root = _checkout(tmp_path, files)
    (root / "CLAUDE.md").write_text("untracked\n", encoding="utf-8")

    assert scan.scan(root) == Scan(
        (Language("Python", 1),),
        ("package.json",),
        (Workspace("apps/*", "package.json workspaces"),),
        (AgentFile("AGENTS.md", 1),),
        (),
        (),
        _NO_CONVENTIONS,
        (),
        (),
        (
            Probe("ruff", None, "ruff is not installed in .venv/bin or on PATH"),
            Probe("oxlint", None, "oxlint is not installed in node_modules/.bin or on PATH"),
        ),
    )


def test_lines_print_one_line_per_fact() -> None:
    assert scan.lines(_FOUND) == [
        "languages: Python (2 files), Go (1 file)",
        "manifests: package.json, pyproject.toml",
        "workspaces: apps/* (package.json workspaces)",
        "agent files: CLAUDE.md (1 line), AGENTS.md (4 lines)",
        "commands: none",
        "pre-commit: none",
        "branch prefixes: none",
        "commit styles: none",
        "pr templates: none",
        "lint tools: none",
    ]


def test_lines_say_none_for_an_empty_fact() -> None:
    assert scan.lines(Scan((), (), (), (), (), (), _NO_CONVENTIONS, (), (), ())) == [
        "languages: none",
        "manifests: none",
        "workspaces: none",
        "agent files: none",
        "commands: none",
        "pre-commit: none",
        "branch prefixes: none",
        "commit styles: none",
        "pr templates: none",
        "lint tools: none",
    ]


_UNPRINTABLE = [
    ("a\nb", "a\\nb"),
    ("a\rb", "a\\rb"),
    ("a\x1bb", "a\\x1bb"),
    ("a\x85b", "a\\x85b"),
    ("a\u2028b", "a\\u2028b"),
    ("a\u2029b", "a\\u2029b"),
    ("a\udcffb", "a\\udcffb"),
    ("é\\b", "é\\b"),
]


@pytest.mark.parametrize(("text", "shown"), _UNPRINTABLE)
def test_lines_escape_a_character_that_would_break_the_line(text: str, shown: str) -> None:
    found = Scan(
        (),
        (f"{text}/package.json",),
        (Workspace(text, "package.json workspaces"),),
        (),
        (),
        (),
        _NO_CONVENTIONS,
        (),
        (),
        (),
    )

    assert scan.lines(found)[1:3] == [
        f"manifests: {shown}/package.json",
        f"workspaces: {shown} (package.json workspaces)",
    ]


@pytest.mark.parametrize(("text", "shown"), _UNPRINTABLE)
def test_lines_escape_a_character_that_would_break_a_command_or_hook_line(
    text: str, shown: str
) -> None:
    found = Scan(
        (),
        (),
        (),
        (),
        (Candidate("test", f"cd {text} && npm run test", f"{text}/package.json script test"),),
        (Hook(f"echo {text}", f"{text}/.husky/pre-commit"),),
        _NO_CONVENTIONS,
        (),
        (),
        (),
    )

    assert scan.lines(found)[4:6] == [
        f"command test: cd {shown} && npm run test ({shown}/package.json script test)",
        f"pre-commit: echo {shown} ({shown}/.husky/pre-commit)",
    ]


def test_as_json_holds_the_facts_as_objects_and_lists() -> None:
    assert scan.as_json(_FOUND) == {
        "languages": [{"name": "Python", "files": 2}, {"name": "Go", "files": 1}],
        "manifests": ["package.json", "pyproject.toml"],
        "workspaces": [{"pattern": "apps/*", "source": "package.json workspaces"}],
        "agentFiles": [{"path": "CLAUDE.md", "lines": 1}, {"path": "AGENTS.md", "lines": 4}],
        "commands": [],
        "preCommit": [],
        "branchPrefixes": [],
        "withoutPrefix": 0,
        "commitStyles": {
            "base": "HEAD",
            "commits": 0,
            "counts": {"conventional": 0, "ticket": 0, "sentence": 0},
        },
        "prTemplates": [],
        "lintTools": [],
        "probes": [],
    }


def test_next_step_asks_for_the_setup_file() -> None:
    assert scan.next_step().startswith("write .gauntlet/setup.md from these facts")
