from textwrap import dedent

import pytest

from gauntlet.gate import ast_engine


def found(path: str, source: str) -> list[tuple[str, int]]:
    return [(entry.specifier, entry.line) for entry in ast_engine.imports(path, dedent(source))]


def test_every_static_import_and_re_export_is_found() -> None:
    source = """\
        import cart from "./cart";
        import * as prices from './lib/prices';
        import { total as sum } from "../total";
        import "./side-effect.css";
        import data from "./data.json" with { type: "json" };
        export { discount } from "@/lib/discount";
        export * from "./all";
        export * as everything from "pkg/sub";
        export const local = 1;
        export { local as other };
        export default cart;
        """

    for path in ("a.js", "a.mjs", "a.ts", "a.tsx", "a.jsx"):
        assert found(path, source) == [
            ("./cart", 1),
            ("./lib/prices", 2),
            ("../total", 3),
            ("./side-effect.css", 4),
            ("./data.json", 5),
            ("@/lib/discount", 6),
            ("./all", 7),
            ("pkg/sub", 8),
        ]


def test_typescript_only_imports_are_found() -> None:
    source = """\
        import type { Cart } from "./cart";
        import { type Line, price } from "./line";
        import legacy = require("legacy");
        export type { Total } from "./total";
        type Loaded = import("./loaded").Loaded;
        """

    assert found("a.ts", source) == [
        ("./cart", 1),
        ("./line", 2),
        ("legacy", 3),
        ("./total", 4),
        ("./loaded", 5),
    ]


def test_require_and_dynamic_import_with_a_literal_are_found() -> None:
    source = """\
        const fs = require("fs");
        const single = require('./single');
        const plain = require(`./plain`);

        async function load() {
          const lazy = await import("./lazy");
          return import(`./page`).then((page) => page.default);
        }
        """

    assert found("a.js", source) == [
        ("fs", 1),
        ("./single", 2),
        ("./plain", 3),
        ("./lazy", 6),
        ("./page", 7),
    ]


def test_a_specifier_that_is_not_written_out_is_left_out() -> None:
    source = """\
        const a = require(name);
        const b = require("./dir/" + name);
        const c = import(`./pages/${name}`);
        const d = require();
        const e = require.resolve("./resolved");
        const f = loader.require("./method");
        const g = importScripts("./worker");
        const text = 'import x from "./in-a-string"';
        // import y from "./in-a-comment";
        """

    assert found("a.js", source) == []


def test_python_imports_keep_their_dots_and_names() -> None:
    source = dedent("""\
        from __future__ import annotations

        import os
        import shop.cart
        import shop.prices as prices, json
        from . import sibling
        from .. import parent as up, other
        from .local import first, second as two
        from ...far.away import *
        from shop.lib import (
            price,
            total,
        )


        def lazy():
            import late
            from .inner import thing
        """)

    assert ast_engine.imports("a.py", source) == [
        ast_engine.Import("__future__", 1, ("annotations",)),
        ast_engine.Import("os", 3),
        ast_engine.Import("shop.cart", 4),
        ast_engine.Import("shop.prices", 5),
        ast_engine.Import("json", 5),
        ast_engine.Import(".", 6, ("sibling",)),
        ast_engine.Import("..", 7, ("parent", "other")),
        ast_engine.Import(".local", 8, ("first", "second")),
        ast_engine.Import("...far.away", 9, ("*",)),
        ast_engine.Import("shop.lib", 10, ("price", "total")),
        ast_engine.Import("late", 17),
        ast_engine.Import(".inner", 18, ("thing",)),
    ]


def test_spaces_inside_a_relative_python_module_are_dropped() -> None:
    source = "from . local import first\nfrom . . deep . leaf import second\n"

    assert ast_engine.imports("a.py", source) == [
        ast_engine.Import(".local", 1, ("first",)),
        ast_engine.Import("..deep.leaf", 2, ("second",)),
    ]


def test_python_text_that_looks_like_an_import_is_not_one() -> None:
    source = '"""\nimport docstring\n"""\n# import comment\ntext = "from a import b"\n'

    assert ast_engine.imports("a.py", source) == []


def test_javascript_imports_carry_no_names() -> None:
    (entry,) = ast_engine.imports("a.ts", 'import { a, b } from "./ab";\n')

    assert entry == ast_engine.Import("./ab", 1, ())


def test_comments_before_dynamic_import_and_require_arguments_are_ignored() -> None:
    source = (
        'const View = () => import(/* webpackChunkName: "view" */ "./view");\n'
        'const legacy = require(/* legacy */ "./legacy");\n'
    )

    assert ast_engine.imports("a.ts", source) == [
        ast_engine.Import("./view", 1),
        ast_engine.Import("./legacy", 2),
    ]


@pytest.mark.parametrize("path", ["a.py", "a.ts"])
def test_a_file_without_imports_has_none(path: str) -> None:
    assert ast_engine.imports(path, "") == []
    assert ast_engine.imports(path, "x = 1\n") == []
