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
    related,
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


def test_s6_related_excludes_only_true_product_imported_test_globs_and_builds_three_stages(
    python_repo: Repo, tmp_path: Path
) -> None:
    # 1. A hand-built import graph: a test-glob module imported by product code is excluded,
    #    one imported only by conftest.py (test-support) stays, unless conftest is promoted.
    files = (
        "src/core.py",
        "src/runner.py",
        "src/test_helpers.py",
        "src/checkout.py",
        "tests/conftest.py",
        "tests/test_core.py",
        "tests/test_other.py",
        "tests/test_shared.py",
        "tests/test_flow.py",
        "tests/integration/test_core_int.py",
    )
    for name in files:
        (tmp_path / name).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / name).write_text("", encoding="utf-8")
    graph = {
        "src/core.py": frozenset(
            {
                "src/test_helpers.py",
                "src/checkout.py",
                "tests/test_core.py",
                "tests/test_other.py",
                "tests/test_shared.py",
                "tests/integration/test_core_int.py",
            }
        ),
        "src/test_helpers.py": frozenset({"src/runner.py"}),
        "tests/test_shared.py": frozenset({"tests/conftest.py"}),
        "src/checkout.py": frozenset({"tests/test_flow.py"}),
    }
    is_test = gate_checks.matches_any(("**/test_*.py",))
    root = tmp_path
    plain = related.prioritized_specs(root, "src/core.py", files, is_test, graph)
    assert "src/test_helpers.py" in plain
    product = related.prioritized_specs(
        root, "src/core.py", files, is_test, graph, promoted=frozenset()
    )
    assert "src/test_helpers.py" not in product
    assert "tests/test_shared.py" in product
    assert "src/test_helpers.py" not in related.related_specs(
        root, "src/core.py", files, is_test, graph, promoted=frozenset()
    )
    promoted = related.prioritized_specs(
        root, "src/core.py", files, is_test, graph, promoted=frozenset({"tests/conftest.py"})
    )
    assert "tests/test_shared.py" not in promoted

    stages = related.staged_specs(root, "src/core.py", files, is_test, graph, frozenset())
    assert stages == (
        ("tests/test_core.py",),
        ("tests/test_other.py", "tests/test_shared.py"),
        ("tests/test_flow.py",),
    )
    assert related.staged_specs(root, "src/test_flow.py", files, is_test, {}, frozenset()) == ()
    only_indirect = {"src/core.py": frozenset({"src/checkout.py"}), **graph}
    only_indirect["src/core.py"] = frozenset({"src/checkout.py"})
    assert related.staged_specs(
        root, "src/core.py", files, is_test, only_indirect, frozenset()
    ) == (("tests/test_core.py",), ("tests/test_flow.py",))

    # 2. mutation_check.targets: real import resolution in a Python repository, with a
    #    test-glob module imported by product code and one imported only by conftest.py.
    story(
        python_repo,
        {
            "src/shop/pricing.py": "def big(total: int) -> bool:\n    return total >= 100\n",
            "src/shop/test_fmt.py": (
                "from shop.pricing import big\n\n\ndef label(n: int) -> str:\n"
                "    return 'big' if big(n) else 'small'\n"
            ),
            "src/shop/report.py": (
                "from shop.test_fmt import label\n\n\ndef show(n: int) -> str:\n"
                "    return label(n)\n"
            ),
            "src/shop/checkout.py": (
                "from shop.pricing import big\n\n\ndef pay(n: int) -> bool:\n    return big(n)\n"
            ),
            "tests/conftest.py": "from tests.test_shared import helper\n",
            "tests/test_shared.py": (
                "from shop.pricing import big\n\n\ndef helper() -> bool:\n    return big(1)\n\n\n"
                "def test_shared() -> None:\n    assert big(100)\n"
            ),
            "tests/test_pricing.py": (
                "from shop.pricing import big\n\n\ndef test_big() -> None:\n    assert big(100)\n"
            ),
            "tests/test_other.py": (
                "from shop.pricing import big\n\n\ndef test_other() -> None:\n"
                "    assert not big(99)\n"
            ),
            "tests/test_flow.py": (
                "from shop.checkout import pay\n\n\ndef test_flow() -> None:\n    assert pay(100)\n"
            ),
        },
    )
    scratch = tmp_path / "s6"
    scratch.mkdir()
    ctx = gate_checks.context(
        python_repo.root, config.load(python_repo.root), "origin/main", scratch
    )
    found = mutation_check.targets(ctx, {"src/shop/pricing.py": [(2, 2)]})
    assert len(found) == 1
    target = found[0]
    assert target.stages == (
        ("tests/test_pricing.py",),
        ("tests/test_other.py", "tests/test_shared.py"),
        ("tests/test_flow.py",),
    )
    assert target.tests == tuple(spec for stage in target.stages for spec in stage)
    assert "src/shop/test_fmt.py" not in target.tests


_FILE = "src/a.ts"
_TEXT = "m0 m1 m2 m3\n"
_SOLO, _SOLO_X, _WIDE, _WIDE_X, _RAW = (
    "solo {tests}",
    "solo -x {tests}",
    "wide {tests}",
    "wide -x {tests}",
    "raw {tests}",
)
type _Call = tuple[str, tuple[str, ...], str, float]
type _Rule = Callable[[str, tuple[str, ...], str], Ran]


def _mutant(k: int) -> ast_engine.Mutant:
    return ast_engine.Mutant(1, "literal", f"m{k}", f"K{k}", 3 * k, 3 * k + 2, _TEXT, f"m{k}")


def _staged_target(
    stages: tuple[tuple[str, ...], ...], count: int = 4, file: str = _FILE
) -> Target:
    mutants = tuple(_mutant(k) for k in range(count))
    tests = tuple(spec for stage in stages for spec in stage)
    ids = tuple(mutation_check.approvals(file, mutants))
    return Target(file, _TEXT, tests, mutants, ids, stages=stages)


def _staged_trees(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, count: int = 1, deadline: float = 600.0
) -> Trees:
    from gauntlet import mutation_trees

    def _no_clean(*_args: object) -> None:
        return None

    monkeypatch.setattr(mutation_trees, "clean", _no_clean)
    made: list[Path] = []
    free: Queue[Path] = Queue()
    for index in range(count):
        tree = tmp_path / f"tree{index}"
        (tree / "src").mkdir(parents=True)
        (tree / _FILE).write_text(_TEXT, encoding="utf-8")
        free.put(tree)
        made.append(tree)
    ctx = Context(tmp_path, config.Config(), "HEAD", (_FILE,), (_FILE,), (), tmp_path)
    return Trees(
        ctx,
        _WIDE,
        {tree: {} for tree in made},
        free,
        time.monotonic() + deadline,
        Groups(),
        _WIDE_X,
        _RAW,
        solo_line=_SOLO,
        solo_mutant_line=_SOLO_X,
    )


def _ran(
    specs: tuple[str, ...],
    failing: Sequence[str] = (),
    skipped: Sequence[str] = (),
    seconds: float = 0.1,
    code: int | None = 0,
) -> Ran:
    def _status(spec: str) -> str:
        return "failed" if spec in failing else "skipped" if spec in skipped else "passed"

    tests = tuple(Case(s, "t", "t", _status(s), "boom" if s in failing else "") for s in specs)
    passed = sum(case.status == "passed" for case in tests)
    failed = sum(case.status == "failed" for case in tests)
    report = Report(len(specs), passed, failed, len(specs) - passed - failed, specs, tests, ())
    return Ran(Timed(1 if failed and code == 0 else code, "", seconds), report)


def _record(monkeypatch: pytest.MonkeyPatch, rule: _Rule) -> list[_Call]:
    calls: list[_Call] = []

    def _report(
        ts: Trees, tree: Path, specs: Sequence[str], timeout: float, line: str | None = None
    ) -> Ran:
        text = (tree / _FILE).read_text(encoding="utf-8")
        who = next((f"K{k}" for k in range(4) if f"K{k}" in text), "orig")
        used = line or ts.line
        calls.append((used, tuple(specs), who, timeout))
        return rule(used, tuple(specs), who)

    monkeypatch.setattr(mutation_check, "_report", _report)
    return calls


_A, _B1, _B2, _B3, _C = "t/a.spec", "t/b1.spec", "t/b2.spec", "t/b3.spec", "t/c.spec"
_STAGES = ((_A,), (_B1, _B2, _B3), (_C,))
_SECONDS: dict[tuple[str, ...], float] = {
    (_A,): 1.0,
    (_B1, _B2, _B3): 20.0,
    (_B2,): 11.0,
    (_C,): 12.0,
}
_KILLERS = {"K0": _B2, "K1": _B2, "K2": _C}


def _s7_rule(alone_fails: bool) -> _Rule:
    def rule(_line: str, specs: tuple[str, ...], who: str) -> Ran:
        if who == "orig":
            broken = (_B2,) if alone_fails and specs == (_B2,) else ()
            return _ran(specs, failing=broken, seconds=_SECONDS.get(specs, 0.1))
        killer = _KILLERS.get(who)
        return _ran(specs, failing=(killer,) if killer in specs else ())

    return rule


def test_s7_mutation_prestage_kill_cache_and_three_stages_use_exact_command_baselines(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    trees = _staged_trees(tmp_path, monkeypatch)
    target = _staged_target(_STAGES)
    calls = _record(monkeypatch, _s7_rule(alone_fails=False))

    findings = mutation_check.mutate(trees, [target], {})

    statuses = [outcome.status for outcome in findings.outcomes]
    assert statuses == [mutation_check.KILLED] * 3 + [mutation_check.SURVIVED]
    lim = mutation_check.limit
    base = mutation_check.Baseline
    assert [(line, specs, who) for line, specs, who, _ in calls] == [
        (_SOLO, (_A,), "orig"),
        (_SOLO_X, (_A,), "K0"),
        (_WIDE, (_B1, _B2, _B3), "orig"),
        (_WIDE_X, (_B1, _B2, _B3), "K0"),
        (_SOLO, (_B2,), "orig"),
        (_SOLO_X, (_B2,), "K1"),
        (_SOLO_X, (_B2,), "K2"),
        (_SOLO_X, (_A,), "K2"),
        (_WIDE_X, (_B1, _B2, _B3), "K2"),
        (_SOLO, (_C,), "orig"),
        (_SOLO_X, (_C,), "K2"),
        (_SOLO_X, (_A,), "K3"),
        (_WIDE_X, (_B1, _B2, _B3), "K3"),
        (_SOLO_X, (_C,), "K3"),
        (_RAW, (_B1, _B2, _B3, _C), "orig"),
    ]
    # Each mutant run is held to the limit of its own stage's exact baseline.
    for line, specs, who, timeout in calls[:-1]:
        if who != "orig":
            assert timeout == pytest.approx(lim(base(_SECONDS[specs]))), (line, specs, who)
    # The recheck re-runs the executed killing files with the killing stages' limits.
    assert calls[-1][3] == pytest.approx(lim(base(20.0 + 11.0 + 12.0)))
    assert findings.rechecks == {}
    assert findings.baselines[_FILE].problem is None
    assert target.stages == _STAGES
    assert [outcome.kill_files for outcome in findings.outcomes[:3]] == [
        (_B1, _B2, _B3),
        (_B2,),
        (_C,),
    ]

    # A promoted killer that only passes beside its companions switches the pre-stage off
    # for that file instead of failing the target.
    calls_off = _record(monkeypatch, _s7_rule(alone_fails=True))
    off = mutation_check.mutate(trees, [target], {})
    assert [outcome.status for outcome in off.outcomes] == statuses
    assert off.baselines[_FILE].problem is None
    assert [c for c in calls_off if c[:3] == (_SOLO, (_B2,), "orig")] != []
    assert len([c for c in calls_off if c[1] == (_B2,)]) == 1
    assert sum(c[2] == "orig" for c in calls_off) == 5


def _gate(
    target: Target, findings: mutation_check.Findings, trees: Trees, approved: Sequence[str] = ()
) -> gate_checks.Result:
    return mutation_check.verdict(
        Scope(trees.context, frozenset(approved), None), [target], findings
    )


_SHARED, _WIDE_STAGE = ("t/s.spec",), ("t/s.spec", "t/x.spec", "t/y.spec")
_SA, _SB = ("t/a.spec",), ("t/b.spec",)


def _passing(_line: str, specs: tuple[str, ...], _who: str) -> Ran:
    return _ran(specs)


class _Blocked:
    """A runner whose unmutated runs block until released, optionally raising after."""

    def __init__(self, raises: bool = False) -> None:
        self.release = threading.Event()
        self.started = threading.Event()
        self.raises = raises

    def __call__(self, _line: str, specs: tuple[str, ...], _who: str) -> Ran:
        self.started.set()
        self.release.wait(timeout=10.0)
        if self.raises:
            raise RuntimeError("runner broke")
        return _ran(specs)


def _baseline_of(trees: Trees, out: list[mutation_check.Baseline]) -> None:
    target = _staged_target((_SHARED,), count=0)
    try:
        out.append(mutation_check.stage_baseline(trees, target, _SHARED, _SOLO))
    except RuntimeError:
        out.append(mutation_check.Baseline(0.0, "raised"))


def _race(
    trees: Trees, runner: _Blocked, pause: float = 0.0
) -> tuple[
    threading.Thread, threading.Thread, list[mutation_check.Baseline], list[mutation_check.Baseline]
]:
    peer_out: list[mutation_check.Baseline] = []
    waiter_out: list[mutation_check.Baseline] = []
    peer = threading.Thread(target=_baseline_of, args=(trees, peer_out))
    waiter = threading.Thread(target=_baseline_of, args=(trees, waiter_out))
    peer.start()
    assert runner.started.wait(timeout=5.0)
    waiter.start()
    time.sleep(pause)
    return peer, waiter, peer_out, waiter_out


def _s8_shares_only_identical_keys(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    trees = _staged_trees(tmp_path / "share", monkeypatch, count=2)
    calls = _record(monkeypatch, _passing)
    first = _staged_target((_SHARED,), count=0, file="src/a.ts")
    second = _staged_target((_SHARED,), count=0, file="src/b.ts")
    third = _staged_target((_WIDE_STAGE,), count=0, file="src/c.ts")
    measured = mutation_check.mutate(trees, [first, second, third], {})
    assert sorted((line, specs) for line, specs, _, _ in calls) == [
        (_SOLO, _SHARED),
        (_WIDE, _WIDE_STAGE),
    ]
    assert measured.baselines["src/a.ts"] == measured.baselines["src/b.ts"]
    mutation_check.mutate(trees, [first], {})
    assert len(calls) == 3
    one = mutation_check.stage_baseline(trees, first, _SHARED, _SOLO)
    assert mutation_check.stage_baseline(trees, second, _SHARED, _SOLO) is one
    mutation_check.stage_baseline(trees, first, _SHARED, _SOLO_X)
    assert [(line, specs) for line, specs, _, _ in calls[3:]] == [
        (_SOLO, _SHARED),
        (_SOLO_X, _SHARED),
    ]


def _s8_waiter_holds_no_tree(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    trees = _staged_trees(tmp_path / "wait", monkeypatch, count=2)
    runner = _Blocked()
    calls = _record(monkeypatch, runner)
    peer, waiter, peer_out, waiter_out = _race(trees, runner, pause=0.3)
    assert trees.free.qsize() == 1
    assert len(calls) == 1
    runner.release.set()
    peer.join(timeout=5.0)
    waiter.join(timeout=5.0)
    assert not peer.is_alive() and not waiter.is_alive()
    assert len(calls) == 1
    assert peer_out[0] is waiter_out[0]


def _s8_waiter_aborts_on_stop(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    trees = _staged_trees(tmp_path / "stop", monkeypatch, count=2)
    runner = _Blocked()
    _record(monkeypatch, runner)
    peer, waiter, _, waiter_out = _race(trees, runner, pause=0.2)
    trees.groups.stop(0.0)
    waiter.join(timeout=3.0)
    assert not waiter.is_alive()
    assert waiter_out[0].problem == mutation_check.UNTESTED
    runner.release.set()
    peer.join(timeout=5.0)


def _s8_waiter_bounded_by_deadline(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    trees = _staged_trees(tmp_path / "late", monkeypatch, count=2, deadline=0.8)
    runner = _Blocked()
    _record(monkeypatch, runner)
    began = time.monotonic()
    peer, waiter, _, waiter_out = _race(trees, runner)
    waiter.join(timeout=5.0)
    assert not waiter.is_alive()
    assert time.monotonic() - began < 4.0
    assert waiter_out[0].problem == mutation_check.UNTESTED
    runner.release.set()
    peer.join(timeout=5.0)


def _s8_event_set_in_finally(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    trees = _staged_trees(tmp_path / "raise", monkeypatch, count=2)
    runner = _Blocked(raises=True)
    _record(monkeypatch, runner)
    peer, waiter, peer_out, waiter_out = _race(trees, runner, pause=0.2)
    runner.release.set()
    peer.join(timeout=5.0)
    waiter.join(timeout=5.0)
    assert not waiter.is_alive()
    assert peer_out[0].problem == "raised"
    assert waiter_out[0].problem == mutation_check.UNTESTED


def _skipped_rule(both: bool) -> _Rule:
    def rule(_line: str, specs: tuple[str, ...], who: str) -> Ran:
        if who == "orig":
            return _ran(specs, skipped=specs if both or specs == _SA else ())
        return _ran(specs, failing=_SB if who == "K0" and specs == _SB else ())

    return rule


def _late_rule(code: int | None) -> _Rule:
    def rule(_line: str, specs: tuple[str, ...], who: str) -> Ran:
        if who == "orig":
            broken = specs == _SB
            return _ran(specs, failing=specs if broken and code else (), code=code if broken else 0)
        return _ran(specs, failing=_SA if who == "K0" and specs == _SA else ())

    return rule


def _s8_at_least_one_passed_per_target(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    trees = _staged_trees(tmp_path / "skip", monkeypatch)
    _record(monkeypatch, _skipped_rule(both=False))
    target = _staged_target((_SA, _SB), count=1)
    findings = mutation_check.mutate(trees, [target], {})
    assert [o.status for o in findings.outcomes] == [mutation_check.KILLED]
    assert _gate(target, findings, trees).status == "pass"

    _record(monkeypatch, _skipped_rule(both=True))
    findings = mutation_check.mutate(trees, [target], {})
    blind = _gate(target, findings, trees, target.ids)
    assert blind.status == "fail"
    assert "its tests ran no test" in blind.detail


def _s8_mid_target_accounting(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    trees = _staged_trees(tmp_path / "break", monkeypatch)
    _record(monkeypatch, _late_rule(code=1))
    target = _staged_target((_SA, _SB), count=2)
    findings = mutation_check.mutate(trees, [target], {})
    assert findings.outcomes[0].status == mutation_check.KILLED
    assert findings.baselines[_FILE].problem == "its tests fail without a mutant"
    broken = _gate(target, findings, trees, target.ids)
    assert broken.status == "fail"
    note = f"1 mutant of {_FILE} not tested: its tests fail without a mutant"
    assert f"{note} {mutation_check.IN_TREE}" in broken.detail
    assert mutation_check.SETUP_NOTE in broken.detail
    assert broken.facts["untested"] == 0
    assert broken.facts["killed"] == 1

    trees = _staged_trees(tmp_path / "cut", monkeypatch)
    _record(monkeypatch, _late_rule(code=None))
    findings = mutation_check.mutate(trees, [target], {})
    statuses = [o.status for o in findings.outcomes]
    assert statuses == [mutation_check.KILLED, mutation_check.UNTESTED]
    assert findings.baselines[_FILE].problem is None
    cut = _gate(target, findings, trees, target.ids)
    assert cut.status == "fail"
    assert cut.facts["untested"] == 1


def test_s8_mutation_lazy_baseline_caches_by_stage_and_command_without_deadlock_or_hang(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # 1. Baselines are shared only on an identical (stage_tuple, command_line); each mutate()
    #    call measures its own.
    _s8_shares_only_identical_keys(tmp_path, monkeypatch)
    # 2. A waiter for a peer's baseline holds no tree, and both get the one run's baseline.
    _s8_waiter_holds_no_tree(tmp_path, monkeypatch)
    # 3. A waiter aborts once the runs are stopped, without waiting for the peer.
    _s8_waiter_aborts_on_stop(tmp_path, monkeypatch)
    # 4. A waiter's wait is bounded by trees.left().
    _s8_waiter_bounded_by_deadline(tmp_path, monkeypatch)
    # 5. The Event is set in `finally`: a peer whose run raises never strands a waiter.
    _s8_event_set_in_finally(tmp_path, monkeypatch)
    # 6. "At least one test passed" holds per target across its stages.
    _s8_at_least_one_passed_per_target(tmp_path, monkeypatch)
    # 7-8. Mid-target Stage 1 baseline failures keep setup diagnostics and count untested
    #      mutants once.
    _s8_mid_target_accounting(tmp_path, monkeypatch)
