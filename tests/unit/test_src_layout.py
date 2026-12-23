import importlib
import json
import sys
from pathlib import Path

import pytest

from tests.conftest import Repo, RunCli

ROOT = Path(__file__).parents[2]
PACKAGE = ROOT / "src" / "gauntlet"

SETUP_MODULES = (
    "setup_scan",
    "freshness",
    "scan_files",
    "scan_git",
    "scan_hooks",
    "scan_probe",
    "scan_scripts",
)

CORE_MODULES_A = ("errors", "atomic", "config", "workers", "state", "brand")

CORE_MODULES_B = ("git_ops", "approvals", "caps", "models")

GATE_MODULES_A = ("gate", "baseline", "check_files", "tiers", "harden", "bench", "sabotage")

GATE_MODULES_B = ("gate_checks", "related", "import_graph", "manifests")

GATE_PROTOCOL_MODULES = ("plan", "plan_checks", "review_quotes", "locks")

GATE_STATIC_MODULES = (
    "linters",
    "rules",
    "type_checks",
    "type_reports",
    "dep_audit",
    "dep_checks",
    "advisories",
    "secret_scan",
    "suppressions",
    "conventions",
)

GATE_TESTING_MODULES = (
    "suite_runs",
    "suite_reports",
    "coverage_checks",
    "coverage_reports",
    "quality",
    "mutation_check",
    "mutation_trees",
    "unit_repeat",
    "scenarios",
    "anticheat",
    "isolation_scan",
)

TOP_LEVEL_ENTRIES = frozenset(
    {"__init__.py", "cli.py", "agents", "ci", "core", "gate", "memory", "setup"}
)

KNOWN_LAZY_EDGE = (
    "src/gauntlet/gate/gate_checks.py",
    "src/gauntlet/gate/ast_engine/__init__.py",
)


def assert_moved(package: str, names: tuple[str, ...]) -> None:
    """Each module of `names` loads from `gauntlet.<package>`, from a file in that folder, and
    its old file at the top of src/gauntlet is gone."""
    folder = PACKAGE.joinpath(*package.split("."))
    for name in names:
        module = importlib.import_module(f"gauntlet.{package}.{name}")
        assert module.__file__ is not None, name
        assert Path(module.__file__).resolve() == (folder / f"{name}.py").resolve(), name
        assert not (PACKAGE / f"{name}.py").exists(), name


@pytest.mark.usefixtures("bin_dir")
def test_s1_setup_package_holds_scanner_and_freshness_modules(
    js_repo: Repo, run_cli: RunCli
) -> None:
    assert_moved("setup", SETUP_MODULES)
    assert (PACKAGE / "setup" / "__init__.py").is_file()

    scanned = run_cli("init-scan", "--json", cwd=js_repo.root)
    fresh = run_cli("check-freshness", cwd=js_repo.root)

    assert scanned.code == 0, scanned.err
    assert json.loads(scanned.out)["manifests"] == [
        {"path": "package.json", "name": "shop", "dependencies": []}
    ]
    assert fresh.out == "missing: this repository has no .gauntlet/setup.md\n"


def test_s2_core_package_holds_plumbing_modules_and_no_loaded_module_is_named_like_a_test() -> None:
    assert_moved("core", CORE_MODULES_A)
    assert (PACKAGE / "core" / "__init__.py").is_file()

    importlib.import_module("gauntlet.cli")

    named_like_tests = sorted(
        name
        for name, module in list(sys.modules.items())
        if (name == "gauntlet" or name.startswith("gauntlet."))
        and (file := getattr(module, "__file__", None)) is not None
        and (Path(file).name.startswith("test_") or Path(file).name.endswith("_test.py"))
    )
    assert named_like_tests == []


def test_s3_core_package_holds_git_governance_and_models_with_toml(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    assert_moved("core", CORE_MODULES_B)
    assert (PACKAGE / "core" / "models.toml").is_file()
    assert not (PACKAGE / "models.toml").exists()

    monkeypatch.setenv("HOME", str(tmp_path))
    models = importlib.import_module("gauntlet.core.models")
    table = models.load()

    assert table.user == frozenset()
    assert table.text("families", "claude", "prefix") == "claude-"


def test_s4_gate_package_holds_engine_root_modules_and_ast_engine_without_shadowing() -> None:
    assert (PACKAGE / "gate" / "__init__.py").is_file()
    assert_moved("gate", GATE_MODULES_A)

    ast_engine = importlib.import_module("gauntlet.gate.ast_engine")
    assert ast_engine.__file__ is not None
    assert (
        Path(ast_engine.__file__).resolve()
        == (PACKAGE / "gate" / "ast_engine" / "__init__.py").resolve()
    )
    assert callable(ast_engine.resolve_imports)
    old_folder = PACKAGE / "ast_engine"
    assert not old_folder.exists() or list(old_folder.glob("*.py")) == []


def test_s5_gate_package_holds_shared_helpers_and_graph_modules() -> None:
    assert_moved("gate", GATE_MODULES_B)


def test_s6_gate_protocol_package_holds_plan_review_and_lock_modules() -> None:
    assert (PACKAGE / "gate" / "protocol" / "__init__.py").is_file()
    assert_moved("gate.protocol", GATE_PROTOCOL_MODULES)


def test_s7_gate_static_package_holds_static_analysis_modules() -> None:
    assert (PACKAGE / "gate" / "static" / "__init__.py").is_file()
    assert_moved("gate.static", GATE_STATIC_MODULES)


def _top_level_entries(folder: Path) -> set[str]:
    entries: set[str] = set()
    for child in folder.iterdir():
        if child.name == "__pycache__":
            continue
        if child.is_dir() and not any(child.rglob("*.py")):
            continue
        entries.add(child.name)
    return entries


def test_s8_gate_testing_package_and_clean_top_level_layout_without_cycles() -> None:
    from gauntlet.gate import ast_engine, import_graph

    assert (PACKAGE / "gate" / "testing" / "__init__.py").is_file()
    assert_moved("gate.testing", GATE_TESTING_MODULES)
    assert _top_level_entries(PACKAGE) == TOP_LEVEL_ENTRIES

    files = sorted(
        file.relative_to(ROOT).as_posix()
        for file in PACKAGE.rglob("*.py")
        if "__pycache__" not in file.parts
    )
    edges = [(edge.source, edge.target) for edge in ast_engine.resolve_imports(ROOT, files)]
    assert edges
    assert KNOWN_LAZY_EDGE in edges

    remaining = [edge for edge in edges if edge != KNOWN_LAZY_EDGE]
    assert import_graph.sccs(remaining) == []
