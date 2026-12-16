import json
from pathlib import Path
from typing import Any

import pytest
import yaml

from gauntlet import scan_files
from tests.conftest import Repo, RunCli, run_git

USE = (
    "next: use these facts in the gauntlet-setup skill, and prove each script candidate before "
    "it goes into .gauntlet.json"
)


@pytest.fixture(autouse=True)
def only_git_on_path(bin_dir: Path) -> Path:
    """No lint tool of this machine is found, so a test decides which ones the scan has."""
    return bin_dir


def scan(run_cli: RunCli, repo: Repo) -> dict[str, Any]:
    result = run_cli("init-scan", "--json", cwd=repo.root)
    assert result.code == 0, result.err
    return json.loads(result.out)


def publish(repo: Repo, files: dict[str, str], message: str = "Grow the shop") -> str:
    for name, text in files.items():
        repo.write(name, text)
    return repo.commit(message)


def everything_in(folder: Path) -> dict[str, tuple[int, int]]:
    """{path: (size, time of the last change)} of every file and folder below `folder`."""
    found = {str(folder): (0, folder.stat().st_mtime_ns)}
    for path in folder.rglob("*"):
        about = path.lstat()
        found[str(path)] = (about.st_size, about.st_mtime_ns)
    return found


def test_a_javascript_repository_is_described_by_its_tracked_files(
    js_repo: Repo, run_cli: RunCli
) -> None:
    result = run_cli("init-scan", "--json", cwd=js_repo.root)

    found = json.loads(result.out)
    assert result.code == 0
    assert found["head"] == js_repo.head()
    assert found["languages"] == [{"language": "TypeScript", "files": 2, "extensions": {".ts": 2}}]
    assert found["packageManagers"] == []
    assert found["manifests"] == [{"path": "package.json", "name": "shop", "dependencies": []}]
    assert found["workspaces"] == []
    assert found["promptFiles"] == []
    assert found["linters"] == []
    assert found["unread"] == []
    assert result.next_lines[0].startswith(USE)


def test_a_python_repository_is_described_by_its_tracked_files(
    python_repo: Repo, run_cli: RunCli
) -> None:
    found = scan(run_cli, python_repo)

    assert found["head"] == python_repo.head()
    assert found["languages"] == [{"language": "Python", "files": 3, "extensions": {".py": 3}}]
    assert found["manifests"] == [{"path": "pyproject.toml", "name": "shop", "dependencies": []}]
    assert found["packageManagers"] == []
    assert found["workspaces"] == []


def test_languages_count_tracked_files_only_and_come_largest_first(
    js_repo: Repo, run_cli: RunCli
) -> None:
    publish(
        js_repo,
        {
            "src/App.tsx": "export const App = 1;\n",
            "src/legacy.js": "module.exports = 1;\n",
            "scripts/build.mjs": "export {};\n",
            "scripts/seed.py": "print('seed')\n",
            "tools/report.py": "print('report')\n",
            "tools/deploy.sh": "echo deploy\n",
            "docs/guide.md": "# Guide\n",
            "data/prices.csv": "1,2\n",
            "vendor/node_modules/pad/index.js": "module.exports = 1;\n",
            "services/api/.venv/lib/site.py": "",
        },
    )
    js_repo.write("src/draft.ts", "export const draft = 1;\n")

    assert scan(run_cli, js_repo)["languages"] == [
        {"language": "TypeScript", "files": 3, "extensions": {".ts": 2, ".tsx": 1}},
        {"language": "JavaScript", "files": 2, "extensions": {".js": 1, ".mjs": 1}},
        {"language": "Python", "files": 2, "extensions": {".py": 2}},
        {"language": "Shell", "files": 1, "extensions": {".sh": 1}},
    ]


def test_every_package_manager_with_a_lock_file_or_a_pin_is_reported_with_its_evidence(
    js_repo: Repo, run_cli: RunCli
) -> None:
    publish(
        js_repo,
        {
            "package.json": '{"name": "shop", "packageManager": "pnpm@9.12.0"}\n',
            "pnpm-lock.yaml": "lockfileVersion: '9.0'\n",
            "package-lock.json": "{}\n",
            "services/api/uv.lock": "version = 1\n",
            "services/api/pyproject.toml": '[project]\nname = "api"\n',
        },
    )

    assert scan(run_cli, js_repo)["packageManagers"] == [
        {"name": "npm", "evidence": ["package-lock.json"]},
        {"name": "pnpm", "evidence": ["pnpm-lock.yaml", "package.json packageManager pnpm@9.12.0"]},
        {"name": "uv", "evidence": ["services/api/uv.lock"]},
    ]


def test_each_manifest_is_listed_with_its_name_and_the_dependencies_it_declares(
    js_repo: Repo, run_cli: RunCli
) -> None:
    publish(
        js_repo,
        {
            "package.json": json.dumps(
                {
                    "name": "shop",
                    "dependencies": {"react": "^19.0.0"},
                    "devDependencies": {"vitest": "^3.0.0", "@types/node": "^22"},
                }
            ),
            "services/api/pyproject.toml": (
                '[project]\nname = "api"\ndependencies = ["FastAPI>=0.110", "pydantic_settings"]\n'
                '[dependency-groups]\ndev = ["pytest>=8"]\n'
            ),
            "services/api/requirements.txt": "uvicorn==0.30.0\n",
            "tools/pyproject.toml": "[tool.ruff]\nline-length = 100\n",
        },
    )

    assert scan(run_cli, js_repo)["manifests"] == [
        {
            "path": "package.json",
            "name": "shop",
            "dependencies": ["@types/node", "react", "vitest"],
        },
        {
            "path": "services/api/pyproject.toml",
            "name": "api",
            "dependencies": ["fastapi", "pydantic-settings", "pytest"],
        },
        {"path": "services/api/requirements.txt", "name": None, "dependencies": ["uvicorn"]},
        {"path": "tools/pyproject.toml", "name": None, "dependencies": []},
    ]


def test_a_manifest_that_does_not_parse_is_listed_without_dependencies_and_named_as_unread(
    js_repo: Repo, run_cli: RunCli
) -> None:
    publish(js_repo, {"package.json": '{"name": "shop",\n', "pyproject.toml": "[project\n"})

    result = run_cli("init-scan", "--json", cwd=js_repo.root)

    found = json.loads(result.out)
    assert result.code == 0
    assert found["manifests"] == [
        {"path": "package.json", "name": None, "dependencies": None},
        {"path": "pyproject.toml", "name": None, "dependencies": None},
    ]
    assert [entry["path"] for entry in found["unread"]] == ["package.json", "pyproject.toml"]
    assert all(entry["reason"].startswith("it does not parse: ") for entry in found["unread"])
    assert result.next_lines[0].endswith("; 2 files could not be read, 'unread' lists them")


def test_a_monorepo_lists_the_members_of_its_npm_workspaces(js_repo: Repo, run_cli: RunCli) -> None:
    publish(
        js_repo,
        {
            "package.json": json.dumps(
                {"name": "shop", "workspaces": ["packages/*", "apps/web", "!packages/legacy"]}
            ),
            "packages/cart/package.json": '{"name": "@shop/cart"}\n',
            "packages/legacy/package.json": '{"name": "@shop/legacy"}\n',
            "packages/cart/examples/demo/package.json": '{"name": "demo"}\n',
            "apps/web/package.json": '{"name": "@shop/web"}\n',
            "apps/admin/package.json": '{"name": "@shop/admin"}\n',
        },
    )

    found = scan(run_cli, js_repo)

    assert found["workspaces"] == [
        {
            "path": "package.json",
            "globs": ["packages/*", "apps/web", "!packages/legacy"],
            "members": ["apps/web/package.json", "packages/cart/package.json"],
        }
    ]
    assert [(entry["path"], entry["name"]) for entry in found["manifests"]] == [
        ("apps/admin/package.json", "@shop/admin"),
        ("apps/web/package.json", "@shop/web"),
        ("package.json", "shop"),
        ("packages/cart/examples/demo/package.json", "demo"),
        ("packages/cart/package.json", "@shop/cart"),
        ("packages/legacy/package.json", "@shop/legacy"),
    ]


def test_the_manifest_that_declares_the_workspaces_is_not_its_own_member(
    js_repo: Repo, run_cli: RunCli
) -> None:
    publish(
        js_repo,
        {
            "package.json": '{"name": "shop", "workspaces": ["**"]}\n',
            "packages/cart/package.json": '{"name": "@shop/cart"}\n',
        },
    )

    assert scan(run_cli, js_repo)["workspaces"] == [
        {"path": "package.json", "globs": ["**"], "members": ["packages/cart/package.json"]}
    ]


def test_workspaces_are_read_from_yarn_pnpm_and_uv_settings_too(
    js_repo: Repo, run_cli: RunCli
) -> None:
    publish(
        js_repo,
        {
            "package.json": '{"name": "shop", "workspaces": {"packages": ["./packages/**"]}}\n',
            "pnpm-workspace.yaml": "packages:\n  - apps/*\n",
            "packages/ui/core/package.json": '{"name": "@shop/core"}\n',
            "apps/web/package.json": '{"name": "@shop/web"}\n',
            "services/pyproject.toml": '[tool.uv.workspace]\nmembers = ["libs/*"]\n',
            "services/libs/pricing/pyproject.toml": '[project]\nname = "pricing"\n',
            "services/tools/lint/pyproject.toml": '[project]\nname = "lint"\n',
        },
    )

    assert scan(run_cli, js_repo)["workspaces"] == [
        {
            "path": "package.json",
            "globs": ["./packages/**"],
            "members": ["packages/ui/core/package.json"],
        },
        {"path": "pnpm-workspace.yaml", "globs": ["apps/*"], "members": ["apps/web/package.json"]},
        {
            "path": "services/pyproject.toml",
            "globs": ["libs/*"],
            "members": ["services/libs/pricing/pyproject.toml"],
        },
    ]


def test_agent_prompt_files_are_listed_with_their_line_counts_in_any_folder(
    js_repo: Repo, run_cli: RunCli
) -> None:
    publish(
        js_repo,
        {
            "CLAUDE.md": "".join(f"- rule {number}\n" for number in range(320)),
            "AGENTS.md": "# Agents\n\nRead CLAUDE.md.",
            "packages/cart/CLAUDE.md": "",
            "docs/GEMINI.md": "# Gemini\n",
            "docs/CLAUDE.md.bak": "old\n",
            "docs/claude.md": "lower case\n",
        },
    )
    js_repo.write("apps/web/CLAUDE.md", "not tracked\n")

    assert scan(run_cli, js_repo)["promptFiles"] == [
        {"path": "AGENTS.md", "lines": 3},
        {"path": "CLAUDE.md", "lines": 320},
        {"path": "docs/GEMINI.md", "lines": 1},
        {"path": "packages/cart/CLAUDE.md", "lines": 0},
    ]


def test_a_prompt_file_that_is_a_link_says_where_it_leads(js_repo: Repo, run_cli: RunCli) -> None:
    js_repo.write("CLAUDE.md", "# Shop\n\nUse pnpm.\n")
    (js_repo.root / "AGENTS.md").symlink_to("CLAUDE.md")
    js_repo.commit("Add the prompt files")

    assert scan(run_cli, js_repo)["promptFiles"] == [
        {"path": "AGENTS.md", "lines": 3, "linkTo": "CLAUDE.md"},
        {"path": "CLAUDE.md", "lines": 3},
    ]


def test_a_prompt_file_that_cannot_be_read_has_no_line_count_and_is_named_as_unread(
    js_repo: Repo, run_cli: RunCli, tmp_path_factory: pytest.TempPathFactory
) -> None:
    outside = tmp_path_factory.mktemp("outside") / "notes.md"
    outside.write_text("one\ntwo\n", encoding="utf-8")
    (js_repo.root / "AGENTS.md").symlink_to(outside)
    (js_repo.root / "CLAUDE.md").write_bytes(b"\xff\xfe\x00\n")
    js_repo.commit("Add the prompt files")

    found = scan(run_cli, js_repo)

    assert found["promptFiles"] == [
        {"path": "AGENTS.md", "lines": None, "linkTo": str(outside)},
        {"path": "CLAUDE.md", "lines": None},
    ]
    assert found["unread"][0] == {
        "path": "AGENTS.md",
        "reason": "it is a link that leads out of the checkout",
    }
    assert found["unread"][1]["path"] == "CLAUDE.md"


def test_the_lint_tools_a_repository_has_are_listed_with_their_configurations(
    js_repo: Repo, run_cli: RunCli
) -> None:
    publish(
        js_repo,
        {
            "package.json": json.dumps(
                {
                    "name": "shop",
                    "devDependencies": {"eslint": "^9", "oxlint": "^1", "@biomejs/biome": "^2"},
                    "eslintConfig": {"root": True},
                }
            ),
            "eslint.config.mjs": "export default [];\n",
            "apps/web/.eslintrc.json": "{}\n",
            ".oxlintrc.json": "{}\n",
            "biome.json": "{}\n",
            "sgconfig.yml": "ruleDirs:\n  - rules\n",
            "services/api/pyproject.toml": (
                '[project]\nname = "api"\n[dependency-groups]\ndev = ["ruff", "pylint"]\n'
                "[tool.ruff]\nline-length = 100\n[tool.pylint.main]\njobs = 2\n"
            ),
            "services/api/ruff.toml": "line-length = 100\n",
            "services/api/.flake8": "[flake8]\n",
        },
    )

    assert scan(run_cli, js_repo)["linters"] == [
        {
            "tool": "eslint",
            "configs": [
                "apps/web/.eslintrc.json",
                "eslint.config.mjs",
                "package.json eslintConfig",
            ],
            "declaredIn": ["package.json"],
        },
        {"tool": "oxlint", "configs": [".oxlintrc.json"], "declaredIn": ["package.json"]},
        {
            "tool": "ruff",
            "configs": ["services/api/ruff.toml", "services/api/pyproject.toml [tool.ruff]"],
            "declaredIn": ["services/api/pyproject.toml"],
        },
        {"tool": "ast-grep", "configs": ["sgconfig.yml"], "declaredIn": []},
        {"tool": "biome", "configs": ["biome.json"], "declaredIn": ["package.json"]},
        {"tool": "flake8", "configs": ["services/api/.flake8"], "declaredIn": []},
        {
            "tool": "pylint",
            "configs": ["services/api/pyproject.toml [tool.pylint]"],
            "declaredIn": ["services/api/pyproject.toml"],
        },
    ]


def test_a_lint_tool_that_is_only_declared_or_only_configured_is_listed(
    python_repo: Repo, run_cli: RunCli
) -> None:
    publish(
        python_repo,
        {
            "pyproject.toml": '[project]\nname = "shop"\ndependencies = ["ast-grep-cli"]\n',
            ".ruff.toml": "line-length = 100\n",
        },
    )

    assert scan(run_cli, python_repo)["linters"] == [
        {"tool": "ruff", "configs": [".ruff.toml"], "declaredIn": []},
        {"tool": "ast-grep", "configs": [], "declaredIn": ["pyproject.toml"]},
    ]


def test_the_scan_changes_no_file_of_the_checkout(repo: Repo, run_cli: RunCli) -> None:
    publish(repo, {"CLAUDE.md": "# Shop\n", "Makefile": "test:\n\tpytest\n"})
    status = repo.git("status", "--porcelain", "--ignored")
    before = everything_in(repo.root)

    result = run_cli("init-scan", "--json", cwd=repo.root)

    assert result.code == 0
    assert {path: about for path, about in everything_in(repo.root).items()} == before
    assert repo.git("status", "--porcelain", "--ignored") == status


def test_a_repository_without_a_commit_is_scanned_with_no_head(
    tmp_path: Path, run_cli: RunCli
) -> None:
    root = tmp_path.resolve()
    run_git(root, "init")
    (root / "package.json").write_text('{"name": "new"}\n', encoding="utf-8")
    run_git(root, "add", "package.json")

    result = run_cli("init-scan", "--json", cwd=root)

    found = json.loads(result.out)
    assert result.code == 0
    assert found["head"] is None
    assert found["manifests"] == [{"path": "package.json", "name": "new", "dependencies": []}]


def test_outside_a_git_checkout_the_scan_exits_2(tmp_path: Path, run_cli: RunCli) -> None:
    result = run_cli("init-scan", "--json", cwd=tmp_path)

    assert result.code == 2
    assert result.out == ""
    assert "is not inside a git checkout" in result.err


def test_without_json_the_scan_prints_one_line_for_each_fact(
    js_repo: Repo, run_cli: RunCli
) -> None:
    publish(js_repo, {"CLAUDE.md": "# Shop\n", "package-lock.json": "{}\n"})

    result = run_cli("init-scan", cwd=js_repo.root)

    lines = result.out.splitlines()
    assert lines[0] == f"head: {js_repo.head()}"
    assert 'languages: {"language": "TypeScript", "files": 2, "extensions": {".ts": 2}}' in lines
    assert 'packageManagers: {"name": "npm", "evidence": ["package-lock.json"]}' in lines
    assert 'promptFiles: {"path": "CLAUDE.md", "lines": 1}' in lines
    assert "workspaces: none" in lines
    assert "unread: none" in lines


def test_every_table_of_a_parsed_file_is_found_with_the_place_it_stands_in() -> None:
    data: object = {
        "jobs": {"test": {"steps": [{"run": "pytest"}, "lint", [{"run": "ruff"}]]}},
        "on": [],
    }

    assert [trail for trail, _ in scan_files.tables(data)] == [
        "",
        "jobs",
        "jobs.test",
        "jobs.test.steps[0]",
        "jobs.test.steps[2][0]",
    ]
    assert list(scan_files.tables("pytest")) == list(scan_files.tables([])) == []


def test_a_table_that_yaml_aliases_repeat_is_read_once_where_it_stands_first() -> None:
    text = "a0: &a0 [{run: pytest}]\n" + "".join(
        f"a{level}: &a{level} [*a{level - 1}, *a{level - 1}]\n" for level in range(1, 17)
    )

    found = list(scan_files.tables(yaml.safe_load(text)))

    assert [trail for trail, _ in found] == ["", "a0[0]"]


def test_a_yaml_list_that_holds_itself_is_read_to_its_end() -> None:
    data = yaml.safe_load("steps: &steps [{run: pytest}, *steps]\n")

    assert [trail for trail, _ in scan_files.tables(data)] == ["", "steps[0]"]


def test_equal_tables_that_are_not_the_same_one_are_each_read() -> None:
    data = yaml.safe_load("unit: {run: pytest}\nnightly: {run: pytest}\n")

    assert [trail for trail, _ in scan_files.tables(data)] == ["", "unit", "nightly"]


@pytest.mark.parametrize(
    ("command", "shown"),
    [
        (
            "REDIS_URL=redis://:Xk29vLq8mZ@redis.prod:6379 vitest run",
            "REDIS_URL=redis://:[redacted]@redis.prod:6379 vitest run",
        ),
        (
            "DATABASE_URL=postgres://u:p@h/db npm test",
            "DATABASE_URL=postgres://u:[redacted]@h/db npm test",
        ),
        ("SSH_PRIVATE_KEY=abc npm test", "SSH_PRIVATE_KEY=[redacted] npm test"),
        ("AWS_ACCESS_KEY=abc npm test", "AWS_ACCESS_KEY=[redacted] npm test"),
        ("PASS=hunter2 npm test", "PASS=[redacted] npm test"),
        ("DB_PASS=hunter2 npm test", "DB_PASS=[redacted] npm test"),
        ("npm test -- --password hunter2", "npm test -- --password [redacted]"),
        ("curl -u ci:hunter2 shop.test && npm test", "curl -u ci:[redacted] shop.test && npm test"),
        (
            "npm test -- --url https://shop.test/orders",
            "npm test -- --url https://shop.test/orders",
        ),
        ("npm test -- --url https://ci@shop.test/x", "npm test -- --url https://ci@shop.test/x"),
        (
            "git ls-remote git@github.com:shop/orders.git && npm test",
            "git ls-remote git@github.com:shop/orders.git && npm test",
        ),
    ],
)
def test_a_command_shows_its_secrets_hidden_as_a_script_candidate_and_as_a_hook_line(
    js_repo: Repo, run_cli: RunCli, command: str, shown: str
) -> None:
    manifest = json.dumps({"name": "shop", "scripts": {"test:ci": command}})
    publish(js_repo, {"package.json": manifest, ".husky/pre-commit": f"{command}\n"})

    found = scan(run_cli, js_repo)

    assert [script["command"] for script in found["scripts"]["test"]] == [shown]
    assert [line["line"] for line in found["hooks"][0]["evidence"]] == [shown]
