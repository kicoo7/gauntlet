import json

import pytest

from gauntlet.gate import manifests
from gauntlet.gate.manifests import NPM, PYTHON

PACKAGE = {
    "name": "shop",
    "version": "1.0.0",
    "scripts": {"test": "jest"},
    "dependencies": {"react": "^18.2.0", "@scope/ui": "workspace:*"},
    "devDependencies": {"jest": "^29.0.0", "react": "^18.3.0"},
    "peerDependencies": {"react-dom": ">=18"},
    "optionalDependencies": {"fsevents": "2.3.3"},
    "bundledDependencies": ["left-pad"],
    "engines": {"node": ">=20"},
}
PYPROJECT = """\
[project]
name = "shop"
dependencies = ["Requests>=2.31", "typing_extensions ; python_version < '3.11'", "rich"]

[project.optional-dependencies]
docs = ["Sphinx[extra]~=7.0"]
speed = ["orjson"]

[dependency-groups]
dev = ["pytest>=8", {include-group = "lint"}]
lint = ["ruff==0.6.0"]

[tool.uv]
dev-dependencies = ["mypy>=1.10"]

[tool.poetry.dependencies]
python = "^3.12"
Django = "^5.0"
httpx = {version = "^0.27", extras = ["http2"]}

[tool.poetry.dev-dependencies]
black = "*"

[tool.poetry.group.test.dependencies]
coverage = "^7"

[tool.pytest.ini_options]
testpaths = ["tests"]
"""
REQUIREMENTS = """\
# The pinned set.
requests==2.31.0  # pinned
Flask_Login >=0.6 ; python_version < "3.13"
-r base.txt
--index-url https://pypi.example
-e .
git+https://example.com/pkg.git
./local/pkg
https://example.com/pkg.whl
uvicorn[standard] @ https://example.com/uvicorn.whl
zope.interface \\
    ==6.0
"""


def names(found: dict[tuple[str, str], str], ecosystem: str) -> list[str]:
    assert {key[0] for key in found} <= {ecosystem}
    return sorted(name for _, name in found)


@pytest.mark.parametrize(
    ("name", "normal"),
    [
        ("requests", "requests"),
        ("Flask_Login", "flask-login"),
        ("zope.interface", "zope-interface"),
        ("A-_.B", "a-b"),
    ],
)
def test_a_python_name_is_lower_case_with_one_dash_for_each_separator(
    name: str, normal: str
) -> None:
    assert manifests.python_name(name) == normal


@pytest.mark.parametrize(
    "path",
    [
        "package.json",
        "packages/ui/package.json",
        "pyproject.toml",
        "services/api/pyproject.toml",
        "requirements.txt",
        "requirements-dev.txt",
        "api/requirements_test.txt",
        "requirements/base.txt",
        "services/api/requirements/prod.txt",
    ],
)
def test_the_manifests_are_told_by_their_file_name_in_any_folder(path: str) -> None:
    assert manifests.is_manifest(path)
    assert not manifests.is_lock(path)


@pytest.mark.parametrize(
    "path",
    [
        "package-lock.json",
        "npm-shrinkwrap.json",
        "pnpm-lock.yaml",
        "apps/web/yarn.lock",
        "uv.lock",
        "poetry.lock",
    ],
)
def test_the_lock_files_are_told_by_their_file_name_in_any_folder(path: str) -> None:
    assert manifests.is_lock(path)
    assert not manifests.is_manifest(path)


@pytest.mark.parametrize(
    "path",
    [
        "package.json5",
        "my-package.json",
        "tsconfig.json",
        "requirements.md",
        "dev-requirements.txt",
        "requirements.txt.bak",
        "Cargo.lock",
        "src/package.json/index.ts",
    ],
)
def test_any_other_file_is_neither_and_holds_no_dependency(path: str) -> None:
    assert not manifests.is_manifest(path)
    assert not manifests.is_lock(path)
    assert manifests.declared(path, "{}") == {}
    assert manifests.locked(path, "{}") == {}


def test_a_package_json_gives_its_four_dependency_tables() -> None:
    found = manifests.declared("apps/web/package.json", json.dumps(PACKAGE))

    assert found == {
        (NPM, "react"): "^18.2.0, ^18.3.0",
        (NPM, "@scope/ui"): "workspace:*",
        (NPM, "jest"): "^29.0.0",
        (NPM, "react-dom"): ">=18",
        (NPM, "fsevents"): "2.3.3",
    }


def test_a_package_json_without_dependencies_gives_none() -> None:
    assert manifests.declared("package.json", '{"name": "shop", "dependencies": []}') == {}


def test_a_pyproject_gives_the_dependencies_of_every_table_that_declares_them() -> None:
    found = manifests.declared("pyproject.toml", PYPROJECT)

    assert found == {
        (PYTHON, "requests"): ">=2.31",
        (PYTHON, "typing-extensions"): "; python_version < '3.11'",
        (PYTHON, "rich"): "",
        (PYTHON, "sphinx"): "[extra]~=7.0",
        (PYTHON, "orjson"): "",
        (PYTHON, "pytest"): ">=8",
        (PYTHON, "ruff"): "==0.6.0",
        (PYTHON, "mypy"): ">=1.10",
        (PYTHON, "django"): '"^5.0"',
        (PYTHON, "httpx"): '{"extras": ["http2"], "version": "^0.27"}',
        (PYTHON, "black"): '"*"',
        (PYTHON, "coverage"): '"^7"',
    }


def test_a_pyproject_without_any_of_those_tables_gives_none() -> None:
    assert manifests.declared("pyproject.toml", '[project]\nname = "shop"\n') == {}
    assert manifests.declared("pyproject.toml", "tool = 1\nproject = []\n") == {}


def test_a_requirements_file_gives_each_requirement_that_starts_with_a_name() -> None:
    found = manifests.declared("requirements-dev.txt", REQUIREMENTS)

    assert found == {
        (PYTHON, "requests"): "==2.31.0",
        (PYTHON, "flask-login"): '>=0.6 ; python_version < "3.13"',
        (PYTHON, "uvicorn"): "[standard] @ https://example.com/uvicorn.whl",
        (PYTHON, "zope-interface"): "==6.0",
    }


@pytest.mark.parametrize(
    ("path", "text", "problem"),
    [
        ("package.json", "{not json", "package.json cannot be read: Expecting property name"),
        ("package.json", "[]", "package.json cannot be read: it does not hold one object"),
        ("pyproject.toml", "[project\n", "pyproject.toml cannot be read: "),
    ],
)
def test_a_manifest_that_does_not_parse_is_refused(path: str, text: str, problem: str) -> None:
    with pytest.raises(ValueError, match=problem.replace("[", r"\[")):
        manifests.declared(path, text)


def test_a_package_lock_gives_every_installed_package_with_its_versions() -> None:
    lock = {
        "name": "shop",
        "lockfileVersion": 3,
        "packages": {
            "": {"name": "shop", "dependencies": {"react": "^18.2.0"}},
            "node_modules/react": {"version": "18.2.0"},
            "node_modules/@scope/ui": {"resolved": "packages/ui", "link": True},
            "node_modules/jest/node_modules/ansi-styles": {"version": "5.2.0"},
            "node_modules/ansi-styles": {"version": "4.3.0"},
            "packages/ui": {"name": "@scope/ui", "version": "1.0.0"},
        },
    }

    assert manifests.locked("package-lock.json", json.dumps(lock)) == {
        (NPM, "react"): "18.2.0",
        (NPM, "@scope/ui"): "",
        (NPM, "ansi-styles"): "4.3.0, 5.2.0",
    }


def test_an_old_package_lock_gives_its_nested_dependencies() -> None:
    lock = {
        "lockfileVersion": 1,
        "dependencies": {
            "react": {"version": "16.0.0", "dependencies": {"loose-envify": {"version": "1.4.0"}}},
            "loose-envify": {"version": "1.3.0"},
        },
    }

    assert manifests.locked("npm-shrinkwrap.json", json.dumps(lock)) == {
        (NPM, "react"): "16.0.0",
        (NPM, "loose-envify"): "1.3.0, 1.4.0",
    }


def test_a_pnpm_lock_gives_the_packages_of_every_key_form() -> None:
    lock = (
        "lockfileVersion: '9.0'\n"
        "importers:\n  .:\n    dependencies:\n      react:\n        version: 18.2.0\n"
        "packages:\n"
        "  '@scope/ui@1.0.0':\n    resolution: {integrity: sha512-a}\n"
        "  react@18.2.0:\n    resolution: {integrity: sha512-b}\n"
        "  /old-form/2.0.0:\n    dev: false\n"
        "  /@scope/old/3.0.0:\n    dev: false\n"
        "  /react-dom@18.2.0(react@18.2.0):\n    dev: false\n"
        "  react@17.0.0:\n    resolution: {integrity: sha512-c}\n"
    )

    assert manifests.locked("pnpm-lock.yaml", lock) == {
        (NPM, "@scope/ui"): "1.0.0",
        (NPM, "react"): "17.0.0, 18.2.0",
        (NPM, "old-form"): "2.0.0",
        (NPM, "@scope/old"): "3.0.0",
        (NPM, "react-dom"): "18.2.0",
    }


def test_a_classic_yarn_lock_gives_each_entry_under_its_first_name() -> None:
    lock = (
        "# THIS IS AN AUTOGENERATED FILE. DO NOT EDIT THIS FILE DIRECTLY.\n"
        "# yarn lockfile v1\n\n\n"
        '"@babel/core@^7.0.0", "@babel/core@^7.1.0":\n'
        '  version "7.24.0"\n'
        '  resolved "https://registry.yarnpkg.com/@babel/core/-/core-7.24.0.tgz"\n'
        "  dependencies:\n"
        '    "@babel/types" "^7.24.0"\n\n'
        "left-pad@^1.3.0:\n"
        '  version "1.3.0"\n'
    )

    assert manifests.locked("yarn.lock", lock) == {
        (NPM, "@babel/core"): "7.24.0",
        (NPM, "left-pad"): "1.3.0",
    }


def test_a_modern_yarn_lock_gives_its_entries_and_not_its_own_version() -> None:
    lock = (
        "__metadata:\n  version: 8\n  cacheKey: 10c0\n\n"
        '"left-pad@npm:^1.3.0":\n'
        "  version: 1.3.0\n"
        '  resolution: "left-pad@npm:1.3.0"\n\n'
        '"@scope/ui@workspace:packages/ui, @scope/ui@workspace:*":\n'
        "  version: 0.0.0-use.local\n"
    )

    assert manifests.locked("yarn.lock", lock) == {
        (NPM, "left-pad"): "1.3.0",
        (NPM, "@scope/ui"): "0.0.0-use.local",
    }


@pytest.mark.parametrize("path", ["uv.lock", "services/api/poetry.lock"])
def test_a_python_lock_gives_each_package_under_its_normal_name(path: str) -> None:
    lock = (
        "version = 1\n\n"
        '[[package]]\nname = "Flask_Login"\nversion = "0.6.3"\n\n'
        '[[package]]\nname = "requests"\nversion = "2.31.0"\n'
        'source = { registry = "https://pypi.org/simple" }\n'
        '\n[[package]]\nversion = "9.9.9"\n'
    )

    assert manifests.locked(path, lock) == {
        (PYTHON, "flask-login"): "0.6.3",
        (PYTHON, "requests"): "2.31.0",
    }


@pytest.mark.parametrize(
    ("path", "text"),
    [
        ("package-lock.json", "{not json"),
        ("pnpm-lock.yaml", "packages: [unclosed\n"),
        ("pnpm-lock.yaml", ""),
        ("uv.lock", "[[package\n"),
    ],
)
def test_a_lock_file_that_does_not_parse_is_refused(path: str, text: str) -> None:
    with pytest.raises(ValueError, match=f"{path} cannot be read: "):
        manifests.locked(path, text)


def test_a_lock_file_without_packages_gives_none() -> None:
    assert manifests.locked("package-lock.json", '{"lockfileVersion": 3}') == {}
    assert manifests.locked("pnpm-lock.yaml", "lockfileVersion: '9.0'\n") == {}
    assert manifests.locked("yarn.lock", "# yarn lockfile v1\n") == {}
    assert manifests.locked("uv.lock", "version = 1\n") == {}


def test_merged_joins_the_versions_of_a_name_sorted_and_once() -> None:
    found = manifests.merged(
        [(NPM, "react", "18"), (PYTHON, "react", "1"), (NPM, "react", "17"), (NPM, "react", "18")]
    )

    assert found == {(NPM, "react"): "17, 18", (PYTHON, "react"): "1"}
