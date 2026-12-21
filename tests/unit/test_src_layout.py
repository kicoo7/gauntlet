import importlib
import json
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
