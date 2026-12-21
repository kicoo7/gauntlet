from collections.abc import Mapping
from pathlib import Path

import pytest

from gauntlet.gate import related
from gauntlet.gate.gate_checks import matches_any

IS_TEST = matches_any(("**/*.spec.*", "**/*.test.*", "**/test_*.py", "**/*_test.py"))


def checkout(folder: Path, files: Mapping[str, str]) -> Path:
    for name, text in files.items():
        path = folder / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    return folder


def about(root: Path, source: str, files: Mapping[str, str], graph: bool = True) -> list[str]:
    """The test files among `files` that are about `source`, with or without the import
    graph."""
    checkout(root, files)
    names = sorted(files)
    found: related.Graph = related.importers(root, names) if graph else {}
    return related.related_specs(root, source, names, IS_TEST, found)


def test_a_test_that_imports_the_file_is_about_it(tmp_path: Path) -> None:
    files = {
        "src/cart.ts": "export const total = 1;\n",
        "src/checks/totals.spec.ts": 'import { total } from "../cart";\n',
        "src/checks/other.spec.ts": 'import { x } from "./helper";\n',
        "src/checks/helper.ts": "export const x = 1;\n",
    }

    assert about(tmp_path, "src/cart.ts", files) == ["src/checks/totals.spec.ts"]


def test_a_test_that_imports_a_file_that_imports_it_is_about_it(tmp_path: Path) -> None:
    files = {
        "src/cart.ts": "export const total = 1;\n",
        "src/price.ts": 'import { total } from "./cart";\nexport const price = total;\n',
        "src/flows/pay.spec.ts": 'import { price } from "../price";\n',
        "src/flows/checkout.ts": 'import { price } from "../price";\nexport const pay = price;\n',
        "src/flows/far.spec.ts": 'import { pay } from "./checkout";\n',
    }

    assert about(tmp_path, "src/cart.ts", files) == ["src/flows/pay.spec.ts"]


def test_two_test_files_in_a_row_do_not_make_a_middle(tmp_path: Path) -> None:
    graph = {"src/cart.ts": frozenset({"src/a.spec.ts"}), "src/a.spec.ts": frozenset({"x.spec.ts"})}

    files = [*graph, "x.spec.ts"]

    found = related.related_specs(tmp_path, "src/cart.ts", files, IS_TEST, graph)

    assert found == ["src/a.spec.ts"]


def test_the_import_graph_finds_a_test_that_names_the_file_by_an_alias(tmp_path: Path) -> None:
    files = {
        "tsconfig.json": '{"compilerOptions": {"paths": {"#money": ["src/cart.ts"]}}}',
        "src/cart.ts": "export const total = 1;\n",
        "src/flows/money.spec.ts": 'import { total } from "#money";\n',
    }

    assert about(tmp_path, "src/cart.ts", files) == ["src/flows/money.spec.ts"]
    assert about(tmp_path, "src/cart.ts", files, graph=False) == []


def test_the_import_graph_finds_python_tests_of_a_src_layout(tmp_path: Path) -> None:
    files = {
        "src/shop/__init__.py": "",
        "src/shop/cart.py": "def total() -> int:\n    return 1\n",
        "tests/test_checkout.py": "from shop.cart import total\n",
        "tests/test_other.py": "import os\n",
    }

    assert about(tmp_path, "src/shop/cart.py", files) == ["tests/test_checkout.py"]


@pytest.mark.parametrize(
    ("source", "test", "about_it"),
    [
        ("src/cart.ts", "src/cart.spec.ts", True),
        ("src/cart.ts", "src/cart.test.tsx", True),
        ("src/cart.ts", "src/__tests__/cart.test.ts", True),
        ("src/cart.ts", "lib/cart.spec.ts", False),
        ("src/cart.ts", "src/inner/cart.spec.ts", False),
        ("src/cart.ts", "src/__tests__/inner/cart.test.ts", False),
        ("src/cart.ts", "src/other/__tests__/cart.test.ts", False),
        ("src/cart.ts", "__tests__/cart.test.ts", False),
        ("cart.ts", "__tests__/cart.test.ts", True),
        ("src/cart.ts", "test/cart.spec.ts", True),
        ("src/cart.ts", "src/carts.spec.ts", False),
        ("src/cart/index.ts", "src/cart/cart.spec.ts", True),
        ("src/cart/index.ts", "src/index.spec.ts", False),
        ("src/shop/cart.py", "src/shop/test_cart.py", True),
        ("src/shop/cart.py", "src/shop/cart_test.py", True),
        ("src/shop/cart.py", "tests/test_cart.py", True),
        ("src/shop/cart.py", "tests/unit/test_cart.py", True),
        ("src/shop/__init__.py", "tests/test_shop.py", True),
        ("src/shop/main.py", "tests/test_shop.py", True),
        ("src/shop/mod.py", "tests/test_shop.py", True),
        ("src/shop/cart.py", "tests/test_basket.py", False),
        ("src/cart.ts", "src/cart_spec.spec.ts", True),
        ("src/cart.helpers.ts", "src/cart.spec.ts", True),
    ],
)
def test_a_test_named_after_the_file_and_beside_it_is_about_it(
    tmp_path: Path, source: str, test: str, about_it: bool
) -> None:
    files = {source: "", test: ""}

    assert about(tmp_path, source, files, graph=False) == ([test] if about_it else [])


@pytest.mark.parametrize(
    "text",
    [
        'import { total } from "./cart";\n',
        "import { total } from '../src/cart';\n",
        'import total from "./cart.js";\n',
        'import "./cart";\n',
        'export { total } from "./cart/index";\n',
        'export { total } from "./cart/index.ts";\n',
        'const { total } = require("./cart");\n',
        "const cart = await import( './cart' );\n",
    ],
)
def test_import_lines_that_name_the_file_make_a_test_about_it(tmp_path: Path, text: str) -> None:
    files = {"src/cart.ts": "", "src/flows/pay.spec.ts": text}

    assert about(tmp_path, "src/cart.ts", files, graph=False) == ["src/flows/pay.spec.ts"]


@pytest.mark.parametrize(
    "text",
    [
        'import { cartoon } from "./cartoon";\n',
        'import { total } from "./my-cart-x";\n',
        "// the cart is tested elsewhere\n",
        'const name = "./cart";\n',
        'import { total } from "cart";\n',
    ],
)
def test_lines_that_do_not_import_the_file_make_no_test_about_it(tmp_path: Path, text: str) -> None:
    files = {"src/cart.ts": "", "src/flows/pay.spec.ts": text}

    assert about(tmp_path, "src/cart.ts", files, graph=False) == []


@pytest.mark.parametrize(
    ("text", "about_it"),
    [
        ("from shop.cart import total\n", True),
        ("from shop.cart.inner import total\n", True),
        ("import shop.cart\n", True),
        ("    import shop.cart as c\n", True),
        ("from shop import cart\n", True),
        ("from shop import basket, cart\n", True),
        ("from shop.cartoon import total\n", False),
        ("import shop.basket\n", False),
        ("x = 'from shop.cart import total'\n", False),
    ],
)
def test_python_import_lines_that_name_the_file(tmp_path: Path, text: str, about_it: bool) -> None:
    files = {"src/shop/cart.py": "", "checks/test_pay.py": text}

    expected = ["checks/test_pay.py"] if about_it else []
    assert about(tmp_path, "src/shop/cart.py", files, graph=False) == expected


def test_a_test_that_imports_a_file_whose_import_lines_name_it_is_about_it(
    tmp_path: Path,
) -> None:
    files = {
        "src/cart.ts": "",
        "src/price.ts": 'import { total } from "./cart";\n',
        "src/flows/pay.spec.ts": 'import { price } from "../price";\n',
        "src/flows/far.spec.ts": 'import { pay } from "./checkout";\n',
    }

    assert about(tmp_path, "src/cart.ts", files, graph=False) == ["src/flows/pay.spec.ts"]


def test_a_file_with_the_same_name_is_no_middle(tmp_path: Path) -> None:
    files = {
        "src/cart.ts": "",
        "lib/cart.ts": 'import { other } from "./other";\n',
        "src/flows/pay.spec.ts": 'import { other } from "../../lib/other";\n',
    }

    assert about(tmp_path, "src/cart.ts", files, graph=False) == []


def test_the_answer_is_sorted_and_holds_test_files_only(tmp_path: Path) -> None:
    files = {
        "src/cart.ts": "",
        "src/z.spec.ts": 'import "./cart";\n',
        "src/a.spec.ts": 'import "./cart";\n',
        "src/price.ts": 'import "./cart";\n',
    }

    assert about(tmp_path, "src/cart.ts", files) == ["src/a.spec.ts", "src/z.spec.ts"]


def test_importers_leave_out_type_imports_self_imports_and_files_that_do_not_parse(
    tmp_path: Path,
) -> None:
    files = {
        "src/cart.ts": 'import "./cart";\nexport const total = 1;\n',
        "src/types.spec.ts": 'import type { Cart } from "./cart";\n',
        "src/real.spec.ts": 'import { total } from "./cart";\n',
        "src/broken.spec.ts": 'import { total } from "./cart"\nconst = ;\n',
        "src/missing.ts": 'import { x } from "./nowhere";\n',
    }
    checkout(tmp_path, files)

    assert related.importers(tmp_path, sorted(files)) == {"src/cart.ts": {"src/real.spec.ts"}}


def test_a_file_that_cannot_be_read_imports_nothing(tmp_path: Path) -> None:
    files = {"src/cart.ts": "", "src/a.spec.ts": 'import "./cart";\n'}
    checkout(tmp_path, files)

    found = related.related_specs(
        tmp_path, "src/cart.ts", [*files, "src/gone.spec.ts"], IS_TEST, {}
    )

    assert found == ["src/a.spec.ts"]


@pytest.mark.parametrize(
    ("path", "expected"),
    [
        ("tests/integration/test_flow.py", True),
        ("tests/Integration/test_flow.py", True),
        ("packages/web/e2e/checkout.spec.ts", True),
        ("e2e/login.spec.ts", True),
        ("tests/unit/test_integration.py", False),
        ("src/e2e.spec.ts", False),
    ],
)
def test_is_integration_matches_integration_and_e2e_parent_dirs(path: str, expected: bool) -> None:
    assert related.is_integration(path) is expected


def test_prefer_unit_drops_integration_when_unit_exists_and_falls_back_otherwise() -> None:
    assert related.prefer_unit(
        ["tests/integration/a.spec.ts", "tests/unit/b.spec.ts", "e2e/c.spec.ts"]
    ) == ["tests/unit/b.spec.ts"]
    assert related.prefer_unit(["tests/integration/a.spec.ts", "e2e/c.spec.ts"]) == [
        "tests/integration/a.spec.ts",
        "e2e/c.spec.ts",
    ]


def test_prioritized_specs_orders_direct_first_and_keeps_direct_integration_when_needed(
    tmp_path: Path,
) -> None:
    files = {
        "src/tax.ts": "export const tax = 1;\n",
        "src/checkout.ts": 'import { tax } from "./tax";\nexport const ok = tax;\n',
        "tests/unit/aaa_indirect.spec.ts": 'import { ok } from "../../src/checkout";\n',
        "tests/unit/tax.spec.ts": 'import { tax } from "../../src/tax";\n',
        "tests/integration/tax_flow.spec.ts": 'import { tax } from "../../src/tax";\n',
        "src/sab.ts": "export const sab = 1;\n",
        "src/gate.ts": 'import { sab } from "./sab";\nexport const g = sab;\n',
        "tests/unit/gate.spec.ts": 'import { g } from "../../src/gate";\n',
        "tests/integration/sab_flow.spec.ts": 'import { sab } from "../../src/sab";\n',
        "src/indirect_only.ts": "export const v = 1;\n",
        "src/mid.ts": 'import { v } from "./indirect_only";\nexport const m = v;\n',
        "tests/integration/mid_flow.spec.ts": 'import { m } from "../../src/mid";\n',
        "src/unused.ts": "export const u = 1;\n",
    }
    checkout(tmp_path, files)
    names = sorted(files)
    graph = related.importers(tmp_path, names)

    assert related.prioritized_specs(tmp_path, "src/tax.ts", names, IS_TEST, graph) == [
        "tests/unit/tax.spec.ts",
        "tests/unit/aaa_indirect.spec.ts",
    ]
    assert related.prioritized_specs(tmp_path, "src/sab.ts", names, IS_TEST, graph) == [
        "tests/integration/sab_flow.spec.ts",
        "tests/unit/gate.spec.ts",
    ]
    assert related.prioritized_specs(tmp_path, "src/indirect_only.ts", names, IS_TEST, graph) == [
        "tests/integration/mid_flow.spec.ts"
    ]
    assert related.prioritized_specs(tmp_path, "src/unused.ts", names, IS_TEST, graph) == []
    # Same-stem without graph and direct import-line without graph or matching stem.
    no_graph = {
        "src/named.ts": "",
        "src/wrap.ts": 'import { x } from "./named";\n',
        "tests/unit/aaa_wrap.spec.ts": 'import { y } from "../../src/wrap";\n',
        "tests/unit/named.spec.ts": "",
        "tests/unit/other.spec.ts": 'import { x } from "../../src/named";\n',
    }
    sub = tmp_path / "no_graph"
    checkout(sub, no_graph)
    assert related.prioritized_specs(sub, "src/named.ts", sorted(no_graph), IS_TEST, {}) == [
        "tests/unit/named.spec.ts",
        "tests/unit/other.spec.ts",
        "tests/unit/aaa_wrap.spec.ts",
    ]


def test_a_test_glob_file_product_code_imports_is_product_code_not_a_spec(tmp_path: Path) -> None:
    files = {
        "src/pkg/core.py": "def f() -> int:\n    return 1\n",
        "src/pkg/test_reports.py": "from pkg.core import f\n",
        "src/pkg/runner.py": "from pkg.test_reports import f\n",
        "tests/conftest.py": "from tests.test_kept import f\n",
        "tests/test_kept.py": "from pkg.core import f\n",
        "tests/test_core.py": "from pkg.core import f\n",
    }
    checkout(tmp_path, files)
    names = sorted(files)
    graph: related.Graph = {
        "src/pkg/core.py": frozenset(
            {"src/pkg/test_reports.py", "tests/test_kept.py", "tests/test_core.py"}
        ),
        "src/pkg/test_reports.py": frozenset({"src/pkg/runner.py"}),
        "tests/test_kept.py": frozenset({"tests/conftest.py"}),
    }
    every = ["src/pkg/test_reports.py", "tests/test_core.py", "tests/test_kept.py"]

    # Without the promoted files no file is left out, as before.
    assert related.related_specs(tmp_path, "src/pkg/core.py", names, IS_TEST, graph) == every
    # Imported by product code: left out. Imported only by conftest.py: kept.
    assert related.related_specs(
        tmp_path, "src/pkg/core.py", names, IS_TEST, graph, frozenset()
    ) == ["tests/test_core.py", "tests/test_kept.py"]
    # A conftest.py product code imports is product code too.
    assert related.prioritized_specs(
        tmp_path, "src/pkg/core.py", names, IS_TEST, graph, frozenset({"tests/conftest.py"})
    ) == ["tests/test_core.py"]


def test_staged_specs_split_named_direct_and_indirect_with_unit_preference(
    tmp_path: Path,
) -> None:
    files = {
        "src/tax.ts": "export const tax = 1;\n",
        "src/checkout.ts": 'import { tax } from "./tax";\nexport const ok = tax;\n',
        "tests/unit/tax.spec.ts": 'import { tax } from "../../src/tax";\n',
        "tests/unit/rates.spec.ts": 'import { tax } from "../../src/tax";\n',
        "tests/unit/aaa_flow.spec.ts": 'import { ok } from "../../src/checkout";\n',
        "tests/integration/tax_flow.spec.ts": 'import { tax } from "../../src/tax";\n',
        "src/only_int.ts": "export const flag = 1;\n",
        "tests/integration/only_int.spec.ts": 'import { flag } from "../../src/only_int";\n',
        "src/plain.ts": "export const plain = 1;\n",
        "tests/unit/uses_plain.spec.ts": 'import { plain } from "../../src/plain";\n',
    }
    checkout(tmp_path, files)
    names = sorted(files)
    graph = related.importers(tmp_path, names)

    tax = related.staged_specs(tmp_path, "src/tax.ts", names, IS_TEST, graph)
    assert tax == (
        ("tests/unit/tax.spec.ts",),
        ("tests/unit/rates.spec.ts",),
        ("tests/unit/aaa_flow.spec.ts",),
    )
    flat = [spec for stage in tax for spec in stage]
    assert sorted(flat) == sorted(
        related.prioritized_specs(tmp_path, "src/tax.ts", names, IS_TEST, graph)
    )
    # A module whose only direct test is an integration test keeps it, named after it.
    assert related.staged_specs(tmp_path, "src/only_int.ts", names, IS_TEST, graph) == (
        ("tests/integration/only_int.spec.ts",),
    )
    # No test named after the module: its direct tests are the first stage.
    assert related.staged_specs(tmp_path, "src/plain.ts", names, IS_TEST, graph) == (
        ("tests/unit/uses_plain.spec.ts",),
    )
    assert related.staged_specs(tmp_path, "src/unused.ts", names, IS_TEST, graph) == ()
