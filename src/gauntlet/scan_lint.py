"""The lint tools a repository has: the tracked configuration files of eslint, oxlint, ruff and
ast-grep, and the manifests that declare one of them. And how often some rules of ruff and
oxlint fire in the checkout, when the tool is installed there or on PATH: a probe never runs
npx, uvx or anything else that downloads a tool, and writes no file."""

import shlex
import shutil
import tomllib
from collections import Counter
from collections.abc import Sequence
from pathlib import Path, PurePosixPath
from typing import NamedTuple

from gauntlet import gate_checks, linters, manifests, scan_commands, secret_scan
from gauntlet.anticheat import many

PROBE_TIMEOUT = 60
# The characters a probe's reason keeps of the last line a tool printed without JSON.
_LAST_LINE = 200
RUFF_RULES = (
    "F401",
    "F841",
    "E722",
    "BLE001",
    "S110",
    "B006",
    "B008",
    "B904",
    "T201",
    "ERA001",
    "C901",
    "PLR0913",
)
OXLINT_RULES = (
    "no-debugger",
    "no-console",
    "eqeqeq",
    "no-var",
    "no-empty",
    "no-unused-vars",
    "no-eval",
    "no-alert",
    "no-param-reassign",
    "typescript/no-explicit-any",
    "typescript/no-non-null-assertion",
    "typescript/ban-ts-comment",
)

# (ecosystem, name) of a declared dependency: the lint tool it installs.
_DECLARED = {
    (manifests.NPM, "eslint"): "eslint",
    (manifests.NPM, "oxlint"): "oxlint",
    (manifests.PYTHON, "ruff"): "ruff",
    (manifests.NPM, "@ast-grep/cli"): "ast-grep",
    (manifests.PYTHON, "ast-grep-cli"): "ast-grep",
}


class LintTool(NamedTuple):
    """A lint tool and the tracked files that show the repository has it."""

    name: str
    evidence: tuple[str, ...]


def _configures(root: Path, tool: str, path: str) -> bool:
    """Whether the tracked file `path` configures `tool`. A `pyproject.toml` configures ruff
    only when it has a `[tool.ruff]` table."""
    name = PurePosixPath(path).name
    if tool == "ast-grep":
        return name == "sgconfig.yml"
    own = linters.is_own_config(tool, path)
    if not own or name != "pyproject.toml":
        return own
    data = scan_commands.loaded(root / path, tomllib.loads)
    return "ruff" in scan_commands.table(data.get("tool"))


def _declared_tools(root: Path, path: str) -> set[str]:
    """The lint tools the manifest `path` declares, none for a file that does not parse."""
    if not manifests.is_manifest(path):
        return set()
    try:
        found = manifests.declared(path, (root / path).read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return set()
    return {tool for key, tool in _DECLARED.items() if key in found}


def _tools_of(root: Path, path: str) -> set[str]:
    """The lint tools the tracked file `path` configures or declares."""
    configured = {tool.name for tool in linters.TOOLS if _configures(root, tool.name, path)}
    return configured | _declared_tools(root, path)


def lint_tools(root: Path, paths: Sequence[str]) -> tuple[LintTool, ...]:
    """Each lint tool of `linters.TOOLS` that a tracked file configures or declares, in that
    order, with those files sorted."""
    evidence: dict[str, set[str]] = {tool.name: set() for tool in linters.TOOLS}
    for path in paths:
        for tool in _tools_of(root, path):
            evidence[tool].add(path)
    return tuple(LintTool(name, tuple(sorted(found))) for name, found in evidence.items() if found)


class Probe(NamedTuple):
    """The hits of each probed rule of a tool, in the order of its rules, or None with the
    reason the probe could not run."""

    tool: str
    hits: tuple[tuple[str, int], ...] | None
    reason: str


class _Prober(NamedTuple):
    tool: str
    folder: str
    rules: tuple[str, ...]
    arguments: str


_PROBERS = (
    _Prober(
        "ruff",
        ".venv/bin",
        RUFF_RULES,
        "check --no-cache --no-fix --exit-zero --output-format json --select "
        + ",".join(RUFF_RULES)
        + " .",
    ),
    _Prober(
        "oxlint",
        "node_modules/.bin",
        OXLINT_RULES,
        "--format json -A all " + " ".join(f"-W {rule}" for rule in OXLINT_RULES) + " .",
    ),
)


def _is_rule(code: str, rule: str) -> bool:
    """Whether a hit's rule is the probed `rule`: the same, or ending with the rule's name in
    brackets, as oxlint writes `eslint(no-debugger)` and `typescript-eslint(no-explicit-any)`."""
    return code == rule or code.endswith(f"({rule.rsplit('/', 1)[-1]})")


def _counts(prober: _Prober, output: str, root: Path) -> tuple[tuple[str, int], ...]:
    """The hits of each rule in the JSON the tool printed. Raises ValueError without JSON."""
    hits = linters.parse(prober.tool, output, root)
    counted = Counter(rule for hit in hits for rule in prober.rules if _is_rule(hit.rule, rule))
    return tuple((rule, counted[rule]) for rule in prober.rules)


def _no_json(tool: str, code: int, output: str) -> str:
    """Why a probe that printed no JSON is unavailable, with the end of the last line it
    printed: a long line would be slow to redact and too long to read."""
    last = next((line.strip() for line in reversed(output.splitlines()) if line.strip()), "")
    if len(last) > _LAST_LINE:
        last = "\u2026" + last[-_LAST_LINE:]
    return f"{tool} printed no JSON (exit code {code})" + (f": {last}" if last else "")


def _unavailable(tool: str, reason: str) -> Probe:
    return Probe(tool, None, secret_scan.redact(reason))


def _on_path(tool: str) -> str | None:
    """The absolute path of `tool` on PATH, or None. A relative PATH entry counts from the
    folder the command started in, not from the checkout the probe runs in."""
    found = shutil.which(tool)
    return None if found is None else str(Path(found).absolute())


def _probe(root: Path, prober: _Prober, timeout: int) -> Probe:
    tool = prober.tool
    binary = linters.local_binary(tool, root) or _on_path(tool)
    if binary is None:
        return _unavailable(tool, f"{tool} is not installed in {prober.folder} or on PATH")
    line = f"{shlex.quote(binary)} {prober.arguments}"
    ran = gate_checks.run_shell_timed(line, root, (), timeout, {})
    if ran.code is None:
        return _unavailable(tool, f"{tool} timed out after {many(timeout, 'second')}")
    try:
        return Probe(tool, _counts(prober, ran.output, root), "")
    except ValueError:
        return _unavailable(tool, _no_json(tool, ran.code, ran.output))


def probes(root: Path, timeout: int = PROBE_TIMEOUT) -> tuple[Probe, ...]:
    """Run ruff and oxlint on the checkout at `root` with the probed rules switched on, each
    stopped after `timeout` seconds. ruff runs without its cache, so nothing is written."""
    return tuple(_probe(root, prober, timeout) for prober in _PROBERS)
