import os
from collections.abc import Mapping
from pathlib import Path

import pytest

from gauntlet.core import workers
from gauntlet.core.workers import Runner

ROOT = Path("/nowhere")
NO_ENV: dict[str, str] = {}


def cgroups(
    folder: Path, monkeypatch: pytest.MonkeyPatch, listing: str, files: Mapping[str, str]
) -> None:
    """Stand-ins for /proc/self/cgroup, holding `listing`, and for /sys/fs/cgroup, holding
    `files`."""
    for name, text in files.items():
        path = folder / "sys" / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="ascii")
    (folder / "sys").mkdir(exist_ok=True)
    (folder / "cgroup").write_text(listing, encoding="ascii")
    monkeypatch.setenv("GAUNTLET_CGROUP_ROOT", str(folder / "sys"))
    monkeypatch.setenv("GAUNTLET_PROC_CGROUP", str(folder / "cgroup"))


def test_a_cgroup_v2_quota_rounds_up(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    cgroups(tmp_path, monkeypatch, "0::/box\n", {"box/cpu.max": "150000 100000\n"})

    assert workers.quota_cpus() == 2


def test_the_tightest_quota_up_to_the_root_counts(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    files = {
        "cpu.max": "800000 100000\n",
        "outer/cpu.max": "300000 100000\n",
        "outer/inner/cpu.max": "max 100000\n",
    }
    cgroups(tmp_path, monkeypatch, "0::/outer/inner\n", files)

    assert workers.quota_cpus() == 3


def test_the_root_quota_counts_too(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    files = {"cpu.max": "100000 100000\n", "outer/cpu.max": "400000 100000\n"}
    cgroups(tmp_path, monkeypatch, "0::/outer\n", files)

    assert workers.quota_cpus() == 1


def test_a_cgroup_v1_quota(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    files = {
        "cpu,cpuacct/job/cpu.cfs_quota_us": "250000\n",
        "cpu,cpuacct/job/cpu.cfs_period_us": "100000\n",
    }
    listing = "4:memory:/job\n3:cpu,cpuacct:/job\n"
    cgroups(tmp_path, monkeypatch, listing, files)

    assert workers.quota_cpus() == 3


def test_a_cgroup_v1_controller_folder_of_its_own_name(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    files = {"cpu/job/cpu.cfs_quota_us": "50000\n", "cpu/job/cpu.cfs_period_us": "100000\n"}
    cgroups(tmp_path, monkeypatch, "3:cpuacct,cpu:/job\n", files)

    assert workers.quota_cpus() == 1


@pytest.mark.parametrize(
    ("listing", "files"),
    [
        ("0::/box\n", {}),
        ("0::/box\n", {"box/cpu.max": "max 100000\n"}),
        ("0::/box\n", {"box/cpu.max": "-1 100000\n"}),
        ("0::/box\n", {"box/cpu.max": "0 100000\n"}),
        ("0::/box\n", {"box/cpu.max": "100000 0\n"}),
        ("0::/box\n", {"box/cpu.max": "lots 100000\n"}),
        ("0::/box\n", {"box/cpu.max": "100000\n"}),
        ("3:cpu:/job\n", {"cpu/job/cpu.cfs_quota_us": "-1\n", "cpu/job/cpu.cfs_period_us": "1\n"}),
        ("3:cpu:/job\n", {"cpu/job/cpu.cfs_quota_us": "100000\n"}),
        ("4:memory:/job\n", {"memory/job/cpu.cfs_quota_us": "1\n"}),
        ("3:cpu:/job\n", {}),
        ("garbage\n", {"cpu.max": "100000 100000\n"}),
        (
            "3:cpuacct:/job\n",
            {"cpuacct/job/cpu.cfs_quota_us": "1\n", "cpuacct/job/cpu.cfs_period_us": "1\n"},
        ),
    ],
)
def test_no_quota(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, listing: str, files: Mapping[str, str]
) -> None:
    cgroups(tmp_path, monkeypatch, listing, files)

    assert workers.quota_cpus() is None


def test_no_cgroup_listing_means_no_quota(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("GAUNTLET_PROC_CGROUP", str(tmp_path / "missing"))

    assert workers.quota_cpus() is None


def test_usable_cpus_are_held_to_the_quota(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(os, "cpu_count", lambda: 8)
    monkeypatch.delattr(os, "sched_getaffinity", raising=False)
    monkeypatch.setattr(workers, "quota_cpus", lambda: 3)

    assert workers.usable_cpus() == 3


def test_usable_cpus_without_a_quota_are_the_machines(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(os, "cpu_count", lambda: 8)
    monkeypatch.delattr(os, "sched_getaffinity", raising=False)
    monkeypatch.setattr(workers, "quota_cpus", lambda: None)

    assert workers.usable_cpus() == 8


def test_usable_cpus_follow_the_affinity(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(os, "cpu_count", lambda: 8)

    def two(pid: int) -> set[int]:
        return {0, 1}

    monkeypatch.setattr(os, "sched_getaffinity", two, raising=False)
    monkeypatch.setattr(workers, "quota_cpus", lambda: 4)

    assert workers.usable_cpus() == 2


def test_usable_cpus_are_at_least_one(monkeypatch: pytest.MonkeyPatch) -> None:
    def refused(pid: int) -> set[int]:
        raise OSError("not allowed")

    monkeypatch.setattr(os, "cpu_count", lambda: None)
    monkeypatch.setattr(os, "sched_getaffinity", refused, raising=False)
    monkeypatch.setattr(workers, "quota_cpus", lambda: None)

    assert workers.usable_cpus() == 1


@pytest.mark.parametrize(
    ("line", "found"),
    [
        ("npx jest --json --outputFile={out} {tests}", ("jest", None)),
        ("npx jest --runInBand {tests}", ("jest", "1")),
        ("npx jest -i {tests}", ("jest", "1")),
        ("npx jest --maxWorkers=50% {tests}", ("jest", "50%")),
        ("npx jest -w 3 {tests}", ("jest", "3")),
        ("npx jest -w3 {tests}", ("jest", "3")),
        ("npx jest --maxWorkers {tests}", ("jest", "")),
        ("npx jest --maxWorkers=2 --maxWorkers=5", ("jest", "5")),
        ("npx vitest run --reporter=json {tests}", ("vitest", None)),
        ("npx vitest run --no-file-parallelism", ("vitest", "1")),
        ("npx vitest run --fileParallelism=false", ("vitest", "1")),
        ("npx vitest run --maxWorkers 2", ("vitest", "2")),
        ("./node_modules/.bin/vitest run", ("vitest", None)),
        ("pytest --junitxml={out} {tests}", ("pytest", "1")),
        ("uv run pytest -n 4 {tests}", ("pytest", "4")),
        ("uv run pytest --numprocesses=auto", ("pytest", None)),
    ],
)
def test_what_the_gate_reads_of_a_test_command(line: str, found: tuple[str, str | None]) -> None:
    read = workers.read(line, ROOT)

    assert (read.name, read.own) == found
    assert read.tokens is not None


def test_a_command_the_gate_does_not_know_is_not_read() -> None:
    assert workers.read("python run_tests.py {tests}", ROOT) == Runner(None)


@pytest.mark.parametrize(
    "line",
    [
        "npm run build && npx jest {tests}",
        "npx jest $(cat list) {tests}",
        "npx jest `cat list`",
        "npx jest 'unclosed",
        "npx jest {tests} | tee log",
    ],
)
def test_more_than_one_command_is_not_read(line: str) -> None:
    assert workers.read(line, ROOT) == Runner("jest")


def test_pytest_runs_in_workers_when_xdist_is_configured(tmp_path: Path) -> None:
    (tmp_path / "pytest.ini").write_text("[pytest]\naddopts = -n auto\n", encoding="utf-8")

    assert workers.read("pytest {tests}", tmp_path).own is None


def test_pytest_runs_in_workers_when_its_options_say_so(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("PYTEST_ADDOPTS", "-q -n 4")

    assert workers.read("pytest {tests}", ROOT).own is None


@pytest.mark.parametrize(
    ("runner", "found"),
    [
        ("jest", (["--maxWorkers=2"], NO_ENV)),
        (
            "vitest",
            (
                ["--maxWorkers=2"],
                {
                    "VITEST_MAX_THREADS": "2",
                    "VITEST_MAX_FORKS": "2",
                    "VITEST_MIN_THREADS": "1",
                    "VITEST_MIN_FORKS": "1",
                },
            ),
        ),
        ("pytest", (["-n", "2"], NO_ENV)),
    ],
)
def test_the_arguments_that_cap_a_runner(
    runner: str, found: tuple[list[str], dict[str, str]]
) -> None:
    assert workers.cap(runner, 2) == found


@pytest.mark.parametrize(
    ("tokens", "found"),
    [
        (["npm", "run", "test", "a.ts"], ["--", "-w"]),
        (["npm", "test"], ["--", "-w"]),
        (["/usr/bin/npm", "t"], ["--", "-w"]),
        (["npm", "run", "test", "--", "a.ts"], ["-w"]),
        (["npm", "exec", "jest"], ["-w"]),
        (["npm"], ["-w"]),
        (["pnpm", "run", "test"], ["-w"]),
        (["npx", "jest"], ["-w"]),
    ],
)
def test_arguments_go_past_npm_to_the_runner(tokens: list[str], found: list[str]) -> None:
    assert workers.after(tokens, ["-w"]) == found


def test_no_arguments_need_no_separator() -> None:
    assert workers.after(["npm", "test"], []) == []


@pytest.mark.parametrize(
    ("line", "found"),
    [
        ("npx jest {tests}", ("npx jest {tests} --maxWorkers=2", NO_ENV)),
        ("npx jest -w 4 {tests}", ("npx jest -w 4 {tests} --maxWorkers=2", NO_ENV)),
        ("npx jest -w 50% {tests}", ("npx jest -w 50% {tests} --maxWorkers=2", NO_ENV)),
        ("npx jest -w 2 {tests}", ("npx jest -w 2 {tests}", NO_ENV)),
        ("npx jest -w 1 {tests}", ("npx jest -w 1 {tests}", NO_ENV)),
        ("npx jest --runInBand {tests}", ("npx jest --runInBand {tests}", NO_ENV)),
        ("pytest {tests}", ("pytest {tests}", NO_ENV)),
        ("pytest -n 8 {tests}", ("pytest -n 8 {tests} -n 2", NO_ENV)),
        ("npm run jest {tests}", ("npm run jest {tests} -- --maxWorkers=2", NO_ENV)),
        ("npm run test {tests}", ("npm run test {tests}", NO_ENV)),
        ("python run.py {tests}", ("python run.py {tests}", NO_ENV)),
        ("make test && npx jest", ("make test && npx jest", NO_ENV)),
    ],
)
def test_a_command_capped_to_its_share(line: str, found: tuple[str, dict[str, str]]) -> None:
    assert workers.capped(line, ROOT, 2) == found


def test_a_vitest_command_is_capped_through_its_environment_too() -> None:
    line, env = workers.capped("npx vitest run {tests}", ROOT, 3)

    assert line == "npx vitest run {tests} --maxWorkers=3"
    assert env["VITEST_MAX_THREADS"] == "3"


@pytest.mark.parametrize(
    ("line", "expected"),
    [
        ("pytest {tests}", "pytest {tests} -x"),
        ("uv run pytest -q {tests}", "uv run pytest -q {tests} -x"),
        ("pytest -kfoo_x {tests}", "pytest -kfoo_x {tests} -x"),
        ("pytest -x {tests}", "pytest -x {tests}"),
        ("pytest -qx {tests}", "pytest -qx {tests}"),
        ("pytest --exitfirst {tests}", "pytest --exitfirst {tests}"),
        ("pytest --maxfail=1 {tests}", "pytest --maxfail=1 {tests}"),
        ("npx jest {tests}", "npx jest {tests} --bail"),
        ("npm run jest {tests}", "npm run jest {tests} -- --bail"),
        ("npm run jest -- {tests}", "npm run jest -- {tests} --bail"),
        ("npm run jest -- -- {tests}", "npm run jest -- -- {tests}"),
        ("npx jest -b {tests}", "npx jest -b {tests}"),
        ("npx jest --bail=2 {tests}", "npx jest --bail=2 {tests}"),
        ("npx vitest run {tests}", "npx vitest run {tests} --bail=1"),
        ("npx vitest run --bail=1 {tests}", "npx vitest run --bail=1 {tests}"),
        ("bun test", "bun test --bail=1"),
        ("bun test {tests}", "bun test {tests} --bail=1"),
        ("/opt/bin/bun.exe test {tests}", "/opt/bin/bun.exe test {tests} --bail=1"),
        ("bun test --bail=1 {tests}", "bun test --bail=1 {tests}"),
        ("bun", "bun"),
        ("bun run vitest {tests}", "bun run vitest {tests} --bail=1"),
        ("bun run build {tests}", "bun run build {tests}"),
        ("bun test 'unclosed", "bun test 'unclosed"),
        ("bun test `ls`", "bun test `ls`"),
        ("bun test {tests} | tee out", "bun test {tests} | tee out"),
        ("pytest -- {tests}", "pytest -- {tests}"),
        ("python run.py {tests}", "python run.py {tests}"),
    ],
)
def test_fail_fast_rewrites_known_runners_and_leaves_unsafe_lines_alone(
    line: str, expected: str
) -> None:
    assert workers.fail_fast(line, ROOT) == expected


def test_pytest_single_worker_cap_uses_n0_and_multi_keeps_count() -> None:
    assert workers.cap("pytest", 1) == (["-n", "0"], NO_ENV)
    assert workers.cap("pytest", 2) == (["-n", "2"], NO_ENV)
    assert workers.capped("pytest -n auto {tests}", ROOT, 1) == (
        "pytest -n auto {tests} -n 0",
        NO_ENV,
    )
    assert workers.capped("pytest -n auto {tests}", ROOT, 2) == (
        "pytest -n auto {tests} -n 2",
        NO_ENV,
    )


def config_root(folder: Path, files: Mapping[str, str]) -> Path:
    """A repository root at `folder` that holds `files`, {name: text}."""
    folder.mkdir(parents=True, exist_ok=True)
    for name, text in files.items():
        (folder / name).write_text(text, encoding="utf-8")
    return folder


def test_s1_pytest_n_0_is_never_raised(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("PYTEST_ADDOPTS", raising=False)
    line = "pytest -n 0 --junitxml={out} {tests}"

    assert workers.capped(line, tmp_path, 4) == (line, NO_ENV)
    assert workers.read(line, tmp_path).own == "1"


def test_s2_a_pytest_number_no_higher_than_the_share_is_kept(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("PYTEST_ADDOPTS", raising=False)
    for line in ("pytest -n 2 --junitxml={out} {tests}", "pytest --numprocesses=2 {tests}"):
        assert workers.capped(line, tmp_path, 4) == (line, NO_ENV)
        assert workers.read(line, tmp_path).own == "2"


def test_s3_a_higher_or_automatic_pytest_number_is_still_lowered(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("PYTEST_ADDOPTS", raising=False)

    assert workers.capped("pytest -n 8 {tests}", tmp_path, 4) == (
        "pytest -n 8 {tests} -n 4",
        NO_ENV,
    )
    assert workers.capped("pytest -n auto {tests}", tmp_path, 4) == (
        "pytest -n auto {tests} -n 4",
        NO_ENV,
    )
    assert workers.capped("pytest -n 2 {tests}", tmp_path, 1) == (
        "pytest -n 2 {tests} -n 0",
        NO_ENV,
    )


def test_s4_n_5_in_another_table_of_pyproject_toml_is_not_xdist(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("PYTEST_ADDOPTS", raising=False)
    root = config_root(
        tmp_path, {"pyproject.toml": '[tool.scripts]\ncheck = "tail -n 5 log.txt"\n'}
    )
    line = "pytest --junitxml={out} {tests}"

    assert workers.capped(line, root, 1) == (line, NO_ENV)
    assert workers.read(line, root).own == "1"


def test_s5_n_4_outside_pytests_section_of_an_ini_file_is_not_xdist(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("PYTEST_ADDOPTS", raising=False)
    files = [
        {"tox.ini": "[testenv]\ncommands = pytest -n 4\n"},
        {"setup.cfg": "[metadata]\ndescription = run -n 4\n"},
    ]
    for index, written in enumerate(files):
        root = config_root(tmp_path / str(index), written)

        assert workers.capped("pytest {tests}", root, 4) == ("pytest {tests}", NO_ENV)


def test_s6_xdist_in_pytests_own_options_is_still_capped(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("PYTEST_ADDOPTS", raising=False)
    files = [
        {"pytest.ini": "[pytest]\naddopts = -n auto\n"},
        {"tox.ini": "[pytest]\naddopts = -n auto\n"},
        {"setup.cfg": "[tool:pytest]\naddopts = -n auto\n"},
        {"pyproject.toml": '[tool.pytest.ini_options]\naddopts = "-n auto"\n'},
    ]
    for index, written in enumerate(files):
        root = config_root(tmp_path / str(index), written)

        assert workers.capped("pytest {tests}", root, 4) == ("pytest {tests} -n 4", NO_ENV)
    monkeypatch.setenv("PYTEST_ADDOPTS", "-n auto")
    bare = config_root(tmp_path / "env", {})

    assert workers.capped("pytest {tests}", bare, 4) == ("pytest {tests} -n 4", NO_ENV)


def test_s7_addopts_written_as_a_toml_list_turns_xdist_on(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("PYTEST_ADDOPTS", raising=False)
    toml = '[tool.pytest.ini_options]\naddopts = ["-q", "-n", "auto"]\n'
    root = config_root(tmp_path, {"pyproject.toml": toml})

    assert workers.capped("pytest {tests}", root, 4) == ("pytest {tests} -n 4", NO_ENV)


def test_s8_a_configuration_file_that_does_not_parse_sets_no_workers(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("PYTEST_ADDOPTS", raising=False)
    broken = {
        "pyproject.toml": '[tool.pytest.ini_options\naddopts = "-n 4"\n',
        "pytest.ini": "addopts = -n 4\n",
    }
    shapes = [
        '[tool.pytest.ini_options]\naddopts = ["-n", 4]\n',
        "[tool.pytest.ini_options]\naddopts = 5\n",
        '[tool]\npytest = "x"\n',
    ]
    roots = [config_root(tmp_path / "broken", broken)]
    roots += [
        config_root(tmp_path / f"shape{index}", {"pyproject.toml": toml})
        for index, toml in enumerate(shapes)
    ]
    for root in roots:
        assert workers.capped("pytest {tests}", root, 4) == ("pytest {tests}", NO_ENV)
        assert workers.read("pytest {tests}", root).own == "1"


def test_a_pyproject_toml_nested_too_deep_to_parse_sets_no_workers(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("PYTEST_ADDOPTS", raising=False)
    nested = [
        "x = " + "[" * 500 + "]" * 500 + "\n",
        "x = " + "{a = " * 500 + "}" * 500 + "\n",
    ]
    for index, toml in enumerate(nested):
        root = config_root(tmp_path / str(index), {"pyproject.toml": toml})

        assert workers.capped("pytest {tests}", root, 4) == ("pytest {tests}", NO_ENV)
        assert workers.read("pytest {tests}", root).own == "1"
