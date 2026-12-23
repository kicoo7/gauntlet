"""The gate's `bench` check. It runs the benchmark command `bench.command` names, reads the
metrics it prints and fails when one is over its budget, such as a bundle that grew past
200 kB. The budgets live in `.gauntlet.json` and the gate never writes them anywhere."""

import json
from collections.abc import Mapping
from typing import cast

from gauntlet.core.config import Json, Metric
from gauntlet.gate.gate_checks import Context, Result, run_shell_apart, tail

NAME = "bench"


def _object(text: str) -> dict[str, Json] | None:
    try:
        found = cast(Json, json.loads(text))
    except ValueError:
        return None
    return found if isinstance(found, dict) else None


def values(stdout: str) -> dict[str, Json] | None:
    """The JSON object the command printed: all of stdout, or its last line that is not empty,
    so that a package manager may print its own lines first. None when there is none."""
    lines = [line for line in stdout.splitlines() if line.strip()]
    whole = _object(stdout) if stdout.strip() else None
    return whole if whole is not None else (_object(lines[-1]) if lines else None)


def _number(value: float) -> str:
    return f"{value:g}"


def _amount(value: float, unit: str) -> str:
    return f"{_number(value)} {unit}" if unit else _number(value)


def _judge(name: str, metric: Metric, value: Json) -> tuple[str | None, dict[str, object]]:
    """(why the metric fails, None when it is within budget; its entry in the JSON output)."""
    fact: dict[str, object] = {"name": name, "max": metric.max, "unit": metric.unit}
    if isinstance(value, bool) or not isinstance(value, int | float):
        shown = "missing from the output" if value is None else f"not a number: {json.dumps(value)}"
        return f"{name}: {shown}", {**fact, "value": value}
    delta = value - metric.max
    fact = {**fact, "value": value, "delta": delta}
    if delta <= 0:
        return None, fact
    share = f", +{delta / metric.max:.0%}" if metric.max > 0 else ""
    over = (
        f"{name}: {_amount(value, metric.unit)}, budget {_amount(metric.max, metric.unit)} "
        f"(+{_amount(delta, metric.unit)}{share})"
    )
    return over, fact


def _within(metrics: Mapping[str, Metric], found: Mapping[str, Json]) -> str:
    return ", ".join(
        f"{name} {_amount(cast(float, found[name]), metric.unit)} of "
        f"{_amount(metric.max, metric.unit)}"
        for name, metric in metrics.items()
    )


def verdict(metrics: Mapping[str, Metric], found: Mapping[str, Json]) -> Result:
    """The check's result on the values the bench printed: it fails for each metric over its
    budget, missing or not a number."""
    judged = [_judge(name, metric, found.get(name)) for name, metric in metrics.items()]
    problems = [problem for problem, _ in judged if problem]
    facts = {"metrics": [fact for _, fact in judged]}
    if problems:
        return Result(NAME, "fail", "; ".join(problems), facts=facts)
    count = len(metrics)
    noun = "metric" if count == 1 else "metrics"
    detail = f"{count} {noun} within budget: {_within(metrics, found)}"
    return Result(NAME, "pass", detail, facts=facts)


def check(context: Context) -> Result:
    """Run `bench.command` in the checkout and hold each metric of `bench.metrics` to its
    `max`."""
    settings = context.settings.bench
    if settings is None:
        return Result(NAME, "skip", "no bench configured")
    ran = run_shell_apart(settings.command, context.root, context.settings.env_keep)
    shown = " ".join(settings.command.split())
    output = tail("\n".join(part.rstrip("\n") for part in (ran.stdout, ran.stderr) if part))
    if ran.code != 0:
        return Result(NAME, "fail", f"exit code {ran.code}: {shown}", output)
    found = values(ran.stdout)
    if found is None:
        detail = f"{shown} printed no JSON object of metric values on stdout"
        return Result(NAME, "fail", detail, output)
    return verdict(settings.metrics, found)
