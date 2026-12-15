import json
import os
import subprocess
import time
from pathlib import Path
from typing import Any

import pytest

from gauntlet import config, freshness, git_ops
from tests.conftest import GIT_OPTIONS, Repo, RunCli, run_git

DAY = 86400
SETUP = ".gauntlet/setup.md"
UNKNOWN = "1234567890abcdef1234567890abcdef12345678"
SOURCES = [f"src/feature{number}.ts" for number in range(1, 9)]


def commit_days_ago(repo: Repo, message: str, days: float) -> str:
    """Commit everything with a commit date that lies `days` days back."""
    return commit_at(repo, message, f"{int(time.time() - days * DAY)} +0000")


def commit_at(repo: Repo, message: str, when: str) -> str:
    """Commit everything with `when` as the commit date."""
    dated = {**os.environ, "GIT_COMMITTER_DATE": when, "GIT_AUTHOR_DATE": when}
    repo.git("add", "--all")
    subprocess.run(
        ["git", *GIT_OPTIONS, "commit", "--allow-empty", "--message", message],
        cwd=repo.root,
        check=True,
        capture_output=True,
        env=dated,
    )
    return repo.head()


def record_setup(repo: Repo, sha: str | None = None) -> str:
    """Commit a setup file whose line 1 names `sha`, by default the commit HEAD is on."""
    sha = sha or repo.head()
    repo.write(SETUP, f"<!-- scanned: {sha} -->\n# Setup\n\n- memory/orders.md\n")
    repo.commit("Add the setup notes")
    return sha


def record_last_scan(repo: Repo, text: str) -> Path:
    path = git_ops.common_dir(repo.root) / "gauntlet" / "last_scan"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def change(repo: Repo, *names: str, message: str = "Change the shop") -> str:
    for name in names:
        repo.write(name, f"export const changed = '{name}';\n")
    return repo.commit(message)


def report(run_cli: RunCli, repo: Repo) -> dict[str, Any]:
    result = run_cli("check-freshness", "--json", cwd=repo.root)
    assert result.code == 0, result.err
    return json.loads(result.out)


def paths(found: dict[str, Any]) -> list[str]:
    return [entry["path"] for entry in found["changed"]]


def everything_in(folder: Path) -> dict[str, tuple[int, int]]:
    """{path: (size, time of the last change)} of every file and folder below `folder`."""
    found = {str(folder): (0, folder.stat().st_mtime_ns)}
    for path in folder.rglob("*"):
        about = path.lstat()
        found[str(path)] = (about.st_size, about.st_mtime_ns)
    return found


def test_setup_from_5_days_ago_with_8_changed_source_files_is_stale_and_git_status_stays_clean(
    js_repo: Repo, run_cli: RunCli
) -> None:
    js_repo.write(".gauntlet.json", '{"setupMaxAgeDays": 3}')
    scanned = commit_days_ago(js_repo, "Configure Gauntlet", days=5)
    record_setup(js_repo)
    head = change(js_repo, *SOURCES)

    result = run_cli("check-freshness", "--json", cwd=js_repo.root)

    found = json.loads(result.out)
    assert result.code == 0
    assert found["state"] == "stale"
    assert found["head"] == head
    assert found["setupCommit"] == scanned
    assert found["setupSource"] == SETUP
    assert found["setupCommitDate"] == js_repo.git("show", "--no-patch", "--format=%cs", scanned)
    assert found["ageDays"] == 5.0
    assert found["setupMaxAgeDays"] == 3
    assert [entry["rule"] for entry in found["stale"]] == ["sources-changed-past-max-age"]
    assert found["stale"][0]["files"] == SOURCES
    assert found["stale"][0]["detail"].startswith("8 source files changed and ")
    assert "5.0 days old, more than setupMaxAgeDays (3)" in found["stale"][0]["detail"]
    assert found["changed"] == [
        {"path": name, "status": "added", "kind": "source"} for name in SOURCES
    ]
    assert found["lastScan"] is None
    assert result.next_lines == [
        "next: tell the user that setup is stale (sources-changed-past-max-age) and that the "
        "gauntlet-setup skill refreshes it, then continue with the story; pass the 8 changed "
        "files to the Planner"
    ]
    assert js_repo.git("status", "--porcelain", "--ignored") == "!! node_modules/"


def test_source_files_changed_within_the_limit_leave_setup_fresh(
    repo: Repo, run_cli: RunCli
) -> None:
    commit_days_ago(repo, "Tidy up", days=2)
    record_setup(repo)
    change(repo, repo.source)

    result = run_cli("check-freshness", "--json", cwd=repo.root)

    found = json.loads(result.out)
    assert result.code == 0
    assert found["state"] == "fresh"
    assert found["stale"] == []
    assert found["ageDays"] == 2.0
    assert found["setupMaxAgeDays"] == 3
    assert found["changed"] == [{"path": repo.source, "status": "modified", "kind": "source"}]
    assert result.next_lines == [
        "next: continue with the story, setup is fresh; pass the 1 changed file to the Planner"
    ]


def test_setup_with_no_change_since_is_fresh_and_names_no_file(
    js_repo: Repo, run_cli: RunCli
) -> None:
    commit_days_ago(js_repo, "Tidy up", days=30)
    record_setup(js_repo)

    result = run_cli("check-freshness", "--json", cwd=js_repo.root)

    found = json.loads(result.out)
    assert (found["state"], found["changed"], found["ageDays"]) == ("fresh", [], 30.0)
    assert result.next_lines == [
        "next: continue with the story, setup is fresh; no file changed since setup"
    ]


def test_a_repository_without_a_setup_file_is_missing_and_points_to_the_setup_skill(
    repo: Repo, run_cli: RunCli
) -> None:
    result = run_cli("check-freshness", "--json", cwd=repo.root)

    assert result.code == 0
    assert json.loads(result.out) == {
        "state": "missing",
        "head": None,
        "setupCommit": None,
        "setupSource": None,
        "setupCommitDate": None,
        "ageDays": None,
        "setupMaxAgeDays": 3,
        "stale": [],
        "changed": None,
        "lastScan": None,
    }
    assert result.next_lines == [
        "next: run the gauntlet-setup skill first: this repository has no .gauntlet/setup.md"
    ]


@pytest.mark.parametrize(
    "name",
    [
        "package.json",
        "packages/web/package.json",
        "pyproject.toml",
        "requirements.txt",
        "package-lock.json",
        "uv.lock",
        "tsconfig.json",
        "tsconfig.build.json",
        "vitest.config.ts",
        "pytest.ini",
        ".prettierrc",
        ".github/workflows/ci.yml",
    ],
)
def test_a_changed_manifest_or_tool_configuration_makes_setup_stale_at_once(
    js_repo: Repo, run_cli: RunCli, name: str
) -> None:
    record_setup(js_repo)
    js_repo.write(name, "{}\n")
    js_repo.commit("Change how the project builds")

    result = run_cli("check-freshness", "--json", cwd=js_repo.root)

    found = json.loads(result.out)
    assert found["state"] == "stale"
    assert found["stale"] == [
        {
            "rule": "config-changed",
            "detail": "a manifest or a tool configuration changed since setup, in 1 file",
            "files": [name],
        }
    ]
    assert found["changed"][0]["kind"] == "config"
    assert "setup is stale (config-changed)" in result.next_lines[0]


def test_old_setup_stays_fresh_when_only_documents_changed(js_repo: Repo, run_cli: RunCli) -> None:
    commit_days_ago(js_repo, "Tidy up", days=40)
    record_setup(js_repo)
    js_repo.write("README.md", "# Shop\n\nNow with discounts.\n")
    js_repo.write("docs/orders.md", "# Orders\n")
    js_repo.write("assets/logo.svg", "<svg/>\n")
    js_repo.commit("Describe the discounts")

    found = report(run_cli, js_repo)

    assert found["state"] == "fresh"
    assert found["changed"] == [
        {"path": "README.md", "status": "modified", "kind": "other"},
        {"path": "assets/logo.svg", "status": "added", "kind": "other"},
        {"path": "docs/orders.md", "status": "added", "kind": "other"},
    ]


def test_a_changed_manifest_and_old_changed_sources_are_both_named(
    js_repo: Repo, run_cli: RunCli
) -> None:
    commit_days_ago(js_repo, "Tidy up", days=4)
    record_setup(js_repo)
    js_repo.write("package.json", '{"name": "shop", "version": "2.0.0"}\n')
    change(js_repo, "src/orders.ts")

    found = report(run_cli, js_repo)

    assert [(entry["rule"], entry["files"]) for entry in found["stale"]] == [
        ("config-changed", ["package.json"]),
        ("sources-changed-past-max-age", ["src/orders.ts"]),
    ]


def test_setup_is_stale_only_once_the_commit_is_older_than_the_limit(js_repo: Repo) -> None:
    js_repo.write(".gauntlet.json", '{"setupMaxAgeDays": 7}')
    scanned = js_repo.commit("Configure Gauntlet")
    committed = int(js_repo.git("show", "--no-patch", "--format=%ct", scanned))
    record_setup(js_repo)
    change(js_repo, "src/orders.ts")
    settings = config.load(js_repo.root)

    at_the_limit = freshness.check(js_repo.root, settings, committed + 7 * DAY)
    past_it = freshness.check(js_repo.root, settings, committed + 7 * DAY + 1)
    before_the_commit = freshness.check(js_repo.root, settings, committed - DAY)

    half_a_day_later = freshness.check(js_repo.root, settings, committed + 1.5 * DAY)

    assert (half_a_day_later.state, half_a_day_later.age_days) == ("fresh", 1.5)
    assert (at_the_limit.state, at_the_limit.age_days) == ("fresh", 7.0)
    assert (past_it.state, past_it.max_age_days) == ("stale", 7)
    assert (before_the_commit.state, before_the_commit.age_days) == ("fresh", -1.0)


def test_the_day_of_the_setup_commit_is_the_day_in_utc_not_in_the_zone_of_the_commit(
    js_repo: Repo,
) -> None:
    commit_at(js_repo, "Tidy up", "2026-03-01T00:30:00 +0200")
    record_setup(js_repo)
    first_of_march_utc = 1772323200

    found = freshness.check(js_repo.root, config.load(js_repo.root), first_of_march_utc + 2 * DAY)

    assert (found.commit_date, found.age_days) == ("2026-02-28", 2.1)


def test_one_day_and_one_file_are_counted_in_the_singular(js_repo: Repo) -> None:
    scanned = commit_days_ago(js_repo, "Tidy up", days=1)
    record_setup(js_repo)
    change(js_repo, "src/orders.ts")
    committed = int(js_repo.git("show", "--no-patch", "--format=%ct", scanned))

    found = freshness.check(js_repo.root, config.load(js_repo.root), committed + DAY)

    assert found.lines()[0].endswith(", 1 day ago, and 1 file changed since")
    assert found.next_step.endswith("pass the 1 changed file to the Planner")


def test_run_reads_the_time_from_the_clock_it_is_given(
    js_repo: Repo, capsys: pytest.CaptureFixture[str]
) -> None:
    scanned = record_setup(js_repo)
    committed = int(js_repo.git("show", "--no-patch", "--format=%ct", scanned))
    change(js_repo, "src/orders.ts")
    settings = config.load(js_repo.root)

    next_step = freshness.run(js_repo.root, settings, True, lambda: committed + 10 * DAY)

    found = json.loads(capsys.readouterr().out)
    assert (found["state"], found["ageDays"]) == ("stale", 10.0)
    assert "setup is stale (sources-changed-past-max-age)" in next_step


def test_a_newer_last_scan_replaces_the_setup_commit(js_repo: Repo, run_cli: RunCli) -> None:
    commit_days_ago(js_repo, "Tidy up", days=9)
    record_setup(js_repo)
    change(js_repo, "src/orders.ts", "package.json")
    rescanned = commit_days_ago(js_repo, "Scan again", days=1)
    record_last_scan(js_repo, f"{rescanned}\n")
    change(js_repo, "src/refunds.ts")

    found = report(run_cli, js_repo)

    assert found["state"] == "fresh"
    assert found["setupCommit"] == rescanned
    assert found["setupSource"] == "last_scan"
    assert found["ageDays"] == 1.0
    assert paths(found) == ["src/refunds.ts"]
    assert found["lastScan"] == {"sha": rescanned, "used": True, "reason": None}


def test_a_last_scan_from_a_linked_worktree_is_read_from_the_shared_git_folder(
    js_repo: Repo, run_cli: RunCli
) -> None:
    record_setup(js_repo)
    rescanned = change(js_repo, "src/orders.ts")
    js_repo.git("push", "origin", "main")
    record_last_scan(js_repo, rescanned)
    linked = js_repo.linked_worktree()

    result = run_cli("check-freshness", "--json", cwd=linked)

    found = json.loads(result.out)
    assert (found["setupCommit"], found["changed"]) == (rescanned, [])


def test_a_last_scan_of_the_setup_commit_itself_or_of_an_older_commit_is_not_used(
    js_repo: Repo, run_cli: RunCli
) -> None:
    older = js_repo.head()
    scanned = change(js_repo, "src/orders.ts")
    record_setup(js_repo)
    refused = "its commit does not come after the commit .gauntlet/setup.md names"

    record_last_scan(js_repo, older)
    with_older = report(run_cli, js_repo)
    record_last_scan(js_repo, scanned)
    with_the_same = report(run_cli, js_repo)

    assert with_older["setupCommit"] == with_the_same["setupCommit"] == scanned
    assert with_older["setupSource"] == SETUP
    assert with_older["lastScan"] == {"sha": older, "used": False, "reason": refused}
    assert with_the_same["lastScan"] == {"sha": scanned, "used": False, "reason": refused}


def test_a_last_scan_on_another_line_of_history_is_not_used(js_repo: Repo, run_cli: RunCli) -> None:
    scanned = record_setup(js_repo)
    js_repo.git("switch", "--create", "feat/other")
    unrelated = change(js_repo, "src/other.ts")
    js_repo.git("switch", "main")
    change(js_repo, "src/orders.ts")
    record_last_scan(js_repo, unrelated)

    found = report(run_cli, js_repo)

    assert found["setupCommit"] == scanned
    assert paths(found) == ["src/orders.ts"]
    assert found["lastScan"] == {
        "sha": unrelated,
        "used": False,
        "reason": "its commit does not lead to HEAD",
    }


@pytest.mark.parametrize(
    ("text", "sha", "reason"),
    [
        ("", None, "it does not hold a full commit SHA"),
        ("yesterday\n", None, "it does not hold a full commit SHA"),
        (UNKNOWN[:12], None, "it does not hold a full commit SHA"),
        (UNKNOWN, UNKNOWN, "it names a commit that is not in this repository"),
    ],
)
def test_a_last_scan_that_names_no_commit_of_the_repository_is_not_used(
    js_repo: Repo, run_cli: RunCli, text: str, sha: str | None, reason: str
) -> None:
    scanned = record_setup(js_repo)
    record_last_scan(js_repo, text)

    found = report(run_cli, js_repo)

    assert found["setupCommit"] == scanned
    assert found["lastScan"] == {"sha": sha, "used": False, "reason": reason}


def test_a_last_scan_that_cannot_be_read_is_not_used_and_says_so(
    js_repo: Repo, run_cli: RunCli
) -> None:
    scanned = record_setup(js_repo)
    record_last_scan(js_repo, "").write_bytes(b"\xff\xfe\x00")

    found = report(run_cli, js_repo)

    last_scan = found["lastScan"]
    assert found["setupCommit"] == scanned
    assert (last_scan["sha"], last_scan["used"]) == (None, False)
    assert last_scan["reason"].startswith("it cannot be read: ")


def test_a_setup_commit_that_history_no_longer_leads_from_makes_setup_stale(
    js_repo: Repo, run_cli: RunCli
) -> None:
    scanned = change(js_repo, "src/orders.ts")
    js_repo.git("commit", "--amend", "--message", "Change the shop, reworded")
    record_setup(js_repo, scanned)

    result = run_cli("check-freshness", "--json", cwd=js_repo.root)

    found = json.loads(result.out)
    assert result.code == 0
    assert found["state"] == "stale"
    assert found["stale"] == [
        {
            "rule": "history-rewritten",
            "detail": f"the commit {scanned} that .gauntlet/setup.md names does not lead to HEAD",
            "files": [],
        }
    ]
    assert (found["changed"], found["ageDays"], found["lastScan"]) == (None, None, None)
    assert found["setupCommitDate"] is None
    assert result.next_lines == [
        "next: tell the user that setup is stale (history-rewritten) and that the "
        "gauntlet-setup skill refreshes it, then continue with the story; the files changed "
        "since setup are not known"
    ]


def test_a_setup_commit_that_is_not_in_the_repository_makes_setup_stale(
    js_repo: Repo, run_cli: RunCli
) -> None:
    record_setup(js_repo, UNKNOWN)
    record_last_scan(js_repo, js_repo.head())

    result = run_cli("check-freshness", "--json", cwd=js_repo.root)

    found = json.loads(result.out)
    assert result.code == 0
    assert found["state"] == "stale"
    assert found["setupCommit"] == UNKNOWN
    assert [entry["rule"] for entry in found["stale"]] == ["setup-commit-unknown"]
    assert (
        f"the commit {UNKNOWN} that .gauntlet/setup.md names is not in this repository"
        in (found["stale"][0]["detail"])
    )
    assert found["changed"] is None
    assert "setup is stale (setup-commit-unknown)" in result.next_lines[0]


def test_a_blob_sha_on_line_1_counts_as_a_commit_that_is_not_in_the_repository(
    js_repo: Repo, run_cli: RunCli
) -> None:
    blob = js_repo.git("rev-parse", "HEAD:README.md")
    record_setup(js_repo, blob)

    found = report(run_cli, js_repo)

    assert [entry["rule"] for entry in found["stale"]] == ["setup-commit-unknown"]


def test_a_renamed_file_is_listed_once_under_its_new_name_with_the_old_one(
    js_repo: Repo, run_cli: RunCli
) -> None:
    record_setup(js_repo)
    js_repo.git("mv", "src/cart.ts", "src/basket.ts")
    js_repo.commit("Call the cart a basket")

    found = report(run_cli, js_repo)

    assert found["changed"] == [
        {"path": "src/basket.ts", "status": "renamed", "kind": "source", "from": "src/cart.ts"}
    ]


def test_a_renamed_file_is_followed_when_the_clone_switches_rename_detection_off(
    js_repo: Repo, run_cli: RunCli
) -> None:
    js_repo.git("config", "diff.renames", "false")
    record_setup(js_repo)
    js_repo.git("mv", "src/cart.ts", "src/basket.ts")
    js_repo.commit("Call the cart a basket")

    assert report(run_cli, js_repo)["changed"] == [
        {"path": "src/basket.ts", "status": "renamed", "kind": "source", "from": "src/cart.ts"}
    ]


def test_the_changed_files_are_sorted_by_path_whatever_order_the_clone_sets_for_diffs(
    js_repo: Repo, run_cli: RunCli, tmp_path_factory: pytest.TempPathFactory
) -> None:
    order = tmp_path_factory.mktemp("order") / "sources-first"
    order.write_text("*.ts\n", encoding="utf-8")
    js_repo.git("config", "diff.orderFile", str(order))
    record_setup(js_repo)
    js_repo.write("README.md", "# Shop\n\nNow with orders.\n")
    change(js_repo, "src/orders.ts", "docs/orders.md")

    assert paths(report(run_cli, js_repo)) == ["README.md", "docs/orders.md", "src/orders.ts"]


def test_a_deleted_file_is_listed_as_deleted(js_repo: Repo, run_cli: RunCli) -> None:
    record_setup(js_repo)
    js_repo.git("rm", "src/cart.test.ts")
    js_repo.commit("Drop the cart test")

    found = report(run_cli, js_repo)

    assert found["changed"] == [{"path": "src/cart.test.ts", "status": "deleted", "kind": "source"}]


def test_a_configuration_renamed_to_another_name_still_counts_as_a_changed_configuration(
    js_repo: Repo, run_cli: RunCli
) -> None:
    record_setup(js_repo)
    js_repo.git("mv", "tsconfig.json", "base.json")
    js_repo.commit("Rename the TypeScript configuration")

    found = report(run_cli, js_repo)

    assert found["state"] == "stale"
    assert found["changed"] == [
        {"path": "base.json", "status": "renamed", "kind": "config", "from": "tsconfig.json"}
    ]


OWN_FILES = {
    ".gauntlet.json": '{"crapMax": 8}\n',
    ".gauntlet/memory/orders.md": "# Orders\n",
    "sgconfig.yml": "ruleDirs:\n  - rules\n  - lint/custom\n",
    "rules/no-raw-fetch.yml": "id: no-raw-fetch\n",
    "rules/__tests__/no-raw-fetch-test.yml": "id: no-raw-fetch\n",
    "lint/custom/no-sleep.yml": "id: no-sleep\n",
    ".oxlintrc.json": "{}\n",
    "ruff.toml": "line-length = 100\n",
    "packages/api/.ruff.toml": "line-length = 100\n",
    "eslint.config.js": "export default [];\n",
    ".eslintrc.json": "{}\n",
    ".husky/pre-commit": "gauntlet-next gate --hook\n",
    "lefthook.yml": "pre-commit:\n  commands: {}\n",
    ".pre-commit-config.yaml": "repos: []\n",
}


def test_the_files_setup_and_learn_write_are_not_listed_and_never_make_setup_stale(
    js_repo: Repo, run_cli: RunCli
) -> None:
    commit_days_ago(js_repo, "Tidy up", days=20)
    record_setup(js_repo)
    for name, text in OWN_FILES.items():
        js_repo.write(name, text)
    js_repo.commit("Set Gauntlet up")

    found = report(run_cli, js_repo)

    assert (found["state"], found["changed"]) == ("fresh", [])


def test_a_file_moved_out_of_the_rule_folder_is_listed(js_repo: Repo, run_cli: RunCli) -> None:
    js_repo.write("rules/helpers.ts", "export const helper = 1;\n")
    js_repo.commit("Add a rule helper")
    record_setup(js_repo)
    js_repo.git("mv", "rules/helpers.ts", "src/helpers.ts")
    js_repo.commit("Move the helper into the product")

    found = report(run_cli, js_repo)

    assert found["changed"] == [
        {
            "path": "src/helpers.ts",
            "status": "renamed",
            "kind": "source",
            "from": "rules/helpers.ts",
        }
    ]


def test_an_unreadable_sgconfig_leaves_the_default_rule_folder_ignored(
    js_repo: Repo, run_cli: RunCli
) -> None:
    record_setup(js_repo)
    js_repo.write("sgconfig.yml", "ruleDirs: [\n")
    js_repo.write("rules/no-raw-fetch.yml", "id: no-raw-fetch\n")
    js_repo.commit("Add a rule")

    assert report(run_cli, js_repo)["changed"] == []


def test_the_configured_source_extensions_decide_what_a_source_file_is(
    js_repo: Repo, run_cli: RunCli
) -> None:
    js_repo.write(".gauntlet.json", '{"sourceExts": [".go"]}')
    commit_days_ago(js_repo, "Configure Gauntlet", days=10)
    record_setup(js_repo)
    change(js_repo, "src/orders.ts", "cmd/shop.go")

    found = report(run_cli, js_repo)

    assert found["state"] == "stale"
    assert found["changed"] == [
        {"path": "cmd/shop.go", "status": "added", "kind": "source"},
        {"path": "src/orders.ts", "status": "added", "kind": "other"},
    ]


def checked_without_a_write(repo: Repo, cwd: Path, run_cli: RunCli) -> dict[str, Any]:
    status = run_git(cwd, "status", "--porcelain", "--ignored")
    git_folder = everything_in(git_ops.common_dir(repo.root))
    checkout = everything_in(cwd)

    result = run_cli("check-freshness", "--json", cwd=cwd)

    assert everything_in(git_ops.common_dir(repo.root)) == git_folder
    assert everything_in(cwd) == checkout
    assert run_git(cwd, "status", "--porcelain", "--ignored") == status
    assert result.code == 0
    return json.loads(result.out)


def test_the_check_writes_no_file_in_the_checkout_or_in_the_git_folder(
    repo: Repo, run_cli: RunCli
) -> None:
    repo.write(".gauntlet.json", '{"setupMaxAgeDays": 1}')
    commit_days_ago(repo, "Configure Gauntlet", days=3)
    record_setup(repo)
    rescanned = change(repo, repo.source, "package.json")
    record_last_scan(repo, rescanned)
    change(repo, "src/orders.ts")

    found = checked_without_a_write(repo, repo.root, run_cli)

    assert found["setupSource"] == "last_scan"
    assert paths(found) == ["src/orders.ts"]


def test_the_check_writes_no_file_when_there_is_no_setup_and_no_state_folder(
    repo: Repo, run_cli: RunCli
) -> None:
    found = checked_without_a_write(repo, repo.root, run_cli)

    assert found["state"] == "missing"
    assert not (git_ops.common_dir(repo.root) / "gauntlet").exists()


def test_the_check_writes_no_file_from_a_linked_worktree(js_repo: Repo, run_cli: RunCli) -> None:
    commit_days_ago(js_repo, "Tidy up", days=6)
    record_setup(js_repo)
    change(js_repo, *SOURCES)
    js_repo.git("push", "origin", "main")
    linked = js_repo.linked_worktree()

    found = checked_without_a_write(js_repo, linked, run_cli)

    assert found["state"] == "stale"
    assert paths(found) == SOURCES
    assert not (git_ops.common_dir(js_repo.root) / "gauntlet").exists()


@pytest.mark.parametrize(
    "line",
    [
        "<!-- scanned: {sha} -->",
        "<!--scanned:{sha}-->",
        "  <!--   scanned:   {sha}   -->  ",
        "{sha}",
        "{sha} scanned on 2026-12-01",
        "{upper}",
        "<!-- scanned: {upper} -->",
    ],
)
def test_line_1_names_the_commit_in_a_comment_or_as_its_first_word(
    js_repo: Repo, run_cli: RunCli, line: str
) -> None:
    scanned = js_repo.head()
    js_repo.write(SETUP, line.format(sha=scanned, upper=scanned.upper()) + "\n# Setup\n")
    js_repo.commit("Add the setup notes")

    found = report(run_cli, js_repo)

    assert (found["state"], found["setupCommit"]) == ("fresh", scanned)


@pytest.mark.parametrize(
    "first",
    [
        "",
        "# Setup",
        "{short}",
        "<!-- scanned: {short} -->",
        "<!-- scanned: -->",
        "<!-- scan: {sha} -->",
        "Setup of {sha}",
        "{sha}0",
        "x{sha}",
    ],
)
def test_a_line_1_without_a_full_commit_sha_exits_2_and_says_how_to_write_it(
    js_repo: Repo, run_cli: RunCli, first: str
) -> None:
    scanned = js_repo.head()
    written = first.format(sha=scanned, short=scanned[:12])
    js_repo.write(SETUP, f"{written}\n<!-- scanned: {scanned} -->\n")

    result = run_cli("check-freshness", "--json", cwd=js_repo.root)

    assert result.code == 2
    assert result.out == ""
    assert f"line 1 of .gauntlet/setup.md names no commit, it reads: {written}" in result.err
    assert result.next_lines == [
        "next: make line 1 of .gauntlet/setup.md read <!-- scanned: <full commit SHA> --> with "
        "the 40-character SHA of the commit that setup scanned (the gauntlet-setup skill writes "
        "it), then run the same command again"
    ]


def test_an_empty_setup_file_exits_2(js_repo: Repo, run_cli: RunCli) -> None:
    js_repo.write(SETUP, "")

    result = run_cli("check-freshness", cwd=js_repo.root)

    assert result.code == 2
    assert "line 1 of .gauntlet/setup.md names no commit" in result.err


def test_a_credential_on_line_1_is_not_repeated_in_the_message(
    js_repo: Repo, run_cli: RunCli
) -> None:
    token = "ghp_" + "a1B2" * 9
    js_repo.write(SETUP, f"token: {token}\n")

    result = run_cli("check-freshness", cwd=js_repo.root)

    assert result.code == 2
    assert token not in result.err
    assert "[redacted]" in result.err


@pytest.mark.parametrize("content", [b"\xff\xfe scanned\n", None])
def test_a_setup_file_that_cannot_be_read_exits_2(
    js_repo: Repo, run_cli: RunCli, content: bytes | None
) -> None:
    path = js_repo.root / SETUP
    if content is None:
        path.mkdir(parents=True)
    else:
        path.parent.mkdir()
        path.write_bytes(content)

    result = run_cli("check-freshness", "--json", cwd=js_repo.root)

    assert result.code == 2
    assert result.out == ""
    assert ".gauntlet/setup.md cannot be read: " in result.err
    assert result.next_lines[0].startswith("next: make line 1 of .gauntlet/setup.md read ")


def test_a_repository_without_a_commit_exits_2_and_asks_for_the_first_commit(
    tmp_path: Path, run_cli: RunCli
) -> None:
    root = tmp_path.resolve()
    run_git(root, "init")
    (root / ".gauntlet").mkdir()
    (root / SETUP).write_text(f"<!-- scanned: {UNKNOWN} -->\n", encoding="utf-8")

    result = run_cli("check-freshness", "--json", cwd=root)

    assert result.code == 2
    assert "HEAD names no commit" in result.err
    assert result.next_lines == [
        "next: make the first commit of this repository, then run the same command again"
    ]


def test_outside_a_git_checkout_the_check_exits_2(tmp_path: Path, run_cli: RunCli) -> None:
    result = run_cli("check-freshness", "--json", cwd=tmp_path)

    assert result.code == 2
    assert "is not inside a git checkout" in result.err


def test_without_json_the_check_prints_the_state_the_reasons_and_one_line_per_file(
    js_repo: Repo, run_cli: RunCli
) -> None:
    scanned = commit_days_ago(js_repo, "Tidy up", days=5)
    day = js_repo.git("show", "--no-patch", "--format=%cs", scanned)
    record_setup(js_repo)
    js_repo.git("mv", "src/cart.ts", "src/basket.ts")
    js_repo.write("package.json", '{"name": "shop", "version": "2.0.0"}\n')
    js_repo.commit("Call the cart a basket")

    result = run_cli("check-freshness", cwd=js_repo.root)

    assert result.out.splitlines() == [
        f"stale: setup scanned {scanned} from {day}, 5 days ago, and 2 files changed since",
        "stale by config-changed: a manifest or a tool configuration changed since setup, "
        "in 1 file",
        "stale by sources-changed-past-max-age: 1 source file changed and the setup commit is "
        "5.0 days old, more than setupMaxAgeDays (3)",
        "modified package.json (config)",
        "renamed src/cart.ts -> src/basket.ts (source)",
    ]


def test_without_json_a_missing_setup_and_a_rewritten_history_are_one_line_each(
    js_repo: Repo, run_cli: RunCli
) -> None:
    missing = run_cli("check-freshness", cwd=js_repo.root)
    record_setup(js_repo, UNKNOWN)
    unknown = run_cli("check-freshness", cwd=js_repo.root)

    assert missing.out == "missing: this repository has no .gauntlet/setup.md\n"
    assert unknown.out.splitlines() == [
        f"stale: setup scanned {UNKNOWN}",
        f"stale by setup-commit-unknown: the commit {UNKNOWN} that .gauntlet/setup.md names is "
        "not in this repository: history was rewritten, or the clone is shallow",
    ]
