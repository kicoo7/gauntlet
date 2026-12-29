"""Automated sabotage proofs (`gauntlet sabotage`) and fast staged pre-commit checks
(`gauntlet gate --hook`).

Sabotage plants controlled violations in throwaway worktrees (never touching the checkout) and
verifies that each covered gate check catches its planted defect, caching the proof by
`(version, configHash)` under `<git-common-dir>/gauntlet/sabotage.json`.

The pre-commit hook checks staged blobs against HEAD (and MERGE_HEAD during merges): it rejects
partially staged files, net-new suppressions, net-new focused tests, and net-new linter/ast-grep
hits across renames.
"""

import hashlib
import json
import os
import re
import secrets
import subprocess
import sys
import tempfile
import time
from collections import Counter
from collections.abc import Callable, Collection, Generator, Mapping, Sequence
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field, replace
from pathlib import Path, PurePosixPath
from typing import NamedTuple, cast

from gauntlet import __version__
from gauntlet.core import atomic, git_ops, live_card
from gauntlet.core.config import Config
from gauntlet.core.errors import UsageError
from gauntlet.gate import ast_engine, gate_checks, manifests
from gauntlet.gate.gate_checks import Context, Result, matches_any
from gauntlet.gate.protocol import memory_check, plan_checks
from gauntlet.gate.protocol import plan as plan_file
from gauntlet.gate.protocol.plan_checks import Story
from gauntlet.gate.static import linters, suppressions
from gauntlet.gate.testing import anticheat, mutation_check, mutation_trees, unit_repeat
from gauntlet.gate.testing.anticheat import BaseTestFile, BaseTests, Scope

CACHE_FILE = "sabotage.json"
CORE_CHECKS: tuple[str, ...] = (
    "clean-tree",
    "secrets",
    "no-skip-only",
    "no-suppressions",
    "checks-unchanged",
    "plan",
    "plan-drift",
    "part-size",
    memory_check.NAME,
)
NOT_COVERED: tuple[str, ...] = (
    "protected-files",
    "plan-unchanged",
    "scenario-tests-locked",
    "branch-name",
    "commit-format",
    "pr-template",
    "lint",
    "types",
    "test",
    "coverage",
    "crap",
    "deps",
    "deps-audit",
    "scenarios",
    "bench",
)
_JS_EXTS = (".ts", ".tsx", ".js", ".jsx", ".mts", ".cts", ".mjs", ".cjs")
_KNOWN_SOURCE_EXTS = (".py", ".vue", *_JS_EXTS)
_PLAYWRIGHT_TEST_DIR = re.compile(r"""testDir\s*:\s*['"]([^'"]+)['"]""")
_PLAYWRIGHT_PATH_JOIN = re.compile(r"""testDir\s*:\s*path\.(?:join|resolve)\s*\(([^)]+)\)""")
_QUOTED_STR = re.compile(r"""['"]([^'"]+)['"]""")
_E2E_IMPORT = re.compile(r"""(?:from\s+|require\s*\(\s*)['"](?:@playwright/test|cypress)['"]""")
MIN_TEST_GLOB_COVERAGE = 0.5
_SABOTAGE_SECRET = "AKIA" + "9X8Y7Z6W5V4U3T2S"
_GIT_PROBE_OPTS = (
    "-c",
    "user.name=Gauntlet Sabotage",
    "-c",
    "user.email=sabotage@gauntlet.local",
    "-c",
    "commit.gpgsign=false",
    "-c",
    f"core.hooksPath={os.devnull}",
)


class Verdict(NamedTuple):
    ok: bool
    next_step: str


def _empty_reasons() -> dict[str, str]:
    return {}


@dataclass(frozen=True)
class Proof:
    """Result of proving the gate's checks on planted sabotage cases."""

    ok: bool
    cached: bool
    seconds: float
    proved: tuple[str, ...]
    unproved: Mapping[str, str]
    failed: tuple[str, ...]
    slow_checked: bool = True
    not_covered: tuple[str, ...] = NOT_COVERED
    test_coverage: tuple[int, int] | None = None
    failed_reasons: Mapping[str, str] = field(default_factory=_empty_reasons)


@dataclass(frozen=True)
class _RepoLayout:
    """Actual language, source folder, and test naming observed in HEAD's tracked files."""

    py: bool
    source_ext: str
    source_dir: str
    test_path: str
    test_is_py: bool
    js_ext: str
    test_coverage: tuple[int, int] | None = None
    test_blinded_reason: str | None = None


def _running_prog() -> str:
    raw = Path(sys.argv[0]).name if sys.argv else ""
    if (
        raw
        and raw not in ("-c", "python", "python3", "pytest")
        and not raw.startswith("python3.")
        and not raw.endswith(".py")
    ):
        return raw
    return "gauntlet-next"


def hook_line(prog: str | None = None) -> str:
    """The teammate-safe shell line for pre-commit hooks. Exits 0 silently when `prog` is
    absent or older than hook API 2."""
    name = prog or _running_prog()
    return f'if [ "$({name} hook-api 2>/dev/null)" -ge 2 ] 2>/dev/null; then {name} gate --hook; fi'


# --- Proof cache ---------------------------------------------------------------------------------


def _config_inputs(root: Path, settings: Config | None = None) -> list[Path]:
    found: list[Path] = []
    for name in (".gauntlet.json", "sgconfig.yml"):
        candidate = root / name
        if candidate.is_file():
            found.append(candidate)
    for folder in (root / "rules", root / ".gauntlet" / "rules"):
        if folder.is_dir():
            found.extend(sorted(p for p in folder.glob("*.yml") if p.is_file()))
    if settings is not None:
        found.extend(linters.config_files(root, settings))
    return sorted(dict.fromkeys(found))


def config_hash(root: Path, settings: Config | None = None) -> str:
    """Stable hash of the repository's Gauntlet configuration, custom rules, and configured
    linter configs."""
    digest = hashlib.sha256()
    for path in _config_inputs(root, settings):
        rel = path.relative_to(root).as_posix()
        digest.update(rel.encode("utf-8"))
        digest.update(b"\0")
        digest.update(path.read_bytes())
        digest.update(b"\0")
    return digest.hexdigest()


def _cache_path(root: Path) -> Path:
    return git_ops.common_dir(root) / "gauntlet" / CACHE_FILE


def _proof_digest(
    version: str,
    cfg_hash: str,
    ok: bool,
    proved: Sequence[str],
    unproved: Mapping[str, str],
    failed: Sequence[str],
    slow_checked: bool,
    not_covered: Sequence[str],
    test_coverage: tuple[int, int] | None = None,
) -> str:
    payload = json.dumps(
        {
            "version": version,
            "configHash": cfg_hash,
            "ok": ok,
            "proved": list(proved),
            "unproved": dict(sorted(unproved.items())),
            "failed": list(failed),
            "slowChecked": slow_checked,
            "notCovered": list(not_covered),
            "testCoverage": list(test_coverage) if test_coverage is not None else None,
        },
        sort_keys=True,
        separators=(",", ":"),
    )
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def _parse_str_list(value: object) -> tuple[str, ...] | None:
    if not isinstance(value, list):
        return None
    items = cast(list[object], value)
    if not all(isinstance(item, str) for item in items):
        return None
    return tuple(cast(list[str], items))


def _parse_str_dict(value: object) -> dict[str, str] | None:
    if not isinstance(value, dict):
        return None
    raw = cast(dict[object, object], value)
    if not all(isinstance(k, str) and isinstance(v, str) for k, v in raw.items()):
        return None
    return dict(cast(dict[str, str], raw))


def _cache_fields(
    data: Mapping[str, object],
) -> tuple[tuple[str, ...], dict[str, str], tuple[str, ...], tuple[str, ...]] | None:
    proved = _parse_str_list(data.get("proved"))
    unproved = _parse_str_dict(data.get("unproved"))
    failed = _parse_str_list(data.get("failed"))
    not_covered = _parse_str_list(data.get("notCovered"))
    if proved is None or unproved is None or failed is None or not_covered is None or failed:
        return None
    if not set(CORE_CHECKS).issubset(proved):
        return None
    return proved, unproved, failed, not_covered


def _cache_slow_flag(
    data: Mapping[str, object], version: str, cfg_hash: str, require_slow: bool
) -> bool | None:
    if data.get("version") != version or data.get("configHash") != cfg_hash:
        return None
    slow = data.get("slowChecked")
    if data.get("ok") is not True or not isinstance(slow, bool):
        return None
    return None if require_slow and not slow else slow


def _parse_coverage(value: object) -> tuple[int, int] | None:
    if value is None:
        return None
    if isinstance(value, list):
        items = cast(list[object], value)
        if (
            len(items) == 2
            and isinstance(items[0], int)
            and not isinstance(items[0], bool)
            and isinstance(items[1], int)
            and not isinstance(items[1], bool)
        ):
            return items[0], items[1]
    return None


def _decode_cache(
    raw: object, version: str, cfg_hash: str, *, require_slow: bool = False
) -> Proof | None:
    if not isinstance(raw, dict):
        return None
    data = cast(dict[str, object], raw)
    slow_checked = _cache_slow_flag(data, version, cfg_hash, require_slow)
    fields = _cache_fields(data) if slow_checked is not None else None
    if slow_checked is None or fields is None:
        return None
    proved, unproved, failed, not_covered = fields
    raw_cov = data.get("testCoverage")
    test_coverage = _parse_coverage(raw_cov)
    if raw_cov is not None and test_coverage is None:
        return None
    digest = _proof_digest(
        version, cfg_hash, True, proved, unproved, failed, slow_checked, not_covered, test_coverage
    )
    if data.get("digest") != digest:
        return None
    return Proof(
        True, True, 0.0, proved, unproved, failed, slow_checked, not_covered, test_coverage
    )


def load_cache(
    root: Path, version: str, cfg_hash: str, *, require_slow: bool = False
) -> Proof | None:
    """Return a cached proof for `(version, cfg_hash)` whose corruption-check digest matches,
    or None if absent or corrupted."""
    path = _cache_path(root)
    if not path.is_file():
        return None
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return _decode_cache(raw, version, cfg_hash, require_slow=require_slow)


def save_cache(root: Path, version: str, cfg_hash: str, proof: Proof) -> None:
    """Persist `proof` atomically under `<git-common-dir>/gauntlet/sabotage.json` with a
    corruption-check digest."""
    payload = {
        "version": version,
        "configHash": cfg_hash,
        "ok": proof.ok,
        "proved": list(proof.proved),
        "unproved": dict(sorted(proof.unproved.items())),
        "failed": list(proof.failed),
        "notCovered": list(proof.not_covered),
        "testCoverage": list(proof.test_coverage) if proof.test_coverage is not None else None,
        "slowChecked": proof.slow_checked,
        "digest": _proof_digest(
            version,
            cfg_hash,
            proof.ok,
            proof.proved,
            proof.unproved,
            proof.failed,
            proof.slow_checked,
            proof.not_covered,
            proof.test_coverage,
        ),
    }
    atomic.write(_cache_path(root), json.dumps(payload, indent=2) + "\n")


# --- Repo layout detection from HEAD -------------------------------------------------------------


def _is_test_named(path: str) -> bool:
    p = PurePosixPath(path)
    if p.suffix == ".py":
        return p.name.startswith("test_") or p.name.endswith("_test.py")
    if p.suffix in _JS_EXTS:
        return p.stem.endswith((".test", ".spec"))
    return False


def _planted_test_from(sample: str) -> tuple[str, bool]:
    p = PurePosixPath(sample)
    parent = "" if str(p.parent) == "." else f"{p.parent.as_posix()}/"
    if p.suffix == ".py":
        if p.name.endswith("_test.py"):
            return f"{parent}_gauntlet_sabotage_test.py", True
        return f"{parent}test_gauntlet_sabotage.py", True
    if p.stem.endswith(".spec"):
        return f"{parent}_gauntlet_sabotage.spec{p.suffix}", False
    if p.stem.endswith(".test"):
        return f"{parent}_gauntlet_sabotage.test{p.suffix}", False
    return f"{parent}_gauntlet_sabotage.test{p.suffix}", False


def _extract_test_dir(text: str) -> str | None:
    if match := _PLAYWRIGHT_TEST_DIR.search(text):
        cleaned = match.group(1).strip().lstrip("./").rstrip("/")
        return cleaned or None
    if joined := _PLAYWRIGHT_PATH_JOIN.search(text):
        segs = [s.strip().strip("./") for s in _QUOTED_STR.findall(joined.group(1)) if s.strip()]
        cleaned = "/".join(s for s in segs if s)
        return cleaned or None
    return None


def _playwright_test_dir(root: Path) -> str | None:
    for ext in (".ts", ".js", ".mjs", ".cjs"):
        cfg = root / f"playwright.config{ext}"
        if cfg.is_file() and (
            found := _extract_test_dir(cfg.read_text(encoding="utf-8", errors="ignore"))
        ):
            return found
    return None


def _is_e2e(root: Path, path: str, pw_dir: str | None) -> bool:
    parts = PurePosixPath(path).parts[:-1]
    if any(part.lower() == "cypress" for part in parts):
        return True
    if pw_dir is not None and (path == pw_dir or path.startswith(f"{pw_dir}/")):
        return True
    full = root / path
    if full.is_file():
        head = full.read_text(encoding="utf-8", errors="ignore")[:1024]
        if _E2E_IMPORT.search(head):
            return True
    return False


def _detect_layout(root: Path, base: str, settings: Config) -> _RepoLayout:
    tracked = sorted(git_ops.files_at(root, base))
    pw_dir = _playwright_test_dir(root)
    source_files = [f for f in tracked if PurePosixPath(f).suffix in _KNOWN_SOURCE_EXTS]
    non_test = [f for f in source_files if not _is_test_named(f) and not _is_e2e(root, f, pw_dir)]
    ext_counts = Counter(PurePosixPath(f).suffix for f in (non_test or source_files))
    if ext_counts:
        source_ext = ext_counts.most_common(1)[0][0]
        py = source_ext == ".py"
    else:
        py = "pyproject.toml" in tracked
        source_ext = ".py" if py else ".ts"
    js_counts = Counter(
        PurePosixPath(f).suffix for f in source_files if PurePosixPath(f).suffix in _JS_EXTS
    )
    js_ext = js_counts.most_common(1)[0][0] if js_counts else ".ts"
    prod_files = [
        f
        for f in non_test
        if not any(
            part.lower() in ("test", "tests", "__tests__", "__mocks__", "fixtures")
            for part in PurePosixPath(f).parts[:-1]
        )
    ]
    dir_counts = Counter(
        "" if str(PurePosixPath(f).parent) == "." else PurePosixPath(f).parts[0]
        for f in (prod_files or non_test or source_files)
    )
    source_dir = dir_counts.most_common(1)[0][0] if dir_counts else "src"
    test_named = [
        f
        for f in source_files
        if _is_test_named(f)
        and (PurePosixPath(f).suffix == ".py" if py else PurePosixPath(f).suffix in _JS_EXTS)
    ]
    is_test = matches_any(settings.test_globs)
    unit_tests = [f for f in test_named if not _is_e2e(root, f, pw_dir)]
    matched_unit = [f for f in unit_tests if is_test(f)]
    matched_any = matched_unit or [f for f in test_named if is_test(f)]
    test_coverage = (
        (len(matched_unit), len(unit_tests))
        if unit_tests and 0 < len(matched_unit) < len(unit_tests)
        else None
    )
    blinded_reason = (
        f"testGlobs match {len(matched_unit)} of {len(unit_tests)} test files"
        if unit_tests and len(matched_unit) / len(unit_tests) < MIN_TEST_GLOB_COVERAGE
        else None
    )
    if matched_any:
        test_path, test_is_py = _planted_test_from(matched_any[0])
    elif unit_tests:
        test_path, test_is_py = _planted_test_from(unit_tests[0])
    elif py:
        test_path, test_is_py = "tests/test_gauntlet_sabotage.py", True
    else:
        prefix = f"{source_dir}/" if source_dir else ""
        test_path, test_is_py = f"{prefix}_gauntlet_sabotage.test{js_ext}", False
    return _RepoLayout(
        py, source_ext, source_dir, test_path, test_is_py, js_ext, test_coverage, blinded_reason
    )


def _in_src(layout: _RepoLayout, filename: str) -> str:
    return f"{layout.source_dir}/{filename}" if layout.source_dir else filename


# --- Throwaway-tree sabotage probes --------------------------------------------------------------


def _reset_tree(tree: Path, base: str, settings: Config) -> None:
    """Put the tree back on `base` and delete what a probe planted, keeping the linked
    `depDirs` and the copies of `linkPaths`."""
    subprocess.run(
        ["git", *_GIT_PROBE_OPTS, "reset", "--hard", base],
        cwd=tree,
        check=True,
        capture_output=True,
    )
    mutation_trees.clean(tree, settings)


def _commit_tree(tree: Path, message: str, settings: Config) -> None:
    """Commit what a probe planted. The linked `depDirs` and the copies of `linkPaths` stay
    out: an ignore pattern like `.venv/` matches directories only, so git counts a linked
    `.venv` as untracked, and a commit of it would make the next reset delete the link."""
    kept = [f":(top,exclude,literal){path.strip('/')}" for path in _kept_paths(settings)]
    subprocess.run(
        ["git", *_GIT_PROBE_OPTS, "add", "-A", "--", ":(top)", *kept],
        cwd=tree,
        check=True,
        capture_output=True,
    )
    subprocess.run(
        ["git", *_GIT_PROBE_OPTS, "commit", "--allow-empty", "-m", message],
        cwd=tree,
        check=True,
        capture_output=True,
    )


def _kept_paths(settings: Config) -> tuple[str, ...]:
    return (*settings.dep_dirs, *settings.link_paths)


@contextmanager
def _with_env(extra: Mapping[str, str]) -> Generator[None]:
    saved = {key: os.environ.get(key) for key in extra}
    os.environ.update(extra)
    try:
        yield
    finally:
        for key, old in saved.items():
            if old is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = old


_SNAP: ContextVar[dict[Path, bytes | None] | None] = ContextVar("_SNAP", default=None)


def _record_path(path: Path) -> None:
    snap = _SNAP.get()
    if snap is not None and path not in snap:
        snap[path] = path.read_bytes() if path.is_file() else None


def _prune_empty_dirs(path: Path, stop: Path) -> None:
    cur = path.parent
    while cur != stop:
        try:
            cur.rmdir()
        except OSError:
            break
        cur = cur.parent


def _restore_snap(tree: Path, snap: dict[Path, bytes | None]) -> None:
    for path, old in snap.items():
        if old is None:
            path.unlink(missing_ok=True)
            _prune_empty_dirs(path, tree)
        else:
            path.write_bytes(old)


@contextmanager
def _sandboxed(tree: Path) -> Generator[None]:
    snap: dict[Path, bytes | None] = {}
    token = _SNAP.set(snap)
    try:
        yield
    finally:
        _SNAP.reset(token)
        _restore_snap(tree, snap)


def _reject_symlink_component(tree: Path, rel: str) -> None:
    cur = tree
    for part in PurePosixPath(rel).parts:
        cur = cur / part
        if cur.is_symlink():
            raise UsageError(f"sabotage refuses to write through symlink: {rel}")


def _write_in(tree: Path, rel: str, text: str) -> None:
    _reject_symlink_component(tree, rel)
    path = tree / rel
    _record_path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def _probe_context(tree: Path, settings: Config, base: str, scratch: Path) -> Context:
    return gate_checks.context(tree, settings, base, scratch)


def _probe_story(
    tree: Path, settings: Config, base: str, scratch: Path, plan_text: str | None = None
) -> Story:
    ctx = _probe_context(tree, settings, base, scratch)
    if plan_text is not None:
        _write_in(tree, plan_file.PLAN_FILE, plan_text)
    loaded = plan_file.read(tree, None)
    return Story(Scope(ctx, frozenset(), None), loaded, None, None, None)


def _probe_clean_tree(tree: Path, settings: Config, base: str, scratch: Path) -> Result:
    _write_in(tree, "_gauntlet_sabotage_untracked.txt", "untracked\n")
    return gate_checks.clean_tree(_probe_context(tree, settings, base, scratch))


def _probe_secrets(
    tree: Path, settings: Config, base: str, scratch: Path, layout: _RepoLayout
) -> Result:
    path = _in_src(layout, f"_gauntlet_sabotage_secret{layout.source_ext}")
    body = (
        f'AWS_KEY = "{_SABOTAGE_SECRET}"\n'
        if layout.py
        else f'export const AWS_KEY = "{_SABOTAGE_SECRET}";\n'
    )
    _write_in(tree, path, body)
    return anticheat.check(
        "secrets", Scope(_probe_context(tree, settings, base, scratch), frozenset(), None)
    )


def _probe_no_skip_only(
    tree: Path, settings: Config, base: str, scratch: Path, layout: _RepoLayout
) -> Result:
    if layout.test_is_py:
        body = (
            "import pytest\n\n@pytest.mark.skip(reason='sabotage')\n"
            "def test_s() -> None:\n    assert True\n"
        )
    else:
        body = 'test.only("sabotage", () => { expect(1).toBe(1); });\n'
    _write_in(tree, layout.test_path, body)
    return anticheat.check(
        "no-skip-only", Scope(_probe_context(tree, settings, base, scratch), frozenset(), None)
    )


def _probe_no_suppressions(
    tree: Path, settings: Config, base: str, scratch: Path, layout: _RepoLayout
) -> Result:
    body = (
        "x = 1  # noqa: F401\n"
        if layout.py
        else "// eslint-disable-next-line no-console\nexport const x = 1;\n"
    )
    _write_in(tree, _in_src(layout, f"_gauntlet_sabotage_sup{layout.source_ext}"), body)
    return anticheat.check(
        "no-suppressions", Scope(_probe_context(tree, settings, base, scratch), frozenset(), None)
    )


def _probe_checks_unchanged(tree: Path, settings: Config, base: str, scratch: Path) -> Result:
    target = tree / ".gauntlet.json"
    before = target.read_text(encoding="utf-8") if target.is_file() else "{}\n"
    _write_in(tree, ".gauntlet.json", before + "\n")
    return anticheat.check(
        "checks-unchanged", Scope(_probe_context(tree, settings, base, scratch), frozenset(), None)
    )


def _probe_plan(tree: Path, settings: Config, base: str, scratch: Path) -> Result:
    story = _probe_story(tree, settings, base, scratch, "# Incomplete plan\n")
    return plan_checks.check("plan", story)


def _probe_plan_drift(
    tree: Path, settings: Config, base: str, scratch: Path, layout: _RepoLayout
) -> Result:
    listed = _in_src(layout, f"_listed{layout.source_ext}")
    unlisted = _in_src(layout, f"_unlisted_drift{layout.source_ext}")
    _write_in(tree, unlisted, "x = 1\n" if layout.py else "export const x = 1;\n")
    plan_md = (
        "# Story\n\n## Part 1: Scope\n\n"
        f"- [ ] T1 — update `{listed}`\n\n"
        "```gherkin\nScenario: S1 — works\n  Then ok\n```\n"
    )
    story = _probe_story(tree, settings, base, scratch, plan_md)
    return plan_checks.check("plan-drift", story)


def _probe_repo_memory(tree: Path, settings: Config, base: str, scratch: Path) -> Result:
    _write_in(tree, ".gauntlet/memory/_gauntlet_sabotage_invalid.py", "x = 1\n")
    scope = Scope(_probe_context(tree, settings, base, scratch), frozenset(), None)
    return memory_check.check(scope, None, 1)


def _probe_part_size(
    tree: Path, settings: Config, base: str, scratch: Path, layout: _RepoLayout
) -> Result:
    path = _in_src(layout, f"_sabotage_size{layout.source_ext}")
    line = "x = 1\n" if layout.py else "export const x = 1;\n"
    _write_in(tree, path, line * (settings.max_diff_lines + 5))
    plan_md = (
        f"# Story\n\n## Part 1: Oversized\n\n- [ ] T1 — touch `{path}`\n\n"
        "```gherkin\nScenario: S1 — works\n  Then ok\n```\n"
    )
    story = _probe_story(tree, settings, base, scratch, plan_md)
    return plan_checks.check("part-size", story)


def _find_base_test_with_cases(
    tree: Path, settings: Config, base: str, layout: _RepoLayout
) -> tuple[str, list[ast_engine.TestCase]] | None:
    is_test = matches_any(settings.test_globs)
    tracked = sorted(git_ops.files_at(tree, base))
    same_lang = [
        p
        for p in tracked
        if _is_test_named(p)
        and (PurePosixPath(p).suffix == ".py" if layout.py else PurePosixPath(p).suffix in _JS_EXTS)
    ]
    configured = [p for p in tracked if is_test(p)]
    ordered = list(dict.fromkeys([*configured, *same_lang]))
    for path in ordered:
        full = tree / path
        if not full.is_file():
            continue
        try:
            cases = ast_engine.tests(path, full.read_text(encoding="utf-8"))
        except (OSError, ast_engine.SyntaxEngineError):
            continue
        if cases:
            return path, cases
    return None


def _probe_test_drop(
    tree: Path, settings: Config, base: str, scratch: Path, check_name: str, layout: _RepoLayout
) -> tuple[str, str]:
    if layout.test_blinded_reason is not None:
        return "failed", layout.test_blinded_reason
    found = _find_base_test_with_cases(tree, settings, base, layout)
    if found is None:
        return "unproved", "no parseable base test file in repository"
    path, cases = found
    if check_name == "assertions-kept" and not any(c.assertions > 0 for c in cases):
        return "unproved", "no base test with countable assertions"
    if matches_any(settings.test_globs)(path):
        names = tuple(c.full_name for c in cases)
        skipped = tuple(c.full_name for c in cases if c.skipped)
        base_tests = BaseTests(
            (BaseTestFile(path, names, sum(c.assertions for c in cases), skipped=skipped),)
        )
    else:
        base_tests = BaseTests(())
    _write_in(tree, path, "# emptied by sabotage\n" if path.endswith(".py") else "// emptied\n")
    ctx = _probe_context(tree, settings, base, scratch)
    res = anticheat.check(check_name, Scope(ctx, frozenset(), None, base_tests))
    return ("proved", "") if res.status == "fail" else ("failed", res.detail)


def _first_invalid_line(text: str) -> str | None:
    in_invalid = False
    for line in text.splitlines():
        stripped = line.strip()
        if stripped.startswith("invalid:"):
            in_invalid = True
        elif in_invalid and stripped.startswith("- "):
            snippet = stripped[2:].strip().strip("'\"")
            if snippet:
                return snippet
        elif in_invalid and stripped and not line.startswith((" ", "\t")):
            in_invalid = False
    return None


def _ast_grep_invalid_snippet(root: Path, layout: _RepoLayout) -> tuple[str, str] | None:
    folders = (root / "rules" / "__tests__", root / ".gauntlet" / "rules" / "__tests__")
    for folder in folders:
        if not folder.is_dir():
            continue
        for yml in sorted(folder.glob("*-test.yml")):
            snippet = _first_invalid_line(yml.read_text(encoding="utf-8", errors="ignore"))
            if snippet:
                return _in_src(layout, f"_gauntlet_sabotage_sg{layout.source_ext}"), snippet + "\n"
    return None


def _linter_sabotage_file(
    root: Path, tool_name: str, layout: _RepoLayout
) -> tuple[str, str] | None:
    if tool_name == "ruff":
        return (
            _in_src(layout, "_gauntlet_sabotage_ruff.py"),
            "import os\n\nx = 1; y = 2\nif x == None:\n    z = 1\n",
        )
    if tool_name in ("eslint", "oxlint"):
        return (
            _in_src(layout, f"_gauntlet_sabotage_lint{layout.js_ext}"),
            'debugger;\nvar _gauntletUnused = 1;\nif (1 == 2) {}\nconsole.log("sabotage");\n',
        )
    if tool_name == "ast-grep":
        return _ast_grep_invalid_snippet(root, layout)
    return None


def _probe_one_linter(
    root: Path,
    tree: Path,
    settings: Config,
    base: str,
    scratch: Path,
    layout: _RepoLayout,
    tool_name: str,
    missing: str | None,
) -> tuple[str, str]:
    if missing is not None:
        return "unproved", f"tool '{missing}' is not installed"
    sample = _linter_sabotage_file(root, tool_name, layout)
    if sample is None:
        return "unproved", "no custom rule test case available to plant"
    _reset_tree(tree, base, settings)
    _write_in(tree, sample[0], sample[1])
    single = replace(settings, linters={tool_name: settings.linters[tool_name]})
    res = linters.check(_probe_context(tree, single, base, scratch))
    if res.status == "fail" and "new" in res.detail:
        return "proved", ""
    direct = linters.probe_hits(tree, single, tool_name, sample[0])
    if direct:
        return "failed", res.detail
    if direct == []:
        return "unproved", f"no enabled {tool_name} rule fired on sabotage probe"
    return "unproved", res.detail


def _probe_linters(
    root: Path, tree: Path, settings: Config, base: str, scratch: Path, layout: _RepoLayout
) -> tuple[list[str], dict[str, str], list[str]]:
    proved: list[str] = []
    unproved: dict[str, str] = {}
    failed: list[str] = []
    installed = linters.installed_tools(root, settings)
    if not installed:
        unproved["rules"] = "no linter configured"
        return proved, unproved, failed
    for tool_name, missing in installed.items():
        st, detail = _probe_one_linter(
            root, tree, settings, base, scratch, layout, tool_name, missing
        )
        _record_probe(f"rules:{tool_name}", st, detail, proved, unproved, failed)
    return proved, unproved, failed


def _pkg_mentions_vitest(pkg: Path) -> bool:
    try:
        data = json.loads(pkg.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False
    if not isinstance(data, dict):
        return False
    raw = cast(dict[str, object], data)
    for key in ("dependencies", "devDependencies", "scripts"):
        section = raw.get(key)
        if isinstance(section, dict) and any(
            "vitest" in str(k).lower() or "vitest" in str(v).lower()
            for k, v in cast(dict[object, object], section).items()
        ):
            return True
    return False


def uses_vitest(tree: Path, settings: Config) -> bool:
    if any(
        cmd and "vitest" in cmd.lower()
        for cmd in (settings.commands.scenario_test, settings.commands.test)
    ):
        return True
    pkg = tree / "package.json"
    return pkg.is_file() and _pkg_mentions_vitest(pkg)


def _probe_mutation(
    root: Path, tree: Path, settings: Config, base: str, scratch: Path, layout: _RepoLayout
) -> tuple[str, str]:
    _reset_tree(tree, base, settings)
    if mutation_check.scenario_line(_probe_context(tree, settings, base, scratch)) is None:
        return "unproved", mutation_check.NO_COMMAND
    mut_path = _in_src(
        layout,
        "_gauntlet_sabotage_mut.py" if layout.py else f"_gauntlet_sabotage_mut{layout.js_ext}",
    )
    if layout.py:
        _write_in(tree, mut_path, "def is_positive(n: int) -> bool:\n    return n > 0\n")
        _write_in(
            tree,
            "tests/test_gauntlet_sabotage_mut.py",
            "from _gauntlet_sabotage_mut import is_positive\n\n\n"
            "def test_weak_mutation_probe() -> None:\n    assert callable(is_positive)\n",
        )
    else:
        vitest_import = (
            'import { test, expect } from "vitest";\n' if uses_vitest(tree, settings) else ""
        )
        _write_in(
            tree,
            mut_path,
            "export function isPositive(n: number): boolean {\n  return n > 0;\n}\n",
        )
        _write_in(
            tree,
            _in_src(layout, f"_gauntlet_sabotage_mut.test{layout.js_ext}"),
            vitest_import
            + 'import { isPositive } from "./_gauntlet_sabotage_mut";\n'
            + 'test("weak", () => { expect(typeof isPositive).toBe("function"); });\n',
        )
    _commit_tree(tree, "Sabotage weak mutation probe", settings)
    ctx = _probe_context(tree, settings, base, scratch)
    with _with_env(git_ops.tree_env(root, tree, settings.dep_dirs)):
        res = mutation_check.check(Scope(ctx, frozenset(), None), {mut_path: [(1, 3)]})
    mutants = res.facts.get("mutants")
    has_survivor = isinstance(mutants, list) and any(
        isinstance(m, dict) and cast(dict[str, object], m).get("status") == mutation_check.SURVIVED
        for m in cast(list[object], mutants)
    )
    if res.status == "fail" and has_survivor:
        return "proved", ""
    if res.status == "pass":
        return "failed", res.detail
    return "unproved", res.detail


def _classify_unit_repeat(res: Result, marker: Path) -> tuple[str, str]:
    if not marker.exists():
        return "unproved", "planted flaky test did not execute under commands.scenarioTest"
    if res.status == "fail" and "no readable report" not in res.detail:
        return "proved", ""
    if res.status == "pass":
        return "failed", res.detail
    return "unproved", res.detail


def _probe_unit_repeat(
    root: Path, tree: Path, settings: Config, base: str, scratch: Path, layout: _RepoLayout
) -> tuple[str, str]:
    _reset_tree(tree, base, settings)
    if mutation_check.scenario_line(_probe_context(tree, settings, base, scratch)) is None:
        return "unproved", mutation_check.NO_COMMAND
    marker = scratch / "flaky_toggle.txt"
    if layout.py:
        _write_in(
            tree,
            "tests/test_gauntlet_sabotage_flaky.py",
            "import pathlib\n\n\n"
            "def test_flaky_probe() -> None:\n"
            f"    p = pathlib.Path({str(marker)!r})\n"
            "    if p.exists():\n"
            "        assert False\n"
            "    p.write_text('1', encoding='utf-8')\n"
            "    assert True\n",
        )
    else:
        vitest_import = 'import { test } from "vitest";\n' if uses_vitest(tree, settings) else ""
        _write_in(
            tree,
            _in_src(layout, f"_gauntlet_sabotage_flaky.test{layout.js_ext}"),
            vitest_import
            + 'import fs from "node:fs";\n'
            + 'test("flaky", () => {\n'
            + f"  const p = {str(marker)!r};\n"
            + '  if (fs.existsSync(p)) { throw new Error("flaky"); }\n'
            + '  fs.writeFileSync(p, "1");\n'
            + "});\n",
        )
    ctx = _probe_context(tree, settings, base, scratch)
    with _with_env(git_ops.tree_env(root, tree, settings.dep_dirs)):
        res = unit_repeat.check(ctx)
    return _classify_unit_repeat(res, marker)


def _record_probe(
    name: str,
    status: str,
    detail: str,
    proved: list[str],
    unproved: dict[str, str],
    failed: list[str],
) -> None:
    if status == "proved":
        proved.append(name)
    elif status == "failed":
        failed.append(name)
    else:
        unproved[name] = detail


def _run_core_probes(
    tree: Path, settings: Config, base: str, scratch: Path, layout: _RepoLayout
) -> tuple[list[str], list[str]]:
    probes: tuple[tuple[str, Callable[[], Result]], ...] = (
        ("clean-tree", lambda: _probe_clean_tree(tree, settings, base, scratch)),
        ("secrets", lambda: _probe_secrets(tree, settings, base, scratch, layout)),
        ("no-skip-only", lambda: _probe_no_skip_only(tree, settings, base, scratch, layout)),
        ("no-suppressions", lambda: _probe_no_suppressions(tree, settings, base, scratch, layout)),
        ("checks-unchanged", lambda: _probe_checks_unchanged(tree, settings, base, scratch)),
        ("plan", lambda: _probe_plan(tree, settings, base, scratch)),
        ("plan-drift", lambda: _probe_plan_drift(tree, settings, base, scratch, layout)),
        ("part-size", lambda: _probe_part_size(tree, settings, base, scratch, layout)),
        (memory_check.NAME, lambda: _probe_repo_memory(tree, settings, base, scratch)),
    )
    _reset_tree(tree, base, settings)
    proved: list[str] = []
    failed: list[str] = []
    for name, fn in probes:
        if name == "no-skip-only" and layout.test_blinded_reason is not None:
            failed.append(name)
            continue
        with _sandboxed(tree):
            res = fn()
        if res.status == "fail":
            proved.append(name)
        else:
            failed.append(name)
    return proved, failed


def _run_slow_probes(
    root: Path,
    tree: Path,
    settings: Config,
    base: str,
    scratch: Path,
    layout: _RepoLayout,
    include_slow: bool,
    proved: list[str],
    unproved: dict[str, str],
    failed: list[str],
) -> None:
    if not include_slow:
        unproved["mutation"] = "run gauntlet-next sabotage to prove slow checks"
        unproved["unit-repeat"] = "run gauntlet-next sabotage to prove slow checks"
        return
    for check_name, fn in (
        ("mutation", lambda: _probe_mutation(root, tree, settings, base, scratch, layout)),
        ("unit-repeat", lambda: _probe_unit_repeat(root, tree, settings, base, scratch, layout)),
    ):
        st, detail = fn()
        _record_probe(check_name, st, detail, proved, unproved, failed)


def _run_all_probes(
    root: Path,
    tree: Path,
    settings: Config,
    base: str,
    scratch: Path,
    layout: _RepoLayout,
    *,
    include_slow: bool = True,
) -> tuple[list[str], dict[str, str], list[str]]:
    live_card.update("Probing core sabotage checks")
    proved, failed = _run_core_probes(tree, settings, base, scratch, layout)
    unproved: dict[str, str] = {}
    for check_name in ("test-count", "assertions-kept"):
        live_card.update(f"Probing sabotage: {check_name}")
        _reset_tree(tree, base, settings)
        st, detail = _probe_test_drop(tree, settings, base, scratch, check_name, layout)
        _record_probe(check_name, st, detail, proved, unproved, failed)
    live_card.update("Probing sabotage: linters")
    l_proved, l_unproved, l_failed = _probe_linters(root, tree, settings, base, scratch, layout)
    proved.extend(l_proved)
    unproved.update(l_unproved)
    failed.extend(l_failed)
    live_card.update("Probing slow sabotage checks")
    _run_slow_probes(
        root, tree, settings, base, scratch, layout, include_slow, proved, unproved, failed
    )
    return proved, unproved, failed


def _maybe_save_cache(root: Path, cfg_hash: str, proof: Proof, save: bool) -> None:
    if proof.ok and save:
        save_cache(root, __version__, cfg_hash, proof)


def prove(
    root: Path,
    settings: Config,
    *,
    force: bool = False,
    include_slow: bool = True,
    save: bool = True,
) -> Proof:
    """Prove that the gate's covered checks catch planted violations in a throwaway worktree of
    HEAD. Uses the cached proof under `<git-common-dir>/gauntlet/sabotage.json` unless `force` is
    set or the version/configuration changed."""
    cfg_hash = config_hash(root, settings)
    if (
        not force
        and (cached := load_cache(root, __version__, cfg_hash, require_slow=include_slow))
        is not None
    ):
        return cached
    started = time.monotonic()
    base = git_ops.resolve_commit(root, "HEAD")
    layout = _detect_layout(root, base, settings)
    name = f"gate-sabotage-{base[:12]}-{secrets.token_hex(3)}"
    tree = git_ops.create_tree(root, base, name, settings.dep_dirs, settings.link_paths)
    try:
        with tempfile.TemporaryDirectory(prefix="gauntlet-sabotage-") as tmp:
            proved, unproved, failed = _run_all_probes(
                root, tree, settings, base, Path(tmp).resolve(), layout, include_slow=include_slow
            )
    finally:
        git_ops.remove_tree(root, name, settings.dep_dirs)
    failed_reasons: dict[str, str] = {}
    if layout.test_blinded_reason is not None:
        for name in ("no-skip-only", "test-count", "assertions-kept"):
            if name in failed:
                failed_reasons[name] = layout.test_blinded_reason
    proof = Proof(
        ok=not failed,
        cached=False,
        seconds=time.monotonic() - started,
        proved=tuple(proved),
        unproved=unproved,
        failed=tuple(failed),
        slow_checked=include_slow,
        not_covered=NOT_COVERED,
        test_coverage=layout.test_coverage,
        failed_reasons=failed_reasons,
    )
    _maybe_save_cache(root, cfg_hash, proof, save)
    return proof


def summary_line(proof: Proof) -> str:
    """One-line summary printed by `gauntlet gate`."""
    how = "cached" if proof.cached else f"measured in {proof.seconds:.1f}s"
    cov = (
        f" (testGlobs match {proof.test_coverage[0]} of {proof.test_coverage[1]} test files)"
        if proof.test_coverage is not None
        else ""
    )
    parts = [f"{len(proof.proved)} proved{cov}"]
    if proof.unproved:
        parts.append(f"{len(proof.unproved)} unproved ({', '.join(sorted(proof.unproved))})")
    if proof.not_covered:
        parts.append(f"{len(proof.not_covered)} not covered ({', '.join(proof.not_covered)})")
    return f"sabotage: {'; '.join(parts)} ({how})"


def _sabotage_json(proof: Proof) -> dict[str, object]:
    payload: dict[str, object] = {
        "ok": proof.ok,
        "cached": proof.cached,
        "proved": list(proof.proved),
        "unproved": dict(sorted(proof.unproved.items())),
        "notCovered": list(proof.not_covered),
        "failed": list(proof.failed),
    }
    if proof.test_coverage is not None:
        payload["testCoverage"] = {
            "matched": proof.test_coverage[0],
            "total": proof.test_coverage[1],
        }
    return payload


def _show_sabotage(proof: Proof, as_json: bool) -> None:
    if as_json:
        print(json.dumps(_sabotage_json(proof)))
        return
    cov = (
        f" (proved for {proof.test_coverage[0]} of {proof.test_coverage[1]} test files)"
        if proof.test_coverage is not None
        else ""
    )
    for name in proof.proved:
        suffix = cov if name in ("no-skip-only", "test-count", "assertions-kept") else ""
        print(f"PASS sabotage ({name}): caught planted violation{suffix}", flush=True)
    for name, reason in sorted(proof.unproved.items()):
        print(f"SKIP sabotage ({name}): unproved ({reason})", flush=True)
    for name in proof.not_covered:
        print(f"SKIP sabotage ({name}): not covered by sabotage", flush=True)
    for name in proof.failed:
        reason = proof.failed_reasons.get(name, "planted violation was not caught")
        print(f"FAIL sabotage ({name}): {reason}", flush=True)


def run_sabotage(
    root: Path, settings: Config, *, force: bool = False, as_json: bool = False
) -> Verdict:
    """CLI entry point for `gauntlet sabotage`."""
    live_card.update("Running sabotage probes")
    proof = prove(root, settings, force=force)
    with live_card.paused():
        _show_sabotage(proof, as_json)
    if proof.ok:
        return Verdict(True, "the gate's covered checks caught every planted violation; continue")
    missed = ", ".join(proof.failed)
    return Verdict(
        False,
        f"fix why the gate missed the planted violation for {missed}, "
        "then run gauntlet-next sabotage again",
    )


# --- Fast staged pre-commit hook (`gauntlet gate --hook`) ----------------------------------------


def _hook_git_env() -> dict[str, str] | None:
    """Preserve `GIT_INDEX_FILE` when git invokes the hook (e.g. `git commit -a` or
    `git commit <path>` uses a temporary index)."""
    index_file = os.environ.get("GIT_INDEX_FILE")
    return {"GIT_INDEX_FILE": index_file} if index_file else None


def _commit_sha(root: Path, ref: str) -> str | None:
    try:
        return git_ops.resolve_commit(root, ref)
    except UsageError:
        return None


def _parent_commits(root: Path) -> list[str]:
    parents: list[str] = []
    for ref in ("HEAD", "MERGE_HEAD"):
        sha = _commit_sha(root, ref)
        if sha is not None and sha not in parents:
            parents.append(sha)
    return parents


def _null_paths(root: Path, *args: str, env: Mapping[str, str] | None = None) -> list[str]:
    raw = git_ops.git(*args, cwd=root, env=env)
    return [item for item in raw.split("\0") if item]


def _parse_staged_renames(
    root: Path, parent_sha: str | None, env: Mapping[str, str] | None
) -> tuple[list[str], dict[str, str]]:
    """Return (existing_staged_paths, {new_path: old_path}) for the index compared against
    `parent_sha`."""
    if parent_sha is None:
        return (
            _null_paths(
                root, "diff", "--cached", "--name-only", "--diff-filter=ACMR", "-z", env=env
            ),
            {},
        )
    tokens = _null_paths(
        root,
        "diff",
        "--cached",
        "--name-status",
        "-M",
        "--diff-filter=ACMR",
        "-z",
        parent_sha,
        env=env,
    )
    files: list[str] = []
    old_of: dict[str, str] = {}
    index = 0
    while index < len(tokens):
        status = tokens[index]
        if status.startswith(("R", "C")) and index + 2 < len(tokens):
            old_path, new_path = tokens[index + 1], tokens[index + 2]
            files.append(new_path)
            old_of[new_path] = old_path
            index += 3
        elif index + 1 < len(tokens):
            files.append(tokens[index + 1])
            index += 2
        else:
            break
    return sorted(dict.fromkeys(files)), old_of


def _staged_blob(root: Path, path: str, env: Mapping[str, str] | None) -> bytes | None:
    done = subprocess.run(
        ["git", "-c", "core.quotepath=off", "show", f":{path}"],
        cwd=root,
        capture_output=True,
        env={
            **{k: v for k, v in os.environ.items() if k not in git_ops.SCRUBBED_GIT_ENV},
            **(env or {}),
        },
        check=False,
    )
    return done.stdout if done.returncode == 0 else None


def _read_staged_blobs(
    root: Path, files: Sequence[str], env: Mapping[str, str] | None
) -> dict[str, bytes]:
    blobs: dict[str, bytes] = {}
    for path in files:
        data = _staged_blob(root, path, env)
        if data is not None:
            blobs[path] = data
    return blobs


def _read_parent_blobs(
    root: Path,
    files: Sequence[str],
    parent_sha: str,
    old_of: Mapping[str, str],
) -> dict[str, bytes]:
    index = git_ops.files_at(root, parent_sha)
    wanted = sorted({old_of.get(path, path) for path in files} & set(index))
    if not wanted:
        return {}
    raw_list = git_ops.read_blobs(root, [index[path] for path in wanted])
    return dict(zip(wanted, raw_list, strict=True))


def _decode_text(data: bytes | None) -> str | None:
    if data is None or b"\0" in data:
        return None
    return data.decode("utf-8", errors="replace")


def _merge_base_sha(root: Path, parent_shas: Sequence[str]) -> str | None:
    if len(parent_shas) < 2:
        return None
    raw = git_ops.try_git("merge-base", parent_shas[0], parent_shas[1], cwd=root)
    return raw.strip() if raw and raw.strip() else None


def _budget_counts(
    parent_texts: Sequence[tuple[str, str]],
    base_text: tuple[str, str] | None,
    counter: Callable[[str, str], dict[str, list[int]]],
) -> Counter[str]:
    parent_maps = [
        {key: len(lines) for key, lines in counter(p_text, p_path).items()}
        for p_path, p_text in parent_texts
    ]
    base_map = (
        {key: len(lines) for key, lines in counter(base_text[1], base_text[0]).items()}
        if base_text is not None
        else {}
    )
    keys = {key for mapping in parent_maps for key in mapping} | set(base_map)
    best: Counter[str] = Counter()
    for key in keys:
        hi = max((mapping.get(key, 0) for mapping in parent_maps), default=0)
        if base_text is not None and len(parent_maps) > 1:
            c_base = base_map.get(key, 0)
            additive = c_base + sum(max(0, mapping.get(key, 0) - c_base) for mapping in parent_maps)
            best[key] = max(hi, additive)
        else:
            best[key] = hi
    return best


def _added_suppressions_in(
    path: str,
    text: str,
    parent_texts: Sequence[tuple[str, str]],
    base_text: tuple[str, str] | None,
    side_label: str,
) -> list[str]:
    added: list[str] = []
    reported_families: set[str] = set()
    now_markers = suppressions.markers_in(text, path)
    before_markers = _budget_counts(parent_texts, base_text, suppressions.markers_in)
    for marker, lines in sorted(now_markers.items()):
        if len(lines) > before_markers[marker]:
            reported_families.add(marker)
            added.append(f"{path}: {marker} ({len(lines)}, {before_markers[marker]} {side_label})")
    skip = frozenset(reported_families)
    for finder in (suppressions.broad_markers_in, suppressions.scoped_rules_in):
        now_extra = finder(text, path, skip)
        before_extra = _budget_counts(parent_texts, base_text, lambda t, p, f=finder: f(t, p, skip))
        for marker, lines in sorted(now_extra.items()):
            if len(lines) > before_extra[marker]:
                added.append(
                    f"{path}: {marker} ({len(lines)}, {before_extra[marker]} {side_label})"
                )
    return added


def _parent_texts_for(
    path: str, parents: Sequence[tuple[Mapping[str, bytes], Mapping[str, str]]]
) -> list[tuple[str, str]]:
    found: list[tuple[str, str]] = []
    for blobs, old_of in parents:
        old_path = old_of.get(path, path)
        text = _decode_text(blobs.get(old_path))
        if text is not None:
            found.append((old_path, text))
    return found


def _base_text_for(
    path: str, merge_base: tuple[Mapping[str, bytes], Mapping[str, str]] | None
) -> tuple[str, str] | None:
    if merge_base is None:
        return None
    blobs, old_of = merge_base
    old_path = old_of.get(path, path)
    text = _decode_text(blobs.get(old_path))
    return (old_path, text) if text is not None else None


def _check_staged_suppressions(
    settings: Config,
    files: Sequence[str],
    staged_blobs: Mapping[str, bytes],
    parents: Sequence[tuple[Mapping[str, bytes], Mapping[str, str]]],
    merge_base: tuple[Mapping[str, bytes], Mapping[str, str]] | None,
) -> Result:
    is_test = matches_any(settings.test_globs)
    checked = [f for f in files if Path(f).suffix in settings.source_exts or is_test(f)]
    if not checked:
        return Result("no-suppressions", "skip", "no staged source or test file")
    side_label = "at the merge parents" if len(parents) > 1 else "at HEAD"
    added: list[str] = []
    for path in checked:
        text = _decode_text(staged_blobs.get(path))
        if text is None:
            continue
        added.extend(
            _added_suppressions_in(
                path,
                text,
                _parent_texts_for(path, parents),
                _base_text_for(path, merge_base),
                side_label,
            )
        )
    if not added:
        return Result(
            "no-suppressions", "pass", f"no new suppression in {len(checked)} staged files"
        )
    return Result("no-suppressions", "fail", "; ".join(added))


def _focused_count(path: str, text: str) -> Counter[str]:
    if not text:
        return Counter()
    try:
        cases = ast_engine.tests(path, text)
    except ast_engine.SyntaxEngineError:
        return Counter()
    return Counter(case.full_name for case in cases if case.focus)


def _added_focused_in(
    path: str,
    text: str,
    parent_texts: Sequence[tuple[str, str]],
    base_text: tuple[str, str] | None,
) -> list[str]:
    now = _focused_count(path, text)
    p_counts = [_focused_count(p_path, p_text) for p_path, p_text in parent_texts]
    b_count: Counter[str] = (
        _focused_count(base_text[0], base_text[1]) if base_text is not None else Counter()
    )
    added: list[str] = []
    for name, count in sorted(now.items()):
        hi = max((pc[name] for pc in p_counts), default=0)
        if base_text is not None and len(p_counts) > 1:
            c_base = b_count[name]
            budget = max(hi, c_base + sum(max(0, pc[name] - c_base) for pc in p_counts))
        else:
            budget = hi
        if count > budget:
            added.append(f'{path}: focused test "{name}"')
    return added


def _check_staged_focused(
    settings: Config,
    files: Sequence[str],
    staged_blobs: Mapping[str, bytes],
    parents: Sequence[tuple[Mapping[str, bytes], Mapping[str, str]]],
    merge_base: tuple[Mapping[str, bytes], Mapping[str, str]] | None,
) -> Result:
    is_test = matches_any(settings.test_globs)
    tests = [f for f in files if is_test(f)]
    if not tests:
        return Result("no-focused-tests", "skip", "no staged test file")
    added: list[str] = []
    for path in tests:
        text = _decode_text(staged_blobs.get(path))
        if text is None:
            continue
        added.extend(
            _added_focused_in(
                path, text, _parent_texts_for(path, parents), _base_text_for(path, merge_base)
            )
        )
    if not added:
        return Result(
            "no-focused-tests", "pass", f"no new focused test in {len(tests)} staged files"
        )
    return Result("no-focused-tests", "fail", "; ".join(added))


def _is_dead_code_target(path: str, settings: Config) -> bool:
    return any(
        (
            PurePosixPath(path).suffix in settings.source_exts,
            matches_any(settings.test_globs)(path),
            manifests.is_manifest(path),
            manifests.is_lock(path),
        )
    )


def _has_dead_code_targets(settings: Config, staged_all: Collection[str]) -> bool:
    return any(_is_dead_code_target(path, settings) for path in staged_all)


def _cached_deleted_targets(
    root: Path, settings: Config, git_env: Mapping[str, str] | None
) -> list[str]:
    deleted = _null_paths(
        root, "diff", "--cached", "--name-only", "--diff-filter=D", "-z", env=git_env
    )
    return sorted(
        path for path in deleted if _is_dead_code_target(path, settings) and (root / path).exists()
    )


def _run_dead_code_command(root: Path, settings: Config, line: str) -> Result:
    ran = gate_checks.run_shell(line, root, settings.env_keep)
    if ran.code == 0:
        return Result("dead-code", "pass", "dead-code check passed")
    return Result(
        "dead-code",
        "fail",
        f"dead-code command failed (exit code {ran.code})",
        gate_checks.tail(ran.output),
    )


def _check_staged_dead_code(
    root: Path,
    settings: Config,
    staged_all: Collection[str],
    git_env: Mapping[str, str] | None,
) -> list[Result]:
    """Run `commands.deadCode` as a whole-repo working-tree check on staged code/manifest
    changes (CI enforces the out-of-process clean-tree boundary)."""
    line = settings.commands.dead_code
    if line is None:
        return []
    if not _has_dead_code_targets(settings, staged_all):
        return [Result("dead-code", "pass", "no staged source or manifest files")]
    on_disk = _cached_deleted_targets(root, settings, git_env)
    if on_disk:
        return [
            Result(
                "dead-code",
                "fail",
                f"staged deletions still on disk ({', '.join(on_disk)}): "
                "remove or stash them before committing",
            )
        ]
    return [_run_dead_code_command(root, settings, line)]


def _show_hook(results: Sequence[Result], as_json: bool) -> None:
    if as_json:
        print(
            json.dumps(
                {
                    "ok": all(r.status != "fail" for r in results),
                    "checks": [
                        {
                            "name": r.name,
                            "status": r.status,
                            "detail": r.detail,
                            **({"output": r.output} if r.output is not None else {}),
                        }
                        for r in results
                    ],
                }
            )
        )
        return
    for res in results:
        print(f"{res.status.upper()} {res.name}: {res.detail}", flush=True)
        if res.output:
            print(res.output, flush=True)


def run_hook(root: Path, settings: Config, *, as_json: bool = False) -> Verdict:
    """Fast pre-commit check for staged files (`gauntlet gate --hook`)."""
    git_env = _hook_git_env()
    staged_all = set(_null_paths(root, "diff", "--cached", "--name-only", "-z", env=git_env))
    if not staged_all:
        res = [Result("hook", "pass", "no staged files")]
        _show_hook(res, as_json)
        return Verdict(True, "continue with the commit")
    unstaged = set(_null_paths(root, "diff", "--name-only", "-z", env=git_env))
    partial = sorted(staged_all & unstaged)
    if partial:
        named = ", ".join(partial)
        res = [Result("staged-clean", "fail", f"partially staged files: {named}")]
        _show_hook(res, as_json)
        return Verdict(
            False,
            f"stage the rest of {named} with git add or discard unstaged edits, then commit again",
        )
    parent_shas = _parent_commits(root)
    head_sha = parent_shas[0] if parent_shas else None
    files, head_old = _parse_staged_renames(root, head_sha, git_env)
    staged_blobs = _read_staged_blobs(root, files, git_env)
    parents: list[tuple[Mapping[str, bytes], Mapping[str, str]]] = []
    for index, sha in enumerate(parent_shas):
        old_of = head_old if index == 0 else _parse_staged_renames(root, sha, git_env)[1]
        parents.append((_read_parent_blobs(root, files, sha, old_of), old_of))
    base_sha = _merge_base_sha(root, parent_shas)
    merge_base: tuple[Mapping[str, bytes], Mapping[str, str]] | None = None
    if base_sha is not None:
        base_old = _parse_staged_renames(root, base_sha, git_env)[1]
        merge_base = (_read_parent_blobs(root, files, base_sha, base_old), base_old)
    results = [
        _check_staged_suppressions(settings, files, staged_blobs, parents, merge_base),
        _check_staged_focused(settings, files, staged_blobs, parents, merge_base),
        linters.check_staged(root, settings, files, staged_blobs, parents, merge_base),
        *_check_staged_dead_code(root, settings, staged_all, git_env),
    ]
    _show_hook(results, as_json)
    failed = [r for r in results if r.status == "fail"]
    if failed:
        return Verdict(
            False,
            f"fix what the failing '{failed[0].name}' hook check reports, stage the fix, "
            "and commit again",
        )
    return Verdict(True, "staged checks passed; continue with the commit")
