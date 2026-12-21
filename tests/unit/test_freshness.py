import json
import os
import re
import subprocess
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from gauntlet import git_ops
from gauntlet.core import config
from gauntlet.setup import freshness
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
    """Commit a setup file whose line 1 names `sha`, by default the commit HEAD is on, and
    return the commit it names. The setup commit gets the time of the commit HEAD is on: setup
    ran right after it."""
    when = repo.git("show", "--no-patch", "--format=%ct", "HEAD")
    sha = sha or repo.head()
    repo.write(SETUP, f"<!-- scanned: {sha} -->\n# Setup\n\n- memory/orders.md\n")
    commit_at(repo, "Add the setup notes", f"{when} +0000")
    return sha


def record_last_scan(repo: Repo, text: str, days: float = 0) -> Path:
    """Write the local scan record as if `days` days ago."""
    path = git_ops.common_dir(repo.root) / "gauntlet" / "last_scan"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    written = time.time() - days * DAY
    os.utime(path, (written, written))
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
    recorded = js_repo.head()
    head = change(js_repo, *SOURCES)

    result = run_cli("check-freshness", "--json", cwd=js_repo.root)

    found = json.loads(result.out)
    assert result.code == 0
    assert found["state"] == "stale"
    assert found["head"] == head
    assert found["scannedCommit"] == scanned
    assert found["setupCommit"] == recorded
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
        "scannedCommit": None,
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
    at_the_commit = freshness.check(js_repo.root, settings, committed)

    half_a_day_later = freshness.check(js_repo.root, settings, committed + 1.5 * DAY)

    assert (half_a_day_later.state, half_a_day_later.age_days) == ("fresh", 1.5)
    assert (at_the_limit.state, at_the_limit.age_days) == ("fresh", 7.0)
    assert (past_it.state, past_it.max_age_days) == ("stale", 7)
    assert (at_the_commit.state, at_the_commit.age_days) == ("fresh", 0.0)


def test_a_setup_commit_from_the_future_has_no_age_and_changed_sources_make_it_stale(
    js_repo: Repo, run_cli: RunCli
) -> None:
    record_setup(js_repo)
    js_repo.write(SETUP, f"<!-- scanned: {js_repo.head()} -->\n# Setup\n")
    ahead = int(time.time()) + 400 * DAY
    commit_at(js_repo, "Scan again", f"{ahead} +0000")
    day = time.strftime("%Y-%m-%d", time.gmtime(ahead))

    nothing_changed = report(run_cli, js_repo)
    change(js_repo, "docs/orders.md", "src/orders.ts", "src/refunds.ts")
    as_json = run_cli("check-freshness", "--json", cwd=js_repo.root)
    as_lines = run_cli("check-freshness", cwd=js_repo.root)

    found = json.loads(as_json.out)
    assert (nothing_changed["state"], nothing_changed["ageDays"]) == ("fresh", None)
    assert (found["state"], found["ageDays"], found["setupCommitDate"]) == ("stale", None, day)
    assert found["stale"] == [
        {
            "rule": "setup-age-unknown",
            "detail": "2 source files changed and the age of setup is not known: the time it "
            "ran lies in the future",
            "files": ["src/orders.ts", "src/refunds.ts"],
        }
    ]
    assert "setup is stale (setup-age-unknown)" in as_json.next_lines[0]
    assert as_lines.out.splitlines()[0] == (
        f"stale: setup scanned {found['scannedCommit']} on {day}, in the future, and "
        "3 files changed since"
    )


def test_setup_notes_written_in_the_future_and_not_committed_have_no_age(
    js_repo: Repo, run_cli: RunCli
) -> None:
    scanned = js_repo.head()
    change(js_repo, "src/orders.ts")
    js_repo.write(SETUP, f"<!-- scanned: {scanned} -->\n# Setup\n")
    ahead = time.time() + 2 * DAY
    os.utime(js_repo.root / SETUP, (ahead, ahead))

    found = report(run_cli, js_repo)

    assert (found["state"], found["ageDays"]) == ("stale", None)
    assert [entry["rule"] for entry in found["stale"]] == ["setup-age-unknown"]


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


def test_the_age_is_counted_from_the_setup_commit_and_not_from_the_commit_it_scanned(
    js_repo: Repo,
) -> None:
    scanned = commit_days_ago(js_repo, "Tidy up", days=10)
    js_repo.write(SETUP, f"<!-- scanned: {scanned} -->\n# Setup\n")
    recorded = js_repo.commit("Add the setup notes")
    made = int(js_repo.git("show", "--no-patch", "--format=%ct", recorded))
    change(js_repo, "src/orders.ts", "src/refunds.ts")

    found = freshness.check(js_repo.root, config.load(js_repo.root), made + DAY)

    assert (found.state, found.age_days) == ("fresh", 1.0)
    assert (found.scanned, found.commit) == (scanned, recorded)
    assert [entry.path for entry in found.changed or ()] == ["src/orders.ts", "src/refunds.ts"]


def test_a_later_edit_of_the_setup_notes_that_keeps_line_1_does_not_make_setup_younger(
    js_repo: Repo, run_cli: RunCli
) -> None:
    scanned = commit_days_ago(js_repo, "Tidy up", days=9)
    record_setup(js_repo)
    recorded = js_repo.head()
    js_repo.write(SETUP, f"<!-- scanned: {scanned} -->\n# Setup\n\n- memory/refunds.md\n")
    js_repo.commit("Correct the setup notes")
    change(js_repo, "src/orders.ts")

    found = report(run_cli, js_repo)

    assert (found["setupCommit"], found["ageDays"], found["state"]) == (recorded, 9.0, "stale")
    assert paths(found) == ["src/orders.ts"]


def test_the_setup_commit_is_found_when_line_1_writes_the_sha_in_capitals(
    js_repo: Repo, run_cli: RunCli
) -> None:
    scanned = commit_days_ago(js_repo, "Tidy up", days=9)
    js_repo.write(SETUP, f"<!-- scanned: {scanned.upper()} -->\n# Setup\n")
    recorded = commit_at(js_repo, "Add the setup notes", f"{int(time.time() - 9 * DAY)} +0000")
    js_repo.write(SETUP, f"<!-- scanned: {scanned.upper()} -->\n# Setup\n\n- memory/x.md\n")
    js_repo.commit("Correct the setup notes")

    found = report(run_cli, js_repo)

    assert (found["scannedCommit"], found["setupCommit"]) == (scanned, recorded)
    assert found["ageDays"] == 9.0


def test_the_age_of_setup_is_counted_from_the_commit_time_of_the_setup_commit(
    js_repo: Repo, run_cli: RunCli
) -> None:
    js_repo.write(SETUP, f"<!-- scanned: {js_repo.head()} -->\n# Setup\n")
    js_repo.git("add", "--all")
    dated = {
        **os.environ,
        "GIT_AUTHOR_DATE": f"{int(time.time() - 9 * DAY)} +0000",
        "GIT_COMMITTER_DATE": f"{int(time.time() - 2 * DAY)} +0000",
    }
    subprocess.run(
        ["git", *GIT_OPTIONS, "commit", "--message", "Add the setup notes"],
        cwd=js_repo.root,
        check=True,
        capture_output=True,
        env=dated,
    )

    assert report(run_cli, js_repo)["ageDays"] == 2.0


def test_setup_notes_that_are_not_committed_yet_count_from_the_time_they_were_written(
    js_repo: Repo, run_cli: RunCli
) -> None:
    commit_days_ago(js_repo, "Tidy up", days=30)
    record_setup(js_repo)
    scanned = change(js_repo, "src/orders.ts")
    written = time.time() - 4 * DAY

    js_repo.write(SETUP, f"<!-- scanned: {scanned} -->\n# Setup\n")
    os.utime(js_repo.root / SETUP, (written, written))
    changed_notes = report(run_cli, js_repo)
    js_repo.git("rm", "--cached", "--quiet", SETUP)
    js_repo.git("commit", "--message", "Forget the setup notes")
    new_notes = report(run_cli, js_repo)

    for found in (changed_notes, new_notes):
        assert (found["scannedCommit"], found["setupCommit"]) == (scanned, scanned)
        assert (found["state"], found["ageDays"]) == ("fresh", 4.0)
        assert found["setupCommitDate"] == time.strftime("%Y-%m-%d", time.gmtime(written))
    assert (paths(changed_notes), paths(new_notes)) == ([], [])


def test_setup_notes_that_only_a_merge_gave_their_line_1_count_from_that_merge(
    js_repo: Repo, run_cli: RunCli
) -> None:
    first = js_repo.head()
    js_repo.git("switch", "--create", "feat/setup")
    record_setup(js_repo)
    js_repo.git("switch", "main")
    second = change(js_repo, "src/orders.ts")
    js_repo.git("merge", "--no-ff", "--no-commit", "feat/setup")
    js_repo.write(SETUP, f"<!-- scanned: {second} -->\n# Setup\n")
    merged = js_repo.commit("Merge the setup notes")
    change(js_repo, "src/refunds.ts")

    found = report(run_cli, js_repo)

    assert first != second
    assert (found["scannedCommit"], found["setupCommit"]) == (second, merged)
    assert paths(found) == ["src/refunds.ts"]


SETUP_PACKAGE = {
    "name": "shop",
    "scripts": {"test": "vitest run", "prepare": "husky"},
    "devDependencies": {"lint-staged": "^15.0.0"},
    "lint-staged": {"*.ts": "oxlint"},
}
SETUP_PYPROJECT = """\
[project]
name = "shop-tools"
dependencies = ["httpx>=0.27"]

[tool.ruff.lint]
select = ["B006"]
"""


SETUP_FILES = {
    ".oxlintrc.json": "{}\n",
    "oxlint.config.ts": "export default {};\n",
    "ruff.toml": "line-length = 100\n",
    "packages/api/.ruff.toml": "line-length = 100\n",
    "eslint.config.js": "export default [];\n",
    ".eslintrc.json": "{}\n",
    ".husky/pre-commit": "gauntlet-next gate --hook\n",
    "lefthook.yml": "pre-commit:\n  commands: {}\n",
    ".pre-commit-config.yaml": "repos: []\n",
}
GAUNTLET_FILES = {
    ".gauntlet.json": '{"crapMax": 8}\n',
    ".gauntlet/memory/orders.md": "# Orders\n",
    "sgconfig.yml": "ruleDirs:\n  - rules\n  - lint/custom\n",
    "rules/no-raw-fetch.yml": "id: no-raw-fetch\n",
    "rules/__tests__/no-raw-fetch-test.yml": "id: no-raw-fetch\n",
    "lint/custom/no-sleep.yml": "id: no-sleep\n",
}
PLAIN_PYPROJECT = '[project]\nname = "shop-tools"\ndependencies = ["httpx>=0.27"]\n'


def write_all(repo: Repo, files: dict[str, str]) -> None:
    for name, text in files.items():
        repo.write(name, text)


def set_up(repo: Repo) -> None:
    """Write what setup writes beside its notes: its own files, the lint configurations, the
    hooks and its parts of the two manifests."""
    write_all(repo, {**GAUNTLET_FILES, **SETUP_FILES})
    repo.write("pyproject.toml", SETUP_PYPROJECT)
    repo.write("package.json", json.dumps(SETUP_PACKAGE))


def test_what_the_setup_commit_itself_writes_leaves_setup_fresh_and_a_new_dependency_does_not(
    js_repo: Repo, run_cli: RunCli
) -> None:
    js_repo.write("pyproject.toml", PLAIN_PYPROJECT)
    scanned = js_repo.commit("Add the tools")
    js_repo.write(SETUP, f"<!-- scanned: {scanned} -->\n# Setup\n")
    set_up(js_repo)
    js_repo.commit("Set up Gauntlet")

    after_setup = report(run_cli, js_repo)
    js_repo.write("package.json", json.dumps({**SETUP_PACKAGE, "dependencies": {"zod": "^3"}}))
    js_repo.commit("Add zod")
    after_a_dependency = report(run_cli, js_repo)

    assert (after_setup["state"], after_setup["changed"]) == ("fresh", [])
    assert after_a_dependency["state"] == "stale"
    assert after_a_dependency["stale"][0]["files"] == ["package.json"]


def test_setup_that_commits_its_files_first_and_its_notes_last_is_fresh(
    js_repo: Repo, run_cli: RunCli
) -> None:
    js_repo.write("pyproject.toml", PLAIN_PYPROJECT)
    scanned = js_repo.commit("Add the tools")
    set_up(js_repo)
    js_repo.commit("Add the lint rules and the hooks")
    before_the_notes = js_repo.head()
    js_repo.write(SETUP, f"<!-- scanned: {scanned} -->\n# Setup\n")
    recorded = js_repo.commit("Add the setup notes")

    found = report(run_cli, js_repo)

    assert before_the_notes != recorded
    assert (found["scannedCommit"], found["setupCommit"]) == (scanned, recorded)
    assert (found["state"], found["changed"]) == ("fresh", [])


def test_while_the_setup_notes_are_not_committed_what_setup_committed_is_no_change(
    js_repo: Repo, run_cli: RunCli
) -> None:
    js_repo.write("pyproject.toml", PLAIN_PYPROJECT)
    before = {**SETUP_PACKAGE, "scripts": {"test": "vitest run"}}
    del before["lint-staged"]
    js_repo.write("package.json", json.dumps(before))
    scanned = js_repo.commit("Add the tools")
    set_up(js_repo)
    js_repo.commit("Add the lint rules and the hooks")
    js_repo.write(SETUP, f"<!-- scanned: {scanned} -->\n# Setup\n")

    after_setup = report(run_cli, js_repo)
    js_repo.write("pyproject.toml", SETUP_PYPROJECT.replace("0.27", "0.28"))
    js_repo.git("add", "pyproject.toml")
    js_repo.git("commit", "--quiet", "--message", "Raise httpx")
    after_a_dependency = report(run_cli, js_repo)

    assert (after_setup["setupCommit"], after_setup["state"]) == (scanned, "fresh")
    assert after_setup["changed"] == []
    assert after_a_dependency["state"] == "stale"
    assert paths(after_a_dependency) == ["pyproject.toml"]


PART_EDITS = {
    "the ruff table": ("pyproject.toml", SETUP_PYPROJECT.replace('"B006"', '"B006", "B904"')),
    "a new ruff table": ("pyproject.toml", SETUP_PYPROJECT + "[tool.ruff.format]\n"),
    "lint-staged": (
        "package.json",
        json.dumps({**SETUP_PACKAGE, "lint-staged": {"*.ts": "oxlint --deny-warnings"}}),
    ),
    "eslintConfig": ("package.json", json.dumps({**SETUP_PACKAGE, "eslintConfig": {"root": True}})),
    "husky": (
        "package.json",
        json.dumps({**SETUP_PACKAGE, "husky": {"hooks": {"pre-commit": "npm test"}}}),
    ),
    "the prepare script": (
        "package.json",
        json.dumps(
            {**SETUP_PACKAGE, "scripts": {"test": "vitest run", "prepare": "lefthook install"}}
        ),
    ),
}


@pytest.mark.parametrize("part", sorted(PART_EDITS))
def test_an_edit_after_the_setup_commit_of_a_part_setup_wrote_in_a_manifest_makes_setup_stale(
    js_repo: Repo, run_cli: RunCli, part: str
) -> None:
    name, text = PART_EDITS[part]
    js_repo.write("pyproject.toml", SETUP_PYPROJECT)
    js_repo.write("package.json", json.dumps(SETUP_PACKAGE))
    js_repo.commit("Add the tools")
    record_setup(js_repo)
    js_repo.write(name, text)
    js_repo.commit("Change the lint rules")

    found = report(run_cli, js_repo)

    assert found["state"] == "stale"
    assert [(entry["rule"], entry["files"]) for entry in found["stale"]] == [
        ("config-changed", [name])
    ]
    assert found["changed"] == [{"path": name, "status": "modified", "kind": "config"}]


@pytest.mark.parametrize("part", sorted(PART_EDITS))
def test_the_same_edit_is_no_change_while_the_setup_notes_are_not_committed(
    js_repo: Repo, run_cli: RunCli, part: str
) -> None:
    name, text = PART_EDITS[part]
    js_repo.write("pyproject.toml", SETUP_PYPROJECT)
    js_repo.write("package.json", json.dumps(SETUP_PACKAGE))
    scanned = js_repo.commit("Add the tools")
    js_repo.write(name, text)
    js_repo.commit("Change the lint rules")
    js_repo.write(SETUP, f"<!-- scanned: {scanned} -->\n# Setup\n")

    found = report(run_cli, js_repo)

    assert (found["state"], found["changed"]) == ("fresh", [])


@pytest.mark.parametrize("name", sorted(SETUP_FILES))
def test_a_lint_configuration_or_a_hook_that_is_new_or_edited_after_the_setup_commit_is_a_change(
    js_repo: Repo, run_cli: RunCli, name: str
) -> None:
    commit_days_ago(js_repo, "Tidy up", days=20)
    record_setup(js_repo)
    js_repo.write(name, SETUP_FILES[name])
    js_repo.commit("Add a configuration")
    new = report(run_cli, js_repo)
    record_setup(js_repo)
    js_repo.write(name, SETUP_FILES[name] + "\n")
    js_repo.commit("Edit the configuration")
    edited = report(run_cli, js_repo)

    assert new["changed"] == [{"path": name, "status": "added", "kind": "config"}]
    assert edited["changed"] == [{"path": name, "status": "modified", "kind": "config"}]
    for found in (new, edited):
        assert found["state"] == "stale"
        assert [(entry["rule"], entry["files"]) for entry in found["stale"]] == [
            ("config-changed", [name])
        ]


@pytest.mark.parametrize("name", ["package.json", "pyproject.toml"])
def test_a_manifest_that_is_new_removed_or_renamed_since_setup_is_a_change(
    js_repo: Repo, run_cli: RunCli, name: str
) -> None:
    text = '{{"name": "{}"}}\n' if name == "package.json" else '[project]\nname = "{}"\n'
    js_repo.write(f"tools/{name}", text.format("tools"))
    js_repo.write(f"apps/web/{name}", text.format("web"))
    scanned = js_repo.commit("Add two packages")
    record_setup(js_repo)
    js_repo.write(f"services/api/{name}", text.format("api"))
    js_repo.git("rm", "--quiet", f"tools/{name}")
    js_repo.git("mv", "apps/web", "apps/shop")
    js_repo.commit("Move the packages")

    found = report(run_cli, js_repo)
    js_repo.write(SETUP, f"<!-- scanned: {scanned} -->\n# Setup\n\nScanned again.\n")
    before_the_notes_are_committed = report(run_cli, js_repo)

    assert found["state"] == before_the_notes_are_committed["state"] == "stale"
    assert found["changed"] == before_the_notes_are_committed["changed"]
    assert [(entry["path"], entry["status"]) for entry in found["changed"]] == [
        (f"apps/shop/{name}", "renamed"),
        (f"services/api/{name}", "added"),
        (f"tools/{name}", "deleted"),
    ]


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
    rescanned = commit_days_ago(js_repo, "Scan again", days=3)
    record_last_scan(js_repo, f"{rescanned}\n", days=1)
    change(js_repo, "src/refunds.ts")

    found = report(run_cli, js_repo)

    assert found["state"] == "fresh"
    assert found["scannedCommit"] == found["setupCommit"] == rescanned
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


def test_a_last_scan_of_the_setup_commit_itself_gives_the_time_of_the_later_scan(
    js_repo: Repo, run_cli: RunCli
) -> None:
    commit_days_ago(js_repo, "Tidy up", days=9)
    record_setup(js_repo)
    recorded = js_repo.head()
    record_last_scan(js_repo, recorded, days=2)
    change(js_repo, "src/orders.ts")

    found = report(run_cli, js_repo)

    assert (found["state"], found["ageDays"]) == ("fresh", 2.0)
    assert (found["setupCommit"], found["setupSource"]) == (recorded, "last_scan")
    assert found["lastScan"] == {"sha": recorded, "used": True, "reason": None}


def test_the_time_of_a_last_scan_is_the_iso_time_after_its_sha(
    js_repo: Repo, run_cli: RunCli
) -> None:
    commit_days_ago(js_repo, "Tidy up", days=9)
    record_setup(js_repo)
    recorded = js_repo.head()
    two_days_ago = datetime.fromtimestamp(time.time() - 2 * DAY, UTC)
    change(js_repo, "src/orders.ts")

    record_last_scan(js_repo, f"{recorded} {two_days_ago.isoformat()}\n", days=8)
    with_a_zone = report(run_cli, js_repo)
    record_last_scan(js_repo, f"{recorded} {two_days_ago.replace(tzinfo=None).isoformat()}\n")
    without_a_zone = report(run_cli, js_repo)

    assert (with_a_zone["ageDays"], with_a_zone["setupCommitDate"]) == (
        2.0,
        two_days_ago.date().isoformat(),
    )
    assert (without_a_zone["ageDays"], without_a_zone["state"]) == (2.0, "fresh")


def test_a_time_of_a_last_scan_that_names_no_zone_is_read_as_utc(
    js_repo: Repo, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("TZ", "Asia/Tokyo")
    time.tzset()
    try:
        commit_at(js_repo, "Tidy up", "2026-02-01T12:00:00 +0000")
        record_setup(js_repo)
        record_last_scan(js_repo, f"{js_repo.head().upper()} 2026-03-01T00:30:00\n")
        first_of_march_utc = 1772323200

        found = freshness.check(js_repo.root, config.load(js_repo.root), first_of_march_utc + DAY)
    finally:
        monkeypatch.delenv("TZ")
        time.tzset()

    assert (found.source, found.commit_date, found.age_days) == ("last_scan", "2026-03-01", 1.0)


def test_what_stands_after_the_sha_of_a_last_scan_is_shown_short_and_without_a_credential(
    js_repo: Repo, run_cli: RunCli
) -> None:
    record_setup(js_repo)
    token = "ghp_" + "a1B2" * 9
    record_last_scan(js_repo, f"{js_repo.head()} {token}-{'y' * 100}\n")

    found = report(run_cli, js_repo)

    assert found["lastScan"]["reason"] == (
        f"the time after its SHA, [redacted]-{'y' * 29}, is no ISO 8601 time"
    )


def test_a_long_credential_after_the_sha_of_a_last_scan_is_hidden_before_the_text_is_cut(
    js_repo: Repo, run_cli: RunCli
) -> None:
    record_setup(js_repo)
    token = "github_pat_" + "a1B2_" * 14
    record_last_scan(js_repo, f"{js_repo.head()} {token}{'y' * 100}\n")

    found = report(run_cli, js_repo)

    assert found["lastScan"]["reason"] == "the time after its SHA, [redacted], is no ISO 8601 time"


def test_a_password_in_a_url_after_the_sha_of_a_last_scan_is_hidden(
    js_repo: Repo, run_cli: RunCli
) -> None:
    record_setup(js_repo)
    record_last_scan(js_repo, f"{js_repo.head()} redis://:pw@cache\n")

    found = report(run_cli, js_repo)

    assert found["lastScan"]["reason"] == (
        "the time after its SHA, redis://:[redacted]@cache, is no ISO 8601 time"
    )


def test_a_last_scan_with_a_time_in_the_future_is_not_used(js_repo: Repo, run_cli: RunCli) -> None:
    commit_days_ago(js_repo, "Tidy up", days=9)
    scanned = record_setup(js_repo)
    recorded = js_repo.head()
    change(js_repo, "src/orders.ts")
    record_last_scan(js_repo, f"{js_repo.head()} 2100-01-01T12:00:00Z\n")

    found = report(run_cli, js_repo)

    assert found["lastScan"] == {
        "sha": js_repo.head(),
        "used": False,
        "reason": "its time, 2100-01-01T12:00:00+00:00, lies in the future",
    }
    assert (found["scannedCommit"], found["setupCommit"]) == (scanned, recorded)
    assert (found["setupSource"], found["ageDays"], found["state"]) == (SETUP, 9.0, "stale")
    assert paths(found) == ["src/orders.ts"]


def test_a_last_scan_without_a_time_whose_file_was_written_in_the_future_is_not_used(
    js_repo: Repo, run_cli: RunCli
) -> None:
    commit_days_ago(js_repo, "Tidy up", days=9)
    record_setup(js_repo)
    change(js_repo, "src/orders.ts")
    record_last_scan(js_repo, f"{js_repo.head()}\n", days=-2)

    found = report(run_cli, js_repo)

    reason = found["lastScan"]["reason"]
    assert found["lastScan"]["used"] is False
    assert re.fullmatch(
        r"its time, 20\d\d-\d\d-\d\dT\d\d:\d\d:\d\d\+00:00, lies in the future", reason
    )
    assert (found["setupSource"], found["ageDays"], found["state"]) == (SETUP, 9.0, "stale")


def test_a_last_scan_is_used_up_to_the_second_the_check_runs_in(js_repo: Repo) -> None:
    record_setup(js_repo)
    now = int(time.time()) + 100
    settings = config.load(js_repo.root)

    record_last_scan(js_repo, f"{js_repo.head()} {datetime.fromtimestamp(now, UTC).isoformat()}\n")
    at_that_second = freshness.check(js_repo.root, settings, now)
    a_second_before = freshness.check(js_repo.root, settings, now - 1)

    assert (at_that_second.source, at_that_second.age_days) == ("last_scan", 0.0)
    assert a_second_before.source == SETUP
    assert a_second_before.last_scan == {
        "sha": js_repo.head(),
        "used": False,
        "reason": f"its time, {datetime.fromtimestamp(now, UTC).isoformat()}, lies in the future",
    }


def test_a_last_scan_with_an_older_time_than_the_setup_commit_does_not_make_setup_older(
    js_repo: Repo, run_cli: RunCli
) -> None:
    commit_days_ago(js_repo, "Tidy up", days=2)
    record_setup(js_repo)
    record_last_scan(js_repo, js_repo.head(), days=30)
    change(js_repo, "src/orders.ts")

    found = report(run_cli, js_repo)

    assert (found["state"], found["ageDays"], found["setupSource"]) == ("fresh", 2.0, "last_scan")


def test_a_last_scan_whose_second_word_is_no_time_is_not_used(
    js_repo: Repo, run_cli: RunCli
) -> None:
    commit_days_ago(js_repo, "Tidy up", days=9)
    record_setup(js_repo)
    recorded = js_repo.head()
    record_last_scan(js_repo, f"{recorded} yesterday\n")

    found = report(run_cli, js_repo)

    assert (found["setupSource"], found["ageDays"]) == (SETUP, 9.0)
    assert found["lastScan"] == {
        "sha": recorded,
        "used": False,
        "reason": "the time after its SHA, yesterday, is no ISO 8601 time",
    }


def test_a_last_scan_of_a_commit_before_the_setup_commit_is_not_used(
    js_repo: Repo, run_cli: RunCli
) -> None:
    older = js_repo.head()
    scanned = change(js_repo, "src/orders.ts")
    record_setup(js_repo)
    recorded = js_repo.head()
    refused = "its commit is neither the setup commit nor one after it"

    record_last_scan(js_repo, older)
    with_older = report(run_cli, js_repo)
    record_last_scan(js_repo, scanned)
    with_the_scanned_one = report(run_cli, js_repo)

    assert with_older["setupCommit"] == with_the_scanned_one["setupCommit"] == recorded
    assert with_older["setupSource"] == SETUP
    assert with_older["lastScan"] == {"sha": older, "used": False, "reason": refused}
    assert with_the_scanned_one["lastScan"] == {"sha": scanned, "used": False, "reason": refused}


def test_a_last_scan_on_another_line_of_history_is_not_used(js_repo: Repo, run_cli: RunCli) -> None:
    scanned = record_setup(js_repo)
    js_repo.git("switch", "--create", "feat/other")
    unrelated = change(js_repo, "src/other.ts")
    js_repo.git("switch", "main")
    change(js_repo, "src/orders.ts")
    record_last_scan(js_repo, unrelated)

    found = report(run_cli, js_repo)

    assert found["scannedCommit"] == scanned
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
        (f"{UNKNOWN} yesterday", UNKNOWN, "it names a commit that is not in this repository"),
    ],
)
def test_a_last_scan_that_names_no_commit_of_the_repository_is_not_used(
    js_repo: Repo, run_cli: RunCli, text: str, sha: str | None, reason: str
) -> None:
    scanned = record_setup(js_repo)
    record_last_scan(js_repo, text)

    found = report(run_cli, js_repo)

    assert (found["scannedCommit"], found["setupSource"]) == (scanned, SETUP)
    assert found["lastScan"] == {"sha": sha, "used": False, "reason": reason}


def test_a_last_scan_that_cannot_be_read_is_not_used_and_says_so(
    js_repo: Repo, run_cli: RunCli
) -> None:
    scanned = record_setup(js_repo)
    record_last_scan(js_repo, "").write_bytes(b"\xff\xfe\x00")

    found = report(run_cli, js_repo)

    last_scan = found["lastScan"]
    assert (found["scannedCommit"], found["setupSource"]) == (scanned, SETUP)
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
    assert (found["scannedCommit"], found["setupCommit"]) == (UNKNOWN, None)
    assert found["setupSource"] == SETUP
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


def test_what_only_setup_and_learn_write_is_never_listed_and_never_makes_setup_stale(
    js_repo: Repo, run_cli: RunCli
) -> None:
    commit_days_ago(js_repo, "Tidy up", days=20)
    record_setup(js_repo)
    write_all(js_repo, GAUNTLET_FILES)
    js_repo.commit("Learn a rule")
    new = report(run_cli, js_repo)
    write_all(js_repo, {name: text + "\n" for name, text in GAUNTLET_FILES.items()})
    js_repo.write(SETUP, (js_repo.root / SETUP).read_text(encoding="utf-8") + "\nA note.\n")
    js_repo.commit("Learn another rule")
    edited = report(run_cli, js_repo)

    assert (new["state"], new["changed"]) == ("fresh", [])
    assert (edited["state"], edited["changed"]) == ("fresh", [])


def test_while_the_setup_notes_are_not_committed_the_files_setup_writes_are_not_listed(
    js_repo: Repo, run_cli: RunCli
) -> None:
    scanned = commit_days_ago(js_repo, "Tidy up", days=20)
    write_all(js_repo, {**GAUNTLET_FILES, **SETUP_FILES, "src/orders.ts": "export {};\n"})
    js_repo.commit("Set Gauntlet up")
    js_repo.write(SETUP, f"<!-- scanned: {scanned} -->\n# Setup\n")

    found = report(run_cli, js_repo)

    assert (found["state"], paths(found)) == ("fresh", ["src/orders.ts"])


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

    assert (found["state"], found["scannedCommit"]) == ("fresh", scanned)
    assert found["setupCommit"] == js_repo.head()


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
        "the full SHA of the commit that setup scanned (the gauntlet-setup skill writes it), "
        "then run the same command again"
    ]


def test_a_64_character_id_on_line_1_is_read_as_a_commit(js_repo: Repo, run_cli: RunCli) -> None:
    long_id = UNKNOWN + "0" * 24
    js_repo.write(SETUP, f"<!-- scanned: {long_id.upper()} -->\n")

    found = report(run_cli, js_repo)

    assert (found["state"], found["scannedCommit"]) == ("stale", long_id)
    assert [entry["rule"] for entry in found["stale"]] == ["setup-commit-unknown"]


@pytest.mark.parametrize("length", [39, 41, 63, 65])
def test_an_id_of_another_length_on_line_1_exits_2(
    js_repo: Repo, run_cli: RunCli, length: int
) -> None:
    js_repo.write(SETUP, f"<!-- scanned: {'a' * length} -->\n")

    assert run_cli("check-freshness", cwd=js_repo.root).code == 2


def test_in_a_sha_256_repository_setup_is_read_like_in_any_other(
    tmp_path: Path, run_cli: RunCli
) -> None:
    root = tmp_path.resolve() / "long"
    root.mkdir()
    run_git(root, "init", "--object-format=sha256", "--initial-branch=main")
    run_git(root, "config", "user.name", "Test Author")
    run_git(root, "config", "user.email", "author@example.com")
    (root / "cart.ts").write_text("export const cart = [];\n", encoding="utf-8")
    run_git(root, "add", "--all")
    run_git(root, "commit", "--message", "Start")
    scanned = run_git(root, "rev-parse", "HEAD")
    (root / ".gauntlet").mkdir()
    (root / SETUP).write_text(f"<!-- scanned: {scanned} -->\n", encoding="utf-8")
    run_git(root, "add", "--all")
    run_git(root, "commit", "--message", "Add the setup notes")
    record = git_ops.common_dir(root) / "gauntlet" / "last_scan"
    record.parent.mkdir()
    record.write_text(run_git(root, "rev-parse", "HEAD"), encoding="utf-8")

    result = run_cli("check-freshness", "--json", cwd=root)

    found = json.loads(result.out)
    assert len(scanned) == 64
    assert (found["state"], found["changed"]) == ("fresh", [])
    assert (found["setupSource"], found["lastScan"]["used"]) == ("last_scan", True)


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


@pytest.mark.parametrize(
    ("first", "shown"),
    [
        ("see redis://:pw@cache for the notes", "see redis://:[redacted]@cache for the notes"),
        ("STAGE=live notes", "STAGE=[redacted] notes"),
        (f"{'x' * 60} ghp_{'a1B2' * 9} notes", f"{'x' * 60} [redacted] notes"),
        (f"{'x' * 100} notes", "x" * 80),
    ],
)
def test_line_1_is_repeated_with_its_secrets_hidden_and_then_cut_to_80_characters(
    js_repo: Repo, run_cli: RunCli, first: str, shown: str
) -> None:
    js_repo.write(SETUP, f"{first}\n")

    result = run_cli("check-freshness", cwd=js_repo.root)

    assert result.code == 2
    assert f"names no commit, it reads: {shown}\n" in result.err


def test_a_secret_in_the_name_of_a_changed_file_is_hidden(js_repo: Repo, run_cli: RunCli) -> None:
    record_setup(js_repo)
    key = "AKIA" + "IOSFODNN7EXAMPLE"
    js_repo.write(f"docs/{key}.md", "# Notes\n")
    js_repo.write("docs/DB_PASS=hunter2.md", "# Notes\n")
    js_repo.write("pyproject.toml", "[project]\n")
    js_repo.git("add", "--all")
    js_repo.git("mv", "pyproject.toml", "TOKEN=abc.toml")
    js_repo.commit("Add notes")

    as_json = run_cli("check-freshness", "--json", cwd=js_repo.root)
    as_lines = run_cli("check-freshness", cwd=js_repo.root)

    found = json.loads(as_json.out)
    assert found["changed"] == [
        {"path": "TOKEN=[redacted]", "status": "added", "kind": "other"},
        {"path": "docs/[redacted].md", "status": "added", "kind": "other"},
        {"path": "docs/DB_PASS=[redacted]", "status": "added", "kind": "other"},
    ]
    assert as_lines.out.splitlines()[1:] == [
        "added TOKEN=[redacted] (other)",
        "added docs/[redacted].md (other)",
        "added docs/DB_PASS=[redacted] (other)",
    ]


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
        f"stale: setup scanned {scanned} on {day}, 5 days ago, and 2 files changed since",
        "stale by config-changed: a manifest or a tool configuration changed since setup, "
        "in 1 file",
        "stale by sources-changed-past-max-age: 1 source file changed and setup is "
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
