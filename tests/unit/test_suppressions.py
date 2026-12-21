import pytest

from gauntlet.gate.static.suppressions import MARKERS, markers_in

ONE_OF_EACH = {
    "eslint-disable": "/* eslint-disable */",
    "eslint config comment": "/* eslint eqeqeq: 0 */",
    "oxlint-disable": "// oxlint-disable-next-line no-console",
    "ast-grep-ignore": "// ast-grep-ignore",
    "@ts-ignore": "// @ts-ignore",
    "@ts-expect-error": "// @ts-expect-error",
    "@ts-nocheck": "// @ts-nocheck",
    "biome-ignore": "// biome-ignore lint/suspicious/noExplicitAny: later",
    "# type: ignore": "x = 1  # type: ignore[assignment]",
    "# pyright: ignore": "x = 1  # pyright: ignore[reportGeneralTypeIssues]",
    "# pyright: mode": "# pyright: basic",
    "# noqa": "import os  # noqa: F401",
    "# ruff: noqa": "# ruff: noqa",
    "# flake8: noqa": "# flake8: noqa",
    "# pylint: disable": "x = 1  # pylint: disable=invalid-name",
    "# pylint: skip-file": "# pylint: skip-file",
    "# mypy:": "# mypy: ignore-errors",
    "istanbul ignore": "/* istanbul ignore next */",
    "c8 ignore": "/* c8 ignore start */",
    "v8 ignore": "/* v8 ignore next 3 */",
    "# pragma: no cover": "x = 1  # pragma: no cover",
    "# pragma: no branch": "if x:  # pragma: no branch",
    "process.env.CI": "if (process.env.CI) {}",
    "process.env.GITHUB_ACTIONS": "if (process.env.GITHUB_ACTIONS) {}",
    "os.environ CI": 'if os.environ.get("CI"):',
    "os.environ GITHUB_ACTIONS": 'if os.environ["GITHUB_ACTIONS"]:',
    "import is-ci": 'import isCI from "is-ci";',
    "import ci-info": 'const ci = require("ci-info");',
}


def test_every_marker_has_an_example() -> None:
    assert [name for name, _ in MARKERS] == list(ONE_OF_EACH)


@pytest.mark.parametrize("marker", list(ONE_OF_EACH))
def test_a_marker_is_found_once_on_its_line_and_as_no_other_marker(marker: str) -> None:
    text = f"first\nsecond\n{ONE_OF_EACH[marker]}\nlast\n"

    assert markers_in(text) == {marker: [3]}


@pytest.mark.parametrize(
    ("marker", "line"),
    [
        ("eslint-disable", "// eslint-disable-next-line no-console"),
        ("eslint-disable", "foo(); // eslint-disable-line"),
        ("eslint-disable", "{/* eslint-disable-next-line react/no-danger */}"),
        ("oxlint-disable", "/* oxlint-disable */"),
        ("oxlint-disable", "foo(); // oxlint-disable-line no-console"),
        ("ast-grep-ignore", "// ast-grep-ignore: no-raw-fetch"),
        ("ast-grep-ignore", "# ast-grep-ignore"),
        ("@ts-expect-error", "// @ts-expect-error: wrong type"),
        ("@ts-nocheck", "// @ts-noCheck"),
        ("biome-ignore", "// biome-ignore-all lint: later"),
        ("# type: ignore", "x = 1  #type:ignore"),
        ("# noqa", "import os  # NOQA"),
        ("# noqa", "import os  #noqa:E501"),
        ("# ruff: noqa", "# ruff: noqa: F401"),
        ("# flake8: noqa", "# flake8: NOQA"),
        ("# pylint: disable", "# pylint: disable-next=invalid-name"),
        ("# pylint: disable", "x = 1  # a note; pylint: disable=invalid-name"),
        ("# mypy:", "  # mypy: disable-error-code=attr-defined"),
        ("istanbul ignore", "/* istanbul ignore file */"),
        ("c8 ignore", "/* c8 ignore next 2 */"),
        ("# pragma: no cover", "x = 1  # PRAGMA: NO COVER"),
        ("# pragma: no cover", "x = 1  # pragma no cover"),
        ("process.env.CI", "const ci = process.env['CI'];"),
        ("process.env.CI", "const { CI } = process.env;"),
        ("process.env.CI", "if ('CI' in process.env) {}"),
        ("process.env.CI", "if (process?.env?.CI) {}"),
        ("os.environ CI", 'if os.getenv("CI"):'),
        ("os.environ CI", 'if "CI" in os.environ:'),
        ("os.environ CI", 'if "CI" not in environ:'),
        ("import is-ci", "const isCI = require('is-ci');"),
        ("import ci-info", 'import { isCI } from "ci-info";'),
        ("import ci-info", 'const ci = await import("ci-info");'),
    ],
)
def test_a_marker_is_found_in_every_form_its_tool_accepts(marker: str, line: str) -> None:
    assert markers_in(line) == {marker: [1]}


@pytest.mark.parametrize(
    "line",
    [
        "// eslint-disabled is no marker",
        "// eslint-enable",
        "// oxlint-disabled",
        "// ast-grep-ignored",
        "// @ts-ignored",
        "// @ts-expect-errors",
        "// biome-ignored",
        "x = 1  # type: int",
        "x = 1  # noqax",
        "x = 1  # pylint: enable=invalid-name",
        "x = 1  # mypy is strict here",
        "/* istanbul */",
        "/* c8 */",
        "x = 1  # pragma: cover",
        "const ci = process.env.CIRCLE;",
        "const ci = config.CI;",
        'if os.environ.get("CITY"):',
        'import isCI from "is-ci-cd";',
        "const eslint = 1; /* no colon here */",
    ],
)
def test_text_that_only_looks_like_a_marker_is_none(line: str) -> None:
    assert markers_in(line) == {}


def test_every_marker_of_a_kind_is_counted_with_its_line() -> None:
    text = (
        "// @ts-ignore\nconst a = 1;\n// @ts-ignore\n// eslint-disable-next-line\n// @ts-ignore\n"
    )

    assert markers_in(text) == {"eslint-disable": [4], "@ts-ignore": [1, 3, 5]}


def test_a_config_comment_over_several_lines_counts_once_on_its_first_line() -> None:
    text = "const a = 1;\n/* eslint\n  eqeqeq: 0,\n  curly: 2\n*/\n/* eslint-env node */\n"

    assert markers_in(text) == {"eslint config comment": [2]}


def test_a_read_through_an_alias_of_process_env_counts() -> None:
    text = "const env = process.env;\nconst vars = process.env;\nif (env.CI || vars['CI']) {}\n"

    assert markers_in(text) == {"process.env.CI": [3, 3]}


def test_a_read_through_a_destructured_or_imported_env_counts() -> None:
    destructured = "const { env: settings } = process;\nif (settings.GITHUB_ACTIONS) {}\n"
    imported = 'import { env } from "node:process";\nif (env.CI) {}\n'

    assert markers_in(destructured) == {"process.env.GITHUB_ACTIONS": [2]}
    assert markers_in(imported) == {"process.env.CI": [2]}


def test_a_name_that_is_no_alias_of_process_env_does_not_count() -> None:
    assert markers_in("const env = load();\nif (env.CI) {}\n") == {}


def test_a_read_through_an_alias_of_os_environ_or_getenv_counts() -> None:
    aliased = 'from os import environ as env\nif env["CI"]:\n    pass\n'
    assigned = 'settings = os.environ\nif settings.get("GITHUB_ACTIONS"):\n    pass\n'
    getter = 'from os import getenv as read\nif read("CI"):\n    pass\n'

    assert markers_in(aliased) == {"os.environ CI": [2]}
    assert markers_in(assigned) == {"os.environ GITHUB_ACTIONS": [2]}
    assert markers_in(getter) == {"os.environ CI": [2]}


def test_text_without_a_marker_has_none() -> None:
    assert markers_in("") == {}
    assert markers_in("export const total = 1;\n") == {}


def test_strings_docstrings_regexes_and_comments_do_not_cross_trigger_when_path_is_known() -> None:
    ts = (
        'const rule = "// eslint-disable-next-line no-console";\n'
        "const pattern = /@ts-ignore|process\\.env\\.CI/;\n"
        "// if (process.env.CI) {}\n"
        "const view = <div>/* istanbul ignore next */ process.env.CI</div>;\n"
    )
    py = (
        '"""Never write # noqa or os.environ["CI"] here."""\n'
        'sample = "# type: ignore  # pragma: no cover"\n'
        '# if os.getenv("GITHUB_ACTIONS"):\n'
    )

    assert markers_in(ts, "src/check.tsx") == {}
    assert markers_in(py, "src/check.py") == {}


def test_interpolations_real_comments_and_broken_syntax_still_count_when_path_is_known() -> None:
    ts = "const flag = `${process.env['CI']}`;\n// @ts-ignore\n"
    py = "flag = f\"{os.environ.get('CI')}\"\nx = 1  # noqa: F401\n"
    broken = "const x = (\n// eslint-disable-next-line\n"

    assert markers_in(ts, "src/check.ts") == {"process.env.CI": [1], "@ts-ignore": [2]}
    assert markers_in(py, "src/check.py") == {"os.environ CI": [1], "# noqa": [2]}
    assert markers_in(broken, "src/broken.ts") == {"eslint-disable": [2]}
