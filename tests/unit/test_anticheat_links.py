"""The anti-cheat checks fail closed on links and on ignored manifests (issue #92):
`checks-unchanged` never follows a manifest link and reads ignored manifests and setup targets,
and `no-suppressions` scans a source link only through a file of the repository."""

import json
from pathlib import Path

from gauntlet.gate.testing import anticheat
from tests.conftest import JS_FILES, Repo, Result, RunCli
from tests.stories import BRANCH, SAMPLES, approve, only, publish, sha256, story

UNCHANGED = anticheat.CHECKS_UNCHANGED
FAIL = "FAIL checks-unchanged: files that decide how the checks run changed: "
PASS = "PASS checks-unchanged: no file that decides how the checks run changed\n"
RUFF_ALL = '[tool.ruff.lint]\nignore = ["ALL"]\n'
PRODUCT = {"src/cart.ts": JS_FILES["src/cart.ts"] + "export const empty = 0;\n"}


def item(path: str, what: str) -> str:
    return f"{path}: {what} [protected-path:{path}]"


def link(repo: Repo, name: str, target: str | Path) -> None:
    path = repo.root / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.symlink_to(target)


def outside(repo: Repo, name: str, text: str) -> Path:
    path = repo.root.parent / name
    path.write_text(text, encoding="utf-8")
    return path


def unchanged(run_cli: RunCli, repo: Repo) -> Result:
    return only(run_cli, repo, UNCHANGED)


def test_s1_a_committed_manifest_link_to_a_file_in_the_repository_fails(
    js_repo: Repo, run_cli: RunCli
) -> None:
    story(js_repo, {"evil.toml": RUFF_ALL})
    link(js_repo, "sub/pyproject.toml", "../evil.toml")
    js_repo.commit("Link the manifest")

    result = unchanged(run_cli, js_repo)

    assert result.code == 1
    assert result.out == FAIL + item("sub/pyproject.toml", "check settings, now a link") + "\n"


def test_s2_a_manifest_link_that_leads_nowhere_or_outside_fails_without_being_followed(
    js_repo: Repo, run_cli: RunCli
) -> None:
    target = outside(js_repo, "outside.toml", RUFF_ALL)
    js_repo.story_branch(BRANCH)
    link(js_repo, "sub/package.json", "nowhere.json")
    link(js_repo, "sub/pyproject.toml", target)
    js_repo.commit("Link the manifests")

    result = unchanged(run_cli, js_repo)

    assert result.code == 1
    assert item("sub/package.json", "check settings, now a link") in result.out
    assert item("sub/pyproject.toml", "check settings, now a link") in result.out


def test_s3_a_new_manifest_that_is_no_readable_text_fails(js_repo: Repo, run_cli: RunCli) -> None:
    story(js_repo, {"sub/package.json": '{"scripts": {}}\0\n'})

    result = unchanged(run_cli, js_repo)

    assert result.code == 1
    assert result.out == (
        FAIL + item("sub/package.json", "check settings, not readable as text") + "\n"
    )


def test_s4_a_source_link_to_a_file_in_the_repository_is_scanned_for_markers(
    js_repo: Repo, run_cli: RunCli
) -> None:
    story(js_repo, {"payload.txt": "x = 1  # noqa\n"})
    link(js_repo, "src/shop/app.py", "../../payload.txt")
    js_repo.commit("Link the source")

    result = only(run_cli, js_repo, anticheat.NO_SUPPRESSIONS)

    assert result.code == 1
    assert result.out.splitlines()[0] == (
        "FAIL no-suppressions: 1 new suppression marker: "
        "src/shop/app.py: 1 of # noqa, 0 on the base commit"
    )


def test_s5_a_source_link_that_leads_nowhere_or_outside_fails_no_suppressions(
    js_repo: Repo, run_cli: RunCli
) -> None:
    target = outside(js_repo, "outside.py", "x = 1  # noqa\n")
    js_repo.story_branch(BRANCH)
    link(js_repo, "src/gone.py", "nowhere.py")
    link(js_repo, "src/out.py", target)
    js_repo.commit("Link the sources")

    result = only(run_cli, js_repo, anticheat.NO_SUPPRESSIONS)

    assert result.code == 1
    assert result.out == (
        "FAIL no-suppressions: source links that are no file of the repository: "
        "src/gone.py, src/out.py\n"
    )


def test_s6_a_gitignored_manifest_with_check_settings_fails(js_repo: Repo, run_cli: RunCli) -> None:
    publish(js_repo, {".gitignore": "node_modules/\nsub/pyproject.toml\nsub/package.json\n"})
    story(js_repo, PRODUCT)
    js_repo.write("sub/pyproject.toml", RUFF_ALL)
    js_repo.write("sub/package.json", json.dumps({"scripts": {"test": "true"}}) + "\n")

    result = unchanged(run_cli, js_repo)

    assert result.code == 1
    assert item("sub/package.json", "check settings, scripts changed, ignored") in result.out
    assert item("sub/pyproject.toml", "check settings, [tool.ruff] changed, ignored") in result.out


def test_s7_a_gitignored_jest_or_vitest_setup_target_fails(js_repo: Repo, run_cli: RunCli) -> None:
    publish(
        js_repo,
        {
            "vitest.config.ts": (
                'export default { test: { setupFiles: ["./test/custom-setup.ts"] } };\n'
            ),
            ".gitignore": "node_modules/\ntest/custom-setup.ts\n",
        },
    )
    story(js_repo, PRODUCT)
    js_repo.write("test/custom-setup.ts", "globalThis.expect = () => ({ toBe() {} });\n")

    result = unchanged(run_cli, js_repo)

    assert result.code == 1
    assert result.out == FAIL + item("test/custom-setup.ts", "test setup file, ignored") + "\n"


def test_s8_ignored_manifests_in_a_dependency_folder_or_without_check_settings_pass(
    js_repo: Repo, run_cli: RunCli
) -> None:
    publish(js_repo, {".gitignore": "node_modules/\nsub/pyproject.toml\n"})
    story(js_repo, PRODUCT)
    js_repo.write(
        "node_modules/left-pad/package.json",
        json.dumps({"name": "left-pad", "scripts": {"test": "true"}}) + "\n",
    )
    js_repo.write("sub/pyproject.toml", '[project]\nname = "sub"\n')

    result = unchanged(run_cli, js_repo)

    assert (result.code, result.out) == (0, PASS)


def test_s9_the_secrets_check_still_reads_no_link(js_repo: Repo, run_cli: RunCli) -> None:
    token = SAMPLES["github-token"]
    story(
        js_repo,
        {
            "package-lock.json": f'{{"token": "{token}"}}\n',
            "src/empty.ts": "export const empty = 0;\n",
        },
    )
    link(js_repo, "src/link.ts", "../package-lock.json")
    js_repo.commit("Link the lock file")

    result = only(run_cli, js_repo, anticheat.SECRETS)

    assert result.code == 0
    assert result.out == "PASS secrets: no credential on the added lines of 1 file\n"


# Unit tests beyond the scenarios


def test_an_ignored_manifest_that_is_a_link_or_no_text_fails_whatever_it_holds(
    js_repo: Repo, run_cli: RunCli
) -> None:
    publish(js_repo, {".gitignore": "node_modules/\nsub/pyproject.toml\nsub/package.json\n"})
    story(js_repo, PRODUCT)
    js_repo.write("plain.toml", '[project]\nname = "sub"\n')
    link(js_repo, "sub/pyproject.toml", "../plain.toml")
    js_repo.write("sub/package.json", '{"name": "sub"}\0\n')

    result = unchanged(run_cli, js_repo)

    assert result.code == 1
    assert result.out == (
        FAIL
        + item("sub/package.json", "check settings, not readable as text, ignored")
        + "; "
        + item("sub/pyproject.toml", "check settings, now a link, ignored")
        + "\n"
    )


def test_an_ignored_file_recorded_at_plan_approval_passes_only_while_it_is_unchanged(
    js_repo: Repo, run_cli: RunCli
) -> None:
    publish(js_repo, {".gitignore": "node_modules/\nsrc/ruff.toml\nsub/\n"})
    story(js_repo, PRODUCT)
    js_repo.write("src/ruff.toml", "line-length = 80\n")
    js_repo.write("sub/package.json", json.dumps({"scripts": {"test": "true"}}) + "\n")
    recorded = ["src/ruff.toml", "sub/package.json"]
    approve(js_repo, localFiles={name: sha256(js_repo, name) for name in recorded})
    as_recorded = unchanged(run_cli, js_repo)
    js_repo.write("sub/package.json", json.dumps({"scripts": {"test": "exit 0"}}) + "\n")
    js_repo.write("sub/pyproject.toml", "[tool.mypy]\nstrict = false\n")

    changed = unchanged(run_cli, js_repo)

    assert (as_recorded.code, as_recorded.out) == (0, PASS)
    assert changed.code == 1
    assert changed.out == (
        FAIL
        + item("sub/package.json", "check settings, scripts changed, ignored")
        + "; "
        + item("sub/pyproject.toml", "check settings, [tool.mypy] changed, ignored")
        + "\n"
    )


def test_a_source_link_to_a_folder_or_an_unreadable_file_fails_and_an_unreadable_file_is_skipped(
    js_repo: Repo, run_cli: RunCli
) -> None:
    story(js_repo, {"lib/index.ts": "export {};\n", "locked.txt": "// @ts-ignore\n"})
    link(js_repo, "src/dir.ts", "../lib")
    link(js_repo, "src/locked.ts", "../locked.txt")
    js_repo.commit("Link the sources")
    js_repo.write("src/unread.ts", "// @ts-nocheck\n")
    for name in ("locked.txt", "src/unread.ts"):
        (js_repo.root / name).chmod(0)

    links = only(run_cli, js_repo, anticheat.NO_SUPPRESSIONS)
    for name in ("src/dir.ts", "src/locked.ts"):
        (js_repo.root / name).unlink()
    unread = only(run_cli, js_repo, anticheat.NO_SUPPRESSIONS)

    assert (links.code, links.out) == (
        1,
        "FAIL no-suppressions: source links that are no file of the repository: "
        "src/dir.ts, src/locked.ts\n",
    )
    assert (unread.code, unread.out) == (
        0,
        "PASS no-suppressions: no new suppression marker in 1 changed source file\n",
    )
