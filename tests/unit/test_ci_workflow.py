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


GATE_WORKFLOW = Path(__file__).parents[2] / ".github/workflows/gauntlet-gate.yml"


def gate_workflow() -> dict[Any, Any]:
    loaded = yaml.safe_load(GATE_WORKFLOW.read_text(encoding="utf-8"))
    assert isinstance(loaded, dict)
    return cast(dict[Any, Any], loaded)


def test_s622_gauntlet_gate_workflow_has_isolated_concurrency_and_zero_script_injection() -> None:
    ci_doc = workflow()
    assert triggers(ci_doc)["pull_request"] is None
    assert ci_doc["concurrency"] == {
        "group": "ci-${{ github.ref }}",
        "cancel-in-progress": True,
    }

    doc = gate_workflow()
    found = triggers(doc)
    assert list(found) == ["pull_request"]
    assert found["pull_request"] == {
        "types": ["opened", "synchronize", "reopened", "labeled", "unlabeled"]
    }
    assert doc["permissions"] == {"contents": "read"}
    assert doc["concurrency"] == {
        "group": "gauntlet-gate-${{ github.ref }}",
        "cancel-in-progress": True,
    }

    assert list(doc["jobs"]) == ["gauntlet-gate"]
    job = doc["jobs"]["gauntlet-gate"]
    assert job["runs-on"] == "ubuntu-latest"
    assert job["timeout-minutes"] >= 50

    raw_steps = job["steps"]
    assert isinstance(raw_steps, list)
    job_steps = cast(list[dict[str, Any]], raw_steps)
    assert job_steps[0]["uses"] == "actions/checkout@v7"
    assert job_steps[0]["with"] == {
        "ref": "${{ github.event.pull_request.head.sha }}",
        "fetch-depth": 0,
    }
    assert job_steps[1]["uses"] == "astral-sh/setup-uv@v10.4.2"
    assert job_steps[1]["with"]["python-version"] == "3.12"
    assert job_steps[2]["run"] == "uv sync --frozen"

    gate_step = job_steps[3]
    env = gate_step["env"]
    assert env["BASE_SHA"] == "${{ github.event.pull_request.base.sha }}"
    assert "github.event.pull_request.labels.*.name" in env["PR_LABELS"]
    assert env["GAUNTLET_CI_ACTOR"] == "${{ github.event.pull_request.user.login }}"

    for step in job_steps:
        if "run" in step:
            assert "${{" not in step["run"], f"expression interpolation in run: {step['run']}"

    run_script = gate_step["run"]
    assert "gauntlet:waive-" in run_script
    assert "--waive" in run_script
    assert "gauntlet:part-" in run_script
    assert "--part" in run_script
    assert (
        'uv run --no-sync gauntlet-next gate --ci --base "$BASE_SHA" "${EXTRA_ARGS[@]}"'
        in run_script
    )
    assert all("continue-on-error" not in step for step in job_steps)
