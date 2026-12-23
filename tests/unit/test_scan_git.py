import json
from pathlib import Path
from typing import Any

import pytest

from gauntlet.setup import scan_git
from gauntlet.setup.scan_git import headings, style_of
from tests.conftest import Repo, RunCli, run_git


@pytest.fixture(autouse=True)
def only_git_on_path(bin_dir: Path) -> Path:
    return bin_dir


def git_facts(run_cli: RunCli, repo: Repo) -> dict[str, Any]:
    result = run_cli("init-scan", "--json", cwd=repo.root)
    assert result.code == 0, result.err
    return json.loads(result.out)["git"]


def commit(repo: Repo, *subjects: str) -> None:
    for subject in subjects:
        repo.git("commit", "--allow-empty", "--message", subject)


@pytest.mark.parametrize(
    ("subject", "style"),
    [
        ("feat: add discount codes", "conventional"),
        ("fix(cart): round the total", "conventional"),
        ("feat(api)!: drop the v1 routes", "conventional"),
        ("chore!: drop Node 18", "conventional"),
        ("SHOP-12 Add discount codes", "ticket"),
        ("SHOP-12: add discount codes", "ticket"),
        ("[SHOP-12] Add discount codes", "ticket"),
        ("AB2-7 Add discount codes", "ticket"),
        ("Add discount codes", "sentence"),
        ("Add discount codes (#12)", "sentence"),
        ("Fix: the total", "sentence"),
        ("fix:the total", "sentence"),
        ("fix the total: round it", "sentence"),
        ("shop-12 add discount codes", "sentence"),
        ("SHOP-12", "sentence"),
        ("X-1 add", "sentence"),
        ("", "sentence"),
    ],
)
def test_a_commit_subject_has_one_of_three_styles(subject: str, style: str) -> None:
    assert style_of(subject) == style


def test_the_default_and_the_current_branch_are_read_from_git(repo: Repo, run_cli: RunCli) -> None:
    repo.story_branch("feat/cart")

    found = git_facts(run_cli, repo)

    assert (found["defaultBranch"], found["currentBranch"]) == ("main", "feat/cart")


def test_the_default_branch_is_the_one_origin_head_names(js_repo: Repo, run_cli: RunCli) -> None:
    js_repo.git("push", "origin", "main:trunk")
    js_repo.git("remote", "set-head", "origin", "trunk")

    assert git_facts(run_cli, js_repo)["defaultBranch"] == "trunk"


def test_the_default_branch_is_null_without_origin_head_and_the_current_one_off_a_branch(
    js_repo: Repo, run_cli: RunCli
) -> None:
    js_repo.git("remote", "set-head", "origin", "--delete")
    js_repo.git("switch", "--detach")

    found = git_facts(run_cli, js_repo)

    assert (found["defaultBranch"], found["currentBranch"]) == (None, None)


def test_the_recent_commit_subjects_are_counted_by_style_with_the_share_and_an_example(
    js_repo: Repo, run_cli: RunCli
) -> None:
    commit(
        js_repo,
        "feat: add discount codes",
        "fix(cart): round the total",
        "SHOP-12 Add refunds",
        "chore: bump vitest",
        "docs: describe refunds",
        "feat(api): list the orders",
        "fix: keep the cart on reload",
    )

    assert git_facts(run_cli, js_repo)["commitSubjects"] == {
        "read": 8,
        "styles": [
            {
                "style": "conventional",
                "commits": 6,
                "share": 0.75,
                "example": "fix: keep the cart on reload",
            },
            {"style": "sentence", "commits": 1, "share": 0.12, "example": "Start the shop"},
            {"style": "ticket", "commits": 1, "share": 0.12, "example": "SHOP-12 Add refunds"},
        ],
    }


def test_merge_commits_are_not_counted_and_only_the_latest_subjects_are_read(
    js_repo: Repo, run_cli: RunCli, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(scan_git, "HISTORY", 3)
    js_repo.story_branch("feat/discount")
    commit(js_repo, "feat: add discount codes")
    js_repo.git("switch", "main")
    commit(js_repo, "fix: round the total")
    js_repo.git("merge", "--no-ff", "--message", "Merge branch 'feat/discount'", "feat/discount")
    commit(js_repo, "feat: list the orders", "fix: keep the cart on reload")

    found = git_facts(run_cli, js_repo)["commitSubjects"]

    assert found == {
        "read": 3,
        "styles": [
            {
                "style": "conventional",
                "commits": 3,
                "share": 1.0,
                "example": "fix: keep the cart on reload",
            }
        ],
    }


def test_a_credential_in_a_commit_subject_is_hidden(js_repo: Repo, run_cli: RunCli) -> None:
    token = "ghp_" + "a1B2" * 9
    commit(js_repo, f"Rotate the token {token}")

    found = git_facts(run_cli, js_repo)["commitSubjects"]

    assert found["styles"][0]["example"] == "Rotate the token [redacted]"


def test_branch_prefixes_are_counted_over_local_remote_and_merged_branches(
    js_repo: Repo, run_cli: RunCli
) -> None:
    for name in ("feat/cart", "feat/refunds", "fix/total", "spike"):
        js_repo.git("branch", name)
    js_repo.git("push", "origin", "main:feat/orders", "main:chore/deps", "main:feat/cart")
    js_repo.git("fetch", "origin")
    js_repo.git("switch", "--create", "feat/gone")
    commit(js_repo, "feat: add a banner")
    js_repo.git("switch", "main")
    js_repo.git(
        "merge", "--no-ff", "--message", "Merge pull request #7 from shop/feat/gone", "feat/gone"
    )
    js_repo.git("branch", "--delete", "feat/gone")
    js_repo.git("switch", "--create", "hotfix/price")
    commit(js_repo, "fix: correct the price")
    js_repo.git("switch", "main")
    js_repo.git("merge", "--no-ff", "--message", "Merge branch 'hotfix/price'", "hotfix/price")
    js_repo.git("branch", "--delete", "hotfix/price")

    assert git_facts(run_cli, js_repo)["branches"] == {
        "read": 8,
        "prefixes": [
            {"prefix": "feat", "branches": 4},
            {"prefix": "chore", "branches": 1},
            {"prefix": "fix", "branches": 1},
            {"prefix": "hotfix", "branches": 1},
        ],
        "unprefixed": 1,
    }


def test_a_repository_with_only_its_default_branch_has_no_prefix(
    repo: Repo, run_cli: RunCli
) -> None:
    assert git_facts(run_cli, repo)["branches"] == {"read": 0, "prefixes": [], "unprefixed": 0}


TEMPLATE = """\
<!-- Thank you for the pull request -->
## Problem

Say what was wrong.

### How to test
```sh
# not a heading
npm test
```
~~~
## not a heading either
~~~
#hashtag is no heading
## Checklist
- [ ] Tests
"""


@pytest.mark.parametrize(
    "path",
    [
        ".github/pull_request_template.md",
        ".github/PULL_REQUEST_TEMPLATE.md",
        "pull_request_template.md",
        "docs/pull_request_template.md",
        ".github/PULL_REQUEST_TEMPLATE/feature.md",
    ],
)
def test_a_pull_request_template_is_listed_with_its_headings(
    js_repo: Repo, run_cli: RunCli, path: str
) -> None:
    js_repo.write(path, TEMPLATE)
    js_repo.write("src/pull_request_template.md", "## Not a template\n")
    js_repo.write(".github/ISSUE_TEMPLATE/bug.md", "## Not for pull requests\n")
    js_repo.commit("Add a pull request template")

    assert git_facts(run_cli, js_repo)["prTemplates"] == [
        {"path": path, "headings": ["## Problem", "### How to test", "## Checklist"]}
    ]


def test_a_repository_without_a_pull_request_template_lists_none(
    repo: Repo, run_cli: RunCli
) -> None:
    assert git_facts(run_cli, repo)["prTemplates"] == []


def test_headings_keep_their_level_and_skip_code_blocks() -> None:
    text = "# One\ntext\n  ```\n# in code\n  ```\n###### Six\n####### seven\n#\n# \n"

    assert headings(text) == ["# One", "###### Six"]


def test_a_repository_without_a_commit_has_no_subjects_and_no_branches(
    tmp_path: Path, run_cli: RunCli
) -> None:
    root = tmp_path.resolve()
    run_git(root, "init")

    result = run_cli("init-scan", "--json", cwd=root)

    assert result.code == 0
    assert json.loads(result.out)["git"] == {
        "defaultBranch": None,
        "currentBranch": "main",
        "branches": {"read": 0, "prefixes": [], "unprefixed": 0},
        "commitSubjects": {"read": 0, "styles": []},
        "prTemplates": [],
        "hooksPath": None,
    }
