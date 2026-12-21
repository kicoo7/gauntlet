import json

import pytest

from gauntlet.gate import check_files
from gauntlet.gate.check_files import (
    kind,
    only_setup_parts_changed,
    parts_changed,
    snapshot,
    snapshot_changed,
    written_by_gauntlet,
    written_by_setup,
)

RULES = ("rules",)


@pytest.mark.parametrize(
    ("path", "expected"),
    [
        (".gauntlet.json", "Gauntlet configuration"),
        (".gauntlet/setup.md", "Gauntlet configuration"),
        (".gauntlet/memory/decisions.md", "Gauntlet configuration"),
        (".gauntlet/memory/deep/note.md", "Gauntlet configuration"),
        ("sgconfig.yml", "custom lint rule"),
        ("rules/no-raw-fetch.yml", "custom lint rule"),
        ("rules/__tests__/no-raw-fetch-test.yml", "custom lint rule"),
        ("rules", "custom lint rule"),
        (".github/workflows/ci.yml", "CI workflow"),
        (".github/actions/setup/action.yml", "CI workflow"),
        (".gitlab-ci.yml", "CI workflow"),
        (".circleci/config.yml", "CI workflow"),
        ("azure-pipelines.yml", "CI workflow"),
        ("bitbucket-pipelines.yml", "CI workflow"),
        ("Jenkinsfile", "CI workflow"),
        (".buildkite/pipeline.yml", "CI workflow"),
        ("turbo.json", "CI workflow"),
        ("nx.json", "CI workflow"),
        ("Makefile", "CI workflow"),
        (".eslintrc.json", "lint, format or type configuration"),
        ("jsconfig.json", "lint, format or type configuration"),
        ("babel.config.js", "lint, format or type configuration"),
        (".npmrc", "lint, format or type configuration"),
        ("apps/web/.eslintrc", "lint, format or type configuration"),
        ("eslint.config.mjs", "lint, format or type configuration"),
        (".eslintignore", "lint, format or type configuration"),
        (".oxlintrc.json", "lint, format or type configuration"),
        ("oxlint.config.ts", "lint, format or type configuration"),
        (".prettierrc", "lint, format or type configuration"),
        (".prettierignore", "lint, format or type configuration"),
        ("prettier.config.js", "lint, format or type configuration"),
        ("biome.jsonc", "lint, format or type configuration"),
        ("tsconfig.json", "lint, format or type configuration"),
        ("packages/app/tsconfig.build.json", "lint, format or type configuration"),
        (".flake8", "lint, format or type configuration"),
        ("ruff.toml", "lint, format or type configuration"),
        (".ruff.toml", "lint, format or type configuration"),
        ("mypy.ini", "lint, format or type configuration"),
        (".mypy.ini", "lint, format or type configuration"),
        (".pylintrc", "lint, format or type configuration"),
        ("setup.cfg", "lint, format or type configuration"),
        ("pyrightconfig.json", "lint, format or type configuration"),
        (".stylelintrc.json", "lint, format or type configuration"),
        ("stylelint.config.js", "lint, format or type configuration"),
        ("jest.config.ts", "test or coverage configuration"),
        ("vite.config.ts", "test or coverage configuration"),
        ("apps/web/vite.config.mts", "test or coverage configuration"),
        ("apps/web/vitest.config.ts", "test or coverage configuration"),
        ("vitest.workspace.ts", "test or coverage configuration"),
        ("playwright.config.ts", "test or coverage configuration"),
        ("cypress.config.js", "test or coverage configuration"),
        ("karma.conf.js", "test or coverage configuration"),
        ("pytest.ini", "test or coverage configuration"),
        ("pytest.toml", "test or coverage configuration"),
        (".pytest.toml", "test or coverage configuration"),
        ("conftest.py", "test or coverage configuration"),
        ("tests/conftest.py", "test or coverage configuration"),
        ("tox.ini", "test or coverage configuration"),
        ("noxfile.py", "test or coverage configuration"),
        (".coveragerc", "test or coverage configuration"),
        (".nycrc.json", "test or coverage configuration"),
        (".c8rc", "test or coverage configuration"),
        ("codecov.yml", "test or coverage configuration"),
        (".codecov.yml", "test or coverage configuration"),
        ("sonar-project.properties", "test or coverage configuration"),
        (".mocharc.yml", "test or coverage configuration"),
        ("ava.config.js", "test or coverage configuration"),
        (".pre-commit-config.yaml", "git hook"),
        (".husky/pre-commit", "git hook"),
        (".husky/_/husky.sh", "git hook"),
        ("lefthook.yml", "git hook"),
        ("lefthook.toml", "git hook"),
        ("lefthook-local.yml", "git hook"),
        ("apps/web/.lintstagedrc.json", "git hook"),
    ],
)
def test_a_file_that_decides_how_the_checks_run_has_a_kind(path: str, expected: str) -> None:
    assert kind(path, RULES) == expected


@pytest.mark.parametrize(
    "path",
    [
        "src/cart.ts",
        "README.md",
        "package.json",
        "pyproject.toml",
        "src/__snapshots__/cart.test.ts.snap",
        ".gauntlet/plan.md",
        ".gauntlet.json.bak",
        "docs/.gauntlet.json",
        "rules.md",
        "src/rules/cart.ts",
        "docs/sgconfig.yml",
        "docs/.github/workflows/ci.yml",
        ".github/CODEOWNERS",
        "docs/Jenkinsfile",
        "src/tsconfig.ts",
        "apps/lefthook.yml",
        "docs/.pre-commit-config.yaml",
        "apps/.husky/pre-commit",
    ],
)
def test_any_other_file_has_no_kind(path: str) -> None:
    assert kind(path, RULES) is None


def test_the_rule_folders_are_the_ones_given() -> None:
    folders = ("lint/rules", "lint/tests")

    assert kind("lint/rules/no-raw-fetch.yml", folders) == "custom lint rule"
    assert kind("lint/tests/no-raw-fetch-test.yml", folders) == "custom lint rule"
    assert kind("rules/no-raw-fetch.yml", folders) is None
    assert kind("lint/rules-old/no-raw-fetch.yml", folders) is None
    assert kind("rules/no-raw-fetch.yml", ()) is None


ONLY_GAUNTLET_WRITES = [
    ".gauntlet.json",
    ".gauntlet/setup.md",
    ".gauntlet/memory/decisions.md",
    ".gauntlet/plan.md",
    "sgconfig.yml",
    "rules",
    "rules/no-raw-fetch.yml",
    "rules/__tests__/no-raw-fetch-test.yml",
]
SETUP_ALSO_WRITES = [
    ".oxlintrc.json",
    "apps/web/.oxlintrc.json",
    "oxlint.config.ts",
    "ruff.toml",
    "services/api/.ruff.toml",
    "eslint.config.mjs",
    "apps/web/.eslintrc.cjs",
    ".pre-commit-config.yaml",
    ".husky/pre-commit",
    "lefthook.yml",
    "lefthook-local.yml",
    "apps/web/.lintstagedrc.json",
]


@pytest.mark.parametrize("path", [*ONLY_GAUNTLET_WRITES, *SETUP_ALSO_WRITES])
def test_the_files_that_setup_writes_are_known(path: str) -> None:
    assert written_by_setup(path, RULES)


@pytest.mark.parametrize("path", ONLY_GAUNTLET_WRITES)
def test_the_files_that_only_setup_and_learn_write_are_known(path: str) -> None:
    assert written_by_gauntlet(path, RULES)


@pytest.mark.parametrize("path", SETUP_ALSO_WRITES)
def test_a_lint_configuration_or_a_hook_is_not_a_file_that_only_gauntlet_writes(path: str) -> None:
    assert not written_by_gauntlet(path, RULES)


@pytest.mark.parametrize(
    "path",
    [
        "src/cart.ts",
        "README.md",
        "CLAUDE.md",
        "package.json",
        "pyproject.toml",
        "tsconfig.json",
        ".prettierrc",
        ".eslintignore",
        "mypy.ini",
        "vitest.config.ts",
        "conftest.py",
        ".github/workflows/ci.yml",
        "Makefile",
        "docs/.gauntlet.json",
        "docs/sgconfig.yml",
        "src/rules/cart.ts",
        "rules.md",
        "apps/.husky/pre-commit",
    ],
)
def test_any_other_file_is_not_written_by_setup(path: str) -> None:
    assert not written_by_setup(path, RULES)
    assert not written_by_gauntlet(path, RULES)


def test_the_rule_folders_that_setup_writes_are_the_ones_given() -> None:
    folders = ("lint/rules", "lint/tests")

    for written in (written_by_setup, written_by_gauntlet):
        assert written("lint/rules/no-raw-fetch.yml", folders)
        assert written("lint/tests/no-raw-fetch-test.yml", folders)
        assert not written("rules/no-raw-fetch.yml", folders)


SHOP_PACKAGE = {
    "name": "shop",
    "scripts": {"test": "vitest run"},
    "dependencies": {"zod": "^3.0.0"},
}
SHOP_PYPROJECT = """\
[project]
name = "shop"
dependencies = ["httpx>=0.27"]

[tool.pytest.ini_options]
testpaths = ["tests"]
"""


@pytest.mark.parametrize(
    "added",
    [
        {"eslintConfig": {"rules": {"no-debugger": "error"}}},
        {"lint-staged": {"*.ts": "oxlint"}},
        {"husky": {"hooks": {"pre-commit": "lint-staged"}}},
        {"scripts": {"test": "vitest run", "prepare": "husky"}},
        {"scripts": {"prepare": "husky", "test": "vitest run"}, "lint-staged": {"*.ts": "oxlint"}},
    ],
)
def test_a_package_json_that_changed_only_in_what_setup_writes_is_told_apart(
    added: dict[str, object],
) -> None:
    then, now = json.dumps(SHOP_PACKAGE), json.dumps({**SHOP_PACKAGE, **added}, indent=2)

    assert only_setup_parts_changed("package.json", then, now)
    assert only_setup_parts_changed("apps/web/package.json", now, then)


@pytest.mark.parametrize(
    "changed",
    [
        {"dependencies": {"zod": "^4.0.0"}},
        {"devDependencies": {"husky": "^9.0.0"}},
        {"scripts": {"test": "jest"}},
        {"scripts": {"test": "vitest run", "lint": "oxlint"}},
        {"scripts": {"prepare": "husky"}},
        {"eslintIgnore": ["dist"]},
        {"jest": {"bail": True}},
        {"name": "store"},
    ],
)
def test_a_package_json_that_changed_anywhere_else_is_changed(changed: dict[str, object]) -> None:
    then, now = json.dumps(SHOP_PACKAGE), json.dumps({**SHOP_PACKAGE, **changed})

    assert not only_setup_parts_changed("package.json", then, now)


def test_a_prepare_script_alone_is_what_setup_writes_when_there_were_no_scripts() -> None:
    then = json.dumps({"name": "shop"})
    now = json.dumps({"name": "shop", "scripts": {"prepare": "husky"}})

    assert only_setup_parts_changed("package.json", then, now)


@pytest.mark.parametrize(
    "added",
    [
        "[tool.ruff]\nline-length = 100\n",
        '[tool.ruff.lint]\nselect = ["B006"]\n',
        '[tool.ruff]\nline-length = 100\n\n[tool.ruff.lint]\nselect = ["B006"]\n',
    ],
)
def test_a_pyproject_that_changed_only_in_its_ruff_tables_is_told_apart(added: str) -> None:
    now = f"{SHOP_PYPROJECT}\n{added}"

    assert only_setup_parts_changed("pyproject.toml", SHOP_PYPROJECT, now)
    assert only_setup_parts_changed("services/api/pyproject.toml", now, SHOP_PYPROJECT)
    assert only_setup_parts_changed(
        "pyproject.toml", '[project]\nname = "shop"\n', ('[project]\nname = "shop"\n\n' + added)
    )


@pytest.mark.parametrize(
    "now",
    [
        SHOP_PYPROJECT.replace("0.27", "0.28"),
        SHOP_PYPROJECT.replace('["tests"]', '["tests", "spec"]'),
        SHOP_PYPROJECT + "\n[tool.mypy]\nstrict = true\n",
        SHOP_PYPROJECT + "\n[tool.black]\nline-length = 100\n",
        SHOP_PYPROJECT + '\n[dependency-groups]\ndev = ["ruff"]\n',
    ],
)
def test_a_pyproject_that_changed_anywhere_else_is_changed(now: str) -> None:
    assert not only_setup_parts_changed("pyproject.toml", SHOP_PYPROJECT, now)


@pytest.mark.parametrize(
    ("path", "broken"),
    [("package.json", "{"), ("package.json", "[]"), ("pyproject.toml", "[tool")],
)
def test_a_manifest_that_does_not_parse_counts_as_changed(path: str, broken: str) -> None:
    whole = json.dumps(SHOP_PACKAGE) if path == "package.json" else SHOP_PYPROJECT

    assert not only_setup_parts_changed(path, broken, whole)
    assert not only_setup_parts_changed(path, whole, broken)
    assert not only_setup_parts_changed(path, broken, broken)


def test_what_setup_writes_inside_a_manifest_is_part_of_what_the_gate_protects() -> None:
    assert set(check_files.SETUP_PKG_KEYS) <= set(check_files.PKG_KEYS)
    assert set(check_files.SETUP_PY_TABLES) <= set(check_files.PY_TABLES)


@pytest.mark.parametrize("glob", check_files.RULE_CONFIGS)
def test_a_rule_configuration_is_still_a_lint_configuration_of_the_gate(glob: str) -> None:
    path = glob.removeprefix("**/").replace("*", "json")

    assert glob in check_files.LINT
    assert kind(path, RULES) == "lint, format or type configuration"
    assert kind(f"apps/web/{path}", RULES) == "lint, format or type configuration"


@pytest.mark.parametrize(
    "path",
    ["src/__snapshots__/cart.test.ts.snap", "__snapshots__/a.txt", "src/cart.snap", "a.snap"],
)
def test_a_snapshot_is_known_by_its_folder_or_its_extension(path: str) -> None:
    assert snapshot(path)


@pytest.mark.parametrize("path", ["src/cart.ts", "src/snapshots/a.txt", "src/cart.snapshot"])
def test_other_files_are_no_snapshot(path: str) -> None:
    assert not snapshot(path)


@pytest.mark.parametrize(
    ("path", "expected"),
    [
        ("package.json", True),
        ("apps/web/package.json", True),
        ("pyproject.toml", True),
        ("services/api/pyproject.toml", True),
        ("package-lock.json", False),
        ("my-package.json", False),
        ("pyproject.toml.bak", False),
    ],
)
def test_only_package_json_and_pyproject_toml_are_protected_in_part(
    path: str, expected: bool
) -> None:
    assert check_files.in_part(path) is expected


def package(**keys: object) -> str:
    return json.dumps({"name": "shop", **keys})


def test_a_dependency_bump_in_package_json_is_no_change() -> None:
    then = package(scripts={"test": "vitest run"}, dependencies={"left-pad": "1.3.0"})
    now = package(
        dependencies={"left-pad": "1.4.0", "zod": "3.0.0"},
        devDependencies={"vitest": "2.0.0"},
        version="2.0.0",
        scripts={"test": "vitest run"},
    )

    assert parts_changed("package.json", then, now) is None


def test_the_order_of_keys_in_package_json_is_no_change() -> None:
    then = package(scripts={"test": "vitest run", "lint": "eslint ."})
    now = package(scripts={"lint": "eslint .", "test": "vitest run"})

    assert parts_changed("apps/web/package.json", then, now) is None


@pytest.mark.parametrize("key", check_files.PKG_KEYS)
def test_every_check_related_key_of_package_json_counts(key: str) -> None:
    then, now = package(**{key: {"a": 1}}), package(**{key: {"a": 2}})

    assert parts_changed("package.json", then, now) == f"{key} changed"
    assert parts_changed("package.json", package(), now) == f"{key} changed"
    assert parts_changed("package.json", then, package()) == f"{key} changed"


def test_the_changed_keys_of_package_json_are_named_in_order() -> None:
    then = package(scripts={"test": "vitest run"}, jest={"bail": True}, nyc={"all": True})
    now = package(scripts={"test": "true"}, jest={"bail": False}, nyc={"all": True})

    assert parts_changed("package.json", then, now) == "jest, scripts changed"


def test_a_package_json_that_is_new_or_gone_counts_by_its_check_related_keys() -> None:
    with_scripts = package(scripts={"test": "vitest run"})

    assert parts_changed("package.json", None, with_scripts) == "scripts changed"
    assert parts_changed("package.json", with_scripts, None) == "scripts changed"
    assert parts_changed("package.json", None, package(dependencies={"zod": "3.0.0"})) is None
    assert parts_changed("package.json", None, None) is None


@pytest.mark.parametrize("broken", ["{", "[1, 2]", '"text"', ""])
def test_a_package_json_that_does_not_parse_counts_as_changed(broken: str) -> None:
    fine = package()

    assert parts_changed("package.json", fine, broken) == "does not parse now"
    assert parts_changed("package.json", broken, fine) == "does not parse on the base commit"
    assert parts_changed("package.json", broken, broken) == "does not parse on the base commit"


PYPROJECT = """\
[project]
name = "shop"
dependencies = ["requests>=2.0"]

[tool.pytest.ini_options]
testpaths = ["tests"]

[tool.hatch.version]
path = "src/shop/__init__.py"
"""


def test_a_dependency_change_in_pyproject_toml_is_no_change() -> None:
    now = PYPROJECT.replace("requests>=2.0", "requests>=3.0").replace(
        'path = "src/shop/__init__.py"', 'path = "src/shop/version.py"'
    )

    assert (
        parts_changed("pyproject.toml", PYPROJECT, now + "\n[dependency-groups]\ndev = []\n")
        is None
    )


def test_a_change_to_the_pytest_table_of_pyproject_toml_counts() -> None:
    now = PYPROJECT.replace('testpaths = ["tests"]', 'testpaths = ["tests/unit"]')

    assert parts_changed("services/api/pyproject.toml", PYPROJECT, now) == "[tool.pytest] changed"


@pytest.mark.parametrize(
    "table",
    [
        "pytest",
        "pytest.markers",
        "coverage.run",
        "ruff",
        "ruff.lint",
        "mypy",
        "pylint.main",
        "pyright",
        "flake8",
        "tox",
        "black",
    ],
)
def test_every_check_related_table_of_pyproject_toml_counts(table: str) -> None:
    now = f"{PYPROJECT}\n[tool.{table}]\nextra = true\n"
    name = table.split(".")[0]

    assert parts_changed("pyproject.toml", PYPROJECT, now) == (
        "[tool.pytest] changed" if name == "pytest" else f"[tool.{name}] changed"
    )


@pytest.mark.parametrize("table", ["blackened", "hatch.envs", "poetry", "uv", "setuptools"])
def test_any_other_tool_table_of_pyproject_toml_is_no_change(table: str) -> None:
    now = f"{PYPROJECT}\n[tool.{table}]\nextra = true\n"

    assert parts_changed("pyproject.toml", PYPROJECT, now) is None


def test_a_pyproject_toml_that_is_new_or_gone_counts_by_its_check_related_tables() -> None:
    plain = '[project]\nname = "shop"\n'

    assert parts_changed("pyproject.toml", None, PYPROJECT) == "[tool.pytest] changed"
    assert parts_changed("pyproject.toml", PYPROJECT, None) == "[tool.pytest] changed"
    assert parts_changed("pyproject.toml", None, plain) is None
    assert parts_changed("pyproject.toml", plain, "tool = false\n") is None


@pytest.mark.parametrize(
    "broken", ["[tool", "tool = 5\n[tool.ruff]\n", "tool = [1]\n", 'tool = "x"\n']
)
def test_a_pyproject_toml_that_does_not_parse_counts_as_changed(broken: str) -> None:
    assert parts_changed("pyproject.toml", PYPROJECT, broken) == "does not parse now"
    assert parts_changed("pyproject.toml", broken, PYPROJECT) == (
        "does not parse on the base commit"
    )


def entry(name: str, value: str) -> str:
    return f"exports[`{name}`] = `{value}`;\n"


HEADER = "// Jest Snapshot v1, https://goo.gl/fbAQLP\n\n"
SNAP = HEADER + entry("cart renders 1", "<ul />") + "\n" + entry("cart totals 1", '"3.00"')
PATH = "src/__snapshots__/cart.test.ts.snap"


def test_an_entry_added_to_a_snapshot_file_is_no_change() -> None:
    now = HEADER + entry("a new test 1", "<p />") + "\n" + SNAP.removeprefix(HEADER)

    assert snapshot_changed(PATH, SNAP, now + "\n" + entry("z last 1", "1")) is None
    assert snapshot_changed(PATH, SNAP, SNAP) is None


def test_a_rewritten_entry_of_a_snapshot_file_is_named() -> None:
    now = SNAP.replace("<ul />", "<ol />")

    assert snapshot_changed(PATH, SNAP, now) == "changed: `cart renders 1` rewritten"


def test_a_removed_entry_of_a_snapshot_file_is_named() -> None:
    now = HEADER + entry("cart totals 1", '"3.00"')

    assert snapshot_changed(PATH, SNAP, now) == "changed: `cart renders 1` removed"


def test_rewritten_and_removed_entries_are_both_named_and_at_most_two_of_each() -> None:
    names = ["a", "b", "c", "d", "e", "f", "g"]
    then = "".join(entry(name, "1") for name in names)
    now = "".join(entry(name, "2") for name in names[:3]) + entry("g", "1")

    assert snapshot_changed(PATH, then, now) == (
        "changed: `a`, `b` and 1 more rewritten, `d`, `e` and 1 more removed"
    )


def test_exactly_two_changed_entries_are_both_named() -> None:
    then = entry("a", "1") + entry("b", "1")

    assert snapshot_changed(PATH, then, entry("a", "2") + entry("b", "2")) == (
        "changed: `a`, `b` rewritten"
    )


def test_line_endings_are_no_change_to_a_snapshot_file() -> None:
    several_lines = SNAP + entry("page renders 1", "\n<main>\n  <ul />\n</main>\n")
    unreadable = several_lines + "module.exports = {};\n"

    assert snapshot_changed(PATH, several_lines, several_lines.replace("\n", "\r\n")) is None
    assert snapshot_changed(PATH, several_lines.replace("\n", "\r\n"), several_lines) is None
    assert snapshot_changed(PATH, unreadable, unreadable.replace("\n", "\r\n")) is None


def test_an_entry_with_escaped_backticks_and_line_breaks_is_read_whole() -> None:
    then = entry("renders \\`code\\` 1", "\n<pre>\n  \\`a\\`\n</pre>\n")
    now = then + entry("another 1", "x")

    assert snapshot_changed(PATH, then, now) is None
    assert snapshot_changed(PATH, then, now.replace("<pre>", "<div>")) == (
        "changed: `renders \\`code\\` 1` rewritten"
    )


@pytest.mark.parametrize(
    "unreadable",
    [
        SNAP + "module.exports = {};\n",
        "const before = 1;\n" + SNAP,
        entry("twice 1", "a") + entry("twice 1", "b"),
    ],
)
def test_a_snapshot_file_that_is_not_read_as_entries_counts_when_it_differs(
    unreadable: str,
) -> None:
    assert snapshot_changed(PATH, SNAP, unreadable) == "changed (not read as entries)"
    assert snapshot_changed(PATH, unreadable, SNAP) == "changed (not read as entries)"
    assert snapshot_changed(PATH, unreadable, unreadable) is None


def test_comment_lines_between_the_entries_are_allowed() -> None:
    then = HEADER + entry("a 1", "1") + "// a note\n\n" + entry("b 1", "2") + "// the end\n"

    assert snapshot_changed(PATH, then, then + entry("c 1", "3")) is None


def test_a_snapshot_that_is_no_snap_file_counts_as_changed() -> None:
    assert snapshot_changed("src/__snapshots__/page.html", "<p>a</p>", "<p>b</p>") == "changed"
    assert snapshot_changed("src/__snapshots__/page.snap.txt", SNAP, SNAP) == "changed"
