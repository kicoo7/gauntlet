import json
import shlex
import sys
from pathlib import Path

from gauntlet.core import config, workers
from gauntlet.gate import gate_checks, related
from gauntlet.gate.testing import mutation_check, unit_repeat
from tests.conftest import Repo, RunCli
from tests.stories import only, publish, story
from tests.tools import RUNNER, settings

ROOT = Path("/nowhere")


def test_s1_runner_fail_fast_adds_bail_flags_safely() -> None:
    fail_fast = getattr(workers, "fail_fast", None)
    assert fail_fast is not None

    assert fail_fast("pytest --junitxml={out} {tests}", ROOT) == (
        "pytest --junitxml={out} {tests} -x"
    )
    assert fail_fast("uv run --no-sync pytest -q {tests}", ROOT) == (
        "uv run --no-sync pytest -q {tests} -x"
    )
    assert fail_fast("pytest -kfoo_x {tests}", ROOT) == "pytest -kfoo_x {tests} -x"
    assert fail_fast("npx jest --json {tests}", ROOT) == "npx jest --json {tests} --bail"
    assert fail_fast("npm run jest {tests}", ROOT) == "npm run jest {tests} -- --bail"
    assert fail_fast("npm run jest -- {tests}", ROOT) == "npm run jest -- {tests} --bail"
    assert fail_fast("npx vitest run {tests}", ROOT) == "npx vitest run {tests} --bail=1"
    assert fail_fast("bun test {tests}", ROOT) == "bun test {tests} --bail=1"
    assert fail_fast("/usr/local/bin/bun test {tests}", ROOT) == (
        "/usr/local/bin/bun test {tests} --bail=1"
    )

    unchanged = (
        "pytest -x {tests}",
        "pytest --exitfirst {tests}",
        "pytest --maxfail=1 {tests}",
        "pytest --maxfail 2 {tests}",
        "pytest -qx {tests}",
        "npx jest -b {tests}",
        "npx jest --bail {tests}",
        "npx jest --bail=1 {tests}",
        "npx vitest run --bail=1 {tests}",
        "npx vitest run --bail {tests}",
        "bun test --bail {tests}",
        "bun run build {tests}",
        "bun test {tests} && echo ok",
        "bun test $(cat list)",
        "python run.py {tests}",
        "make test && pytest {tests}",
        "pytest -- {tests}",
        "npx jest -- {tests}",
        "npm test -- -- {tests}",
    )
    for line in unchanged:
        assert fail_fast(line, ROOT) == line


def test_s2_mutation_runs_fail_fast_only_on_mutants(
    python_repo: Repo, run_cli: RunCli, tmp_path: Path
) -> None:
    assert hasattr(workers, "fail_fast")
    log = (tmp_path / "runs.log").resolve()
    cmd = (
        f"PYTHONPATH=src {shlex.quote(sys.executable)} -m pytest -q -p no:cacheprovider "
        "--junitxml={out} {tests}"
    )
    publish(python_repo, settings(commands={"scenarioTest": cmd}, mutation={"workers": 1}))
    product = "def big(total: int) -> bool:\n    return total >= 100\n"
    test_src = (
        "from pathlib import Path\n"
        "from shop.discount import big\n\n"
        f"LOG = Path({str(log)!r})\n\n"
        "def _mark(name: str) -> None:\n"
        "    with LOG.open('a', encoding='utf-8') as handle:\n"
        "        handle.write(name + '\\n')\n\n"
        "def test_1_kills_mutant() -> None:\n"
        "    _mark('first')\n"
        "    assert big(100) is True\n\n"
        "def test_2_runs_after_first() -> None:\n"
        "    _mark('second')\n"
        "    assert big(150) is True\n"
    )
    story(
        python_repo,
        {"src/shop/discount.py": product, "tests/test_discount.py": test_src},
    )

    mutated = only(run_cli, python_repo, "mutation")

    assert mutated.code == 0, mutated.out + mutated.err
    assert mutated.out == "PASS mutation: 2 mutants in 1 file: 2 killed\n"
    marks = log.read_text(encoding="utf-8").splitlines()
    # Baseline (first+second), 2 mutants with -x (first only each), recheck (first+second).
    assert marks.count("first") == 4
    assert marks.count("second") == 2

    log.unlink()
    repeated = only(run_cli, python_repo, "unit-repeat")
    assert repeated.code == 0, repeated.out + repeated.err
    rep_marks = log.read_text(encoding="utf-8").splitlines()
    assert rep_marks.count("first") == 3
    assert rep_marks.count("second") == 3


def test_s3_mutation_targets_prioritize_direct_and_prefer_unit_tests(
    js_repo: Repo, tmp_path: Path
) -> None:
    assert hasattr(related, "prioritized_specs")
    story(
        js_repo,
        {
            "src/tax.ts": "export const tax = (n: number): boolean => n >= 10;\n",
            "src/checkout.ts": (
                'import { tax } from "./tax";\nexport const ok = (n: number) => tax(n);\n'
            ),
            "tests/unit/aaa_indirect.spec.ts": 'import { ok } from "../../src/checkout";\nok(1);\n',
            "tests/unit/tax.spec.ts": 'import { tax } from "../../src/tax";\ntax(10);\n',
            "tests/integration/tax_flow.spec.ts": (
                'import { tax } from "../../src/tax";\ntax(10);\n'
            ),
            "src/only_int.ts": "export const flag = (n: number): boolean => n >= 5;\n",
            "src/facade.ts": (
                'import { flag } from "./only_int";\nexport const run = (n: number) => flag(n);\n'
            ),
            "tests/unit/facade.spec.ts": 'import { run } from "../../src/facade";\nrun(5);\n',
            "tests/integration/only_int.spec.ts": (
                'import { flag } from "../../src/only_int";\nflag(5);\n'
            ),
            "src/pure_int.ts": "export const pure = (n: number): boolean => n >= 1;\n",
            "tests/integration/pure_int.spec.ts": (
                'import { pure } from "../../src/pure_int";\npure(1);\n'
            ),
        },
    )
    ctx = gate_checks.Context(
        js_repo.root,
        config.load(js_repo.root),
        "HEAD~1",
        ("src/tax.ts", "src/only_int.ts", "src/pure_int.ts"),
        ("src/tax.ts", "src/only_int.ts", "src/pure_int.ts"),
        (),
        tmp_path,
    )
    made = mutation_check.targets(
        ctx,
        {
            "src/tax.ts": [(1, 1)],
            "src/only_int.ts": [(1, 1)],
            "src/pure_int.ts": [(1, 1)],
        },
    )
    found = {target.file: target.tests for target in made}
    staged = {target.file: target.stages for target in made}

    assert found["src/tax.ts"] == ("tests/unit/tax.spec.ts", "tests/unit/aaa_indirect.spec.ts")
    assert found["src/only_int.ts"] == (
        "tests/integration/only_int.spec.ts",
        "tests/unit/facade.spec.ts",
    )
    assert found["src/pure_int.ts"] == ("tests/integration/pure_int.spec.ts",)
    # Mutants meet the specs named after the file first, then the other direct ones, then the
    # indirect ones, each stage its own run.
    assert staged["src/tax.ts"] == (
        ("tests/unit/tax.spec.ts",),
        ("tests/unit/aaa_indirect.spec.ts",),
    )
    assert staged["src/only_int.ts"] == (
        ("tests/integration/only_int.spec.ts",),
        ("tests/unit/facade.spec.ts",),
    )
    assert staged["src/pure_int.ts"] == (("tests/integration/pure_int.spec.ts",),)


def test_s4_unit_repeat_excludes_integration_and_e2e_tests(
    js_repo: Repo, run_cli: RunCli, tmp_path: Path
) -> None:
    assert hasattr(related, "is_integration")
    publish(js_repo, settings(commands={"scenarioTest": f"{RUNNER} {{out}} {{tests}}"}))
    ok_spec = "// test passes | src/cart.ts | cart\n"
    story(
        js_repo,
        {
            "tests/integration/flow.spec.ts": ok_spec,
            "e2e/checkout.spec.ts": ok_spec,
        },
    )

    only_int = only(run_cli, js_repo, "unit-repeat")
    assert (only_int.code, only_int.out) == (0, "SKIP unit-repeat: no changed unit test file\n")

    js_repo.write("tests/unit/cart.spec.ts", ok_spec)
    js_repo.commit("Add unit spec")
    mixed = only(run_cli, js_repo, "unit-repeat", "--json")
    assert mixed.code == 0
    payload = json.loads(mixed.out)["checks"][0]
    assert payload["files"] == ["tests/unit/cart.spec.ts"]

    # Product + integration change still repeats related unit tests.
    js_repo.write("src/tax.ts", "export const tax = 1;\n")
    js_repo.write("tests/unit/tax.spec.ts", 'import { tax } from "../../src/tax";\n')
    js_repo.commit("Add tax and unit spec")
    ctx = gate_checks.Context(
        js_repo.root,
        config.load(js_repo.root),
        "HEAD~1",
        ("src/tax.ts", "tests/integration/flow.spec.ts"),
        ("src/tax.ts",),
        ("tests/integration/flow.spec.ts",),
        tmp_path,
    )
    assert unit_repeat.test_files(ctx) == ["tests/unit/tax.spec.ts"]
