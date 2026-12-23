import json
import tempfile
from pathlib import Path

from gauntlet.core import config
from gauntlet.gate import gate_checks
from gauntlet.gate.baseline import BaseTypes
from gauntlet.gate.static import type_checks, type_reports
from gauntlet.gate.testing import quality
from gauntlet.gate.testing.anticheat import Scope
from tests.conftest import Repo, RunCli, check_lines, run_git
from tests.stories import checks, only, publish, story
from tests.tools import TYPE_CHECKER, settings

CART = "src/cart.ts"
WRONG_RETURN = "  return String(prices); // TYPE-ERROR TS2322 Type 'string' is not a 'number'.\n"
ANY = "export const tax = (rate) => rate; // TYPE-ERROR TS7006 Parameter 'rate' is any.\n"
BROKEN_CART = f"export function total(prices: number[]): number {{\n{WRONG_RETURN}}}\n"
TYPES = settings(commands={"types": TYPE_CHECKER})
SHOWN = " ".join(TYPE_CHECKER.split())


def types(run_cli: RunCli, repo: Repo) -> list[str]:
    """The lines the types check prints."""
    return check_lines(only(run_cli, repo, "types"))


def test_a_branch_without_type_errors_passes(js_repo: Repo, run_cli: RunCli) -> None:
    publish(js_repo, TYPES)
    story(js_repo, {"src/tax.ts": "export const tax = 0.2;\n"})

    result = only(run_cli, js_repo, "types")

    assert result.code == 0
    assert check_lines(result) == ["PASS types: no errors"]


def test_the_errors_of_the_base_commit_pass_whatever_the_exit_code(
    js_repo: Repo, run_cli: RunCli
) -> None:
    publish(js_repo, {**TYPES, CART: BROKEN_CART, "src/tax.ts": ANY})
    story(js_repo, {"src/rates.ts": "export const rate = 0.2;\n"})

    result = only(run_cli, js_repo, "types")

    assert result.code == 0
    assert check_lines(result) == ["PASS types: 2 errors, none new"]


def test_a_new_error_fails_and_is_listed_with_file_line_code_and_message(
    js_repo: Repo, run_cli: RunCli
) -> None:
    publish(js_repo, {**TYPES, CART: BROKEN_CART})
    story(js_repo, {"src/tax.ts": ANY})

    result = only(run_cli, js_repo, "types")

    assert result.code == 1
    assert check_lines(result) == [
        "FAIL types: 2 errors, 1 new: src/tax.ts: 1 of TS7006, 0 on the base commit",
        "src/tax.ts:1: TS7006: Parameter 'rate' is any.",
    ]
    assert result.next_lines == [
        "next: fix the cause of the failing 'types' check in product code, then run "
        "gauntlet-next gate again"
    ]


def test_one_more_error_of_a_code_the_file_has_already_fails_and_lists_them_all(
    js_repo: Repo, run_cli: RunCli
) -> None:
    publish(js_repo, {**TYPES, CART: BROKEN_CART})
    story(js_repo, {CART: BROKEN_CART + WRONG_RETURN.strip() + "\n"})

    assert types(run_cli, js_repo) == [
        "FAIL types: 2 errors, 1 new: src/cart.ts: 2 of TS2322, 1 on the base commit",
        "src/cart.ts:2: TS2322: Type 'string' is not a 'number'.",
        "src/cart.ts:4: TS2322: Type 'string' is not a 'number'.",
    ]


def test_another_code_in_a_file_that_has_errors_is_new(js_repo: Repo, run_cli: RunCli) -> None:
    publish(js_repo, {**TYPES, CART: BROKEN_CART})
    story(js_repo, {CART: BROKEN_CART + ANY})

    assert types(run_cli, js_repo) == [
        "FAIL types: 2 errors, 1 new: src/cart.ts: 1 of TS7006, 0 on the base commit",
        "src/cart.ts:4: TS7006: Parameter 'rate' is any.",
    ]


def test_an_error_that_moves_inside_its_file_is_not_new(js_repo: Repo, run_cli: RunCli) -> None:
    publish(js_repo, {**TYPES, CART: BROKEN_CART})
    story(js_repo, {CART: "// The cart.\n\n" + BROKEN_CART})

    assert types(run_cli, js_repo) == ["PASS types: 1 error, none new"]


def test_an_error_that_moves_to_another_file_is_new_there(js_repo: Repo, run_cli: RunCli) -> None:
    publish(js_repo, {**TYPES, CART: BROKEN_CART, "src/sum.ts": "export const sum = 0;\n"})
    story(js_repo, {CART: "export const total = 0;\n", "src/sum.ts": BROKEN_CART})

    assert types(run_cli, js_repo)[0] == (
        "FAIL types: 1 error, 1 new: src/sum.ts: 1 of TS2322, 0 on the base commit"
    )


def test_a_renamed_file_is_compared_with_itself_under_its_old_name(
    js_repo: Repo, run_cli: RunCli
) -> None:
    publish(js_repo, {**TYPES, CART: BROKEN_CART})
    js_repo.story_branch()
    js_repo.git("mv", CART, "src/basket.ts")
    js_repo.commit("Rename the cart")

    renamed = types(run_cli, js_repo)
    js_repo.write("src/basket.ts", BROKEN_CART + WRONG_RETURN.strip() + "\n")
    grown = types(run_cli, js_repo)

    assert renamed == ["PASS types: 1 error, none new"]
    assert grown[0] == (
        "FAIL types: 2 errors, 1 new: src/basket.ts: 2 of TS2322, 1 on the base commit as "
        "src/cart.ts"
    )
    assert grown[1:] == [
        "src/basket.ts:2: TS2322: Type 'string' is not a 'number'.",
        "src/basket.ts:4: TS2322: Type 'string' is not a 'number'.",
    ]


def test_at_most_20_new_errors_are_listed(js_repo: Repo, run_cli: RunCli) -> None:
    publish(js_repo, {**TYPES, CART: BROKEN_CART})
    story(js_repo, {"src/tax.ts": ANY * 20, "src/vat.ts": ANY * 3})

    result = only(run_cli, js_repo, "types")
    shown = check_lines(result)

    assert shown[0] == (
        "FAIL types: 24 errors, 23 new: src/tax.ts: 20 of TS7006, 0 on the base commit; "
        "src/vat.ts: 3 of TS7006, 0 on the base commit"
    )
    assert shown[1:21] == [
        f"src/tax.ts:{line}: TS7006: Parameter 'rate' is any." for line in range(1, 21)
    ]
    assert shown[21:] == ["and 3 more"]


def test_exactly_20_new_errors_are_listed_without_a_rest(js_repo: Repo, run_cli: RunCli) -> None:
    publish(js_repo, TYPES)
    story(js_repo, {"src/tax.ts": ANY * 20})

    shown = types(run_cli, js_repo)

    assert len(shown) == 21
    assert shown[-1] == "src/tax.ts:20: TS7006: Parameter 'rate' is any."


def test_mypy_errors_are_compared_the_same_way(python_repo: Repo, run_cli: RunCli) -> None:
    wrong = "    return str(prices)  # TYPE-ERROR return-value Incompatible return value type\n"
    cart = f"def total(prices: list[float]) -> float:\n{wrong}"
    publish(python_repo, {**TYPES, "src/shop/cart.py": cart})
    story(python_repo, {"src/shop/tax.py": f"def tax(prices: list[float]) -> float:\n{wrong}"})

    assert types(run_cli, python_repo) == [
        "FAIL types: 2 errors, 1 new: src/shop/tax.py: 1 of return-value, 0 on the base commit",
        "src/shop/tax.py:2: return-value: Incompatible return value type",
    ]


def test_json_holds_the_new_errors_as_output(js_repo: Repo, run_cli: RunCli) -> None:
    publish(js_repo, TYPES)
    story(js_repo, {"src/tax.ts": ANY})

    result = only(run_cli, js_repo, "types", "--json")

    assert result.code == 1
    assert json.loads(result.out)["baseline"]["cached"] is False
    assert checks(result)["types"] == {
        "name": "types",
        "status": "fail",
        "detail": "1 error, 1 new: src/tax.ts: 1 of TS7006, 0 on the base commit",
        "output": "src/tax.ts:1: TS7006: Parameter 'rate' is any.",
    }


def test_without_errors_of_the_base_commit_the_exit_code_decides(
    js_repo: Repo, run_cli: RunCli
) -> None:
    line = f"{TYPE_CHECKER} {{files}}"
    publish(js_repo, {**settings(commands={"types": line}), CART: BROKEN_CART})
    story(js_repo, {"src/tax.ts": "export const tax = 0.2;\n"})
    why = (
        "(judged by its exit code: the type errors of the base commit could not be measured, "
        "commands.types names {files}, the changed files, and a base commit has none)"
    )

    failed = only(run_cli, js_repo, "types")
    js_repo.write(CART, "export const total = 0;\n")
    passed = only(run_cli, js_repo, "types")

    assert failed.code == 1
    assert check_lines(failed) == [
        f"FAIL types: exit code 2: {SHOWN} {{files}} {why}",
        "src/cart.ts(2,1): error TS2322: Type 'string' is not a 'number'.",
    ]
    assert passed.code == 0
    assert check_lines(passed) == [f"PASS types: {SHOWN} {{files}} {why}"]


def test_output_without_a_readable_error_is_judged_by_the_exit_code(
    js_repo: Repo, run_cli: RunCli
) -> None:
    line = "if test -f src/crash.ts; then seq 1 45; echo 'tsc: out of memory'; exit 3; fi"
    publish(js_repo, settings(commands={"types": line}))
    story(js_repo, {"src/crash.ts": "export {};\n"})

    result = only(run_cli, js_repo, "types")

    assert result.code == 1
    assert check_lines(result) == [
        f"FAIL types: exit code 3: {line} (judged by its exit code: its output holds no error "
        "the gate can read)",
        *[str(number) for number in range(7, 46)],
        "tsc: out of memory",
    ]


def test_only_types_loads_the_baseline_just_when_a_type_command_is_configured(
    js_repo: Repo, run_cli: RunCli
) -> None:
    js_repo.story_branch()
    js_repo.write(CART, "export const total = 0;\n")

    assert only(run_cli, js_repo, "types").out == "SKIP types: no command configured\n"
    assert not (js_repo.root / ".gauntlet/cache").exists()


def test_a_type_command_without_a_changed_file_to_name_is_skipped(
    js_repo: Repo, run_cli: RunCli
) -> None:
    publish(js_repo, settings(commands={"types": f"{TYPE_CHECKER} {{files}}"}))
    story(js_repo, {"README.md": "# Shop\n\nReworded.\n"})

    assert types(run_cli, js_repo) == ["SKIP types: no changed source file"]


def test_a_run_that_did_not_load_the_baseline_is_judged_by_the_exit_code(js_repo: Repo) -> None:
    publish(js_repo, {**TYPES, CART: BROKEN_CART})
    story(js_repo, {"src/tax.ts": "export const tax = 0.2;\n"})
    loaded = config.load(js_repo.root)

    with tempfile.TemporaryDirectory() as scratch:
        context = gate_checks.context(js_repo.root, loaded, "origin/main", Path(scratch))
        found = quality.check("types", quality.Session(Scope(context)))
        compared = type_checks.check(context, BaseTypes(("src/cart.ts: TS2322",)))

    assert found.status == "fail"
    assert found.detail == (
        f"exit code 2: {SHOWN} (judged by its exit code: the type errors of the base commit "
        "could not be measured, the baseline was not loaded)"
    )
    assert (compared.status, compared.detail) == ("pass", "1 error, none new")


def test_s13_external_dep_symlink_fingerprint_and_clone_link_paths(
    js_repo: Repo, run_cli: RunCli
) -> None:
    bad = js_repo.root / "node_modules" / "badlib" / "index.d.ts"
    bad.parent.mkdir(parents=True)
    bad.write_text("export type X = Missing;\n", encoding="utf-8")
    error = f"{bad.resolve()}(1,1): error TS2304: Cannot find name 'Missing'."
    publish(js_repo, settings(commands={"types": f'echo "{error}" && exit 1'}))
    linked = js_repo.linked_worktree()
    (linked / "node_modules").symlink_to(js_repo.root / "node_modules")
    (linked / "src/tax.ts").write_text("export const tax = 0.2;\n", encoding="utf-8")
    run_git(linked, "add", "src/tax.ts")
    run_git(linked, "commit", "--message", "Add the tax")

    result = run_cli("gate", "--only", "types", cwd=linked)

    assert check_lines(result) == ["PASS types: 1 error, none new"]
    found = type_reports.diagnostics(error, linked, dep_dirs=("node_modules",))
    assert type_reports.fingerprint(found) == ["node_modules/badlib/index.d.ts: TS2304"]
