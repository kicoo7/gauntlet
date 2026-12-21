import hashlib
import json
import os
import shlex
import shutil
import sys
from collections import Counter
from collections.abc import Callable, Mapping, Sequence
from dataclasses import replace
from pathlib import Path
from typing import cast

import pytest

import gauntlet
from gauntlet.core import config, git_ops
from gauntlet.core.config import Config
from gauntlet.core.errors import UsageError
from gauntlet.gate import baseline
from gauntlet.gate.baseline import BaseImports, BaseTestFile, BaseTests, BaseTypes
from gauntlet.gate.static import type_reports
from tests.conftest import Repo, RunCli, check_lines, trees

CHECKER = Path(__file__).parents[1] / "fake_type_checker.py"
TYPES = f"{shlex.quote(sys.executable)} tools/check_types.py"
UNKNOWN = "0" * 40

JS_BASE = {
    "tools/check_types.py": CHECKER.read_text(encoding="utf-8"),
    "tsconfig.json": '{"compilerOptions": {"strict": true, "paths": {"@/*": ["./src/*"]}}}\n',
    "src/cart.ts": (
        "export function total(prices: number[]): number {\n"
        "  return String(prices); // TYPE-ERROR TS2322 Type 'string' is not a 'number'.\n"
        "}\n"
    ),
    "src/rates.ts": "export const rate = 0.2;\n",
    "src/tax.spec.tsx": (
        'import { describe, expect, it } from "vitest";\n'
        'import { total } from "./cart";\n'
        'import { rate } from "@/rates";\n'
        'import { rate as again } from "./rates";\n'
        "\n"
        'describe("tax", () => {\n'
        '  it("adds the tax", () => {\n'
        "    expect(total([1])).toBe(1);\n"
        "    expect(rate).toBe(again);\n"
        "  });\n"
        '  it.skip("rounds down", () => {});\n'
        "});\n"
    ),
}
JS_TESTS = BaseTests(
    (
        BaseTestFile("src/cart.test.ts", ("adds the prices",), 1),
        BaseTestFile(
            "src/tax.spec.tsx",
            ("tax > adds the tax", "tax > rounds down"),
            2,
            skipped=("tax > rounds down",),
        ),
    )
)
JS_EDGES = (
    ("src/cart.test.ts", "src/cart.ts"),
    ("src/tax.spec.tsx", "src/cart.ts"),
    ("src/tax.spec.tsx", "src/rates.ts"),
)

PYTHON_BASE = {
    "tools/check_types.py": CHECKER.read_text(encoding="utf-8"),
    "src/shop/cart.py": (
        "def total(prices: list[float]) -> float:\n"
        "    return str(prices)  # TYPE-ERROR return-value Incompatible return value type\n"
    ),
    "tests/test_tax.py": (
        "import pytest\n"
        "\n"
        "from shop import cart\n"
        "from shop.cart import total\n"
        "\n"
        "\n"
        "class TestTax:\n"
        "    def test_adds_the_tax(self) -> None:\n"
        "        assert total([1]) == 1\n"
        "        assert cart.total([]) == 0\n"
        "\n"
        "    def test_refuses_text(self) -> None:\n"
        "        with pytest.raises(TypeError):\n"
        '            total(["a"])\n'
    ),
}
PYTHON_TESTS = BaseTests(
    (
        BaseTestFile("tests/test_cart.py", ("test_adds_the_prices",), 1),
        BaseTestFile(
            "tests/test_tax.py", ("TestTax::test_adds_the_tax", "TestTax::test_refuses_text"), 3
        ),
    )
)
PYTHON_EDGES = (
    ("tests/test_cart.py", "src/shop/cart.py"),
    ("tests/test_tax.py", "src/shop/cart.py"),
)


def publish(repo: Repo, files: Mapping[str, str]) -> str:
    """Put the files on main and on origin/main and return that commit: a base commit."""
    for name, text in files.items():
        repo.write(name, text)
    commit = repo.commit("Grow the shop")
    repo.git("push", "origin", "main")
    return commit


def settings(repo: Repo, **keys: object) -> Config:
    """The settings of the checkout once its `.gauntlet.json` holds these keys."""
    repo.write(".gauntlet.json", json.dumps(keys))
    return config.load(repo.root)


def story(repo: Repo, **keys: object) -> str:
    """A committed story branch off a base commit whose `.gauntlet.json` holds these keys.
    Returns that base commit."""
    base = publish(repo, {".gauntlet.json": json.dumps(keys)})
    repo.story_branch()
    repo.write(repo.source, "changed\n")
    repo.commit("Change the cart")
    return base


def cache(repo: Repo) -> list[str]:
    folder = baseline.cache_dir(repo.root)
    if not folder.is_dir():
        return []
    return sorted(name for name in os.listdir(folder) if not name.endswith(".sha256"))


def entry(repo: Repo, commit: str, chosen: Config | None = None) -> Path:
    cfg = chosen if chosen is not None else config.load(repo.root)
    return baseline.cache_file(repo.root, commit, baseline.config_hash(cfg, repo.root))


def stored(repo: Repo, commit: str, chosen: Config | None = None) -> dict[str, object]:
    text = entry(repo, commit, chosen).read_text(encoding="utf-8")
    return json.loads(text)


@pytest.fixture
def created(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """The names of the throwaway trees that get created during the test."""
    names: list[str] = []
    create = git_ops.create_tree

    def counted(
        root: Path, commit: str, name: str, dep_dirs: Sequence[str], link_paths: Sequence[str]
    ) -> Path:
        if name.startswith("baseline-"):
            names.append(name)
        return create(root, commit, name, dep_dirs, link_paths)

    monkeypatch.setattr(git_ops, "create_tree", counted)
    return names


def test_the_first_gate_run_measures_the_base_commit_and_the_second_reuses_it_without_a_tree(
    repo: Repo, run_cli: RunCli, created: list[str]
) -> None:
    base = story(repo)

    first = run_cli("gate", cwd=repo.root)
    after_first = (list(created), cache(repo))
    second = run_cli("gate", cwd=repo.root)

    assert first.out.splitlines()[0].startswith(f"baseline {base[:12]}: measured in ")
    assert after_first == ([created[0]], [entry(repo, base).name])
    assert created[0].startswith(f"baseline-{base[:12]}-")
    assert second.out.splitlines()[0] == f"baseline {base[:12]}: cached"
    assert len(created) == 1
    assert check_lines(second) == check_lines(first)
    assert (first.code, second.code) == (0, 0)
    assert trees(repo) == []


def test_a_gate_run_leaves_git_status_clean(repo: Repo, run_cli: RunCli) -> None:
    story(repo)

    result = run_cli("gate", cwd=repo.root)

    assert cache(repo) != []
    assert not (repo.root / ".gauntlet" / "cache").exists()
    assert repo.git("status", "--porcelain", "--untracked-files=all") == ""
    assert check_lines(result)[0] == "PASS clean-tree: nothing uncommitted or untracked"
    assert "PASS clean-tree" in run_cli("gate", cwd=repo.root).out


def test_only_loads_no_baseline(repo: Repo, run_cli: RunCli, created: list[str]) -> None:
    story(repo)

    lines = run_cli("gate", "--only", "clean-tree", cwd=repo.root)
    as_json = run_cli(
        "gate", "--only", "clean-tree", "--json", "--no-baseline-cache", cwd=repo.root
    )

    assert lines.out == "PASS clean-tree: nothing uncommitted or untracked\n"
    assert sorted(json.loads(as_json.out)) == [
        "approvalsUsed",
        "base",
        "caps",
        "checks",
        "envScrubbed",
        "ok",
    ]
    assert (created, cache(repo)) == ([], [])


def test_json_names_the_baseline_and_whether_it_was_cached(repo: Repo, run_cli: RunCli) -> None:
    base = story(repo)

    first = run_cli("gate", "--json", cwd=repo.root)
    second = run_cli("gate", "--json", cwd=repo.root)

    assert json.loads(first.out)["baseline"] == {"sha": base, "cached": False}
    assert json.loads(second.out)["baseline"] == {"sha": base, "cached": True}
    assert list(json.loads(second.out)) == [
        "ok",
        "base",
        "baseline",
        "sabotage",
        "tier",
        "checks",
        "approvalsUsed",
        "caps",
        "envScrubbed",
    ]
    assert (len(first.out.splitlines()), len(second.out.splitlines())) == (1, 1)


def test_no_baseline_cache_measures_again(repo: Repo, run_cli: RunCli, created: list[str]) -> None:
    base = story(repo)
    run_cli("gate", cwd=repo.root)

    again = run_cli("gate", "--no-baseline-cache", cwd=repo.root)
    as_json = run_cli("gate", "--no-baseline-cache", "--json", cwd=repo.root)
    cached = run_cli("gate", cwd=repo.root)

    assert again.out.splitlines()[0].startswith(f"baseline {base[:12]}: measured in ")
    assert json.loads(as_json.out)["baseline"] == {"sha": base, "cached": False}
    assert cached.out.splitlines()[0] == f"baseline {base[:12]}: cached"
    assert len(created) == 3
    assert cache(repo) == [entry(repo, base).name]
    assert "--no-baseline-cache" in run_cli("gate", "--help", cwd=repo.root).out


def test_the_gate_measures_the_commit_where_head_left_the_given_base(
    js_repo: Repo, run_cli: RunCli
) -> None:
    story(js_repo)
    first = js_repo.head()
    js_repo.write("src/tax.ts", "export {};\n")
    js_repo.commit("Add tax")

    result = run_cli("gate", "--base", first, "--json", cwd=js_repo.root)

    assert json.loads(result.out)["baseline"] == {"sha": first, "cached": False}
    assert cache(js_repo) == [entry(js_repo, first).name]


def test_the_gate_measures_nothing_on_the_default_branch(repo: Repo, run_cli: RunCli) -> None:
    result = run_cli("gate", cwd=repo.root)

    assert (result.code, result.out) == (2, "")
    assert not (repo.root / ".gauntlet").exists()


def test_a_part_that_cannot_be_measured_does_not_fail_the_gate(
    js_repo: Repo, run_cli: RunCli
) -> None:
    on_story_only = "test -f src/tax.ts || { echo 'tsc: not found'; exit 127; }"
    base = story(js_repo, commands={"types": on_story_only})
    js_repo.write("src/tax.ts", "export {};\n")
    js_repo.commit("Add tax")

    result = run_cli("gate", cwd=js_repo.root)

    unmeasured = "commands.types printed no error the gate can read and exited with code 127"
    assert result.code == 0
    assert (
        f"PASS types: {on_story_only} (judged by its exit code: the type errors of the base "
        f"commit could not be measured, {unmeasured})"
    ) in check_lines(result)
    assert stored(js_repo, base)["types"] == {"unmeasured": unmeasured, "output": "tsc: not found"}


def test_the_tests_of_a_javascript_base_commit_are_counted_per_file(js_repo: Repo) -> None:
    base = publish(js_repo, JS_BASE)

    found = baseline.load(js_repo.root, settings(js_repo), base)

    assert found.tests == JS_TESTS
    assert (found.tests.tests, found.tests.assertions) == (3, 3)
    assert (found.sha, found.cached) == (base, False)
    assert 0 < found.seconds < 60


def test_the_tests_of_a_python_base_commit_are_counted_per_file(python_repo: Repo) -> None:
    base = publish(python_repo, PYTHON_BASE)

    found = baseline.load(python_repo.root, settings(python_repo), base)

    assert found.tests == PYTHON_TESTS
    assert (found.tests.tests, found.tests.assertions) == (3, 4)


def test_test_globs_decide_which_files_are_test_files(js_repo: Repo) -> None:
    base = publish(js_repo, {**JS_BASE, "checks/cart.ts": 'it("checks", () => {});\n'})

    found = baseline.load(js_repo.root, settings(js_repo, testGlobs=["checks/**"]), base)

    assert found.tests == BaseTests((BaseTestFile("checks/cart.ts", ("checks",), 0),))


def test_the_skipped_tests_of_a_python_base_commit_are_named(python_repo: Repo) -> None:
    source = (
        "import pytest\n"
        "\n"
        "\n"
        "@pytest.mark.skip\n"
        "def test_rounds_down() -> None:\n"
        "    assert round(1.5) == 1\n"
        "\n"
        "\n"
        "def test_rounds_up() -> None:\n"
        "    assert round(2.5) == 3\n"
    )
    base = publish(python_repo, {"tests/test_rounding.py": source})

    found = baseline.load(python_repo.root, settings(python_repo), base).tests.files[1]

    assert found == BaseTestFile(
        "tests/test_rounding.py",
        ("test_rounds_down", "test_rounds_up"),
        2,
        skipped=("test_rounds_down",),
    )
    assert found.active == Counter(["test_rounds_up"])


def test_the_active_tests_of_a_file_are_the_ones_that_are_not_skipped() -> None:
    file = BaseTestFile("src/cart.test.ts", ("a", "b", "b", "c"), 3, skipped=("b", "c"))

    assert file.active == Counter({"a": 1, "b": 1})
    assert file.active.total() == 2


def test_a_test_file_that_cannot_be_read_as_tests_is_recorded_with_its_error(
    js_repo: Repo,
) -> None:
    files = {"src/broken.test.ts": 'test("adds", () => {\n  expect(1).toBe(\n', "a.test.md": "#\n"}
    base = publish(js_repo, {**JS_BASE, **files})

    found = baseline.load(js_repo.root, settings(js_repo), base)

    assert found.tests.files == (
        BaseTestFile(
            "a.test.md",
            error="a.test.md is not a file the syntax engine parses (.py, .js, .mjs, .cjs, .ts, "
            ".mts, .cts, .tsx, .jsx)",
        ),
        BaseTestFile(
            "src/broken.test.ts",
            error="src/broken.test.ts does not parse: syntax error on line 1",
        ),
        *JS_TESTS.files,
    )
    assert (found.tests.tests, found.tests.assertions) == (3, 3)
    assert found.tests.unmeasured is None


def test_a_test_file_is_read_as_the_base_commit_holds_it(js_repo: Repo) -> None:
    (js_repo.root / "src/latin.test.ts").write_bytes(b'test("caf\xe9", () => {});\n')
    base = publish(js_repo, JS_BASE)
    js_repo.story_branch()
    js_repo.write("src/cart.test.ts", 'test("one", () => {});\ntest("two", () => {});\n')
    js_repo.write("src/new.test.ts", 'test("new", () => {});\n')
    js_repo.git("rm", "--quiet", "src/tax.spec.tsx")
    js_repo.commit("Rework the tests")
    js_repo.write("src/untracked.test.ts", 'test("untracked", () => {});\n')

    found = baseline.load(js_repo.root, settings(js_repo), base)

    assert found.tests.files == (
        JS_TESTS.files[0],
        BaseTestFile("src/latin.test.ts", ("caf�",), 0),
        JS_TESTS.files[1],
    )


def test_the_type_errors_of_a_typescript_base_commit_are_fingerprinted(js_repo: Repo) -> None:
    tax = "export const tax: number = null; // TYPE-ERROR TS2322 Type 'null' is not a 'number'.\n"
    base = publish(js_repo, {**JS_BASE, "src/tax.ts": tax + "tax(); // TYPE-ERROR TS2349 No.\n"})

    found = baseline.load(js_repo.root, settings(js_repo, commands={"types": TYPES}), base)

    assert found.types == BaseTypes(
        ("src/cart.ts: TS2322", "src/tax.ts: TS2322", "src/tax.ts: TS2349")
    )
    assert found.types.count == 3


def test_the_type_errors_of_a_python_base_commit_are_fingerprinted(python_repo: Repo) -> None:
    base = publish(python_repo, PYTHON_BASE)

    found = baseline.load(python_repo.root, settings(python_repo, commands={"types": TYPES}), base)

    assert found.types == BaseTypes(("src/shop/cart.py: return-value",))


def test_a_type_error_with_a_path_from_the_root_of_the_disk_is_named_from_the_tree(
    repo: Repo,
) -> None:
    as_pyright = (
        'echo "  $(pwd -P)/src/cart.py:2:12 - error: \\"rate\\" is not defined '
        '(reportUndefinedVariable)"; exit 1'
    )

    found = baseline.load(repo.root, settings(repo, commands={"types": as_pyright}), repo.head())

    assert found.types == BaseTypes(("src/cart.py: reportUndefinedVariable",))


def test_the_types_command_runs_on_the_files_of_the_base_commit(js_repo: Repo) -> None:
    base = publish(js_repo, JS_BASE)
    js_repo.story_branch()
    js_repo.write("src/cart.ts", "export const total = (prices: number[]) => prices.length;\n")
    js_repo.commit("Fix the type error")
    with_types = settings(js_repo, commands={"types": TYPES})

    found = baseline.load(js_repo.root, with_types, base)
    of_the_story = baseline.load(js_repo.root, with_types, js_repo.head())

    assert found.types.fingerprints == ("src/cart.ts: TS2322",)
    assert of_the_story.types == BaseTypes(())
    assert of_the_story.types.count == 0


def test_a_type_fingerprint_stays_when_an_error_moves_or_is_reworded(js_repo: Repo) -> None:
    first = publish(js_repo, JS_BASE)
    moved = JS_BASE["src/cart.ts"].replace("is not a 'number'", "cannot be a 'number' here")
    second = publish(js_repo, {"src/cart.ts": f"// The total of a cart.\n\n{moved}"})
    third = publish(js_repo, {"src/cart.ts": moved.replace("TS2322", "TS2345")})
    with_types = settings(js_repo, commands={"types": TYPES})

    prints = [
        baseline.load(js_repo.root, with_types, commit).types.fingerprints
        for commit in (first, second, third)
    ]

    assert prints == [("src/cart.ts: TS2322",), ("src/cart.ts: TS2322",), ("src/cart.ts: TS2345",)]


def test_without_a_types_command_the_types_are_not_measured(repo: Repo) -> None:
    found = baseline.load(repo.root, settings(repo), repo.head())

    assert found.types == BaseTypes(unmeasured="no commands.types configured")
    assert (found.tests.unmeasured, found.imports.unmeasured) == (None, None)


def test_a_types_command_that_prints_no_error_and_fails_is_recorded_with_its_last_20_lines(
    repo: Repo,
) -> None:
    crash = "seq 1 30; echo 'tsc: not found' >&2; exit 127"

    found = baseline.load(repo.root, settings(repo, commands={"types": crash}), repo.head())

    assert found.types == BaseTypes(
        unmeasured="commands.types printed no error the gate can read and exited with code 127",
        output="\n".join([*[str(number) for number in range(12, 31)], "tsc: not found"]),
    )
    assert found.imports.unmeasured is None


def test_a_types_command_that_prints_no_error_and_exits_with_0_found_none(repo: Repo) -> None:
    found = baseline.load(repo.root, settings(repo, commands={"types": "echo fine"}), repo.head())

    assert found.types == BaseTypes(())


@pytest.mark.parametrize("placeholder", ["files", "tests"])
def test_a_types_command_that_names_the_changed_files_is_not_measured(
    repo: Repo, placeholder: str, created: list[str]
) -> None:
    line = f"echo 'src/cart.ts(1,1): error TS1: no' {{{placeholder}}}"

    found = baseline.load(repo.root, settings(repo, commands={"types": line}), repo.head())

    assert found.types == BaseTypes(
        unmeasured=f"commands.types names {{{placeholder}}}, the changed files, and a base "
        "commit has none"
    )
    assert len(created) == 1


def test_a_types_command_gets_a_path_for_out(repo: Repo) -> None:
    line = "case {out} in /*/types.json) touch {out};; *) echo 'no path'; exit 9;; esac"

    found = baseline.load(repo.root, settings(repo, commands={"types": line}), repo.head())

    assert found.types == BaseTypes(())


def test_a_shell_that_cannot_start_is_recorded_for_the_types(
    repo: Repo, monkeypatch: pytest.MonkeyPatch
) -> None:
    def no_shell(line: str, cwd: Path, keep: Sequence[str], env: object = None) -> object:
        raise UsageError(f"the shell could not start in {cwd}: no shell")

    monkeypatch.setattr(baseline.gate_checks, "run_shell", no_shell)

    found = baseline.load(repo.root, settings(repo, commands={"types": "true"}), repo.head())

    assert found.types.unmeasured is not None
    assert found.types.unmeasured.endswith(": no shell")
    assert trees(repo) == []


def test_the_types_command_finds_the_dependencies_and_the_link_paths_in_its_tree(
    repo: Repo, tmp_path: Path
) -> None:
    log = shlex.quote(str(tmp_path / "run.txt"))
    line = f"(pwd; git rev-parse HEAD; ls {repo.dep_file}; cat next-env.d.ts) > {log}"
    repo.write("next-env.d.ts", "local-types\n")
    keys = {"commands": {"types": line}, "linkPaths": ["next-env.d.ts", "not-there"]}

    found = baseline.load(repo.root, settings(repo, **keys), repo.head())
    tree, commit, dependency, local = (tmp_path / "run.txt").read_text(encoding="utf-8").split()

    assert found.types == BaseTypes(())
    assert Path(tree).parent == git_ops.trees_dir(repo.root)
    assert (commit, dependency, local) == (repo.head(), repo.dep_file, "local-types")
    assert not Path(tree).exists()


def test_the_imports_of_a_javascript_base_commit_are_sorted_pairs(js_repo: Repo) -> None:
    base = publish(js_repo, JS_BASE)

    found = baseline.load(js_repo.root, settings(js_repo), base)

    assert found.imports == BaseImports(JS_EDGES)


def test_the_imports_of_a_python_base_commit_are_sorted_pairs(python_repo: Repo) -> None:
    base = publish(python_repo, PYTHON_BASE)

    found = baseline.load(python_repo.root, settings(python_repo), base)

    assert found.imports == BaseImports(PYTHON_EDGES)


def test_the_imports_are_those_of_the_base_commit(js_repo: Repo) -> None:
    base = publish(js_repo, JS_BASE)
    js_repo.story_branch()
    js_repo.write("src/rates.ts", 'export { total as rate } from "./cart";\n')
    js_repo.write("src/new.ts", 'import "./cart";\n')
    js_repo.commit("Import more")

    found = baseline.load(js_repo.root, settings(js_repo), base)

    assert found.imports.edges == JS_EDGES


def test_only_files_with_a_source_extension_have_their_imports_read(js_repo: Repo) -> None:
    base = publish(js_repo, {**JS_BASE, "docs/cart.md": 'import "../src/cart";\n'})

    found = baseline.load(js_repo.root, settings(js_repo, sourceExts=[".ts", ".md"]), base)

    assert found.imports == BaseImports((JS_EDGES[0],))


def test_a_source_file_that_does_not_parse_is_listed_apart_from_the_imports(
    js_repo: Repo,
) -> None:
    broken = {"src/broken.ts": 'import "./cart";\nexport const = ;\n', "src/b.tsx": "<div>\n"}
    base = publish(js_repo, {**JS_BASE, **broken})

    found = baseline.load(js_repo.root, settings(js_repo), base)

    assert found.imports == BaseImports(JS_EDGES, unparsed=("src/b.tsx", "src/broken.ts"))


def test_imports_that_cannot_be_resolved_are_recorded_with_the_reason(js_repo: Repo) -> None:
    base = publish(js_repo, {**JS_BASE, "tsconfig.json": "{"})

    found = baseline.load(js_repo.root, settings(js_repo, commands={"types": TYPES}), base)

    assert found.imports.unmeasured is not None
    assert "tsconfig.json cannot be read as JSON" in found.imports.unmeasured
    assert found.imports.edges == ()
    assert (found.tests, found.types.count) == (JS_TESTS, 1)
    assert trees(js_repo) == []


def test_a_source_file_that_cannot_be_read_is_recorded_for_the_imports(
    js_repo: Repo, monkeypatch: pytest.MonkeyPatch
) -> None:
    def unreadable(path: str, source: str) -> object:
        raise PermissionError(13, "Permission denied", path)

    base = publish(js_repo, JS_BASE)
    monkeypatch.setattr(baseline.syntax, "parse", unreadable)

    found = baseline.load(js_repo.root, settings(js_repo), base)

    assert found.imports == BaseImports(
        unmeasured="[Errno 13] Permission denied: 'src/cart.test.ts'"
    )
    assert trees(js_repo) == []


def test_the_imports_are_read_before_the_types_command_touches_the_tree(js_repo: Repo) -> None:
    base = publish(js_repo, JS_BASE)
    wipe = "rm src/cart.ts src/rates.ts"

    found = baseline.load(js_repo.root, settings(js_repo, commands={"types": wipe}), base)

    assert found.imports == BaseImports(JS_EDGES)
    assert found.types == BaseTypes(())


def test_tests_that_cannot_be_read_are_recorded_and_the_other_parts_are_measured(
    js_repo: Repo, monkeypatch: pytest.MonkeyPatch
) -> None:
    def no_blobs(root: Path, blobs: Sequence[str]) -> list[bytes]:
        raise UsageError("git cat-file --batch failed: fatal: out of memory")

    base = publish(js_repo, JS_BASE)
    monkeypatch.setattr(git_ops, "read_blobs", no_blobs)

    found = baseline.load(js_repo.root, settings(js_repo, commands={"types": TYPES}), base)

    assert found.tests == BaseTests(unmeasured="git cat-file --batch failed: fatal: out of memory")
    assert (found.tests.tests, found.tests.assertions) == (0, 0)
    assert (found.types.count, found.imports.edges) == (1, JS_EDGES)


def test_a_commit_that_cannot_be_listed_leaves_every_part_unmeasured_and_makes_no_tree(
    repo: Repo, created: list[str]
) -> None:
    found = baseline.load(repo.root, settings(repo, commands={"types": TYPES}), UNKNOWN)

    reason = found.tests.unmeasured
    assert reason is not None
    assert reason.startswith(f"git ls-tree -r -z {UNKNOWN} failed: ")
    assert found.tests == BaseTests(unmeasured=reason)
    assert found.types == BaseTypes(unmeasured=reason)
    assert found.imports == BaseImports(unmeasured=reason)
    assert created == []
    assert baseline.load(repo.root, config.load(repo.root), UNKNOWN) == replace(found, cached=True)


def test_a_tree_that_cannot_be_created_leaves_types_and_imports_unmeasured(
    js_repo: Repo, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    base = publish(js_repo, JS_BASE)
    blocker = tmp_path / "not-a-folder"
    blocker.write_text("a file\n", encoding="utf-8")
    monkeypatch.setenv("XDG_CACHE_HOME", str(blocker))

    found = baseline.load(js_repo.root, settings(js_repo, commands={"types": TYPES}), base)

    reason = found.types.unmeasured
    assert reason is not None
    assert reason.startswith("the folder for throwaway trees could not be created: ")
    assert (found.types, found.imports) == (
        BaseTypes(unmeasured=reason),
        BaseImports(unmeasured=reason),
    )
    assert found.tests == JS_TESTS


def test_the_tree_is_removed_when_measuring_breaks_off(
    js_repo: Repo, monkeypatch: pytest.MonkeyPatch, created: list[str]
) -> None:
    def broken(
        text: str, root: Path, origin: Path | None = None, dep_dirs: Sequence[str] = ()
    ) -> list[type_reports.Diagnostic]:
        raise RuntimeError(f"cannot read the output in {root}")

    base = publish(js_repo, JS_BASE)
    monkeypatch.setattr(type_reports, "diagnostics", broken)

    with pytest.raises(RuntimeError, match="cannot read the output in "):
        baseline.load(js_repo.root, settings(js_repo, commands={"types": TYPES}), base)

    assert len(created) == 1
    assert trees(js_repo) == []
    assert cache(js_repo) == []


def test_the_cache_file_holds_every_part_with_its_totals(js_repo: Repo) -> None:
    base = publish(js_repo, {**JS_BASE, "src/broken.test.ts": "test(\n"})
    with_types = settings(js_repo, commands={"types": TYPES})

    found = baseline.load(js_repo.root, with_types, base)

    assert stored(js_repo, base) == {
        "schema": 2,
        "sha": base,
        "configHash": baseline.config_hash(with_types, js_repo.root),
        "seconds": found.seconds,
        "tests": {
            "files": [
                {
                    "path": "src/broken.test.ts",
                    "error": "src/broken.test.ts does not parse: syntax error on line 1",
                },
                {
                    "path": "src/cart.test.ts",
                    "tests": 1,
                    "assertions": 1,
                    "names": ["adds the prices"],
                    "skipped": [],
                },
                {
                    "path": "src/tax.spec.tsx",
                    "tests": 2,
                    "assertions": 2,
                    "names": ["tax > adds the tax", "tax > rounds down"],
                    "skipped": ["tax > rounds down"],
                },
            ],
            "totals": {"tests": 3, "assertions": 3},
        },
        "types": {"count": 1, "fingerprints": ["src/cart.ts: TS2322"]},
        "imports": {
            "edges": [list(edge) for edge in JS_EDGES],
            "unparsed": ["src/broken.test.ts"],
        },
    }
    assert found.seconds == round(found.seconds, 3)


def test_the_cache_file_says_which_parts_could_not_be_measured(
    js_repo: Repo, monkeypatch: pytest.MonkeyPatch
) -> None:
    def no_blobs(root: Path, blobs: Sequence[str]) -> list[bytes]:
        raise UsageError("no blobs")

    base = publish(js_repo, {**JS_BASE, "tsconfig.json": "{"})
    monkeypatch.setattr(git_ops, "read_blobs", no_blobs)

    found = baseline.load(js_repo.root, settings(js_repo), base)

    saved = stored(js_repo, base)
    assert saved["tests"] == {"unmeasured": "no blobs"}
    assert saved["types"] == {"unmeasured": "no commands.types configured"}
    assert saved["imports"] == {"unmeasured": found.imports.unmeasured}


@pytest.mark.parametrize(
    "keys",
    [
        {"commands": {"types": TYPES}},
        {"commands": {"types": "seq 1 30; exit 3"}},
        {"commands": {"types": TYPES}, "testGlobs": ["nothing/**"], "sourceExts": [".vue"]},
    ],
)
def test_a_cached_baseline_is_the_measured_one(
    js_repo: Repo, keys: dict[str, object], created: list[str]
) -> None:
    files = {"src/broken.test.ts": "test(\n", "src/latin.test.ts": 'test("caf\\xe9", () => {});\n'}
    base = publish(js_repo, {**JS_BASE, **files})
    chosen = settings(js_repo, **keys)

    measured = baseline.load(js_repo.root, chosen, base)
    cached = baseline.load(js_repo.root, chosen, base)

    assert measured.cached is False
    assert cached == replace(measured, cached=True)
    assert len(created) == 1


@pytest.mark.parametrize(
    "keys",
    [
        {"commands": {"types": "true"}},
        {"commands": {"lint": "true"}},
        {"commands": {"test": "true"}},
        {"commands": {"scenarioTest": "true"}},
        {"sourceExts": [".ts"]},
        {"testGlobs": ["**/*.test.*"]},
        {"depDirs": ["node_modules"]},
        {"linkPaths": ["next-env.d.ts"]},
    ],
)
def test_a_cache_of_other_settings_is_ignored_and_replaced(
    repo: Repo, keys: dict[str, object], created: list[str]
) -> None:
    base = repo.head()
    before = settings(repo)
    baseline.load(repo.root, before, base)

    after = settings(repo, **keys)
    measured = baseline.load(repo.root, after, base)
    cached = baseline.load(repo.root, after, base)

    assert baseline.config_hash(after, repo.root) != baseline.config_hash(before, repo.root)
    assert (measured.cached, cached.cached) == (False, True)
    assert len(created) == 2
    assert stored(repo, base, after)["configHash"] == baseline.config_hash(after, repo.root)
    assert cache(repo) == sorted([entry(repo, base, before).name, entry(repo, base, after).name])


def test_a_cache_of_another_version_of_the_tool_is_ignored_and_replaced(
    repo: Repo, monkeypatch: pytest.MonkeyPatch
) -> None:
    chosen = settings(repo)
    baseline.load(repo.root, chosen, repo.head())

    monkeypatch.setattr(gauntlet, "__version__", "99.0.0")

    assert baseline.load(repo.root, chosen, repo.head()).cached is False
    assert baseline.load(repo.root, chosen, repo.head()).cached is True


def test_settings_the_measurement_does_not_read_keep_the_cache(repo: Repo) -> None:
    base = repo.head()
    baseline.load(repo.root, settings(repo), base)

    other = settings(repo, crapMax=9, maxDiffLines=10, linters={"ruff": True}, riskGlobs=["a"])

    assert baseline.load(repo.root, other, base).cached is True


def test_a_cache_of_another_schema_is_ignored_and_replaced(
    repo: Repo, monkeypatch: pytest.MonkeyPatch
) -> None:
    base, chosen = repo.head(), settings(repo)
    baseline.load(repo.root, chosen, base)

    monkeypatch.setattr(baseline, "SCHEMA", baseline.SCHEMA + 1)

    assert baseline.load(repo.root, chosen, base).cached is False
    assert stored(repo, base)["schema"] == baseline.SCHEMA
    assert baseline.load(repo.root, chosen, base).cached is True


def test_a_cache_file_that_holds_another_commit_is_ignored_and_replaced(repo: Repo) -> None:
    first, chosen = repo.head(), settings(repo)
    repo.write("README.md", "# Shop\n\nReworded.\n")
    second = repo.commit("Reword the README")
    baseline.load(repo.root, chosen, first)
    shutil.copyfile(entry(repo, first, chosen), entry(repo, second, chosen))

    found = baseline.load(repo.root, chosen, second)

    assert (found.sha, found.cached) == (second, False)
    assert stored(repo, second)["sha"] == second
    assert baseline.load(repo.root, chosen, first).cached is True


def damaged(change: Callable[[dict[str, object]], object]) -> Callable[[str], bytes]:
    """A way to damage the text of a cache file: `change` alters what it holds."""

    def damage(text: str) -> bytes:
        record = json.loads(text)
        change(record)
        return json.dumps(record).encode()

    return damage


def _first_test_file(record: dict[str, object]) -> dict[str, object]:
    return json.loads(json.dumps(record["tests"]))["files"][0]


def _with_first_test_file(record: dict[str, object], file: dict[str, object]) -> None:
    tests = json.loads(json.dumps(record["tests"]))
    tests["files"][0] = file
    record["tests"] = tests


def _in_first_test_file(key: str, value: object) -> Callable[[dict[str, object]], object]:
    def change(record: dict[str, object]) -> None:
        _with_first_test_file(record, {**_first_test_file(record), key: value})

    return change


def _without(part: str, key: str) -> Callable[[dict[str, object]], object]:
    def change(record: dict[str, object]) -> None:
        inner = json.loads(json.dumps(record[part]))
        del inner[key]
        record[part] = inner

    return change


def _within(part: str, key: str, value: object) -> Callable[[dict[str, object]], object]:
    def change(record: dict[str, object]) -> None:
        record[part] = {**json.loads(json.dumps(record[part])), key: value}

    return change


DAMAGE: dict[str, Callable[[str], bytes]] = {
    "empty": lambda text: b"",
    "half written": lambda text: text[: len(text) // 2].encode(),
    "not json": lambda text: b"baseline\n",
    "not utf-8": lambda text: b"\xff\xfe" + text.encode(),
    "a list": lambda text: f"[{text}]".encode(),
    "null": lambda text: b"null",
    "nested too deep": lambda text: b"[" * 200_000,
    "no schema": damaged(lambda record: record.pop("schema")),
    "no sha": damaged(lambda record: record.pop("sha")),
    "no config hash": damaged(lambda record: record.pop("configHash")),
    "no seconds": damaged(lambda record: record.pop("seconds")),
    "seconds as text": damaged(lambda record: record.update(seconds="fast")),
    "seconds as a flag": damaged(lambda record: record.update(seconds=True)),
    "negative seconds": damaged(lambda record: record.update(seconds=-1)),
    "no tests": damaged(lambda record: record.pop("tests")),
    "tests as a number": damaged(lambda record: record.update(tests=5)),
    "test files as an object": damaged(_within("tests", "files", {})),
    "no test files": damaged(_without("tests", "files")),
    "no totals": damaged(_without("tests", "totals")),
    "totals as a list": damaged(_within("tests", "totals", [3, 3])),
    "wrong totals": damaged(_within("tests", "totals", {"tests": 4, "assertions": 3})),
    "wrong assertion total": damaged(_within("tests", "totals", {"tests": 3, "assertions": 9})),
    "a test file as text": damaged(lambda record: _with_first_test_file(record, {})),
    "a test file without a path": damaged(_in_first_test_file("path", None)),
    "a test count that is not the number of names": damaged(_in_first_test_file("tests", 7)),
    "a test count as a flag": damaged(_in_first_test_file("tests", True)),
    "a test count below the number of names": damaged(_in_first_test_file("tests", 0)),
    "a negative assertion count that fits the totals": damaged(
        lambda record: (
            _in_first_test_file("assertions", -1)(record),
            _within("tests", "totals", {"tests": 3, "assertions": 1})(record),
        )
    ),
    "assertions as text": damaged(_in_first_test_file("assertions", "1")),
    "names as text": damaged(_in_first_test_file("names", "adds the prices")),
    "a name that is a number": damaged(_in_first_test_file("names", [1])),
    "no skipped names": damaged(
        lambda record: _with_first_test_file(
            record,
            {key: value for key, value in _first_test_file(record).items() if key != "skipped"},
        )
    ),
    "skipped names as text": damaged(_in_first_test_file("skipped", "adds the prices")),
    "a skipped test that is not among the names": damaged(
        _in_first_test_file("skipped", ["rounds down"])
    ),
    "a test skipped more often than it is named": damaged(
        _in_first_test_file("skipped", ["adds the prices", "adds the prices"])
    ),
    "an error that is a number, with totals that fit": damaged(
        lambda record: (
            _in_first_test_file("error", 1)(record),
            _within("tests", "totals", {"tests": 2, "assertions": 2})(record),
        )
    ),
    "an unmeasured reason that is a number": damaged(_within("tests", "unmeasured", 1)),
    "no types": damaged(lambda record: record.pop("types")),
    "types as a list": damaged(lambda record: record.update(types=[])),
    "no fingerprints": damaged(_without("types", "fingerprints")),
    "no type count": damaged(_without("types", "count")),
    "a type count that is not the number of fingerprints": damaged(_within("types", "count", 5)),
    "a fingerprint that is a number": damaged(_within("types", "fingerprints", [1])),
    "no imports": damaged(lambda record: record.pop("imports")),
    "imports as text": damaged(lambda record: record.update(imports="none")),
    "no edges": damaged(_without("imports", "edges")),
    "edges as an object": damaged(_within("imports", "edges", {})),
    "an edge of one file": damaged(_within("imports", "edges", [["src/cart.ts"]])),
    "an edge of three files": damaged(_within("imports", "edges", [["a", "b", "c"]])),
    "an edge of numbers": damaged(_within("imports", "edges", [[1, 2]])),
    "an edge as text": damaged(_within("imports", "edges", ["ab"])),
    "no unparsed files": damaged(_without("imports", "unparsed")),
    "unparsed files as text": damaged(_within("imports", "unparsed", "src/cart.ts")),
}


@pytest.mark.parametrize("damage", DAMAGE.values(), ids=DAMAGE.keys())
def test_a_corrupt_cache_file_is_ignored_and_replaced(
    js_repo: Repo, damage: Callable[[str], bytes], created: list[str]
) -> None:
    base = publish(js_repo, JS_BASE)
    chosen = settings(js_repo, commands={"types": TYPES})
    measured = baseline.load(js_repo.root, chosen, base)
    path = entry(js_repo, base, chosen)
    path.write_bytes(damage(path.read_text(encoding="utf-8")))

    again = baseline.load(js_repo.root, chosen, base)
    cached = baseline.load(js_repo.root, chosen, base)

    assert again == replace(measured, seconds=again.seconds)
    assert cached == replace(again, cached=True)
    assert len(created) == 2
    assert cache(js_repo) == [path.name]


def test_an_output_that_is_not_text_makes_a_cache_file_corrupt(repo: Repo) -> None:
    base, chosen = repo.head(), settings(repo, commands={"types": "echo boom; exit 3"})
    measured = baseline.load(repo.root, chosen, base)
    path = entry(repo, base, chosen)
    record = json.loads(path.read_text(encoding="utf-8"))
    record["types"]["output"] = ["boom"]
    path.write_text(json.dumps(record), encoding="utf-8")

    assert measured.types.output == "boom"
    assert baseline.load(repo.root, chosen, base).cached is False
    assert baseline.load(repo.root, chosen, base).types.output == "boom"


def test_a_cache_file_that_is_a_folder_stops_the_command(repo: Repo, run_cli: RunCli) -> None:
    base = story(repo)
    target = entry(repo, base)
    target.mkdir(parents=True)

    result = run_cli("gate", cwd=repo.root)

    assert result.code == 2
    assert f"the baseline could not be saved as {target}: " in result.err
    assert f"make {baseline.cache_dir(repo.root)} a folder you can write to" in result.next_lines[0]
    assert cache(repo) == [target.name]
    assert trees(repo) == []


def test_a_cache_folder_that_cannot_be_made_stops_the_command(repo: Repo) -> None:
    baseline.cache_dir(repo.root).write_text("a file where the folder belongs\n", encoding="utf-8")

    with pytest.raises(UsageError, match="the baseline could not be saved as "):
        baseline.load(repo.root, config.Config(), repo.head())


def test_the_cache_file_is_written_whole_and_then_moved_into_place(
    repo: Repo, monkeypatch: pytest.MonkeyPatch
) -> None:
    base = repo.head()
    path = entry(repo, base, config.Config())
    moved: list[tuple[Path, bool, str]] = []
    names: list[str] = []
    move = os.replace

    def watched(source: str, target: Path) -> None:
        text = Path(source).read_text(encoding="utf-8")
        moved.append((Path(source).parent, target.exists(), json.loads(text)["sha"]))
        names.append(Path(source).name)
        move(source, target)

    monkeypatch.setattr(baseline.os, "replace", watched)

    baseline.load(repo.root, config.Config(), base)

    assert moved == [(path.parent, False, base)]
    assert not list(path.parent.glob("baseline-*.json.*"))
    assert [name.startswith(f"{path.name}.") and name.endswith(".tmp") for name in names] == [True]
    assert cache(repo) == [path.name]
    assert repo.git("status", "--porcelain", "--untracked-files=all") == ""


def test_a_write_that_fails_leaves_no_temporary_file_and_keeps_the_old_cache_file(
    repo: Repo, monkeypatch: pytest.MonkeyPatch
) -> None:
    def full(source: str, target: Path) -> None:
        raise OSError(28, "No space left on device")

    base = repo.head()
    baseline.load(repo.root, config.Config(), base)
    target = entry(repo, base, config.Config())
    before = target.read_bytes()
    monkeypatch.setattr(baseline.os, "replace", full)

    with pytest.raises(UsageError, match="could not be saved as .*No space left on device"):
        baseline.load(repo.root, config.Config(), base, fresh=True)

    assert cache(repo) == [target.name]
    assert target.read_bytes() == before


def aged(repo: Repo, name: str, age: int) -> Path:
    """A file in the cache folder that was last used `age` hours ago."""
    path = baseline.cache_dir(repo.root) / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("{}", encoding="utf-8")
    then = path.stat().st_mtime - age * 3600
    os.utime(path, (then, then))
    return path


def test_the_cache_keeps_the_5_baselines_used_last(repo: Repo) -> None:
    base = repo.head()
    for age in (3, 1, 6, 2, 5, 4):
        aged(repo, f"baseline-{age}{UNKNOWN[1:]}.json", age)
    aged(repo, "baseline-notes.txt", 9)
    aged(repo, "baseline-report-1.json", 9)
    aged(repo, f"baseline-{UNKNOWN}.json.x1.tmp", 9)
    aged(repo, "review.json", 9)

    baseline.load(repo.root, config.Config(), base)

    assert cache(repo) == sorted(
        [
            entry(repo, base, config.Config()).name,
            *[f"baseline-{age}{UNKNOWN[1:]}.json" for age in (1, 2, 3, 4)],
            "baseline-notes.txt",
            "baseline-report-1.json",
            f"baseline-{UNKNOWN}.json.x1.tmp",
            "review.json",
        ]
    )


def test_a_baseline_that_was_just_measured_is_kept_whatever_its_time(repo: Repo) -> None:
    base = repo.head()
    future = [aged(repo, f"baseline-{age}{UNKNOWN[1:]}.json", -age) for age in range(1, 7)]

    baseline.load(repo.root, config.Config(), base)

    assert cache(repo) == sorted(
        [entry(repo, base, config.Config()).name, *[path.name for path in future[2:]]]
    )


def test_reading_a_cached_baseline_counts_as_using_it(repo: Repo) -> None:
    first = repo.head()
    repo.write("README.md", "# Shop\n\nReworded.\n")
    second = repo.commit("Reword the README")
    baseline.load(repo.root, config.Config(), first)
    path = entry(repo, first, config.Config())
    os.utime(path, (1, 1))
    others = [aged(repo, f"baseline-{age}{UNKNOWN[1:]}.json", age) for age in (1, 2, 3, 4)]

    assert baseline.load(repo.root, config.Config(), first).cached is True
    baseline.load(repo.root, config.Config(), second)

    assert cache(repo) == sorted(
        [
            path.name,
            entry(repo, second, config.Config()).name,
            *[other.name for other in others[:3]],
        ]
    )


def test_fresh_measures_again_and_replaces_the_cache_file(repo: Repo, created: list[str]) -> None:
    base, chosen = repo.head(), settings(repo)
    baseline.load(repo.root, chosen, base)
    path = entry(repo, base, chosen)
    record = json.loads(path.read_text(encoding="utf-8"))
    path.write_text(json.dumps({**record, "seconds": 4000}), encoding="utf-8")

    cached = baseline.load(repo.root, chosen, base)
    fresh = baseline.load(repo.root, chosen, base, fresh=True)

    assert (cached.cached, cached.seconds) == (True, 4000.0)
    assert (fresh.cached, fresh.seconds < 4000) == (False, True)
    assert stored(repo, base, chosen)["seconds"] == fresh.seconds
    assert len(created) == 2


def test_tampering_any_part_or_deleting_the_seal_forces_remeasure(
    js_repo: Repo, created: list[str]
) -> None:
    base = publish(js_repo, JS_BASE)
    chosen = settings(js_repo, commands={"types": TYPES})
    measured = baseline.load(js_repo.root, chosen, base)
    path = entry(js_repo, base, chosen)
    seal = path.with_suffix(".sha256")

    # 1. Tamper types only -> seal mismatch forces re-measure.
    forged = json.loads(path.read_text(encoding="utf-8"))
    forged["types"] = {"count": 2, "fingerprints": ["src/cart.ts: TS2322", "src/cart.ts: TS9999"]}
    path.write_text(json.dumps(forged), encoding="utf-8")
    after_types = baseline.load(js_repo.root, chosen, base)

    # 2. Tamper imports only -> seal mismatch forces re-measure.
    forged = json.loads(path.read_text(encoding="utf-8"))
    forged["imports"] = {"edges": [], "unparsed": []}
    path.write_text(json.dumps(forged), encoding="utf-8")
    after_imports = baseline.load(js_repo.root, chosen, base)

    # 3. Delete the seal -> missing seal forces re-measure.
    seal.unlink()
    after_unsealed = baseline.load(js_repo.root, chosen, base)

    # 4. Tamper tests AND recompute seal -> live blob cross-check still forces re-measure.
    forged = json.loads(path.read_text(encoding="utf-8"))
    forged["tests"] = {"files": [], "totals": {"tests": 0, "assertions": 0}}
    path.write_text(json.dumps(forged), encoding="utf-8")
    payload = {key: value for key, value in forged.items() if key != "seconds"}
    seal.write_text(hashlib.sha256(json.dumps(payload, sort_keys=True).encode()).hexdigest())
    after_forged_tests = baseline.load(js_repo.root, chosen, base)

    assert [
        res.cached for res in (after_types, after_imports, after_unsealed, after_forged_tests)
    ] == [False, False, False, False]
    assert (after_forged_tests.tests, after_forged_tests.types, after_forged_tests.imports) == (
        measured.tests,
        measured.types,
        measured.imports,
    )
    assert len(created) == 5


def test_linked_worktrees_share_the_cached_baseline(js_repo: Repo, created: list[str]) -> None:
    base = publish(js_repo, JS_BASE)
    chosen = settings(js_repo)
    first = baseline.load(js_repo.root, chosen, base)
    linked = js_repo.linked_worktree("feat/linked")
    # The linked worktree shares the dependency folder of the main one, so its dependency
    # state is the same and so is its cache entry.
    (linked / js_repo.dep_dir).symlink_to(js_repo.root / js_repo.dep_dir)

    second = baseline.load(linked, chosen, base)

    assert (first.cached, second.cached) == (False, True)
    assert len(created) == 1
    assert not (linked / ".gauntlet" / "cache").exists()

    other = replace(chosen, source_exts=(".ts",))
    measured_other = baseline.load(linked, other, base)
    assert measured_other.cached is False
    assert baseline.load(js_repo.root, chosen, base).cached is True
    assert baseline.load(linked, other, base).cached is True


def test_a_type_error_in_a_linked_dependency_folder_keeps_its_checkout_fingerprint(
    js_repo: Repo,
) -> None:
    bad = js_repo.root / "node_modules" / "badlib" / "index.d.ts"
    bad.parent.mkdir(parents=True, exist_ok=True)
    bad.write_text("export type X = Missing;\n", encoding="utf-8")
    resolved = bad.resolve()
    cmd = f"""echo "{resolved}(1,1): error TS2304: Cannot find name 'Missing'." && exit 1"""

    found = baseline.load(js_repo.root, settings(js_repo, commands={"types": cmd}), js_repo.head())

    assert found.types == BaseTypes(("node_modules/badlib/index.d.ts: TS2304",))


def test_baseline_types_run_sets_uv_no_sync_when_venv_is_linked(
    python_repo: Repo, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("UV_NO_SYNC", raising=False)
    (python_repo.root / ".venv").mkdir(exist_ok=True)
    log = tmp_path / "uv_env.txt"
    cmd = f'printf "%s\\n" "${{UV_NO_SYNC:-unset}}" > {shlex.quote(str(log))}'

    found = baseline.load(
        python_repo.root, settings(python_repo, commands={"types": cmd}), python_repo.head()
    )

    assert found.types == BaseTypes(())
    assert log.read_text(encoding="utf-8").splitlines() == ["1"]


def test_baseline_types_run_omits_uv_no_sync_when_venv_is_not_linked(
    python_repo: Repo, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("UV_NO_SYNC", raising=False)
    (python_repo.root / ".venv").mkdir(exist_ok=True)
    log = tmp_path / "uv_env.txt"
    cmd = f'printf "%s\\n" "${{UV_NO_SYNC:-unset}}" > {shlex.quote(str(log))}'

    found = baseline.load(
        python_repo.root,
        settings(python_repo, commands={"types": cmd}, depDirs=["node_modules"]),
        python_repo.head(),
    )

    assert found.types == BaseTypes(())
    assert log.read_text(encoding="utf-8").splitlines() == ["unset"]


def _resealed(path: Path, change: Callable[[dict[str, object]], object]) -> None:
    """Change the cache file at `path` and write the seal its changed content would get, the
    way a forger who knows how the seal is made would."""
    record = json.loads(path.read_text(encoding="utf-8"))
    change(record)
    counted = [file for file in _test_files(record) if "error" not in file]
    cast(dict[str, object], record["tests"])["totals"] = {
        "tests": sum(cast(int, file["tests"]) for file in counted),
        "assertions": sum(cast(int, file["assertions"]) for file in counted),
    }
    path.write_text(json.dumps(record), encoding="utf-8")
    payload = {key: value for key, value in record.items() if key != "seconds"}
    digest = hashlib.sha256(json.dumps(payload, sort_keys=True).encode()).hexdigest()
    path.with_suffix(".sha256").write_text(digest, encoding="utf-8")


def _test_files(record: dict[str, object]) -> list[dict[str, object]]:
    return cast(dict[str, list[dict[str, object]]], record["tests"])["files"]


def _fewer_tests_in_tax(record: dict[str, object]) -> None:
    for file in _test_files(record):
        if file["path"] == "src/tax.spec.tsx":
            file.update(tests=1, names=["tax > adds the tax"], skipped=[])


def _without_old_test(record: dict[str, object]) -> None:
    files = _test_files(record)
    files[:] = [file for file in files if file["path"] != "src/old.test.ts"]


OLD_TEST = 'test("stays", () => {\n  expect(1).toBe(1);\n});\n'


def test_s10_cached_baseline_skips_untouched_blobs_and_catches_forged_touched_test(
    js_repo: Repo, monkeypatch: pytest.MonkeyPatch
) -> None:
    base = publish(js_repo, {**JS_BASE, "src/old.test.ts": OLD_TEST})
    chosen = settings(js_repo)
    measured = baseline.load(js_repo.root, chosen, base)
    files = git_ops.files_at(js_repo.root, base)
    path = entry(js_repo, base, chosen)
    read: list[list[str]] = []
    real = git_ops.read_blobs

    def counted(root: Path, blobs: Sequence[str]) -> list[bytes]:
        read.append(list(blobs))
        return real(root, blobs)

    monkeypatch.setattr(git_ops, "read_blobs", counted)
    touched = ["src/tax.spec.tsx", "src/cart.ts", "src/added.test.ts"]

    whole = baseline.load(js_repo.root, chosen, base)
    one = baseline.load(js_repo.root, chosen, base, touched=touched)

    assert (whole.cached, one.cached) == (True, True)
    assert one == replace(measured, cached=True)
    assert read == [[files["src/tax.spec.tsx"]]]

    _resealed(path, _fewer_tests_in_tax)
    forged_touched = baseline.load(js_repo.root, chosen, base, touched=touched)
    _resealed(path, _without_old_test)
    dropped_untouched = baseline.load(js_repo.root, chosen, base, touched=touched)
    _resealed(path, _without_old_test)
    dropped_whole = baseline.load(js_repo.root, chosen, base)

    assert [found.cached for found in (forged_touched, dropped_untouched, dropped_whole)] == [
        False,
        False,
        False,
    ]
    assert dropped_whole.tests == measured.tests


def test_s10_the_gate_loads_the_baseline_with_the_paths_the_branch_touched(
    js_repo: Repo, run_cli: RunCli, monkeypatch: pytest.MonkeyPatch
) -> None:
    base = publish(js_repo, {**JS_BASE, ".gauntlet.json": "{}\n"})
    js_repo.story_branch()
    js_repo.write("src/tax.spec.tsx", JS_BASE["src/tax.spec.tsx"] + "// touched\n")
    js_repo.git("mv", "src/rates.ts", "src/rate.ts")
    js_repo.git("rm", "--quiet", "tools/check_types.py")
    js_repo.commit("Touch one test file")
    asked: list[Sequence[str] | None] = []
    real = baseline.load

    def spy(
        root: Path,
        chosen: Config,
        base_sha: str,
        fresh: bool = False,
        touched: Sequence[str] | None = None,
    ) -> baseline.Baseline:
        asked.append(touched)
        return real(root, chosen, base_sha, fresh, touched=touched)

    monkeypatch.setattr(baseline, "load", spy)

    result = run_cli("gate", "--only", "test-count", cwd=js_repo.root)

    assert result.out.splitlines()[0].startswith(f"baseline {base[:12]}: measured in ")
    assert [sorted(touched or ()) for touched in asked] == [
        ["src/rate.ts", "src/rates.ts", "src/tax.spec.tsx", "tools/check_types.py"]
    ]


def test_s11_cache_keys_on_dep_state_and_scales_with_worktrees(
    js_repo: Repo, created: list[str]
) -> None:
    base = publish(js_repo, JS_BASE)
    chosen = settings(js_repo)
    root = js_repo.root
    keyed = baseline.config_hash(chosen, root)
    baseline.load(root, chosen, base)

    shared = js_repo.linked_worktree("feat/shared")
    (shared / "node_modules").symlink_to(root / "node_modules")
    elsewhere = root.parent / "elsewhere"
    js_repo.git("worktree", "add", "-b", "feat/elsewhere", str(elsewhere), "origin/main")
    shutil.copytree(root / "node_modules", root.parent / "other-deps")
    (elsewhere / "node_modules").symlink_to(root.parent / "other-deps")
    bare = root.parent / "bare"
    js_repo.git("worktree", "add", "-b", "feat/bare", str(bare), "origin/main")

    assert baseline.config_hash(chosen, shared) == keyed
    assert baseline.load(shared, chosen, base).cached is True
    assert baseline.config_hash(chosen, elsewhere) != keyed
    assert [baseline.load(elsewhere, chosen, base).cached for _ in range(2)] == [False, True]
    assert baseline.config_hash(chosen, bare) == baseline.config_hash(chosen)

    (shared / "package-lock.json").write_text('{"lockfileVersion": 3}\n', encoding="utf-8")
    locked = baseline.config_hash(chosen, shared)
    assert [baseline.load(shared, chosen, base).cached for _ in range(2)] == [False, True]
    (shared / "package-lock.json").write_text('{"lockfileVersion": 2}\n', encoding="utf-8")
    relocked = baseline.config_hash(chosen, shared)

    assert len({keyed, locked, relocked, baseline.config_hash(chosen, elsewhere)}) == 4
    assert baseline.load(shared, chosen, base).cached is False
    assert baseline.load(root, chosen, base).cached is True
    assert len(created) == 4


def test_s11_cache_retention_scales_with_active_linked_worktrees(repo: Repo) -> None:
    base = repo.head()
    for index in range(6):
        folder = str(repo.root.parent / f"wt{index}")
        repo.git("worktree", "add", "-b", f"feat/wt{index}", folder, "origin/main")
    # Seven worktrees keep 7 + KEPT - 1 = 11 baselines, so none evicts another's.
    others = [aged(repo, f"baseline-{age:x}{UNKNOWN[1:]}.json", age) for age in range(1, 12)]

    baseline.load(repo.root, config.Config(), base)

    assert cache(repo) == sorted(
        [entry(repo, base, config.Config()).name, *[other.name for other in others[:10]]]
    )


def test_cached_tests_that_could_not_be_read_are_used_until_they_can_be_read(
    js_repo: Repo, monkeypatch: pytest.MonkeyPatch
) -> None:
    def no_blobs(root: Path, blobs: Sequence[str]) -> list[bytes]:
        raise UsageError("no blobs")

    base = publish(js_repo, JS_BASE)
    chosen = settings(js_repo)
    with monkeypatch.context() as patched:
        patched.setattr(git_ops, "read_blobs", no_blobs)
        unread = baseline.load(js_repo.root, chosen, base)
        still_unread = baseline.load(js_repo.root, chosen, base, touched=["src/tax.spec.tsx"])

    readable = baseline.load(js_repo.root, chosen, base)

    assert unread.tests == BaseTests(unmeasured="no blobs")
    assert (unread.cached, still_unread.cached, readable.cached) == (False, True, False)
    assert readable.tests.unmeasured is None


def test_dep_digest_is_empty_for_a_checkout_without_lockfiles_or_dependency_folders(
    tmp_path: Path,
) -> None:
    assert baseline.dep_digest(tmp_path, ("node_modules", ".venv")) == ""


def test_dep_digest_does_not_depend_on_the_order_of_the_dependency_folders(
    tmp_path: Path,
) -> None:
    (tmp_path / "node_modules").mkdir()
    (tmp_path / ".venv").mkdir()
    (tmp_path / ".venv" / "pyvenv.cfg").write_text("home = /usr/bin\n", encoding="utf-8")

    forward = baseline.dep_digest(tmp_path, ("node_modules", ".venv"))
    backward = baseline.dep_digest(tmp_path, (".venv", "node_modules"))

    assert forward == backward
    assert forward != baseline.dep_digest(tmp_path, ("node_modules",))
