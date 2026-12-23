import json
import subprocess
import sys
from pathlib import Path
from typing import cast

ROOT = Path(__file__).parents[2]
RUFF = str(Path(sys.executable).parent / "ruff")
ARGS = ("--output-format", "json")

FAMILY_SAMPLES = {
    "A001": "max = 1\n",
    "PIE790": 'class Empty:\n    """Holds nothing."""\n\n    pass\n',
    "RET505": (
        "def sign(number):\n    if number < 0:\n        return -1\n    else:\n        return 1\n"
    ),
    "DTZ005": "import datetime\n\nNOW = datetime.datetime.now()\n",
    "ERA001": "# total = price * count\n",
    "RUF009": (
        "from dataclasses import dataclass\n\n\n@dataclass\nclass Base:\n"
        "    note: str = ''\n\n\n@dataclass(frozen=True)\nclass Scope:\n    base: Base = Base()\n"
    ),
    "PERF401": (
        "def doubled(numbers):\n    found = []\n    for number in numbers:\n"
        "        found.append(number * 2)\n    return found\n"
    ),
    "C409": "PAIR = tuple([1, 2])\n",
    "FURB167": 'import re\n\nWORD = re.compile("word", re.I)\n',
}
BANDIT_SAMPLE = (
    'import subprocess\n\npassword = "hunter2"\nsubprocess.run("ls -l", shell=True, check=False)\n'
)
QUIET_SAMPLE = (
    "import subprocess\n\n\ndef status(root):\n    assert root\n"
    '    return subprocess.run(["git", "status"], cwd=root, check=False)\n'
)


def codes(folder: Path, files: dict[str, str]) -> dict[str, set[str]]:
    """{file: the rule codes ruff reports in it} under the ruff.toml of this repository."""
    for name, source in files.items():
        (folder / name).parent.mkdir(parents=True, exist_ok=True)
        (folder / name).write_text(source, encoding="utf-8")
    done = subprocess.run(
        [
            RUFF,
            "check",
            "--config",
            str(ROOT / "ruff.toml"),
            "--no-cache",
            "--exit-zero",
            *ARGS,
            *files,
        ],
        cwd=folder,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        check=False,
    )
    hits = cast(list[dict[str, str]], json.loads(done.stdout))
    found: dict[str, set[str]] = {name: set() for name in files}
    for hit in hits:
        found[Path(hit["filename"]).relative_to(folder.resolve()).as_posix()].add(hit["code"])
    return found


def test_s1_each_new_rule_family_reports_its_violation_in_product_code(tmp_path: Path) -> None:
    files = {f"src/shop/{code.lower()}.py": source for code, source in FAMILY_SAMPLES.items()}
    found = codes(tmp_path, files)
    missed = [code for code in FAMILY_SAMPLES if code not in found[f"src/shop/{code.lower()}.py"]]
    assert missed == []


def test_s2_bandit_reports_in_product_code_and_stays_quiet_in_tests(tmp_path: Path) -> None:
    found = codes(tmp_path, {"src/shop/run.py": BANDIT_SAMPLE, "tests/test_run.py": BANDIT_SAMPLE})
    assert {"S105", "S602"} <= found["src/shop/run.py"]
    assert not {code for code in found["tests/test_run.py"] if code.startswith("S")}


def test_s3_an_assert_and_an_argument_list_subprocess_call_stay_unreported(tmp_path: Path) -> None:
    assert codes(tmp_path, {"src/shop/status.py": QUIET_SAMPLE}) == {"src/shop/status.py": set()}


def test_s4_the_code_of_this_repository_has_no_ruff_hit() -> None:
    done = subprocess.run(
        [RUFF, "check", "--no-cache", "--output-format", "concise", "src", "tests"],
        cwd=ROOT,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        check=False,
    )
    assert done.returncode == 0, done.stdout
