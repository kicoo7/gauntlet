import json
from pathlib import Path
from typing import Any

import pytest

from gauntlet.setup.scan_scripts import KINDS, kinds_of
from tests.conftest import Repo, RunCli

PACKAGE = "package.json scripts"
NONE: dict[str, object] = {**{kind: [] for kind in KINDS}, "leftOut": {}}


@pytest.fixture(autouse=True)
def only_git_on_path(bin_dir: Path) -> Path:
    return bin_dir


def scripts(run_cli: RunCli, repo: Repo, files: dict[str, str]) -> dict[str, Any]:
    for name, text in files.items():
        repo.write(name, text)
    if files:
        repo.commit("Add the scripts")
    result = run_cli("init-scan", "--json", cwd=repo.root)
    assert result.code == 0, result.err
    return json.loads(result.out)["scripts"]


def package(**lines: str) -> str:
    return json.dumps({"name": "shop", "scripts": lines})


def named(found: list[dict[str, str]]) -> list[tuple[str, str]]:
    return [(script["path"], script["name"]) for script in found]


@pytest.mark.parametrize(
    ("line", "kinds"),
    [
        ("vitest run", ("test",)),
        ("jest --ci", ("test",)),
        ("npm test", ("test",)),
        ("npm run test:unit", ("test",)),
        ("uv run pytest -q", ("test",)),
        ("python -m pytest tests/", ("test",)),
        ("node_modules/.bin/jest", ("test",)),
        ("pytest -k add", ("test",)),
        ("playwright test", ("test",)),
        ("NODE_ENV=test mocha", ("test",)),
        ("eslint .", ("lint",)),
        ("npx oxlint", ("lint",)),
        ("ruff check .", ("lint",)),
        ("biome lint src", ("lint",)),
        ("tsc --noEmit", ("types",)),
        ("npx tsc -p .", ("types",)),
        ("pyright", ("types",)),
        ("uv run mypy src", ("types",)),
        ("vitest run --coverage", ("test", "coverage")),
        ("pytest --cov=src", ("test", "coverage")),
        ("c8 mocha", ("test", "coverage")),
        ("coverage run -m pytest", ("test", "coverage")),
        ("vitest bench", ("test", "bench")),
        ("npm start", ("start",)),
        ("npm run dev", ("start",)),
        ("next dev", ("start",)),
        ("vite preview", ("start",)),
        ("nodemon server.js", ("start",)),
        ("uvicorn shop.app:app --reload", ("start",)),
        ("python manage.py runserver", ("start",)),
        ("gunicorn shop.wsgi", ("start",)),
        ("pytest --benchmark-only", ("test", "bench")),
        ("eslint . && tsc --noEmit", ("lint", "types")),
        ("cd web && npm run lint", ("lint",)),
        ("npm run lint; npm test", ("test", "lint")),
        ("ruff format .", ()),
        ("ruff format --check . && ruff check .", ("lint",)),
        ("prettier --write .", ()),
        ("npm ci", ()),
        ("npm install", ()),
        ("npm i vitest", ()),
        ("pnpm add -D jest", ()),
        ("pip install pytest ruff", ()),
        ("uv pip install pytest", ()),
        ("uv sync", ()),
        ('echo "run the test with npm test"', ()),
        ("printf 'lint\\n'", ()),
        ("export CI=test", ()),
        ("node server.js", ()),
        ("lint-staged", ()),
        ("", ()),
    ],
)
def test_a_command_line_is_judged_by_the_programs_and_script_names_it_holds(
    line: str, kinds: tuple[str, ...]
) -> None:
    assert kinds_of(line) == kinds


def test_a_javascript_repository_names_its_test_script(js_repo: Repo, run_cli: RunCli) -> None:
    found = scripts(run_cli, js_repo, {})

    assert found == {
        "test": [
            {"name": "test", "command": "vitest run", "path": "package.json", "source": PACKAGE}
        ],
        "lint": [],
        "types": [],
        "coverage": [],
        "bench": [],
        "start": [],
        "leftOut": {},
    }


def test_a_python_repository_without_scripts_has_an_empty_list_for_each_kind(
    python_repo: Repo, run_cli: RunCli
) -> None:
    assert scripts(run_cli, python_repo, {}) == NONE


def test_two_test_scripts_are_both_reported_and_none_is_chosen(
    js_repo: Repo, run_cli: RunCli
) -> None:
    found = scripts(
        run_cli, js_repo, {"package.json": package(test="vitest run", **{"test:unit": "jest"})}
    )

    assert found["test"] == [
        {"name": "test", "command": "vitest run", "path": "package.json", "source": PACKAGE},
        {"name": "test:unit", "command": "jest", "path": "package.json", "source": PACKAGE},
    ]


def test_package_scripts_are_sorted_into_the_kinds_by_name_and_by_command(
    js_repo: Repo, run_cli: RunCli
) -> None:
    lines = {
        "test": "vitest run",
        "lint": "eslint .",
        "typecheck": "tsc --noEmit",
        "coverage": "vitest run --coverage",
        "bench": "vitest bench",
        "check": "npm run lint && npm run typecheck",
        "verify": "node scripts/verify.js",
        "unit-tests": "node --test",
        "format": "prettier --write .",
        "build": "vite build",
        "start": "node server.js",
    }

    found = scripts(run_cli, js_repo, {"package.json": package(**lines)})

    assert {kind: [script["name"] for script in found[kind]] for kind in KINDS} == {
        "test": ["test", "coverage", "bench", "unit-tests"],
        "lint": ["lint", "check"],
        "types": ["typecheck", "check"],
        "coverage": ["coverage"],
        "bench": ["bench"],
        "start": ["start"],
    }


def test_a_script_that_only_prints_is_no_candidate_whatever_its_name(
    js_repo: Repo, run_cli: RunCli
) -> None:
    lines = {
        "test": 'echo "Error: no test specified" && exit 1',
        "lint": "echo lint; true",
        "typecheck": ":",
    }

    found = scripts(run_cli, js_repo, {"package.json": package(**lines)})

    assert found == NONE


def test_the_scripts_of_a_nested_package_come_after_the_ones_of_the_root(
    js_repo: Repo, run_cli: RunCli
) -> None:
    found = scripts(
        run_cli,
        js_repo,
        {
            "packages/cart/package.json": package(test="jest"),
            "apps/web/package.json": package(test="playwright test", lint="next lint"),
        },
    )

    assert named(found["test"]) == [
        ("package.json", "test"),
        ("apps/web/package.json", "test"),
        ("packages/cart/package.json", "test"),
    ]
    assert named(found["lint"]) == [("apps/web/package.json", "lint")]


def test_a_package_json_with_no_usable_scripts_gives_none(js_repo: Repo, run_cli: RunCli) -> None:
    files = {
        "package.json": '{"name": "shop", "scripts": {"test": 5, "lint": null}}',
        "apps/web/package.json": '{"name": "web", "scripts": ["test"]}',
        "apps/api/package.json": '["test"]',
    }

    assert scripts(run_cli, js_repo, files) == NONE


def test_the_tool_tables_of_pyproject_toml_each_give_a_candidate(
    python_repo: Repo, run_cli: RunCli
) -> None:
    pyproject = (
        '[project]\nname = "shop"\n'
        '[tool.pytest.ini_options]\naddopts = "-q"\n'
        "[tool.ruff]\nline-length = 100\n"
        "[tool.mypy]\nstrict = true\n"
        '[tool.pyright]\ninclude = ["src"]\n'
        "[tool.coverage.run]\nbranch = true\n"
        "[tool.black]\nline-length = 100\n"
    )

    found = scripts(run_cli, python_repo, {"pyproject.toml": pyproject})

    def table(name: str, command: str) -> dict[str, str]:
        return {
            "name": name,
            "command": command,
            "path": "pyproject.toml",
            "source": f"pyproject.toml [tool.{name}]",
        }

    assert found == {
        "test": [table("pytest", "pytest")],
        "lint": [table("ruff", "ruff check")],
        "types": [table("mypy", "mypy"), table("pyright", "pyright")],
        "coverage": [table("coverage", "coverage run")],
        "bench": [],
        "start": [],
        "leftOut": {},
    }


def test_the_task_tables_of_pyproject_toml_give_their_commands(
    python_repo: Repo, run_cli: RunCli
) -> None:
    pyproject = (
        '[project]\nname = "shop"\n'
        '[tool.poe.tasks]\ntest = "pytest -x"\nfmt = "ruff format ."\n'
        'check = ["ruff check .", "pyright"]\ncov = {cmd = "pytest --cov=src"}\n'
        'docs = {script = "docs:build"}\nnothing = 5\n'
        '[tool.pdm.scripts]\nlint = {shell = "ruff check src"}\n'
        '[tool.taskipy.tasks]\ntypes = "mypy src"\n'
        '[tool.hatch.envs.default.scripts]\nbench = "pytest --benchmark-only"\n'
        '[tool.hatch.envs.docs.scripts]\nbuild = "mkdocs build"\n'
    )

    found = scripts(run_cli, python_repo, {"pyproject.toml": pyproject})

    assert [(script["name"], script["command"], script["source"]) for script in found["test"]] == [
        ("test", "pytest -x", "pyproject.toml [tool.poe.tasks]"),
        ("cov", "pytest --cov=src", "pyproject.toml [tool.poe.tasks]"),
        ("bench", "pytest --benchmark-only", "pyproject.toml [tool.hatch.envs.default.scripts]"),
    ]
    assert [(script["name"], script["command"], script["source"]) for script in found["lint"]] == [
        ("check", "ruff check . && pyright", "pyproject.toml [tool.poe.tasks]"),
        ("lint", "ruff check src", "pyproject.toml [tool.pdm.scripts]"),
    ]
    assert [(script["name"], script["command"]) for script in found["types"]] == [
        ("check", "ruff check . && pyright"),
        ("types", "mypy src"),
    ]
    assert [script["name"] for script in found["coverage"]] == ["cov"]
    assert [script["name"] for script in found["bench"]] == ["bench"]


MAKEFILE = """\
.PHONY: test lint
PY := python
URL = https://example.com/a:b

test: deps
\t@$(PY) -m pytest tests/

lint:
\truff check .
\t-ruff format --check .

deps:
\tuv sync

all: test lint
"""


def test_the_targets_of_a_makefile_give_their_recipes(python_repo: Repo, run_cli: RunCli) -> None:
    found = scripts(run_cli, python_repo, {"Makefile": MAKEFILE})

    def target(name: str, command: str) -> dict[str, str]:
        return {"name": name, "command": command, "path": "Makefile", "source": "Makefile target"}

    assert found["test"] == [
        target("test", "$(PY) -m pytest tests/"),
        target("all", "all: test lint"),
    ]
    assert found["lint"] == [
        target("lint", "ruff check .\nruff format --check ."),
        target("all", "all: test lint"),
    ]
    assert found["types"] == []


JUSTFILE = """\
set shell := ["bash", "-c"]

# run the tests
test *args:
    uv run pytest {{args}}

types:
    @uv run pyright

fmt:
    uv run ruff format .
"""


def test_the_recipes_of_a_justfile_give_their_commands(python_repo: Repo, run_cli: RunCli) -> None:
    found = scripts(run_cli, python_repo, {"justfile": JUSTFILE})

    assert found["test"] == [
        {
            "name": "test",
            "command": "uv run pytest {{args}}",
            "path": "justfile",
            "source": "justfile recipe",
        }
    ]
    assert found["types"] == [
        {
            "name": "types",
            "command": "uv run pyright",
            "path": "justfile",
            "source": "justfile recipe",
        }
    ]
    assert found["lint"] == []


WORKFLOW = """\
name: CI
on: [push]
jobs:
  test:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v4
      - run: npm ci
      - name: Unit tests
        run: |
          # the tests
          npm test -- --coverage
          npx tsc --noEmit
      - name: Lint
        run: npm run lint
        env:
          NPM_TOKEN: ${{ secrets.NPM_TOKEN }}
"""


def test_the_steps_of_a_github_workflow_give_one_candidate_for_each_command_line(
    js_repo: Repo, run_cli: RunCli
) -> None:
    found = scripts(
        run_cli, js_repo, {".github/workflows/ci.yml": WORKFLOW, "package.json": package()}
    )

    def step(name: str, command: str) -> dict[str, str]:
        return {
            "name": name,
            "command": command,
            "path": ".github/workflows/ci.yml",
            "source": "CI step",
        }

    assert found == {
        "test": [step("jobs.test.steps[2]: Unit tests", "npm test -- --coverage")],
        "lint": [step("jobs.test.steps[3]: Lint", "npm run lint")],
        "types": [step("jobs.test.steps[2]: Unit tests", "npx tsc --noEmit")],
        "coverage": [step("jobs.test.steps[2]: Unit tests", "npm test -- --coverage")],
        "bench": [],
        "start": [],
        "leftOut": {},
    }


def test_the_steps_of_other_ci_files_are_read_and_come_after_the_scripts(
    python_repo: Repo, run_cli: RunCli
) -> None:
    files = {
        ".gitlab-ci.yml": "unit:\n  script:\n    - pip install -e .\n    - tox -e py312\n",
        ".circleci/config.yml": (
            "jobs:\n  build:\n    steps:\n      - run:\n          name: Tests\n"
            "          command: pytest -k add\n      - run: pip install pytest\n"
        ),
        "azure-pipelines.yml": "steps:\n  - script: pytest\n",
        "docs/ci.yml": "steps:\n  - run: pytest\n",
        "Makefile": "test:\n\tpytest\n",
    }

    found = scripts(run_cli, python_repo, files)

    assert [(script["path"], script["name"], script["command"]) for script in found["test"]] == [
        ("Makefile", "test", "pytest"),
        (".gitlab-ci.yml", "unit", "tox -e py312"),
        ("azure-pipelines.yml", "steps[0]", "pytest"),
        (".circleci/config.yml", "jobs.build.steps[0].run: Tests", "pytest -k add"),
    ]


def test_a_makefile_and_a_document_in_the_workflow_folder_are_not_read_as_ci_files(
    python_repo: Repo, run_cli: RunCli
) -> None:
    python_repo.write("Makefile", MAKEFILE)
    python_repo.write(".github/workflows/README.md", "run: pytest\n")
    python_repo.write("turbo.json", '{"tasks": {"test": {"command": "pytest"}}}\n')
    python_repo.commit("Add a Makefile and notes")

    result = run_cli("init-scan", "--json", cwd=python_repo.root)

    found = json.loads(result.out)
    assert [script["path"] for script in found["scripts"]["test"]] == ["Makefile", "Makefile"]
    assert found["unread"] == []


def test_a_ci_file_that_does_not_parse_gives_no_step_and_is_named_as_unread(
    js_repo: Repo, run_cli: RunCli
) -> None:
    js_repo.write(".github/workflows/ci.yml", "jobs: [\n")
    js_repo.commit("Break the workflow")

    result = run_cli("init-scan", "--json", cwd=js_repo.root)

    found = json.loads(result.out)
    assert result.code == 0
    assert [script["path"] for script in found["scripts"]["test"]] == ["package.json"]
    assert [entry["path"] for entry in found["unread"]] == [".github/workflows/ci.yml"]
    assert found["unread"][0]["reason"].startswith("it does not parse: ")
    assert result.next_lines[0].endswith("; 1 file could not be read, 'unread' lists them")


def test_a_credential_in_a_command_line_is_hidden(js_repo: Repo, run_cli: RunCli) -> None:
    token = "ghp_" + "a1B2" * 9
    files = {"package.json": package(test=f"GITHUB_TOKEN={token} vitest run")}

    found = scripts(run_cli, js_repo, files)

    assert found["test"][0]["command"] == "GITHUB_TOKEN=[redacted] vitest run"


def test_a_command_that_sets_an_environment_variable_is_listed_as_it_is_written(
    js_repo: Repo, run_cli: RunCli
) -> None:
    files = {
        "package.json": package(
            test="cross-env NODE_ENV=test jest", **{"test:utc": "TZ=UTC vitest run"}
        ),
        ".github/workflows/ci.yml": WORKFLOW.replace("npx tsc", "NODE_ENV=test npx tsc"),
    }

    found = scripts(run_cli, js_repo, files)

    assert [script["command"] for script in found["test"][:2]] == [
        "cross-env NODE_ENV=test jest",
        "TZ=UTC vitest run",
    ]
    assert found["types"][-1]["command"] == "NODE_ENV=test npx tsc --noEmit"


BOMB = "a0: &a0 [{run: pytest}]\n" + "".join(
    f"a{level}: &a{level} [*a{level - 1}, *a{level - 1}]\n" for level in range(1, 17)
)


def test_a_ci_file_whose_aliases_repeat_one_step_many_times_gives_that_step_once(
    python_repo: Repo, run_cli: RunCli
) -> None:
    found = scripts(run_cli, python_repo, {".gitlab-ci.yml": BOMB})

    assert [(script["name"], script["command"]) for script in found["test"]] == [
        ("a0[0]", "pytest")
    ]
    assert found["leftOut"] == {}


def test_a_step_that_two_jobs_take_from_one_anchor_is_listed_for_each_job(
    python_repo: Repo, run_cli: RunCli
) -> None:
    ci = (
        ".tests: &tests\n  script: [pytest -q]\n"
        "unit:\n  <<: *tests\n  stage: test\n"
        "nightly:\n  <<: *tests\n  stage: nightly\n"
    )

    found = scripts(run_cli, python_repo, {".gitlab-ci.yml": ci})

    assert [script["name"] for script in found["test"]] == [".tests", "unit", "nightly"]


@pytest.mark.parametrize(
    ("name", "kind"),
    [
        ("type-check", "types"),
        ("check-types", "types"),
        ("Type-Check", "types"),
        ("Test", "test"),
        ("LINT:CSS", "lint"),
    ],
)
def test_a_script_name_is_read_whatever_its_case_and_with_a_hyphen_in_it(
    js_repo: Repo, run_cli: RunCli, name: str, kind: str
) -> None:
    found = scripts(run_cli, js_repo, {"package.json": package(**{name: "node scripts/run.js"})})

    assert [script["name"] for script in found[kind]] == [name]


def test_the_scripts_that_start_the_app_are_candidates_of_their_own_kind(
    js_repo: Repo, run_cli: RunCli
) -> None:
    lines = {
        "test": "vitest run",
        "dev": "next dev",
        "start": "next start",
        "serve:docs": "vitepress serve docs",
        "storybook": "storybook dev -p 6006",
        "build": "next build",
    }

    found = scripts(run_cli, js_repo, {"package.json": package(**lines)})

    assert [script["name"] for script in found["start"]] == [
        "dev",
        "start",
        "serve:docs",
        "storybook",
    ]
    assert [script["name"] for script in found["test"]] == ["test"]


@pytest.mark.parametrize(
    ("name", "line"),
    [
        ("test:watch", "vitest"),
        ("test", "jest --watch"),
        ("test", "jest --watchAll"),
        ("test", "vitest watch"),
        ("test", "vitest --watch"),
        ("test", "vitest dev"),
        ("test", "vitest -w"),
        ("test", "node_modules/.bin/vitest watch"),
        ("test", "Vitest watch"),
        ("test", "ava -w"),
        ("test", "webpack -w"),
        ("test", "rollup -c -w"),
        ("test", "nx watch --all -- nx test"),
        ("test", "onchange src -- jest"),
        ("test", "watchexec jest"),
        ("test", "tsc-watch --onSuccess jest"),
        ("test", "npm-watch test"),
        ("test", "npx mocha --exit -w"),
        ("test", "npm test -- --watch"),
        ("test", "jest --WatchAll=true"),
        ("test", "turbo watch test"),
        ("test", "tsx watch scripts/test.ts"),
        ("test", "nodemon --exec jest"),
        ("test", "node_modules/.bin/chokidar src -c jest"),
        ("test", 'concurrently "tsc -w" "jest"'),
        ("typecheck", "tsc --noEmit --watch"),
        ("typecheck", "tsc -w && jest"),
        ("typecheck", "tsc --noEmit\nvue-tsc -w"),
        ("watch", "tsc --noEmit"),
        ("lint:watch", "eslint ."),
        ("WATCH:types", "tsc --noEmit"),
    ],
)
def test_a_script_that_watches_for_changes_is_no_candidate_for_a_check(
    js_repo: Repo, run_cli: RunCli, name: str, line: str
) -> None:
    found = scripts(run_cli, js_repo, {"package.json": package(**{name: line})})

    assert {**found, "start": []} == NONE


def test_a_watch_script_whose_command_starts_something_is_only_a_start_candidate(
    js_repo: Repo, run_cli: RunCli
) -> None:
    lines = {"test:dev": "vitest dev", "test:loop": "nodemon --exec jest"}

    found = scripts(run_cli, js_repo, {"package.json": package(**lines)})

    assert [script["name"] for script in found["start"]] == ["test:dev", "test:loop"]
    assert found["test"] == []


@pytest.mark.parametrize(
    ("name", "line", "kind"),
    [
        ("test", "jest packages/watch", "test"),
        ("test", "jest src/nodemon", "test"),
        ("test", "jest src/bin/nodemon", "test"),
        ("test", "vitest run watch", "test"),
        ("test", "tsc --noEmit && npm test -w web", "test"),
        ("test:watch-service", "jest", "test"),
        ("test:watcher", "jest", "test"),
        ("test.watch", "jest", "test"),
        ("test", "jest -w 4", "test"),
        ("test", "npm test -w packages/web", "test"),
        ("test", "pnpm -w vitest run", "test"),
        ("test", "jest --no-watch", "test"),
        ("test", "jest watch", "test"),
        ("test", "tsx scripts/test.ts watch", "test"),
        ("lint", "eslint . -w", "lint"),
        ("typecheck", "tsc --noEmit --watch=false", "types"),
    ],
)
def test_a_path_a_script_name_or_another_program_s_w_does_not_make_a_script_a_watch_script(
    js_repo: Repo, run_cli: RunCli, name: str, line: str, kind: str
) -> None:
    found = scripts(run_cli, js_repo, {"package.json": package(**{name: line})})

    assert [(script["name"], script["command"]) for script in found[kind]] == [(name, line)]


def test_a_script_that_watches_for_changes_can_still_start_the_app(
    js_repo: Repo, run_cli: RunCli
) -> None:
    lines = {"dev": "nodemon --watch src server.js", "test": "jest --watchAll=false --watch=FALSE"}

    found = scripts(run_cli, js_repo, {"package.json": package(**lines)})

    assert [script["name"] for script in found["start"]] == ["dev"]
    assert [script["name"] for script in found["test"]] == ["test"]


@pytest.mark.parametrize(
    "line",
    [
        "vitest",
        "vitest --coverage",
        "npm run build && npx vitest",
        "pnpm run --run vitest",
        "CI=false vitest",
        "CI= vitest",
        "MOCK_CI=true vitest",
        "vitest related src/cart.ts",
        "node_modules/.bin/vitest",
    ],
)
def test_vitest_without_run_stays_a_test_candidate_with_a_note_about_watching(
    js_repo: Repo, run_cli: RunCli, line: str
) -> None:
    found = scripts(run_cli, js_repo, {"package.json": package(test=line)})

    assert found["test"] == [
        {
            "name": "test",
            "command": line,
            "path": "package.json",
            "source": PACKAGE,
            "note": (
                "vitest watches for changes when a terminal is attached: add --run to run it once"
            ),
        }
    ]


@pytest.mark.parametrize(
    "line",
    [
        "vitest run",
        "vitest --run",
        "npx vitest related --run src",
        "vitest --no-watch",
        "vitest --watch=false",
        "Vitest --Watch=False",
        "cross-env CI=true vitest",
        "CI=1 vitest --coverage",
        "jest packages/vitest",
    ],
)
def test_vitest_that_runs_once_has_no_note(js_repo: Repo, run_cli: RunCli, line: str) -> None:
    found = scripts(run_cli, js_repo, {"package.json": package(test=line)})

    assert "note" not in found["test"][0]


TOOLS = '[project]\nname = "{}"\n[tool.pytest.ini_options]\naddopts = "-q"\n[tool.ruff]\n'


def test_with_a_uv_lock_the_tool_tables_of_pyproject_toml_give_commands_that_uv_runs(
    python_repo: Repo, run_cli: RunCli
) -> None:
    files = {
        "pyproject.toml": TOOLS.format("shop"),
        "uv.lock": "version = 1\n",
        "services/api/pyproject.toml": TOOLS.format("api"),
    }

    found = scripts(run_cli, python_repo, files)

    assert [(script["path"], script["command"]) for script in found["test"]] == [
        ("pyproject.toml", "uv run pytest"),
        ("services/api/pyproject.toml", "uv run pytest"),
    ]
    assert [script["command"] for script in found["lint"]] == ["uv run ruff check"] * 2


def test_a_uv_lock_in_another_folder_does_not_put_uv_in_front(
    python_repo: Repo, run_cli: RunCli
) -> None:
    files = {
        "pyproject.toml": TOOLS.format("shop"),
        "services/api/uv.lock": "version = 1\n",
        "services/api/pyproject.toml": TOOLS.format("api"),
        "services/worker/pyproject.toml": TOOLS.format("worker"),
    }

    found = scripts(run_cli, python_repo, files)

    assert [(script["path"], script["command"]) for script in found["test"]] == [
        ("pyproject.toml", "pytest"),
        ("services/api/pyproject.toml", "uv run pytest"),
        ("services/worker/pyproject.toml", "pytest"),
    ]


@pytest.mark.parametrize(
    ("scripted", "said"),
    [(20, "1 script candidate was left out"), (22, "3 script candidates were left out")],
)
def test_a_kind_lists_its_first_20_candidates_and_counts_the_ones_left_out(
    js_repo: Repo, run_cli: RunCli, scripted: int, said: str
) -> None:
    lines = {f"test:part{number:02}": f"vitest run part{number:02}" for number in range(scripted)}
    files = {"package.json": package(lint="oxlint", **lines), ".github/workflows/ci.yml": WORKFLOW}
    for name, text in files.items():
        js_repo.write(name, text)
    js_repo.commit("Add many scripts")

    result = run_cli("init-scan", "--json", cwd=js_repo.root)

    found = json.loads(result.out)["scripts"]
    assert [script["name"] for script in found["test"]] == sorted(lines)[:20]
    assert [script["name"] for script in found["lint"]] == ["lint", "jobs.test.steps[3]: Lint"]
    assert found["leftOut"] == {"test": scripted - 19}
    assert f"; {said}, scripts.leftOut counts them by kind" in result.next_lines[0]


def test_a_kind_with_exactly_20_candidates_leaves_none_out(js_repo: Repo, run_cli: RunCli) -> None:
    lines = {f"test:part{number:02}": f"vitest run part{number:02}" for number in range(20)}

    result = run_cli("init-scan", "--json", cwd=js_repo.root)
    found = scripts(run_cli, js_repo, {"package.json": package(**lines)})

    assert (len(found["test"]), found["leftOut"]) == (20, {})
    assert "left out" not in result.next_lines[0]


def test_the_next_step_says_so_when_no_test_command_was_found(repo: Repo, run_cli: RunCli) -> None:
    result = run_cli("init-scan", "--json", cwd=repo.root)

    notice = (
        "; no test command was found in a script, a tool table or a CI step: look for the "
        "tests another way, and when there are none tell the user that this repository has no "
        "test suite and set up the other checks without one"
    )
    said = notice in result.next_lines[0]
    assert result.code == 0
    assert said == (json.loads(result.out)["scripts"]["test"] == [])
    assert said == (repo.source.endswith(".py"))
