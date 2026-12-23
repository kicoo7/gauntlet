import configparser
import importlib.metadata
import os
import shutil
import subprocess
import sys
import tarfile
import tomllib
import zipfile
from pathlib import Path
from typing import Any

import pytest

from gauntlet import __version__, cli

ROOT = Path(__file__).parents[2]
OUTER_ENV = dict(os.environ)
UV = shutil.which("uv")
EXPECTED_SKILLS = (
    "gauntlet-code",
    "gauntlet-plan",
    "gauntlet-retro",
    "gauntlet-run",
    "gauntlet-setup",
)
EXPECTED_ROLES = ("planner", "plan_reviewer", "coder", "code_reviewer")
GITHUB_URL = "https://github.com/kicoo7/gauntlet"


def _uv(*command: str) -> None:
    subprocess.run(command, env=OUTER_ENV, check=True, capture_output=True)


def test_s31_pyproject_declares_gauntlet_loop_metadata_scripts_and_bundling() -> None:
    data: dict[str, Any] = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    project: dict[str, Any] = data["project"]
    urls: dict[str, str] = project.get("urls", {})
    classifiers: list[str] = project.get("classifiers", [])
    authors: list[dict[str, str]] = project.get("authors", [])
    keywords: list[str] = project.get("keywords", [])

    assert project["name"] == "gauntlet-loop"
    assert authors and all(author.get("name") for author in authors)
    assert keywords and all(isinstance(word, str) and word for word in keywords)
    assert "License :: OSI Approved :: MIT License" in classifiers
    assert "Programming Language :: Python :: 3.12" in classifiers
    assert urls.get("Homepage") == GITHUB_URL
    assert urls.get("Repository") == GITHUB_URL
    assert urls.get("Issues") == f"{GITHUB_URL}/issues"
    assert project["scripts"] == {
        "gauntlet": "gauntlet.cli:main",
        "gauntlet-next": "gauntlet.cli:main",
    }

    hatch_targets: dict[str, Any] = data["tool"]["hatch"]["build"]["targets"]
    assert hatch_targets["wheel"]["force-include"]["skills"] == "gauntlet/skills"
    assert set(hatch_targets["sdist"]["include"]) >= {
        "/src",
        "/skills",
        "/README.md",
        "/LICENSE",
    }


def test_s31_wheel_and_sdist_bundle_metadata_scripts_skills_and_run_version(
    tmp_path: Path,
) -> None:
    if UV is None:
        pytest.skip("uv is not installed, so no distribution was built")
    dist_dir = tmp_path / "dist"
    site = tmp_path / "site"
    _uv(UV, "build", "--wheel", "--sdist", "--out-dir", str(dist_dir), str(ROOT))

    (wheel,) = dist_dir.glob("gauntlet_loop-*.whl")
    (sdist,) = dist_dir.glob("gauntlet_loop-*.tar.gz")

    with zipfile.ZipFile(wheel) as packed:
        wheel_names = set(packed.namelist())
        for skill in EXPECTED_SKILLS:
            assert f"gauntlet/skills/{skill}/SKILL.md" in wheel_names
        for role in EXPECTED_ROLES:
            assert f"gauntlet/agents/{role}/prompt.md" in wheel_names
        assert "gauntlet/core/models.toml" in wheel_names
        assert any(name.endswith("/LICENSE") or name == "LICENSE" for name in wheel_names)

        (entry_points_name,) = [
            name for name in wheel_names if name.endswith(".dist-info/entry_points.txt")
        ]
        parser = configparser.ConfigParser()
        parser.read_string(packed.read(entry_points_name).decode("utf-8"))
        assert dict(parser["console_scripts"]) == {
            "gauntlet": "gauntlet.cli:main",
            "gauntlet-next": "gauntlet.cli:main",
        }

    with tarfile.open(sdist, "r:gz") as archive:
        sdist_names = [member.name for member in archive.getmembers()]
        assert any(name.endswith("/src/gauntlet/core/models.toml") for name in sdist_names)
        for skill in EXPECTED_SKILLS:
            assert any(name.endswith(f"/skills/{skill}/SKILL.md") for name in sdist_names)
        assert any(name.endswith("/README.md") for name in sdist_names)
        assert any(name.endswith("/LICENSE") for name in sdist_names)

    for skill in EXPECTED_SKILLS:
        assert (ROOT / "skills" / skill / "SKILL.md").is_file()

    target = ["--python", sys.executable, "--target", str(site)]
    _uv(UV, "pip", "install", "--no-deps", *target, str(wheel))

    (dist_info,) = site.glob("gauntlet_loop-*.dist-info")
    installed = importlib.metadata.PathDistribution(dist_info)
    assert installed.metadata["Name"] == "gauntlet-loop"
    installed_scripts = {
        ep.name: ep.value for ep in installed.entry_points if ep.group == "console_scripts"
    }
    assert installed_scripts == {
        "gauntlet": "gauntlet.cli:main",
        "gauntlet-next": "gauntlet.cli:main",
    }

    command = (
        "import sys; sys.path.insert(0, sys.argv[1]); "
        "from gauntlet import cli; sys.exit(cli.main(sys.argv[2:]))"
    )
    done = subprocess.run(
        [sys.executable, "-I", "-c", command, str(site), "version"],
        env=OUTER_ENV,
        capture_output=True,
        text=True,
        cwd=tmp_path,
    )
    assert done.returncode == 0, done.stderr
    assert done.stdout == f"{cli.PROG} {__version__}\n"
    assert done.stderr.startswith("next: ")
