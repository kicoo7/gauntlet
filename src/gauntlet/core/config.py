import json
import math
from collections.abc import Callable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath
from typing import Any, cast

from gauntlet.core import git_ops
from gauntlet.core.errors import UsageError

CONFIG_FILE = ".gauntlet.json"
FIX = f"correct {CONFIG_FILE} in the repository root, then run the same command again"

LINTERS = ("eslint", "oxlint", "ruff", "ast-grep")

type Json = dict[str, Json] | list[Json] | str | int | float | bool | None


@dataclass(frozen=True)
class Commands:
    """The shell command lines the gate runs. A command left out is None."""

    lint: str | None = None
    types: str | None = None
    test: str | None = None
    scenario_test: str | None = None
    coverage: str | None = None
    audit: str | None = None
    dead_code: str | None = None


@dataclass(frozen=True)
class Layer:
    """One rule about which files may import which: a file that matches one of `sources` must
    not import a file that matches one of `not_to`, and `why` says what the rule protects."""

    sources: tuple[str, ...]
    not_to: tuple[str, ...]
    why: str


@dataclass(frozen=True)
class Mutation:
    """How the `mutation` check runs: at most `workers` throwaway trees side by side, and no
    longer than `timeout_sec` seconds in all."""

    workers: int = 4
    timeout_sec: int = 1800


@dataclass(frozen=True)
class Metric:
    """One budget of the `bench` check: the highest value the metric may have, and the unit it
    is measured in."""

    max: float
    unit: str = ""


@dataclass(frozen=True)
class Bench:
    """The `bench` check: `command` prints one JSON object of metric values on stdout, and each
    of `metrics` must stay within its budget."""

    command: str
    metrics: Mapping[str, Metric]


AGENT_ROLES = ("planner", "plan-reviewer", "coder", "code-reviewer")
_TURNS = {"planner": 60, "plan-reviewer": 40, "coder": 150, "code-reviewer": 60}


@dataclass(frozen=True)
class Agents:
    """The turn cap of each role subagent, which `install-agents` writes as its `maxTurns`."""

    max_turns: Mapping[str, int] = field(default_factory=lambda: dict(_TURNS))


@dataclass(frozen=True)
class Memory:
    max_repeats: int = 2
    max_plan_rounds: int = 10
    digest_chars: int = 3200
    handoff_chars: int = 3200


@dataclass(frozen=True)
class Protocol:
    receipts: str = "agent"


@dataclass(frozen=True)
class Retro:
    max_check_sec: float = 300.0
    max_attempts: int = 1
    max_plan_rounds: int = 10
    max_tokens_per_line: int = 5000
    max_repeats: int = 2
    max_guard_denials: int = 2
    size_ratio_max: float = 1.5
    max_tool_failures: int = 5
    max_subagent_sec: float = 1800.0
    max_role_respawns: int = 3


@dataclass(frozen=True)
class Config:
    default_branch: str = "main"
    crap_max: int = 6
    max_tasks_per_part: int = 6
    max_diff_lines: int = 400
    dep_dirs: tuple[str, ...] = ("node_modules", ".venv")
    link_paths: tuple[str, ...] = ()
    commands: Commands = Commands()
    source_exts: tuple[str, ...] = (
        ".ts",
        ".tsx",
        ".mts",
        ".cts",
        ".js",
        ".jsx",
        ".mjs",
        ".cjs",
        ".py",
    )
    test_globs: tuple[str, ...] = ("**/*.spec.*", "**/*.test.*", "**/test_*.py", "**/*_test.py")
    linters: Mapping[str, str | None] = field(default_factory=dict[str, str | None])
    protected_local_globs: tuple[str, ...] = (".env*",)
    risk_globs: tuple[str, ...] = ()
    low_risk_globs: tuple[str, ...] = ("**/*.md", "docs/**")
    coverage_report: str | None = None
    env_keep: tuple[str, ...] = ()
    layers: tuple[Layer, ...] = ()
    mutation: Mutation = Mutation()
    repeat_count: int = 3
    bench: Bench | None = None
    agents: Agents = Agents()
    max_step_returns: int = 3
    max_total_returns: int = 6
    coder_timebox_min: int = 60
    coder_token_cap: int = 1_000_000
    memory: Memory = Memory()
    setup_max_age_days: int = 3
    protocol: Protocol = Protocol()
    retro: Retro = Retro()
    spike_max_minutes: int = 10
    spike_max_turns: int = 15
    spike_max_probes: int = 3
    extra: Mapping[str, Json] = field(default_factory=dict[str, Json])


def repo_root(start: Path | None = None) -> Path:
    """The top folder of the checkout that holds `start` (the current folder by default). In a
    linked worktree that is the worktree's own folder."""
    here = start or Path.cwd()
    out = git_ops.try_git("rev-parse", "--show-toplevel", cwd=here)
    if not out:
        raise UsageError(
            f"{here} is not inside a git checkout",
            "cd into the repository's checkout, then run the same command again",
        )
    return Path(out.rstrip("\n"))


def _invalid(key: str, expected: str, value: object) -> UsageError:
    shown = json.dumps(value)
    return UsageError(f"{CONFIG_FILE}: '{key}' must be {expected}, not {shown}", FIX)


def _whole_number(key: str, value: Json) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        raise _invalid(key, "a whole number of 1 or more", value)
    return value


def _branch(key: str, value: Json) -> str:
    if not isinstance(value, str) or not value.strip() or value.startswith("-"):
        raise _invalid(key, "a branch name", value)
    return value


def _inside_checkout(folder: Json) -> bool:
    if not isinstance(folder, str):
        return False
    path = PurePosixPath(folder)
    escapes = path.is_absolute() or ".." in path.parts
    return bool(path.parts) and not escapes and path.parts[0] != ".git"


def _paths_inside(key: str, value: Json, expected: str) -> tuple[str, ...]:
    if not isinstance(value, list) or not all(_inside_checkout(path) for path in value):
        raise _invalid(key, expected, value)
    return tuple(str(PurePosixPath(cast(str, path))) for path in value)


def _dep_dirs(key: str, value: Json) -> tuple[str, ...]:
    return _paths_inside(key, value, "a list of folder paths inside the checkout")


def _link_paths(key: str, value: Json) -> tuple[str, ...]:
    return _paths_inside(key, value, "a list of file and folder paths inside the checkout")


_COMMANDS = {
    "lint": "lint",
    "types": "types",
    "test": "test",
    "scenarioTest": "scenario_test",
    "coverage": "coverage",
    "audit": "audit",
    "deadCode": "dead_code",
}


def _command(key: str, value: Json) -> str:
    if not isinstance(value, str) or not value.strip():
        raise _invalid(key, "a shell command line", value)
    return value


def _commands(key: str, value: Json) -> Commands:
    if not isinstance(value, dict):
        raise _invalid(key, "an object of shell command lines", value)
    unknown = sorted(set(value) - set(_COMMANDS))
    if unknown:
        raise UsageError(
            f"{CONFIG_FILE}: '{key}.{unknown[0]}' is not a command the gate runs, it runs "
            f"{', '.join(_COMMANDS)}",
            FIX,
        )
    lines = {_COMMANDS[name]: _command(f"{key}.{name}", line) for name, line in value.items()}
    return Commands(**lines)


def _is_extension(item: Json) -> bool:
    return isinstance(item, str) and len(item) > 1 and item.startswith(".") and "/" not in item


def _source_exts(key: str, value: Json) -> tuple[str, ...]:
    if not isinstance(value, list) or not all(_is_extension(item) for item in value):
        raise _invalid(key, 'a list of file extensions like ".ts"', value)
    return tuple(cast(str, item) for item in value)


def _globs(key: str, value: Json, example: str) -> tuple[str, ...]:
    if not isinstance(value, list) or not all(isinstance(item, str) and item for item in value):
        raise _invalid(key, f'a list of glob patterns like "{example}"', value)
    return tuple(cast(str, item) for item in value)


def _test_globs(key: str, value: Json) -> tuple[str, ...]:
    return _globs(key, value, "**/*.test.*")


def _protected_local_globs(key: str, value: Json) -> tuple[str, ...]:
    return _globs(key, value, ".env*")


def _risk_globs(key: str, value: Json) -> tuple[str, ...]:
    return _globs(key, value, "db/migrations/**")


def _low_risk_globs(key: str, value: Json) -> tuple[str, ...]:
    return _globs(key, value, "docs/**")


def _coverage_report(key: str, value: Json) -> str:
    if not _inside_checkout(value):
        raise _invalid(key, "the path of a file inside the checkout", value)
    return str(PurePosixPath(cast(str, value)))


def _env_keep(key: str, value: Json) -> tuple[str, ...]:
    if not isinstance(value, list) or not all(isinstance(item, str) and item for item in value):
        raise _invalid(key, 'a list of environment variable names like "NPM_TOKEN"', value)
    return tuple(cast(str, item) for item in value)


_LAYER_KEYS = ("from", "notTo", "why")


def _layer(key: str, value: Json) -> Layer:
    if not isinstance(value, dict) or set(value) != set(_LAYER_KEYS):
        raise _invalid(key, f"an object with {', '.join(_LAYER_KEYS)}", value)
    why = value["why"]
    if not isinstance(why, str) or not why.strip():
        raise _invalid(f"{key}.why", "a text that says what the rule protects", why)
    sources = _globs(f"{key}.from", value["from"], "src/ui/**")
    not_to = _globs(f"{key}.notTo", value["notTo"], "src/db/**")
    if not sources or not not_to:
        raise _invalid(key, "an object whose 'from' and 'notTo' each hold a glob pattern", value)
    return Layer(sources, not_to, why)


def _layers(key: str, value: Json) -> tuple[Layer, ...]:
    if not isinstance(value, list):
        raise _invalid(key, "a list of rules, each an object with from, notTo and why", value)
    return tuple(_layer(f"{key}[{index}]", rule) for index, rule in enumerate(value))


def _linter(key: str, value: Json) -> str | None:
    if value is True:
        return None
    if not isinstance(value, str) or not value.strip():
        raise _invalid(key, "true or a shell command line", value)
    return value


def _linters(key: str, value: Json) -> dict[str, str | None]:
    """{tool: its command line, or None for the tool's default command}."""
    if not isinstance(value, dict):
        raise _invalid(key, "an object of lint tools", value)
    unknown = sorted(set(value) - set(LINTERS))
    if unknown:
        raise UsageError(
            f"{CONFIG_FILE}: '{key}.{unknown[0]}' is not a lint tool the gate runs, it runs "
            f"{', '.join(LINTERS)}",
            FIX,
        )
    return {name: _linter(f"{key}.{name}", line) for name, line in value.items()}


def _repeat_count(key: str, value: Json) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 2:
        raise _invalid(key, "a whole number of 2 or more", value)
    return value


def _object(key: str, value: Json, known: Sequence[str], expected: str) -> dict[str, Json]:
    if not isinstance(value, dict):
        raise _invalid(key, expected, value)
    unknown = sorted(set(value) - set(known))
    if unknown:
        raise UsageError(
            f"{CONFIG_FILE}: '{key}.{unknown[0]}' is not a setting, it takes {', '.join(known)}",
            FIX,
        )
    return value


def _mutation(key: str, value: Json) -> Mutation:
    found = _object(key, value, ("workers", "timeoutSec"), "an object with workers, timeoutSec")
    workers = found.get("workers", Mutation.workers)
    timeout = found.get("timeoutSec", Mutation.timeout_sec)
    return Mutation(
        _whole_number(f"{key}.workers", workers), _whole_number(f"{key}.timeoutSec", timeout)
    )


def _metric(key: str, value: Json) -> Metric:
    found = _object(key, value, ("max", "unit"), 'an object like {"max": 200, "unit": "kB"}')
    limit, unit = found.get("max"), found.get("unit", "")
    if isinstance(limit, bool) or not isinstance(limit, int | float):
        raise _invalid(f"{key}.max", "a number", limit)
    if not isinstance(unit, str):
        raise _invalid(f"{key}.unit", "a text", unit)
    return Metric(float(limit), unit)


def _bench(key: str, value: Json) -> Bench:
    found = _object(key, value, ("command", "metrics"), "an object with command and metrics")
    command = _command(f"{key}.command", found.get("command"))
    metrics = found.get("metrics")
    if not isinstance(metrics, dict) or not metrics:
        raise _invalid(f"{key}.metrics", "an object of one or more metric budgets", metrics)
    return Bench(
        command, {name: _metric(f"{key}.metrics.{name}", m) for name, m in metrics.items()}
    )


def _agents(key: str, value: Json) -> Agents:
    found = _object(key, value, ("maxTurns",), "an object with maxTurns")
    turns = _object(f"{key}.maxTurns", found.get("maxTurns", {}), AGENT_ROLES, "an object")
    caps = {name: _whole_number(f"{key}.maxTurns.{name}", cap) for name, cap in turns.items()}
    return Agents({**_TURNS, **caps})


def _memory(key: str, value: Json) -> Memory:
    ks = ("maxRepeats", "maxPlanRounds", "digestChars", "handoffChars")
    ds = (
        Memory.max_repeats,
        Memory.max_plan_rounds,
        Memory.digest_chars,
        Memory.handoff_chars,
    )
    f = _object(key, value, ks, f"an object with {', '.join(ks)}")
    return Memory(*(_whole_number(f"{key}.{k}", f.get(k, d)) for k, d in zip(ks, ds, strict=True)))


def _protocol(key: str, value: Json) -> Protocol:
    found = _object(key, value, ("receipts",), "an object with receipts")
    receipts = found.get("receipts", "agent")
    if receipts not in ("agent", "hooks"):
        raise _invalid(f"{key}.receipts", "'agent' or 'hooks'", receipts)
    return Protocol(cast(str, receipts))


def _positive_float(key: str, value: Json) -> float:
    if (
        isinstance(value, bool)
        or not isinstance(value, int | float)
        or not math.isfinite(value)
        or value <= 0
    ):
        raise _invalid(key, "a finite number greater than 0", value)
    return float(value)


_RETRO_SPEC: tuple[tuple[str, str, Callable[[str, Json], Any], int | float], ...] = (
    ("maxCheckSec", "max_check_sec", _positive_float, Retro.max_check_sec),
    ("maxAttempts", "max_attempts", _whole_number, Retro.max_attempts),
    ("maxPlanRounds", "max_plan_rounds", _whole_number, Retro.max_plan_rounds),
    ("maxTokensPerLine", "max_tokens_per_line", _whole_number, Retro.max_tokens_per_line),
    ("maxRepeats", "max_repeats", _whole_number, Retro.max_repeats),
    ("maxGuardDenials", "max_guard_denials", _whole_number, Retro.max_guard_denials),
    ("sizeRatioMax", "size_ratio_max", _positive_float, Retro.size_ratio_max),
    ("maxToolFailures", "max_tool_failures", _whole_number, Retro.max_tool_failures),
    ("maxSubagentSec", "max_subagent_sec", _positive_float, Retro.max_subagent_sec),
    ("maxRoleRespawns", "max_role_respawns", _whole_number, Retro.max_role_respawns),
)


def _retro(key: str, value: Json) -> Retro:
    keys = tuple(json_key for json_key, _, _, _ in _RETRO_SPEC)
    found = _object(key, value, keys, f"an object with {', '.join(keys)}")
    values = {
        attr: check(f"{key}.{json_key}", found.get(json_key, default))
        for json_key, attr, check, default in _RETRO_SPEC
    }
    return Retro(**values)


_FIELDS: dict[str, tuple[str, Callable[[str, Json], Any]]] = {
    "defaultBranch": ("default_branch", _branch),
    "crapMax": ("crap_max", _whole_number),
    "maxTasksPerPart": ("max_tasks_per_part", _whole_number),
    "maxDiffLines": ("max_diff_lines", _whole_number),
    "depDirs": ("dep_dirs", _dep_dirs),
    "linkPaths": ("link_paths", _link_paths),
    "commands": ("commands", _commands),
    "sourceExts": ("source_exts", _source_exts),
    "testGlobs": ("test_globs", _test_globs),
    "linters": ("linters", _linters),
    "protectedLocalGlobs": ("protected_local_globs", _protected_local_globs),
    "riskGlobs": ("risk_globs", _risk_globs),
    "lowRiskGlobs": ("low_risk_globs", _low_risk_globs),
    "coverageReport": ("coverage_report", _coverage_report),
    "envKeep": ("env_keep", _env_keep),
    "layers": ("layers", _layers),
    "mutation": ("mutation", _mutation),
    "repeatCount": ("repeat_count", _repeat_count),
    "bench": ("bench", _bench),
    "agents": ("agents", _agents),
    "maxStepReturns": ("max_step_returns", _whole_number),
    "maxTotalReturns": ("max_total_returns", _whole_number),
    "coderTimeboxMin": ("coder_timebox_min", _whole_number),
    "coderTokenCap": ("coder_token_cap", _whole_number),
    "memory": ("memory", _memory),
    "setupMaxAgeDays": ("setup_max_age_days", _whole_number),
    "protocol": ("protocol", _protocol),
    "retro": ("retro", _retro),
    "spikeMaxMinutes": ("spike_max_minutes", _whole_number),
    "spikeMaxTurns": ("spike_max_turns", _whole_number),
    "spikeMaxProbes": ("spike_max_probes", _whole_number),
}


def _model_keys(value: Json, trail: str = "") -> Iterator[str]:
    if isinstance(value, dict):
        for key, inner in value.items():
            here = f"{trail}.{key}" if trail else key
            if key in ("model", "models"):
                yield here
            yield from _model_keys(inner, here)
    elif isinstance(value, list):
        for index, inner in enumerate(value):
            yield from _model_keys(inner, f"{trail}[{index}]")


def _parse(text: str, where: str) -> dict[str, Json]:
    try:
        raw = cast(Json, json.loads(text))
    except ValueError as error:
        raise UsageError(f"{where} cannot be read as JSON: {error}", FIX) from error
    if not isinstance(raw, dict):
        raise UsageError(f"{where} must hold one JSON object", FIX)
    return raw


def _read(path: Path) -> dict[str, Json]:
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return {}
    except OSError as error:
        raise UsageError(f"{CONFIG_FILE} cannot be read as JSON: {error}", FIX) from error
    return _parse(text, CONFIG_FILE)


def load(root: Path) -> Config:
    """The settings in the checkout's `.gauntlet.json`, with a default for every key the file
    leaves out. Keys this version does not know are kept in `extra`."""
    return _config(root, _read(root / CONFIG_FILE))


def load_at(root: Path, commit: str) -> Config:
    """The settings as `.gauntlet.json` is at `commit`, for the settings an uncommitted or
    branch edit must not change, such as the caps on the Coder."""
    text = git_ops.try_git("show", f"{commit}:{CONFIG_FILE}", cwd=root)
    return _config(root, _parse(text, f"{CONFIG_FILE} at {commit[:12]}") if text else {})


def _config(root: Path, raw: dict[str, Json]) -> Config:
    pinned = next(_model_keys(raw), None)
    if pinned:
        raise UsageError(
            f"{CONFIG_FILE}: '{pinned}' is not allowed, a repository never pins a model",
            f"delete '{pinned}' from {CONFIG_FILE}, then run the same command again",
        )
    known = {name: check(key, raw[key]) for key, (name, check) in _FIELDS.items() if key in raw}
    if "default_branch" not in known:
        known["default_branch"] = git_ops.origin_default_branch(root) or "main"
    extra = {key: value for key, value in raw.items() if key not in _FIELDS}
    return Config(**known, extra=extra)
