import json
import shlex
from pathlib import Path

import pytest

from tests.conftest import Repo, RunCli
from tests.stories import approve, checks, only, publish, story, used, used_json
from tests.tools import SAMPLES, lines, settings

NOT_CHECKED = "advisories not checked, no commands.audit configured"
NOTHING_NEW = f"PASS deps-audit: no new dependency, {NOT_CHECKED}\n"


def package(**tables: object) -> str:
    return json.dumps({"name": "shop", "private": True, **tables}) + "\n"


def audit_with(name: str, then: str = "exit 1") -> dict[str, str]:
    """The settings whose audit command prints the sample report `name`."""
    sample = shlex.quote(str(SAMPLES / "audit" / f"{name}.json"))
    return settings(commands={"audit": f"cat {sample}; {then}"})


def audit(run_cli: RunCli, repo: Repo) -> str:
    """What the deps-audit check prints."""
    return only(run_cli, repo, "deps-audit").out


def test_a_story_that_changes_no_dependency_file_passes_without_running_the_audit(
    js_repo: Repo, run_cli: RunCli, tmp_path_factory: pytest.TempPathFactory
) -> None:
    ran = tmp_path_factory.mktemp("ran") / "audit"
    publish(js_repo, settings(commands={"audit": f"touch {shlex.quote(str(ran))}"}))
    story(js_repo, {"src/cart.ts": "export const total = 0;\n"})

    result = only(run_cli, js_repo, "deps-audit")

    assert result.code == 0
    assert result.out == "PASS deps-audit: no dependency changed\n"
    assert not ran.exists()


def test_a_new_dependency_fails_until_the_user_approves_it(js_repo: Repo, run_cli: RunCli) -> None:
    publish(js_repo, {"package.json": package(dependencies={"react": "^18.0.0"})})
    story(
        js_repo,
        {
            "package.json": package(
                dependencies={"react": "^18.0.0", "left-pad": "^1.3.0"},
                devDependencies={"@types/left-pad": "^1.2.0"},
            )
        },
    )

    refused = only(run_cli, js_repo, "deps-audit")
    approve(js_repo, items=["new-dep:left-pad"])
    half = only(run_cli, js_repo, "deps-audit")
    approve(js_repo, items=["new-dep:left-pad", "new-dep:@types/left-pad", "new-dep:react"])
    passed = only(run_cli, js_repo, "deps-audit")

    types = "@types/left-pad is a new dependency in package.json [new-dep:@types/left-pad]"
    assert refused.code == 1
    assert refused.out == (
        f"FAIL deps-audit: {types}; "
        "left-pad is a new dependency in package.json [new-dep:left-pad]\n"
    )
    assert refused.next_lines == [
        "next: undo what the failing 'deps-audit' check names, or stop and ask the user to "
        "approve it, then run gauntlet-next gate again"
    ]
    assert half.code == 1
    assert half.out.splitlines() == [
        f"FAIL deps-audit: {types}",
        *used(js_repo, "new-dep:left-pad"),
    ]
    assert passed.code == 0
    assert passed.out.splitlines() == [
        f"PASS deps-audit: no unapproved new dependency, 2 approved, {NOT_CHECKED}",
        *used(js_repo, "new-dep:@types/left-pad", "new-dep:left-pad"),
    ]


def test_json_lists_the_approvals_that_were_used(js_repo: Repo, run_cli: RunCli) -> None:
    story(js_repo, {"package.json": package(dependencies={"left-pad": "^1.3.0"})})
    approve(js_repo, items=["new-dep:left-pad", "new-dep:other"])

    result = only(run_cli, js_repo, "deps-audit", "--json")

    assert json.loads(result.out)["approvalsUsed"] == used_json(js_repo, "new-dep:left-pad")
    assert checks(result)["deps-audit"] == {
        "name": "deps-audit",
        "status": "pass",
        "detail": f"no unapproved new dependency, 1 approved, {NOT_CHECKED}",
    }


def test_another_version_or_table_of_a_dependency_and_a_removed_one_pass(
    js_repo: Repo, run_cli: RunCli
) -> None:
    before = package(dependencies={"react": "^18.0.0", "left-pad": "^1.3.0", "old": "1.0.0"})
    publish(js_repo, {"package.json": before})
    after = package(dependencies={"react": "^19.0.0"}, devDependencies={"left-pad": "^1.3.0"})
    story(js_repo, {"package.json": after})

    result = only(run_cli, js_repo, "deps-audit")

    assert (result.code, result.out) == (0, NOTHING_NEW)


def test_the_package_json_of_every_workspace_package_counts(js_repo: Repo, run_cli: RunCli) -> None:
    publish(
        js_repo,
        {
            "package.json": package(workspaces=["packages/*"], dependencies={"react": "^18"}),
            "packages/ui/package.json": package(dependencies={"clsx": "^2.0.0"}),
        },
    )
    story(
        js_repo,
        {
            "packages/ui/package.json": package(
                dependencies={"clsx": "^2.0.0", "react": "^18", "zod": "^3"}
            ),
            "packages/api/package.json": package(dependencies={"clsx": "^2.0.0", "zod": "^3"}),
        },
    )

    assert audit(run_cli, js_repo) == (
        "FAIL deps-audit: zod is a new dependency in packages/api/package.json [new-dep:zod]\n"
    )


def test_a_package_json_inside_a_dependency_folder_does_not_count(
    js_repo: Repo, run_cli: RunCli
) -> None:
    publish(js_repo, settings(depDirs=["node_modules", "vendor"]))
    story(
        js_repo,
        {
            "vendor/tool/package.json": package(dependencies={"left-pad": "^1.3.0"}),
            "src/cart.ts": "export const total = 0;\n",
        },
    )

    assert audit(run_cli, js_repo) == "PASS deps-audit: no dependency changed\n"


def test_a_new_dependency_of_a_pyproject_fails_under_its_normal_name(
    python_repo: Repo, run_cli: RunCli
) -> None:
    project = '[project]\nname = "shop"\nversion = "0.1.0"\n'
    publish(python_repo, {"pyproject.toml": project + 'dependencies = ["requests>=2"]\n'})
    grown = project + 'dependencies = ["requests>=2.31", "Flask_Login"]\n'
    story(python_repo, {"pyproject.toml": grown + '\n[dependency-groups]\ndev = ["pytest"]\n'})

    refused = only(run_cli, python_repo, "deps-audit")
    approve(python_repo, items=["new-dep:flask-login", "new-dep:pytest"])
    passed = only(run_cli, python_repo, "deps-audit")

    assert refused.out == (
        "FAIL deps-audit: "
        "flask-login is a new dependency in pyproject.toml [new-dep:flask-login]; "
        "pytest is a new dependency in pyproject.toml [new-dep:pytest]\n"
    )
    assert passed.code == 0


def test_a_new_line_of_a_requirements_file_fails(python_repo: Repo, run_cli: RunCli) -> None:
    publish(python_repo, {"requirements.txt": "requests==2.31.0\n"})
    story(
        python_repo,
        {
            "requirements.txt": "requests==2.32.0\n",
            "requirements-dev.txt": "-r requirements.txt\nrequests==2.32.0\npytest==8.0.0\n",
        },
    )

    assert audit(run_cli, python_repo) == (
        "FAIL deps-audit: pytest is a new dependency in requirements-dev.txt [new-dep:pytest]\n"
    )


def test_a_dependency_another_manifest_declared_already_is_not_new(
    python_repo: Repo, run_cli: RunCli
) -> None:
    publish(python_repo, {"requirements.txt": "requests==2.31.0\n"})
    project = '[project]\nname = "shop"\nversion = "0.1.0"\ndependencies = ["Requests"]\n'
    story(python_repo, {"pyproject.toml": project})
    python_repo.git("rm", "--quiet", "requirements.txt")

    assert audit(run_cli, python_repo) == NOTHING_NEW


def test_a_deleted_manifest_passes(js_repo: Repo, run_cli: RunCli) -> None:
    publish(js_repo, {"tools/package.json": package(dependencies={"left-pad": "^1.3.0"})})
    js_repo.story_branch()
    js_repo.git("rm", "--quiet", "tools/package.json")
    js_repo.commit("Drop the tools")

    assert audit(run_cli, js_repo) == NOTHING_NEW


def test_a_manifest_that_does_not_parse_now_fails(js_repo: Repo, run_cli: RunCli) -> None:
    story(js_repo, {"package.json": "{not json\n"})

    result = only(run_cli, js_repo, "deps-audit")

    assert result.code == 1
    assert result.out.startswith(
        "FAIL deps-audit: package.json cannot be read: Expecting property name"
    )


def test_a_manifest_that_did_not_parse_on_the_base_commit_declared_nothing(
    js_repo: Repo, run_cli: RunCli
) -> None:
    publish(js_repo, {"package.json": "{not json\n"})
    story(js_repo, {"package.json": package(dependencies={"react": "^18.0.0"})})

    assert audit(run_cli, js_repo) == (
        "FAIL deps-audit: react is a new dependency in package.json [new-dep:react]\n"
    )


def test_a_high_advisory_on_an_added_package_fails_whatever_the_exit_code(
    js_repo: Repo, run_cli: RunCli
) -> None:
    publish(js_repo, {**audit_with("npm", "exit 0"), "package.json": package()})
    story(js_repo, {"package.json": package(dependencies={"lodash": "4.17.15"})})
    approve(js_repo, items=["new-dep:lodash"])

    result = only(run_cli, js_repo, "deps-audit")

    assert result.code == 1
    assert result.out.splitlines() == [
        "FAIL deps-audit: advisory on lodash: high: Prototype Pollution in lodash "
        "[advisory:GHSA-p6mc-m468-83gw]",
        *used(js_repo, "new-dep:lodash"),
    ]


def test_an_advisory_is_named_beside_an_unapproved_new_dependency(
    js_repo: Repo, run_cli: RunCli
) -> None:
    publish(js_repo, {**audit_with("npm"), "package.json": package()})
    story(js_repo, {"package.json": package(dependencies={"shop-forms": "1.0.0"})})

    assert audit(run_cli, js_repo) == (
        "FAIL deps-audit: shop-forms is a new dependency in package.json [new-dep:shop-forms]; "
        "advisory on shop-forms: critical: through lodash [advisory:shop-forms]\n"
    )


def test_an_advisory_on_a_package_whose_version_the_branch_changed_fails(
    js_repo: Repo, run_cli: RunCli
) -> None:
    publish(
        js_repo,
        {**audit_with("pnpm"), "package.json": package(dependencies={"node-fetch": "^2.5.0"})},
    )
    story(js_repo, {"package.json": package(dependencies={"node-fetch": "^2.6.0"})})

    assert audit(run_cli, js_repo) == (
        "FAIL deps-audit: advisory on node-fetch: critical: "
        "https://github.com/advisories/GHSA-r683-j2x4-v87g [advisory:1097682]\n"
    )


def test_advisories_on_other_packages_and_below_high_pass(js_repo: Repo, run_cli: RunCli) -> None:
    before = package(dependencies={"lodash": "4.17.15", "minimist": "0.0.8", "react": "^18"})
    publish(js_repo, {**audit_with("npm"), "package.json": before})
    after = package(dependencies={"lodash": "4.17.15", "minimist": "0.0.10", "react": "^19"})
    story(js_repo, {"package.json": after})

    result = only(run_cli, js_repo, "deps-audit")

    assert result.code == 0
    assert result.out == (
        "PASS deps-audit: no new dependency, no high or critical advisory on 2 added or changed "
        "packages\n"
    )


def test_a_package_whose_version_only_the_lock_file_changes_is_audited(
    js_repo: Repo, run_cli: RunCli
) -> None:
    def lock(version: str) -> str:
        packages = {"": {"name": "shop"}, "node_modules/lodash": {"version": version}}
        return json.dumps({"lockfileVersion": 3, "packages": packages})

    publish(js_repo, {**audit_with("npm"), "package-lock.json": lock("4.17.21")})
    story(js_repo, {"package-lock.json": lock("4.17.15")})

    assert audit(run_cli, js_repo) == (
        "FAIL deps-audit: advisory on lodash: high: Prototype Pollution in lodash "
        "[advisory:GHSA-p6mc-m468-83gw]\n"
    )


def test_pip_audit_findings_fail_on_changed_packages_without_a_grade(
    python_repo: Repo, run_cli: RunCli
) -> None:
    project = '[project]\nname = "shop"\nversion = "0.1.0"\n'
    before = project + 'dependencies = ["flask==0.4", "typing_extensions==3.7.4"]\n'
    publish(python_repo, {**audit_with("pip-audit"), "pyproject.toml": before})
    after = project + 'dependencies = ["Flask==0.5", "typing_extensions==3.7.4"]\n'
    story(python_repo, {"pyproject.toml": after})

    assert audit(run_cli, python_repo) == (
        "FAIL deps-audit: advisory on flask: PYSEC-2019-179, fixed in 1.0 "
        "[advisory:PYSEC-2019-179]; "
        "advisory on flask: PYSEC-2018-66, fixed in 0.12.3 [advisory:PYSEC-2018-66]\n"
    )


def test_a_python_lock_file_names_the_changed_packages_too(
    python_repo: Repo, run_cli: RunCli
) -> None:
    def lock(version: str) -> str:
        return f'version = 1\n\n[[package]]\nname = "typing_extensions"\nversion = "{version}"\n'

    publish(python_repo, {**audit_with("pip-audit"), "uv.lock": lock("3.7.3")})
    story(python_repo, {"uv.lock": lock("3.7.4")})

    assert audit(run_cli, python_repo) == (
        "FAIL deps-audit: advisory on typing-extensions: GHSA-0000-example "
        "[advisory:GHSA-0000-example]\n"
    )


def test_an_npm_advisory_does_not_fail_a_python_package_of_the_same_name(
    js_repo: Repo, run_cli: RunCli
) -> None:
    publish(js_repo, {**audit_with("npm"), "requirements.txt": "lodash==1.0\n"})
    story(js_repo, {"requirements.txt": "lodash==2.0\n"})

    assert audit(run_cli, js_repo) == (
        "PASS deps-audit: no new dependency, no high or critical advisory on 1 added or changed "
        "package\n"
    )


def test_the_audit_does_not_run_when_the_branch_only_removes_dependencies(
    js_repo: Repo, run_cli: RunCli, tmp_path_factory: pytest.TempPathFactory
) -> None:
    ran = tmp_path_factory.mktemp("ran") / "audit"
    before = package(dependencies={"lodash": "4.17.15", "react": "^18"})
    publish(
        js_repo,
        {**settings(commands={"audit": f"touch {shlex.quote(str(ran))}"}), "package.json": before},
    )
    story(js_repo, {"package.json": package(dependencies={"react": "^18"})})

    assert audit(run_cli, js_repo) == (
        "PASS deps-audit: no new dependency, no dependency added or moved to another version\n"
    )
    assert not ran.exists()


def test_output_that_is_no_audit_report_fails_and_shows_its_last_40_lines(
    js_repo: Repo, run_cli: RunCli
) -> None:
    line = "seq 1 45; echo 'npm error code ENOLOCK' >&2; exit 1"
    publish(js_repo, {**settings(commands={"audit": line}), "package.json": package()})
    story(js_repo, {"package.json": package(dependencies={"react": "^18"})})
    approve(js_repo, items=["new-dep:react"])

    result = only(run_cli, js_repo, "deps-audit")

    assert result.code == 1
    assert result.out.splitlines() == [
        "FAIL deps-audit: commands.audit printed nothing the gate reads as the JSON of npm "
        f"audit, pnpm audit or pip-audit (exit code 1): {line}",
        *[str(number) for number in range(7, 46)],
        "npm error code ENOLOCK",
        *used(js_repo, "new-dep:react"),
    ]


def test_the_audit_command_runs_in_the_root_with_its_placeholders_filled(
    js_repo: Repo, run_cli: RunCli, tmp_path_factory: pytest.TempPathFactory
) -> None:
    seen = tmp_path_factory.mktemp("seen") / "audit"
    line = f"pwd > {shlex.quote(str(seen))}; echo {{out}} >> {shlex.quote(str(seen))}; echo '[]'"
    publish(js_repo, {**settings(commands={"audit": line}), "package.json": package()})
    story(js_repo, {"package.json": package(dependencies={"react": "^18"})})

    only(run_cli, js_repo, "deps-audit")

    where, out = lines(seen)
    assert where == str(js_repo.root)
    assert Path(out).name == "deps-audit.json"


def test_z4_preexisting_advisory_on_untouched_version_passes_and_advisory_id_is_approvable(
    js_repo: Repo, run_cli: RunCli
) -> None:
    # Pre-existing npm advisory on node_modules/lodash; branch adds a safe second copy under
    # node_modules/other/node_modules/lodash.
    base_lock = json.dumps(
        {
            "lockfileVersion": 3,
            "packages": {
                "": {"name": "shop"},
                "node_modules/lodash": {"version": "4.17.15"},
            },
        }
    )
    head_lock = json.dumps(
        {
            "lockfileVersion": 3,
            "packages": {
                "": {"name": "shop"},
                "node_modules/lodash": {"version": "4.17.15"},
                "node_modules/other/node_modules/lodash": {"version": "4.17.21"},
            },
        }
    )
    publish(js_repo, {**audit_with("npm"), "package-lock.json": base_lock})
    story(js_repo, {"package-lock.json": head_lock})

    assert only(run_cli, js_repo, "deps-audit").code == 0

    # When an advisory DOES hit a changed package, advisory:<id> approves it.
    js_repo.write("package.json", package(dependencies={"lodash": "4.17.15"}))
    js_repo.write("package-lock.json", base_lock.replace("4.17.15", "4.17.14"))
    js_repo.commit("Change lodash version")
    approve(js_repo, items=["new-dep:lodash", "advisory:GHSA-p6mc-m468-83gw"])
    approved = only(run_cli, js_repo, "deps-audit")
    assert approved.code == 0
    assert "advisory:GHSA-p6mc-m468-83gw" in approved.out


def test_z9_workspace_internal_dependencies_need_no_new_dep_approval(
    js_repo: Repo, run_cli: RunCli
) -> None:
    publish(
        js_repo,
        {
            "package.json": json.dumps({"name": "root", "workspaces": ["packages/*"]}),
            "packages/ui/package.json": json.dumps({"name": "@acme/ui", "version": "0.1.0"}),
            "packages/local/package.json": json.dumps({"name": "local-pkg", "version": "0.1.0"}),
            "packages/linked/package.json": json.dumps({"name": "linked-pkg", "version": "0.1.0"}),
            "packages/web/package.json": json.dumps({"name": "@acme/web", "dependencies": {}}),
        },
    )
    story(
        js_repo,
        {
            "packages/web/package.json": json.dumps(
                {
                    "name": "@acme/web",
                    "dependencies": {
                        "@acme/ui": "workspace:*",
                        "local-pkg": "file:../local",
                        "linked-pkg": "link:../linked",
                    },
                }
            )
        },
    )

    assert only(run_cli, js_repo, "deps-audit").code == 0


def test_aa1_fixture_manifest_and_external_file_link_specs_require_new_dep_approval(
    js_repo: Repo, run_cli: RunCli
) -> None:
    publish(
        js_repo,
        {
            "package.json": json.dumps({"name": "root", "workspaces": ["packages/*"]}),
            "packages/web/package.json": json.dumps({"name": "@acme/web", "dependencies": {}}),
        },
    )
    story(
        js_repo,
        {
            "tests/fixtures/left-pad/package.json": json.dumps({"name": "left-pad"}),
            "packages/web/package.json": json.dumps(
                {
                    "name": "@acme/web",
                    "dependencies": {
                        "left-pad": "^1.3.0",
                        "evil-file": "file:../../../evil",
                        "evil-link": "link:/tmp/evil",
                        "fake-ws": "workspace:*",
                    },
                }
            ),
        },
    )

    res = only(run_cli, js_repo, "deps-audit")
    assert res.code == 1
    for pkg in ("left-pad", "evil-file", "evil-link", "fake-ws"):
        assert f"[new-dep:{pkg}]" in res.out
