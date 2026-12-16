import json
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import cast

from tests.conftest import RunCli, run_git


def _checkout(folder: Path) -> Path:
    """An empty checkout made with git init on main, with a commit author."""
    folder.mkdir(parents=True, exist_ok=True)
    root = folder.resolve() / "checkout"
    run_git(folder, "init", str(root))
    run_git(root, "config", "user.name", "Test Author")
    run_git(root, "config", "user.email", "author@example.com")
    return root


def _repository(
    folder: Path, subjects: Sequence[str] = (), files: Mapping[str, str] | None = None
) -> Path:
    """A checkout whose first commit "Initial commit" tracks `files`, followed by one empty
    commit per subject, pushed to a bare origin beside it whose HEAD names main."""
    origin = folder.resolve() / "origin.git"
    run_git(folder, "init", "--bare", str(origin))
    root = _checkout(folder)
    for name, text in (files or {"README.md": "# Shop\n"}).items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    run_git(root, "add", "--all")
    run_git(root, "commit", "--message", "Initial commit")
    for subject in subjects:
        run_git(root, "commit", "--allow-empty", "--message", subject)
    run_git(root, "remote", "add", "origin", str(origin))
    run_git(root, "push", "--set-upstream", "origin", "main")
    run_git(root, "remote", "set-head", "origin", "main")
    return root


def _json(text: str) -> dict[str, object]:
    found: object = json.loads(text)
    assert isinstance(found, dict)
    return cast(dict[str, object], found)


def _lines_starting(lines: list[str], start: str) -> list[str]:
    return [line for line in lines if line.startswith(start)]


def test_s9_init_scan_counts_the_branch_prefixes_the_repository_has_used(
    tmp_path: Path, run_cli: RunCli
) -> None:
    root = _repository(tmp_path)
    run_git(root, "switch", "--create", "feat/d")
    run_git(root, "commit", "--allow-empty", "--message", "Add the discount")
    run_git(root, "switch", "main")
    run_git(root, "merge", "--no-ff", "--message", "Merge branch 'feat/d'", "feat/d")
    run_git(root, "branch", "--delete", "feat/d")
    run_git(root, "push", "origin", "main")
    for name in ("feat/a", "feat/b", "fix/c", "notes", "dependabot/npm/x"):
        run_git(root, "push", "origin", f"HEAD:refs/heads/{name}")
    run_git(root, "fetch", "origin")

    text = run_cli("init-scan", cwd=root)
    as_json = run_cli("init-scan", "--json", cwd=root)

    assert (text.code, as_json.code) == (0, 0)
    assert _lines_starting(text.out.splitlines(), "branch prefixes") == [
        "branch prefixes: feat/ (3), fix/ (1); 1 without a prefix"
    ]
    found = _json(as_json.out)
    assert found.get("branchPrefixes") == [
        {"prefix": "feat/", "branches": 3},
        {"prefix": "fix/", "branches": 1},
    ]
    assert found.get("withoutPrefix") == 1


def test_s10_init_scan_counts_the_commit_subject_styles_of_the_default_branch(
    tmp_path: Path, run_cli: RunCli
) -> None:
    root = _repository(
        tmp_path,
        ["fix(cart): round the total", "SHOP-12 Add refunds", "Merge branch 'x'", "Add a README"],
    )
    run_git(root, "commit", "--allow-empty", "--message", "Change the cart locally")

    text = run_cli("init-scan", cwd=root)
    as_json = run_cli("init-scan", "--json", cwd=root)

    assert (text.code, as_json.code) == (0, 0)
    assert _lines_starting(text.out.splitlines(), "commit styles") == [
        "commit styles: conventional 1, ticket 1, sentence 1 (last 3 commits of origin/main)"
    ]
    assert _json(as_json.out).get("commitStyles") == {
        "base": "origin/main",
        "commits": 3,
        "counts": {"conventional": 1, "ticket": 1, "sentence": 1},
    }


def test_s11_init_scan_lists_the_pull_request_templates(tmp_path: Path, run_cli: RunCli) -> None:
    root = _repository(
        tmp_path,
        files={
            ".github/pull_request_template.md": "## Summary\n",
            ".github/PULL_REQUEST_TEMPLATE/bug.md": "## Bug\n",
        },
    )

    text = run_cli("init-scan", cwd=root)
    as_json = run_cli("init-scan", "--json", cwd=root)

    assert (text.code, as_json.code) == (0, 0)
    assert _lines_starting(text.out.splitlines(), "pr templates") == [
        "pr templates: .github/pull_request_template.md, .github/PULL_REQUEST_TEMPLATE/bug.md"
    ]
    assert _json(as_json.out).get("prTemplates") == [
        ".github/pull_request_template.md",
        ".github/PULL_REQUEST_TEMPLATE/bug.md",
    ]


def test_s12_a_repository_without_origin_or_without_commits_still_scans(
    tmp_path: Path, run_cli: RunCli
) -> None:
    alone = _checkout(tmp_path / "alone")
    for subject in ("feat(cart): add codes", "fix: round the total"):
        run_git(alone, "commit", "--allow-empty", "--message", subject)
    empty = _checkout(tmp_path / "empty")

    alone_text = run_cli("init-scan", cwd=alone)
    alone_json = run_cli("init-scan", "--json", cwd=alone)
    empty_text = run_cli("init-scan", cwd=empty)
    empty_json = run_cli("init-scan", "--json", cwd=empty)

    assert (alone_text.code, alone_json.code, empty_text.code, empty_json.code) == (0, 0, 0, 0)
    alone_lines = alone_text.out.splitlines()
    assert "branch prefixes: none" in alone_lines
    assert (
        "commit styles: conventional 2, ticket 0, sentence 0 (last 2 commits of HEAD)"
        in alone_lines
    )
    assert _json(alone_json.out).get("commitStyles") == {
        "base": "HEAD",
        "commits": 2,
        "counts": {"conventional": 2, "ticket": 0, "sentence": 0},
    }
    empty_lines = empty_text.out.splitlines()
    assert "commit styles: none" in empty_lines
    assert "branch prefixes: none" in empty_lines
    found = _json(empty_json.out)
    assert found.get("branchPrefixes") == []
    assert found.get("withoutPrefix") == 0
    assert found.get("prTemplates") == []
