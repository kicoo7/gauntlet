import json
import shlex
import sys
import threading
import time
from collections.abc import Callable, Sequence
from pathlib import Path
from queue import Queue

import pytest

from gauntlet import (
    ast_engine,
    config,
    dep_checks,
    gate_checks,
    mutation_check,
    quality,
    test_runs,
    unit_repeat,
    workers,
)
from gauntlet.anticheat import Scope
from gauntlet.baseline import BaseImports, Baseline, BaseTests, BaseTypes
from gauntlet.gate_checks import Context, Groups, Timed
from gauntlet.mutation_check import Ran, Target, Trees
from gauntlet.test_reports import Case, Report
from tests.conftest import Repo, RunCli
from tests.stories import only, publish, story
from tests.tools import RUNNER, settings

ROOT = Path("/nowhere")


def test_s1_single_worker_pytest_uses_in_process_n0() -> None:
    assert workers.cap("pytest", 1) == (["-n", "0"], {})
    assert workers.cap("pytest", 2) == (["-n", "2"], {})
    assert workers.cap("pytest", 4) == (["-n", "4"], {})
    assert workers.capped("pytest -n auto {tests}", ROOT, 1) == (
        "pytest -n auto {tests} -n 0",
        {},
    )
    assert workers.capped("pytest -n auto {tests}", ROOT, 3) == (
        "pytest -n auto {tests} -n 3",
        {},
    )
    assert workers.cap("jest", 1) == (["--maxWorkers=1"], {})
    assert workers.cap("vitest", 1)[0] == ["--maxWorkers=1"]


def test_s2_mutation_recheck_runs_all_executed_killing_files_and_catches_cross_file_pollution(
    js_repo: Repo, run_cli: RunCli, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    log = (tmp_path / "runner.log").resolve()
    wrapper = tmp_path / "wrap.py"
    wrapper.write_text(
        "import json, subprocess, sys\n"
        "from pathlib import Path\n"
        f"with open({str(log)!r}, 'a', encoding='utf-8') as f:\n"
        "    f.write(json.dumps(sys.argv[1:]) + '\\n')\n"
        f"cmd = [{sys.executable!r}, {str(Path(shlex.split(RUNNER)[1]))!r}, *sys.argv[1:]]\n"
        "code = subprocess.call(cmd)\n"
        "out = Path(sys.argv[1])\n"
        "if out.is_file():\n"
        "    data = json.loads(out.read_text(encoding='utf-8'))\n"
        "    kept = []\n"
        "    for suite in data.get('testResults', []):\n"
        "        kept.append(suite)\n"
        "        if suite.get('status') == 'failed':\n"
        "            break\n"
        "    data['testResults'] = kept\n"
        "    out.write_text(json.dumps(data), encoding='utf-8')\n"
        "sys.exit(code)\n",
        encoding="utf-8",
    )
    cmd = f"{shlex.quote(sys.executable)} {shlex.quote(str(wrapper))} {{out}} {{tests}}"
    publish(js_repo, settings(commands={"scenarioTest": cmd}, mutation={"workers": 1}))
    story(
        js_repo,
        {
            "src/alpha.ts": "export const alpha = (n: number): boolean => n >= 10;\n",
            "src/beta.ts": "export const beta = (n: number): boolean => n >= 20;\n",
            "tests/unit/alpha_1_setup.spec.ts": (
                'import { alpha } from "../../src/alpha";\n'
                "// test setup passes | src/alpha.ts | export\n"
                "alpha(10);\n"
            ),
            "tests/unit/alpha_2_kill.spec.ts": (
                'import { alpha } from "../../src/alpha";\n'
                "// test kills alpha | src/alpha.ts | >=\n"
                "alpha(10);\n"
            ),
            "tests/unit/alpha_3_later.spec.ts": (
                'import { alpha } from "../../src/alpha";\n'
                "// test later never runs on fail-fast | src/alpha.ts | export\n"
                "alpha(10);\n"
            ),
            "tests/unit/beta_1_kill.spec.ts": (
                'import { beta } from "../../src/beta";\n'
                "// test kills beta | src/beta.ts | >=\n"
                "beta(20);\n"
            ),
            "tests/unit/beta_2_later.spec.ts": (
                'import { beta } from "../../src/beta";\n'
                "// test beta later | src/beta.ts | export\n"
                "beta(20);\n"
            ),
        },
    )

    result = only(run_cli, js_repo, "mutation")

    assert result.code == 0, result.out + result.err
    calls = [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines()]
    # 2 baselines + 2 mutants + 1 combined recheck over executed killing files = 5 calls.
    assert len(calls) == 5, calls
    recheck_specs = calls[-1][1:]
    assert set(recheck_specs) == {
        "tests/unit/alpha_1_setup.spec.ts",
        "tests/unit/alpha_2_kill.spec.ts",
        "tests/unit/beta_1_kill.spec.ts",
    }
    assert "tests/unit/alpha_3_later.spec.ts" not in recheck_specs
    assert "tests/unit/beta_2_later.spec.ts" not in recheck_specs

    # Direct recheck() soundness guards: per-target failure, zero-test-ran, missing report,
    # timeout with partial report, and external failing file (conftest.py).
    tree = tmp_path / "tree"
    tree.mkdir()
    ctx = Context(js_repo.root, config.load(js_repo.root), "HEAD~1", (), (), (), tmp_path)
    free: Queue[Path] = Queue()
    free.put(tree)
    trees = Trees(ctx, "pytest {tests}", {tree: {}}, free, time.monotonic() + 60, Groups())
    target_a = Target("src/alpha.ts", "a", ("tests/unit/alpha_2_kill.spec.ts",), (), ())
    target_b = Target("src/beta.ts", "b", ("tests/unit/beta_1_kill.spec.ts",), (), ())
    baselines = {
        "src/alpha.ts": mutation_check.Baseline(1.0),
        "src/beta.ts": mutation_check.Baseline(1.0),
    }

    def _stub_report(ran: Ran) -> Callable[..., Ran]:
        def _call(*_args: object, **_kwargs: object) -> Ran:
            return ran

        return _call

    partial_fail = Report(
        total=2,
        passed=1,
        failed=1,
        skipped=0,
        files=("tests/unit/alpha_2_kill.spec.ts", "tests/unit/beta_1_kill.spec.ts"),
        tests=(
            Case("tests/unit/alpha_2_kill.spec.ts", "a", "a", "failed", "boom"),
            Case("tests/unit/beta_1_kill.spec.ts", "b", "b", "passed"),
        ),
        load_errors=(),
    )
    monkeypatch.setattr(
        mutation_check, "_report", _stub_report(Ran(Timed(1, "", 0.2), partial_fail))
    )
    only_a = mutation_check.recheck(
        trees,
        tree,
        [target_a, target_b],
        baselines,
        ("tests/unit/alpha_2_kill.spec.ts", "tests/unit/beta_1_kill.spec.ts"),
    )
    assert set(only_a) == {"src/alpha.ts"}

    zero_ran_b = Report(
        total=2,
        passed=1,
        failed=0,
        skipped=1,
        files=("tests/unit/alpha_2_kill.spec.ts", "tests/unit/beta_1_kill.spec.ts"),
        tests=(
            Case("tests/unit/alpha_2_kill.spec.ts", "a", "a", "passed"),
            Case("tests/unit/beta_1_kill.spec.ts", "b", "b", "skipped"),
        ),
        load_errors=(),
    )
    monkeypatch.setattr(mutation_check, "_report", _stub_report(Ran(Timed(0, "", 0.2), zero_ran_b)))
    only_b = mutation_check.recheck(
        trees,
        tree,
        [target_a, target_b],
        baselines,
        ("tests/unit/alpha_2_kill.spec.ts", "tests/unit/beta_1_kill.spec.ts"),
    )
    assert set(only_b) == {"src/beta.ts"}
    assert only_b["src/beta.ts"].problem == "its tests ran no test"

    monkeypatch.setattr(mutation_check, "_report", _stub_report(Ran(Timed(0, "", 0.2), None)))
    missing = mutation_check.recheck(
        trees,
        tree,
        [target_a, target_b],
        baselines,
        ("tests/unit/alpha_2_kill.spec.ts", "tests/unit/beta_1_kill.spec.ts"),
    )
    assert set(missing) == {"src/alpha.ts", "src/beta.ts"}

    tight_trees = Trees(ctx, "pytest {tests}", {tree: {}}, free, time.monotonic() + 1.0, Groups())
    monkeypatch.setattr(
        mutation_check, "_report", _stub_report(Ran(Timed(None, "", 1.0), partial_fail))
    )
    cut = mutation_check.recheck(
        tight_trees,
        tree,
        [target_a, target_b],
        baselines,
        ("tests/unit/alpha_2_kill.spec.ts", "tests/unit/beta_1_kill.spec.ts"),
    )
    assert set(cut) == {"src/alpha.ts", "src/beta.ts"}
    assert all(found.problem == mutation_check.UNTESTED for found in cut.values())

    ext_fail = Report(
        total=2,
        passed=1,
        failed=1,
        skipped=0,
        files=("tests/conftest.py", "tests/unit/beta_1_kill.spec.ts"),
        tests=(
            Case("tests/conftest.py", "setup", "setup", "failed", "boom"),
            Case("tests/unit/beta_1_kill.spec.ts", "b", "b", "passed"),
        ),
        load_errors=(),
    )
    monkeypatch.setattr(mutation_check, "_report", _stub_report(Ran(Timed(1, "", 0.2), ext_fail)))
    poisoned = mutation_check.recheck(
        trees,
        tree,
        [target_a, target_b],
        baselines,
        ("tests/unit/alpha_2_kill.spec.ts", "tests/unit/beta_1_kill.spec.ts"),
    )
    assert set(poisoned) == {"src/alpha.ts", "src/beta.ts"}


def test_s3_session_caches_import_scan_under_rlock_and_preserves_parse_errors_and_bridges(
    js_repo: Repo, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    publish(
        js_repo,
        {
            **settings(sourceExts=[".ts"]),
            "src/legacy.ts": "export const = ;\n",
        },
    )
    story(
        js_repo,
        {
            "src/app.ts": (
                'import { bridge } from "./bridge.js";\n'
                "export const run = (n: number): number => (n >= 1 ? bridge() : 0);\n"
            ),
            "src/bridge.js": (
                'import { secret } from "../tests/support/hidden.ts";\n'
                "export const bridge = () => secret();\n"
            ),
            "tests/support/hidden.ts": "export const secret = () => 42;\n",
            "tests/unit/app.spec.ts": (
                'import { run } from "../../src/app";\nexport const ok = () => run(1);\n'
            ),
        },
    )
    cfg = config.load(js_repo.root)
    scratch = tmp_path / "s3"
    scratch.mkdir()
    ctx = gate_checks.context(js_repo.root, cfg, "origin/main", scratch)
    base_excused = Baseline(
        "0" * 40, True, 0.0, BaseTests(), BaseTypes(), BaseImports(unparsed=("src/legacy.ts",))
    )
    session = quality.Session(Scope(ctx, frozenset(), None), base_excused)

    # 1. Excused base-unparsed file is ignored by deps, while bridge.js outside scanned
    #    still resolves on demand to promote tests/support/hidden.ts.
    assert "src/bridge.js" not in session.source_files
    assert quality.check(quality.DEPS, session).status == "pass"
    promoted = dep_checks.promoted_from_edges(
        ctx.root, cfg, session.source_files, session.import_scan
    )
    assert "tests/support/hidden.ts" in promoted
    assert "tests/support/hidden.ts" in session.lines

    # 2. After initial import_scan, deps / lines / importers / mutation / unit-repeat
    #    make zero extra resolve_imports calls on scanned files.
    orig_resolve = ast_engine.resolve_imports
    calls: list[tuple[str, ...]] = []

    def _spy_resolve(root: Path, files: Sequence[str]) -> list[ast_engine.Edge]:
        calls.append(tuple(files))
        return orig_resolve(root, files)

    monkeypatch.setattr(ast_engine, "resolve_imports", _spy_resolve)
    assert quality.check(quality.DEPS, session).status == "pass"
    assert mutation_check.targets(ctx, session.lines, session.source_files, session.importers)
    assert unit_repeat.test_files(ctx, session.source_files, session.importers)
    assert all("src/app.ts" not in batch for batch in calls)

    # 3. Clean repo without parse errors calls ast_engine.resolve_imports exactly once across
    #    deps, lines, importers, mutation_check.targets, and unit_repeat.test_files.
    js_repo.write("src/legacy.ts", "export const legacy = 1;\n")
    js_repo.commit("Fix legacy file")
    ctx_clean = gate_checks.context(js_repo.root, cfg, "origin/main", scratch)
    session_clean = quality.Session(Scope(ctx_clean, frozenset(), None), base_excused)
    calls.clear()
    assert quality.check(quality.DEPS, session_clean).status == "pass"
    assert "src/app.ts" in session_clean.lines
    assert mutation_check.targets(
        ctx_clean, session_clean.lines, session_clean.source_files, session_clean.importers
    )
    assert unit_repeat.test_files(ctx_clean, session_clean.source_files, session_clean.importers)
    full_scans = [batch for batch in calls if "src/app.ts" in batch]
    assert len(full_scans) == 1

    # 4. Session.run stays off the shared RLock: reading source_files / import_scan never blocks
    #    while Session.run is mid-flight.
    entered = threading.Event()
    release = threading.Event()

    def _slow_run(_c: Context) -> str:
        entered.set()
        release.wait(timeout=5.0)
        return "done"

    monkeypatch.setattr(test_runs, "run", _slow_run)
    session_conc = quality.Session(Scope(ctx_clean, frozenset(), None), base_excused)

    def _run_it() -> None:
        _ = session_conc.run

    t = threading.Thread(target=_run_it)
    t.start()
    assert entered.wait(timeout=2.0)
    assert "src/app.ts" in session_conc.source_files
    assert session_conc.import_scan.edges
    release.set()
    t.join(timeout=2.0)
    assert not t.is_alive()

    # 5. Unexcused broken source file added on the branch still fails deps.
    js_repo.write("src/broken.ts", "export const = ;\n")
    js_repo.commit("Add broken file")
    ctx_broken = gate_checks.context(js_repo.root, cfg, "origin/main", scratch)
    session_broken = quality.Session(Scope(ctx_broken, frozenset(), None), base_excused)
    failed_deps = quality.check(quality.DEPS, session_broken)
    assert failed_deps.status == "fail"
    assert "src/broken.ts" in failed_deps.detail


@pytest.mark.parametrize("round_num", [1, 2])
def test_s5_repo_fixtures_stay_isolated_and_integration_tests_excluded_from_unit_repeat(
    repo: Repo, tmp_path: Path, round_num: int
) -> None:
    # 1. Consecutive tests requesting js_repo / python_repo each receive a clean isolated repo
    #    with untouched history, refs, and dependencies despite prior mutations.
    assert repo.root.is_relative_to(tmp_path.resolve())
    assert repo.origin.is_relative_to(tmp_path.resolve())
    assert repo.git("status", "--porcelain") == ""
    assert repo.git("branch", "--show-current") == "main"
    assert repo.git("rev-parse", "HEAD") == repo.git("rev-parse", "origin/main")
    assert "feat/mutated" not in repo.git("branch", "-a")
    assert (repo.root / repo.dep_file).is_file()

    # Mutate commits, remote refs, and working tree so round 2 proves isolation.
    repo.story_branch("feat/mutated")
    ext = ".py" if repo.source.endswith(".py") else ".ts"
    repo.write(f"mutated_{round_num}{ext}", "x = 1\n" if ext == ".py" else "export const x = 1;\n")
    repo.commit(f"Mutate round {round_num}")
    repo.git("push", "origin", "feat/mutated")

    # 2. unit-repeat excludes tests/integration/* specs while retaining tests/unit/* specs.
    int_spec = (
        "tests/integration/test_slow_integration.py"
        if ext == ".py"
        else "tests/integration/slow.spec.ts"
    )
    unit_spec = "tests/unit/test_fast_unit.py" if ext == ".py" else "tests/unit/fast.spec.ts"
    body = "def test_ok() -> None:\n    assert True\n" if ext == ".py" else "export const ok = 1;\n"
    repo.write(int_spec, body)
    repo.write(unit_spec, body)
    repo.commit("Add unit and integration specs")
    repo.write("dirty.txt", "untracked\n")

    cfg = config.load(repo.root)
    scratch = tmp_path / f"s5-{round_num}"
    scratch.mkdir()
    ctx = gate_checks.context(repo.root, cfg, "origin/main", scratch)
    assert int_spec in ctx.tests
    assert unit_spec in ctx.tests
    selected = unit_repeat.test_files(ctx)
    assert unit_spec in selected
    assert int_spec not in selected
