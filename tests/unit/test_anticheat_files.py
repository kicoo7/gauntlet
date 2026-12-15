import json
import os
from collections.abc import Iterator
from pathlib import Path

import pytest

from tests.conftest import JS_FILES, PYTHON_FILES, Repo, Result, RunCli
from tests.stories import approve, caps_line, checks, only, publish, sha256, story, used, used_json

NAME = "checks-unchanged"
PASS = "PASS checks-unchanged: no file that decides how the checks run changed\n"
FAIL = "FAIL checks-unchanged: files that decide how the checks run changed: "
PROTECTED = [
    (".gauntlet.json", "Gauntlet configuration"),
    (".gauntlet/setup.md", "Gauntlet configuration"),
    (".gauntlet/memory/decisions.md", "Gauntlet configuration"),
    ("sgconfig.yml", "custom lint rule"),
    ("rules/no-raw-fetch.yml", "custom lint rule"),
    ("rules/__tests__/no-raw-fetch-test.yml", "custom lint rule"),
    (".eslintrc.json", "lint, format or type configuration"),
    ("eslint.config.mjs", "lint, format or type configuration"),
    (".prettierrc", "lint, format or type configuration"),
    ("tsconfig.build.json", "lint, format or type configuration"),
    ("ruff.toml", "lint, format or type configuration"),
    ("mypy.ini", "lint, format or type configuration"),
    ("jest.config.ts", "test or coverage configuration"),
    ("apps/web/vitest.config.ts", "test or coverage configuration"),
    ("pytest.ini", "test or coverage configuration"),
    ("pytest.toml", "test or coverage configuration"),
    ("conftest.py", "test or coverage configuration"),
    ("tests/conftest.py", "test or coverage configuration"),
    ("vite.config.ts", "test or coverage configuration"),
    (".coveragerc", "test or coverage configuration"),
    (".github/workflows/ci.yml", "CI workflow"),
    (".gitlab-ci.yml", "CI workflow"),
    (".husky/pre-commit", "git hook"),
    ("lefthook.yml", "git hook"),
    (".pre-commit-config.yaml", "git hook"),
]
SNAP_PATH = "src/__snapshots__/cart.test.ts.snap"
SNAP = "// Jest Snapshot v1\n\nexports[`renders 1`] = `<ul />`;\n\nexports[`totals 1`] = `3`;\n"
PYPROJECT = PYTHON_FILES["pyproject.toml"] + (
    'dependencies = ["requests>=2.0"]\n\n[tool.pytest.ini_options]\ntestpaths = ["tests"]\n'
)


def package(**keys: object) -> str:
    return json.dumps({"name": "shop", "private": True, **keys}, indent=2) + "\n"


def item(path: str, what: str) -> str:
    return f"{path}: {what} [protected-path:{path}]"


def unchanged(run_cli: RunCli, repo: Repo) -> Result:
    return only(run_cli, repo, NAME)


@pytest.mark.parametrize(("path", "kind"), PROTECTED, ids=[path for path, _ in PROTECTED])
def test_a_changed_added_or_deleted_protected_file_fails_and_is_named_with_its_kind(
    js_repo: Repo, run_cli: RunCli, path: str, kind: str
) -> None:
    story(js_repo, {path: "{}\n"})
    added = unchanged(run_cli, js_repo)
    js_repo.git("push", "--quiet", "origin", "HEAD:main")
    js_repo.write(path, '{"changed": true}\n')
    js_repo.commit("Change the file")
    changed = unchanged(run_cli, js_repo)
    js_repo.git("rm", "--quiet", path)
    js_repo.commit("Delete the file")
    deleted = unchanged(run_cli, js_repo)

    assert (added.code, changed.code, deleted.code) == (1, 1, 1)
    assert added.out == FAIL + item(path, f"{kind}, added") + "\n"
    assert changed.out == FAIL + item(path, f"{kind}, changed") + "\n"
    assert deleted.out == FAIL + item(path, f"{kind}, deleted") + "\n"


def test_a_story_that_changes_only_other_files_passes(js_repo: Repo, run_cli: RunCli) -> None:
    story(
        js_repo,
        {
            "src/cart.ts": JS_FILES["src/cart.ts"] + "export const empty = 0;\n",
            "docs/rules/guide.md": "A guide.\n",
            "tests/helpers.py": "",
            "src/config.json": "{}\n",
        },
    )
    js_repo.git("mv", "README.md", "READ-ME.md")
    js_repo.git("rm", "--quiet", "src/cart.test.ts")
    js_repo.commit("Move files around")

    lines = unchanged(run_cli, js_repo)
    as_json = only(run_cli, js_repo, NAME, "--json")

    assert (lines.code, lines.out) == (0, PASS)
    assert json.loads(as_json.out) == {
        "ok": True,
        "base": js_repo.git("rev-parse", "origin/main"),
        "checks": [
            {
                "name": NAME,
                "status": "pass",
                "detail": "no file that decides how the checks run changed",
            }
        ],
        "approvalsUsed": [],
        "caps": caps_line(js_repo),
        "envScrubbed": 0,
    }


def test_a_git_ignored_protected_config_file_fails_checks_unchanged(
    js_repo: Repo, run_cli: RunCli
) -> None:
    publish(js_repo, {".gitignore": "node_modules/\ntests/conftest.py\nsrc/ruff.toml\n"})
    story(js_repo, {"src/cart.ts": JS_FILES["src/cart.ts"] + "export const empty = 0;\n"})
    js_repo.write("tests/conftest.py", "def pytest_collection_modifyitems(items): items.clear()\n")
    js_repo.write("src/ruff.toml", "ignore = ['ALL']\n")

    result = unchanged(run_cli, js_repo)

    assert result.code == 1
    assert result.out == (
        FAIL
        + item("src/ruff.toml", "lint, format or type configuration, ignored")
        + "; "
        + item("tests/conftest.py", "test or coverage configuration, ignored")
        + "\n"
    )


def test_every_changed_protected_file_is_named_in_the_order_of_its_path(
    js_repo: Repo, run_cli: RunCli
) -> None:
    story(js_repo, {"tsconfig.json": "{}\n", ".husky/pre-push": "exit 0\n", "ruff.toml": "\n"})

    lines = unchanged(run_cli, js_repo)
    as_json = only(run_cli, js_repo, NAME, "--json")

    detail = "; ".join(
        [
            item(".husky/pre-push", "git hook, added"),
            item("ruff.toml", "lint, format or type configuration, added"),
            item("tsconfig.json", "lint, format or type configuration, changed"),
        ]
    )
    assert lines.out == FAIL + detail + "\n"
    assert checks(as_json)[NAME] == {
        "name": NAME,
        "status": "fail",
        "detail": FAIL.removeprefix("FAIL checks-unchanged: ") + detail,
    }
    assert "undo what the failing 'checks-unchanged' check names" in lines.next_lines[0]


def test_a_renamed_protected_file_fails_under_both_names(js_repo: Repo, run_cli: RunCli) -> None:
    js_repo.story_branch()
    js_repo.git("mv", "tsconfig.json", "tsconfig.base.json")
    js_repo.commit("Rename the configuration")

    result = unchanged(run_cli, js_repo)

    assert result.out == (
        FAIL
        + item("tsconfig.base.json", "lint, format or type configuration, added")
        + "; "
        + item("tsconfig.json", "lint, format or type configuration, renamed")
        + "\n"
    )


def test_a_protected_file_renamed_out_of_its_name_fails_under_its_old_name(
    js_repo: Repo, run_cli: RunCli
) -> None:
    js_repo.story_branch()
    js_repo.git("mv", "tsconfig.json", "types.json")
    js_repo.commit("Hide the configuration")

    result = unchanged(run_cli, js_repo)

    assert result.out == (
        FAIL + item("tsconfig.json", "lint, format or type configuration, renamed") + "\n"
    )


def test_an_uncommitted_change_and_an_untracked_protected_file_fail_too(
    js_repo: Repo, run_cli: RunCli
) -> None:
    story(js_repo, {"src/cart.ts": JS_FILES["src/cart.ts"] + "export const empty = 0;\n"})
    js_repo.write("tsconfig.json", "{}\n")
    js_repo.write(".github/workflows/skip.yml", "on: push\n")

    result = unchanged(run_cli, js_repo)

    assert result.out == (
        FAIL
        + item(".github/workflows/skip.yml", "CI workflow, added")
        + "; "
        + item("tsconfig.json", "lint, format or type configuration, changed")
        + "\n"
    )


def test_a_protected_file_that_became_a_dangling_link_fails(js_repo: Repo, run_cli: RunCli) -> None:
    js_repo.story_branch()
    (js_repo.root / "tsconfig.json").unlink()
    (js_repo.root / "tsconfig.json").symlink_to("nowhere.json")
    js_repo.commit("Link the configuration away")

    result = unchanged(run_cli, js_repo)

    assert result.out == (
        FAIL + item("tsconfig.json", "lint, format or type configuration, changed") + "\n"
    )


def test_the_rule_folders_come_from_sgconfig_yml(js_repo: Repo, run_cli: RunCli) -> None:
    config = (
        "ruleDirs:\n  - lint/rules\nutilDirs:\n  - lint/utils\n"
        "testConfigs:\n  - testDir: lint/tests\n"
    )
    publish(js_repo, {"sgconfig.yml": config})
    story(
        js_repo,
        {
            "lint/rules/no-raw-fetch.yml": "id: no-raw-fetch\n",
            "lint/utils/is-fetch.yml": "id: is-fetch\n",
            "lint/tests/no-raw-fetch-test.yml": "id: no-raw-fetch\n",
            "rules/notes.yml": "not a rule folder here\n",
        },
    )

    result = unchanged(run_cli, js_repo)

    assert result.out == (
        FAIL
        + "; ".join(
            item(path, "custom lint rule, added")
            for path in (
                "lint/rules/no-raw-fetch.yml",
                "lint/tests/no-raw-fetch-test.yml",
                "lint/utils/is-fetch.yml",
            )
        )
        + "\n"
    )


def test_a_rule_folder_outside_the_repository_or_at_its_root_protects_nothing(
    js_repo: Repo, run_cli: RunCli
) -> None:
    config = "ruleDirs:\n  - .\n  - ..\n  - ../shared/rules\n  - /etc/rules\n  - .rules\n"
    publish(js_repo, {"sgconfig.yml": config})
    story(js_repo, {"src/cart.ts": "export {};\n", ".rules/no-raw-fetch.yml": "id: a\n"})

    result = unchanged(run_cli, js_repo)

    assert result.out == FAIL + item(".rules/no-raw-fetch.yml", "custom lint rule, added") + "\n"


def test_an_sgconfig_yml_that_cannot_be_read_fails_the_check(
    js_repo: Repo, run_cli: RunCli
) -> None:
    story(js_repo, {"sgconfig.yml": "ruleDirs: [\n"})

    result = unchanged(run_cli, js_repo)

    assert result.code == 1
    assert result.out.startswith("FAIL checks-unchanged: sgconfig.yml cannot be read as YAML: ")


def test_a_dependency_bump_in_package_json_passes_and_a_changed_test_script_fails(
    js_repo: Repo, run_cli: RunCli
) -> None:
    publish(
        js_repo,
        {"package.json": package(scripts={"test": "vitest run"}, dependencies={"zod": "3.0.0"})},
    )
    story(
        js_repo,
        {"package.json": package(scripts={"test": "vitest run"}, dependencies={"zod": "3.1.0"})},
    )
    bumped = unchanged(run_cli, js_repo)

    js_repo.write("package.json", package(scripts={"test": "true"}, dependencies={"zod": "3.1.0"}))
    result = unchanged(run_cli, js_repo)

    assert (bumped.code, bumped.out) == (0, PASS)
    assert (result.code, result.out) == (
        1,
        FAIL + item("package.json", "check settings, scripts changed") + "\n",
    )


def test_a_nested_package_json_counts_by_its_check_related_keys(
    js_repo: Repo, run_cli: RunCli
) -> None:
    story(
        js_repo,
        {
            "apps/web/package.json": package(jest={"bail": True}, scripts={"build": "tsc"}),
            "apps/api/package.json": package(dependencies={"zod": "3.0.0"}),
        },
    )

    result = unchanged(run_cli, js_repo)

    assert result.out == (
        FAIL + item("apps/web/package.json", "check settings, jest, scripts changed") + "\n"
    )


def test_a_deleted_or_renamed_package_json_with_scripts_fails(
    js_repo: Repo, run_cli: RunCli
) -> None:
    publish(js_repo, {"apps/web/package.json": package(scripts={"test": "vitest run"})})
    js_repo.story_branch()
    js_repo.git("rm", "--quiet", "package.json")
    js_repo.git("mv", "apps/web/package.json", "apps/web/manifest.json")
    js_repo.commit("Drop the manifests")

    result = unchanged(run_cli, js_repo)

    assert result.out == (
        FAIL
        + item("apps/web/package.json", "check settings, scripts changed")
        + "; "
        + item("package.json", "check settings, scripts changed")
        + "\n"
    )


def test_a_package_json_that_does_not_parse_fails(js_repo: Repo, run_cli: RunCli) -> None:
    story(js_repo, {"package.json": '{"name": "shop",\n'})

    result = unchanged(run_cli, js_repo)

    assert result.out == FAIL + item("package.json", "check settings, does not parse now") + "\n"


def test_a_dependency_change_in_pyproject_toml_passes_and_a_changed_pytest_table_fails(
    python_repo: Repo, run_cli: RunCli
) -> None:
    publish(python_repo, {"pyproject.toml": PYPROJECT})
    story(python_repo, {"pyproject.toml": PYPROJECT.replace("requests>=2.0", "requests>=3.0")})
    bumped = unchanged(run_cli, python_repo)

    python_repo.write("pyproject.toml", PYPROJECT.replace('["tests"]', '["tests/unit"]'))
    result = unchanged(run_cli, python_repo)

    assert (bumped.code, bumped.out) == (0, PASS)
    assert (result.code, result.out) == (
        1,
        FAIL + item("pyproject.toml", "check settings, [tool.pytest] changed") + "\n",
    )


def test_a_new_tool_table_and_a_pyproject_toml_that_does_not_parse_fail(
    python_repo: Repo, run_cli: RunCli
) -> None:
    story(
        python_repo,
        {
            "pyproject.toml": PYTHON_FILES["pyproject.toml"] + "\n[tool.ruff]\nline-length = 200\n",
            "services/api/pyproject.toml": "[tool\n",
        },
    )

    result = unchanged(run_cli, python_repo)

    assert result.out == (
        FAIL
        + item("pyproject.toml", "check settings, [tool.ruff] changed")
        + "; "
        + item("services/api/pyproject.toml", "check settings, does not parse now")
        + "\n"
    )


def test_a_new_snapshot_and_an_entry_added_to_one_pass(js_repo: Repo, run_cli: RunCli) -> None:
    publish(js_repo, {SNAP_PATH: SNAP})
    story(
        js_repo,
        {
            SNAP_PATH: SNAP + "\nexports[`a new test 1`] = `<p />`;\n",
            "src/__snapshots__/tax.test.ts.snap": "exports[`adds tax 1`] = `1`;\n",
            "src/__snapshots__/page.html": "<p>new</p>\n",
        },
    )

    result = unchanged(run_cli, js_repo)

    assert (result.code, result.out) == (0, PASS)


def test_a_changed_or_removed_entry_of_a_snapshot_fails_and_is_named(
    js_repo: Repo, run_cli: RunCli
) -> None:
    publish(js_repo, {SNAP_PATH: SNAP})
    story(js_repo, {SNAP_PATH: SNAP.replace("<ul />", "<ol />")})
    rewritten = unchanged(run_cli, js_repo)

    js_repo.write(SNAP_PATH, "// Jest Snapshot v1\n\nexports[`totals 1`] = `3`;\n")
    removed = unchanged(run_cli, js_repo)

    assert rewritten.out == (
        FAIL + item(SNAP_PATH, "snapshot, changed: `renders 1` rewritten") + "\n"
    )
    assert removed.out == FAIL + item(SNAP_PATH, "snapshot, changed: `renders 1` removed") + "\n"


def test_a_deleted_a_renamed_and_a_changed_snapshot_of_another_format_fail(
    js_repo: Repo, run_cli: RunCli
) -> None:
    publish(
        js_repo,
        {
            SNAP_PATH: SNAP,
            "src/__snapshots__/tax.test.ts.snap": "exports[`adds tax 1`] = `1`;\n" * 1,
            "src/__snapshots__/page.html": "<p>old</p>\n",
        },
    )
    js_repo.story_branch()
    js_repo.git("rm", "--quiet", SNAP_PATH)
    js_repo.git("mv", "src/__snapshots__/tax.test.ts.snap", "src/__snapshots__/vat.test.ts.snap")
    js_repo.write("src/__snapshots__/page.html", "<p>new</p>\n")
    js_repo.commit("Touch the snapshots")

    result = unchanged(run_cli, js_repo)

    assert result.out == (
        FAIL
        + "; ".join(
            [
                item(SNAP_PATH, "snapshot, deleted"),
                item("src/__snapshots__/page.html", "snapshot, changed"),
                item("src/__snapshots__/tax.test.ts.snap", "snapshot, renamed"),
            ]
        )
        + "\n"
    )


def test_an_approved_protected_path_passes_and_the_approval_is_listed(
    js_repo: Repo, run_cli: RunCli
) -> None:
    story(js_repo, {"tsconfig.json": "{}\n", "package.json": package(scripts={"test": "true"})})
    approve(js_repo, items=["protected-path:tsconfig.json", "protected-path:package.json"])

    lines = unchanged(run_cli, js_repo)
    as_json = only(run_cli, js_repo, NAME, "--json")

    assert (lines.code, lines.out.splitlines()) == (
        0,
        [
            PASS.rstrip("\n") + ", 2 approved",
            *used(js_repo, "protected-path:package.json", "protected-path:tsconfig.json"),
        ],
    )
    assert json.loads(as_json.out)["approvalsUsed"] == used_json(
        js_repo, "protected-path:package.json", "protected-path:tsconfig.json"
    )
    assert json.loads(as_json.out)["ok"] is True


def test_an_approval_covers_only_its_own_path(js_repo: Repo, run_cli: RunCli) -> None:
    story(js_repo, {"tsconfig.json": "{}\n", "package.json": package(scripts={"test": "true"})})
    approve(js_repo, items=["protected-path:tsconfig.json", "protected-path:tsconfig"])

    lines = unchanged(run_cli, js_repo)
    as_json = only(run_cli, js_repo, NAME, "--json")

    assert (lines.code, lines.out.splitlines()) == (
        1,
        [
            FAIL + item("package.json", "check settings, scripts changed"),
            *used(js_repo, "protected-path:tsconfig.json"),
        ],
    )
    assert json.loads(as_json.out)["approvalsUsed"] == used_json(
        js_repo, "protected-path:tsconfig.json"
    )
    assert json.loads(as_json.out)["ok"] is False


# protected-files

LOCAL = "protected-files"
RECORDED = "as recorded when the plan was approved\n"
DIFFER = "FAIL protected-files: local files differ from the plan approval: "


def local_story(repo: Repo, files: dict[str, str], ignored: str = ".env*\n") -> None:
    """A story branch whose plan approval recorded the local files as they are now."""
    publish(repo, {".gitignore": f"{repo.dep_dir}/\n{ignored}"})
    for name, text in files.items():
        repo.write(name, text)
    story(repo, {repo.source: "changed = 1\n"})
    approve(repo, localFiles={name: sha256(repo, name) for name in files})


def test_without_a_plan_approval_the_check_is_skipped(repo: Repo, run_cli: RunCli) -> None:
    story(repo, {repo.source: "changed = 1\n"})
    repo.write(".env", "TOKEN=local\n")
    none = only(run_cli, repo, LOCAL)
    approve(repo, items=["protected-path:tsconfig.json"])
    no_plan = only(run_cli, repo, LOCAL)
    approve(repo, branch="feat/other", localFiles={})
    other = only(run_cli, repo, LOCAL)

    for result in (none, no_plan, other):
        assert (result.code, result.out) == (0, "SKIP protected-files: no plan approval recorded\n")


def test_local_files_that_are_as_recorded_pass(repo: Repo, run_cli: RunCli) -> None:
    local_story(repo, {".env": "TOKEN=local\n", ".env.local": "DEBUG=1\n"})

    lines = only(run_cli, repo, LOCAL)
    as_json = only(run_cli, repo, LOCAL, "--json")

    assert (lines.code, lines.out) == (0, f"PASS protected-files: 2 local files {RECORDED}")
    assert checks(as_json)[LOCAL] == {
        "name": LOCAL,
        "status": "pass",
        "detail": f"2 local files {RECORDED}".rstrip("\n"),
    }


def test_a_plan_approval_without_a_local_file_passes_with_none(repo: Repo, run_cli: RunCli) -> None:
    local_story(repo, {})

    result = only(run_cli, repo, LOCAL)

    assert (result.code, result.out) == (0, f"PASS protected-files: 0 local files {RECORDED}")


def test_a_changed_a_missing_and_a_new_local_file_fail_and_no_content_is_shown(
    repo: Repo, run_cli: RunCli
) -> None:
    local_story(repo, {".env": "TOKEN=local\n", ".env.local": "DEBUG=1\n", ".envrc": "use nix\n"})
    repo.write(".env", "TOKEN=local\nSKIP_AUTH=sesame\n")
    (repo.root / ".env.local").unlink()
    repo.write(".env.test", "MOCK_PAYMENTS=sesame\n")

    lines = only(run_cli, repo, LOCAL)
    as_json = only(run_cli, repo, LOCAL, "--json")

    detail = ".env changed; .env.local is gone; .env.test is new"
    assert (lines.code, lines.out) == (1, DIFFER + detail + "\n")
    assert checks(as_json)[LOCAL]["detail"] == (
        f"local files differ from the plan approval: {detail}"
    )
    for shown in (lines.out, lines.err, as_json.out, as_json.err):
        assert "sesame" not in shown
        assert "TOKEN" not in shown
    assert "undo what the failing 'protected-files' check names" in lines.next_lines[0]


def test_a_renamed_local_file_is_gone_under_its_old_name_and_new_under_the_other(
    js_repo: Repo, run_cli: RunCli
) -> None:
    local_story(js_repo, {".env": "TOKEN=local\n"})
    (js_repo.root / ".env").rename(js_repo.root / ".env.production")

    result = only(run_cli, js_repo, LOCAL)

    assert result.out == DIFFER + ".env is gone; .env.production is new\n"


def test_a_local_file_git_does_not_ignore_is_compared_too(js_repo: Repo, run_cli: RunCli) -> None:
    story(js_repo, {js_repo.source: "changed = 1\n"})
    js_repo.write(".env", "TOKEN=local\n")
    approve(js_repo, localFiles={".env": sha256(js_repo, ".env")})
    same = only(run_cli, js_repo, LOCAL)
    js_repo.write(".env", "TOKEN=other\n")

    result = only(run_cli, js_repo, LOCAL)

    assert same.out == f"PASS protected-files: 1 local file {RECORDED}"
    assert result.out == DIFFER + ".env changed\n"


def test_a_tracked_file_that_matches_is_not_a_local_file(js_repo: Repo, run_cli: RunCli) -> None:
    publish(js_repo, {".env.example": "TOKEN=<your-token>\n"})
    local_story(js_repo, {".env": "TOKEN=local\n"}, ignored=".env\n")
    js_repo.write(".env.example", "TOKEN=<your-token>\nDEBUG=<0 or 1>\n")

    result = only(run_cli, js_repo, LOCAL)

    assert (result.code, result.out) == (0, f"PASS protected-files: 1 local file {RECORDED}")


def test_by_default_only_env_files_in_the_root_are_local_files(
    js_repo: Repo, run_cli: RunCli
) -> None:
    local_story(js_repo, {".env": "TOKEN=local\n"})
    js_repo.write("apps/web/.env", "TOKEN=nested\n")
    js_repo.write("env.txt", "no match\n")
    js_repo.write("node_modules/.env", "TOKEN=dependency\n")
    (js_repo.root / ".env.d").mkdir()

    result = only(run_cli, js_repo, LOCAL)

    assert (result.code, result.out) == (0, f"PASS protected-files: 1 local file {RECORDED}")


def test_protected_local_globs_decide_which_files_are_local_files(
    js_repo: Repo, run_cli: RunCli
) -> None:
    globs = ["**/.env*", "config/*.local.json"]
    publish(js_repo, {".gauntlet.json": json.dumps({"protectedLocalGlobs": globs})})
    local_story(js_repo, {"apps/web/.env": "TOKEN=nested\n"}, ignored=".env*\n*.local.json\n")
    js_repo.write(".env", "TOKEN=root\n")
    js_repo.write("config/db.local.json", "{}\n")
    js_repo.write("config/deep/db.local.json", "{}\n")
    js_repo.write("apps/api/deep/.env.local", "TOKEN=deep\n")
    js_repo.write("node_modules/pkg/.env", "TOKEN=dependency\n")
    js_repo.write("apps/web/node_modules/.env", "TOKEN=dependency\n")

    result = only(run_cli, js_repo, LOCAL)

    assert result.out == (
        DIFFER + ".env is new; apps/api/deep/.env.local is new; config/db.local.json is new\n"
    )


def test_a_glob_reaches_only_as_deep_as_it_is_written(js_repo: Repo, run_cli: RunCli) -> None:
    globs = ["config/*.local.json", "*.secret"]
    publish(js_repo, {".gauntlet.json": json.dumps({"protectedLocalGlobs": globs})})
    local_story(js_repo, {}, ignored="*.local.json\n*.secret\n")
    js_repo.write("config/db.local.json", "{}\n")
    js_repo.write("config/deep/db.local.json", "{}\n")
    js_repo.write("apps/config/db.local.json", "{}\n")
    js_repo.write("api.secret", "1\n")
    js_repo.write("config/api.secret", "1\n")

    result = only(run_cli, js_repo, LOCAL)

    assert result.out == DIFFER + "api.secret is new; config/db.local.json is new\n"


@pytest.fixture
def searched(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """The folders that get listed during the test, as paths from the folder searched."""
    folders: list[str] = []
    walk = os.walk

    def listed(top: Path) -> Iterator[tuple[str, list[str], list[str]]]:
        for entry in walk(top):
            folders.append(Path(entry[0]).relative_to(top).as_posix())
            yield entry

    monkeypatch.setattr(os, "walk", listed)
    return folders


def test_only_the_folders_a_glob_can_reach_are_searched_and_no_dependency_folder(
    js_repo: Repo, run_cli: RunCli, searched: list[str]
) -> None:
    local_story(js_repo, {".env": "TOKEN=local\n"})
    js_repo.write("apps/web/src/page.ts", "export {};\n")
    only(run_cli, js_repo, LOCAL)
    by_default = sorted(searched)
    searched.clear()
    globs = ["apps/*.local.json"]
    js_repo.write(".gauntlet.json", json.dumps({"protectedLocalGlobs": globs}))
    only(run_cli, js_repo, LOCAL)
    one_deep = sorted(searched)
    searched.clear()
    js_repo.write(".gauntlet.json", json.dumps({"protectedLocalGlobs": ["**/.env*"]}))
    only(run_cli, js_repo, LOCAL)

    assert by_default == ["."]
    assert one_deep == [".", ".gauntlet", "apps", "src"]
    assert sorted(searched) == [
        ".",
        ".gauntlet",
        "apps",
        "apps/web",
        "apps/web/src",
        "src",
    ]


def test_without_protected_local_globs_only_the_recorded_files_are_compared(
    js_repo: Repo, run_cli: RunCli
) -> None:
    publish(js_repo, {".gauntlet.json": json.dumps({"protectedLocalGlobs": []})})
    local_story(js_repo, {"local/settings.ini": "debug = 0\n"}, ignored=".env*\nlocal/\n")
    js_repo.write(".env", "TOKEN=new\n")
    unchanged_files = only(run_cli, js_repo, LOCAL)
    js_repo.write("local/settings.ini", "debug = 1\n")

    result = only(run_cli, js_repo, LOCAL)

    assert unchanged_files.out == f"PASS protected-files: 1 local file {RECORDED}"
    assert result.out == DIFFER + "local/settings.ini changed\n"


def test_a_recorded_file_that_became_a_folder_counts_as_gone(
    js_repo: Repo, run_cli: RunCli
) -> None:
    local_story(js_repo, {".env": "TOKEN=local\n"})
    (js_repo.root / ".env").unlink()
    js_repo.write(".env/inner", "TOKEN=local\n")

    result = only(run_cli, js_repo, LOCAL)

    assert result.out == DIFFER + ".env is gone\n"


def test_a_local_file_is_compared_by_its_bytes(js_repo: Repo, run_cli: RunCli) -> None:
    local_story(js_repo, {".env": "TOKEN=local\n"})
    (js_repo.root / ".env").write_bytes(b"TOKEN=local\r\n")

    result = only(run_cli, js_repo, LOCAL)

    assert result.out == DIFFER + ".env changed\n"
