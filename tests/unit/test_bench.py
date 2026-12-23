import json
import shlex
from collections.abc import Mapping

import pytest

from gauntlet.core.config import Metric
from gauntlet.gate import bench
from tests.conftest import Repo, RunCli
from tests.stories import checks, only, publish, story
from tests.tools import settings

BUNDLE = {"bundle": {"max": 200, "unit": "kB"}}
CART = "export const total = 0;\n"


def printing(*lines: str) -> str:
    """A bench command that prints these lines on stdout."""
    return "; ".join(f"echo {shlex.quote(line)}" for line in lines)


def configured(repo: Repo, command: str, metrics: Mapping[str, object] | None = None) -> None:
    publish(repo, settings(bench={"command": command, "metrics": metrics or BUNDLE}))
    story(repo, {"src/cart.ts": CART})


def test_scenario_a_bundle_over_its_budget_fails_with_the_delta(
    js_repo: Repo, run_cli: RunCli
) -> None:
    configured(js_repo, printing('{"bundle": 230}'))

    result = run_cli("gate", "--json", cwd=js_repo.root)

    found = checks(result)
    assert result.code == 1
    assert [name for name, check in found.items() if check["status"] == "fail"] == ["bench"]
    assert found["bench"] == {
        "name": "bench",
        "status": "fail",
        "detail": "bundle: 230 kB, budget 200 kB (+30 kB, +15%)",
        "metrics": [{"name": "bundle", "max": 200.0, "unit": "kB", "value": 230, "delta": 30.0}],
    }
    assert "failing 'bench' check in product code" in result.next_lines[0]


def test_metrics_within_their_budget_pass(js_repo: Repo, run_cli: RunCli) -> None:
    metrics = {**BUNDLE, "startup": {"max": 1.5, "unit": "s"}, "requests": {"max": 3}}
    configured(js_repo, printing('{"bundle": 200, "startup": 0.25, "requests": 3}'), metrics)

    result = only(run_cli, js_repo, "bench")

    assert result.code == 0
    assert result.out == (
        "PASS bench: 3 metrics within budget: bundle 200 kB of 200 kB, startup 0.25 s of 1.5 s, "
        "requests 3 of 3\n"
    )


def test_every_metric_over_budget_is_named(js_repo: Repo, run_cli: RunCli) -> None:
    metrics = {**BUNDLE, "latency": {"max": 50, "unit": "ms"}}
    configured(js_repo, printing('{"bundle": 201.5, "latency": 75}'), metrics)

    result = only(run_cli, js_repo, "bench")

    assert result.out == (
        "FAIL bench: bundle: 201.5 kB, budget 200 kB (+1.5 kB, +1%); "
        "latency: 75 ms, budget 50 ms (+25 ms, +50%)\n"
    )


def test_a_metric_the_output_lacks_fails(js_repo: Repo, run_cli: RunCli) -> None:
    metrics = {**BUNDLE, "latency": {"max": 50, "unit": "ms"}}
    configured(js_repo, printing('{"bundle": 100}'), metrics)

    result = only(run_cli, js_repo, "bench", "--json")

    assert checks(result)["bench"]["detail"] == "latency: missing from the output"
    assert checks(result)["bench"]["metrics"] == [
        {"name": "bundle", "max": 200.0, "unit": "kB", "value": 100, "delta": -100.0},
        {"name": "latency", "max": 50.0, "unit": "ms", "value": None},
    ]


@pytest.mark.parametrize("value", ['"230"', "true", "[1]", "null"])
def test_a_metric_that_is_no_number_fails(js_repo: Repo, run_cli: RunCli, value: str) -> None:
    configured(js_repo, printing(f'{{"bundle": {value}}}'))

    result = only(run_cli, js_repo, "bench")

    shown = "missing from the output" if value == "null" else f"not a number: {value}"
    assert result.out == f"FAIL bench: bundle: {shown}\n"


def test_output_that_is_no_json_object_fails(js_repo: Repo, run_cli: RunCli) -> None:
    configured(js_repo, printing("bundle is 230 kB"))

    result = only(run_cli, js_repo, "bench")

    assert result.out.splitlines() == [
        "FAIL bench: echo 'bundle is 230 kB' printed no JSON object of metric values on stdout",
        "bundle is 230 kB",
    ]


def test_a_json_list_is_no_object(js_repo: Repo, run_cli: RunCli) -> None:
    configured(js_repo, printing("[230]"))

    assert only(run_cli, js_repo, "bench").out.startswith("FAIL bench: echo '[230]' printed no ")


def test_lines_a_package_manager_prints_first_are_left_out(js_repo: Repo, run_cli: RunCli) -> None:
    configured(
        js_repo, printing("", "> shop@0.1.0 bench", "> node bench.js", "", '{"bundle": 150}')
    )

    result = only(run_cli, js_repo, "bench")

    assert result.out == "PASS bench: 1 metric within budget: bundle 150 kB of 200 kB\n"


def test_a_failing_bench_command_fails_with_its_output(js_repo: Repo, run_cli: RunCli) -> None:
    configured(js_repo, "echo building; echo 'out of memory' >&2; exit 3")

    result = only(run_cli, js_repo, "bench")

    assert result.code == 1
    assert result.out.splitlines() == [
        "FAIL bench: exit code 3: echo building; echo 'out of memory' >&2; exit 3",
        "building",
        "out of memory",
    ]


def test_without_a_bench_the_check_is_skipped(js_repo: Repo, run_cli: RunCli) -> None:
    story(js_repo, {"src/cart.ts": CART})

    assert only(run_cli, js_repo, "bench").out == "SKIP bench: no bench configured\n"


def test_the_bench_runs_in_the_checkout_and_writes_no_budget_there(
    js_repo: Repo, run_cli: RunCli
) -> None:
    configured(js_repo, """test -f src/cart.ts && echo '{"bundle": 1}'""")
    before = (js_repo.root / ".gauntlet.json").read_text(encoding="utf-8")

    result = only(run_cli, js_repo, "bench")

    assert result.code == 0
    assert (js_repo.root / ".gauntlet.json").read_text(encoding="utf-8") == before
    assert js_repo.git("status", "--porcelain") == ""


@pytest.mark.parametrize(
    ("stdout", "found"),
    [
        ('{"a": 1}', {"a": 1}),
        ('  {"a": 1}\n\n', {"a": 1}),
        ('{\n  "a": 1\n}\n', {"a": 1}),
        ('noise\n{"a": 2}\n', {"a": 2}),
        ('{"a": 1}\nnoise\n', None),
        ("", None),
        ("\n\n", None),
        ("1", None),
    ],
)
def test_the_values_a_bench_printed(stdout: str, found: object) -> None:
    assert bench.values(stdout) == found


def test_a_budget_below_zero_shows_no_share() -> None:
    result = bench.verdict({"drift": Metric(-10.0)}, {"drift": -5})

    assert result.detail == "drift: -5, budget -10 (+5)"


def test_a_budget_of_zero_shows_no_share() -> None:
    result = bench.verdict({"errors": Metric(0.0)}, {"errors": 2})

    assert result.detail == "errors: 2, budget 0 (+2)"
    assert json.loads(json.dumps(dict(result.facts)))["metrics"][0]["delta"] == 2.0
