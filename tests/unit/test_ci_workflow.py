from pathlib import Path
from typing import Any, cast

import yaml

WORKFLOW = Path(__file__).parents[2] / ".github/workflows/ci.yml"


def workflow() -> dict[Any, Any]:
    loaded = yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))
    assert isinstance(loaded, dict)
    return cast(dict[Any, Any], loaded)


def triggers(document: dict[Any, Any]) -> dict[str, Any]:
    """PyYAML reads a bare `on` key as the boolean True."""
    found = document["on"] if "on" in document else document[True]
    assert isinstance(found, dict)
    return cast(dict[str, Any], found)


def steps() -> list[dict[str, Any]]:
    found = workflow()["jobs"]["ci"]["steps"]
    assert isinstance(found, list)
    return cast(list[dict[str, Any]], found)


def test_s1_workflow_is_yaml_with_one_job_ci_on_ubuntu_latest() -> None:
    document = workflow()

    assert list(document["jobs"]) == ["ci"]
    assert document["jobs"]["ci"]["runs-on"] == "ubuntu-latest"


def test_s2_runs_on_every_pull_request_and_on_pushes_to_main_only() -> None:
    found = triggers(workflow())

    assert sorted(found) == ["pull_request", "push"]
    assert found["pull_request"] is None
    assert found["push"] == {"branches": ["main"]}


def test_s3_read_only_permissions_and_install_from_the_lock_file() -> None:
    assert workflow()["permissions"] == {"contents": "read"}
    found = steps()

    assert found[0]["uses"] == "actions/checkout@v7"
    assert found[1]["uses"] == "astral-sh/setup-uv@v10.4.2"
    assert found[1]["with"]["python-version"] == "3.12"
    assert found[2]["run"] == "uv sync --frozen"


def test_s4_runs_lint_format_types_and_tests_in_that_order() -> None:
    found = steps()
    commands = [step["run"] for step in found if "run" in step]

    assert commands[commands.index("uv sync --frozen") + 1 :] == [
        "uv run --no-sync ruff check src tests",
        "uv run --no-sync ruff format --check src tests",
        "uv run --no-sync pyright",
        "uv run --no-sync vulture",
        "uv run --no-sync deptry .",
        "uv run --no-sync pytest -q -n auto",
    ]
    assert all("continue-on-error" not in step for step in found)
