from textwrap import dedent

import pytest

from gauntlet.gate import ast_engine
from gauntlet.gate.ast_engine import syntax

DISCOUNT = """\
type Tier = "gold" | "none";

export function discount(
  total: number,
  vip: boolean = false,
): number {
  // if (total >= 100) return true;
  if (total >= 100) {
    return total * 0.9;
  }
  return total;
}
"""


def changes(path: str, source: str, *lines: int) -> list[tuple[str, str]]:
    """The (original, replacement) pairs of the mutants on the given lines, or on every line
    of the source when none is given."""
    wanted = lines or range(1, source.count("\n") + 2)
    return [
        (mutant.original, mutant.replacement) for mutant in ast_engine.mutants(path, source, wanted)
    ]


def assert_all_parse(path: str, source: str) -> None:
    found = ast_engine.mutants(path, source, range(1, source.count("\n") + 2))
    assert found
    for mutant in found:
        assert mutant.apply() != source
        ast_engine.functions(path, mutant.apply())


def test_only_the_executable_code_of_the_changed_lines_is_mutated() -> None:
    found = ast_engine.mutants("src/discount.ts", DISCOUNT, [1, 4, 6, 7, 8])

    assert [
        (mutant.line, mutant.kind, mutant.original, mutant.replacement) for mutant in found
    ] == [(8, "comparison", ">=", ">")]
    assert found[0].apply() == DISCOUNT.replace("if (total >= 100) {", "if (total > 100) {")
    assert ast_engine.mutants("src/discount.ts", DISCOUNT, [1, 4, 6, 7]) == []
    ast_engine.functions("src/discount.ts", found[0].apply())


def test_the_other_changed_lines_get_their_own_mutants() -> None:
    assert changes("src/discount.ts", DISCOUNT, 5) == [("false", "true")]
    assert changes("src/discount.ts", DISCOUNT, 9) == [("total * 0.9", "null"), ("*", "/")]
    assert changes("src/discount.ts", DISCOUNT, 11) == [("total", "null")]
    assert changes("src/discount.ts", DISCOUNT, 2, 3, 10, 12, 13, 99) == []
    assert_all_parse("src/discount.ts", DISCOUNT)


@pytest.mark.parametrize(
    ("operator", "replacement"),
    [
        (">=", ">"),
        (">", ">="),
        ("<=", "<"),
        ("<", "<="),
        ("==", "!="),
        ("!=", "=="),
        ("===", "!=="),
        ("!==", "==="),
    ],
)
def test_comparison_operators_are_swapped_in_javascript(operator: str, replacement: str) -> None:
    source = f"const result = left {operator} right;\n"

    for path in ("a.js", "a.ts", "a.tsx"):
        (mutant,) = ast_engine.mutants(path, source, [1])
        assert (mutant.kind, mutant.original, mutant.replacement) == (
            "comparison",
            operator,
            replacement,
        )
        assert mutant.apply() == f"const result = left {replacement} right;\n"


@pytest.mark.parametrize(
    ("operator", "replacement"),
    [(">=", ">"), (">", ">="), ("<=", "<"), ("<", "<="), ("==", "!="), ("!=", "==")],
)
def test_comparison_operators_are_swapped_in_python(operator: str, replacement: str) -> None:
    source = f"result = left {operator} right\n"

    (mutant,) = ast_engine.mutants("a.py", source, [1])

    assert (mutant.kind, mutant.original, mutant.replacement) == (
        "comparison",
        operator,
        replacement,
    )
    assert mutant.apply() == f"result = left {replacement} right\n"


def test_each_operator_of_a_chained_python_comparison_is_its_own_mutant() -> None:
    source = "ok = low <= value < high != other\n"

    found = ast_engine.mutants("a.py", source, [1])

    assert [mutant.apply() for mutant in found] == [
        "ok = low < value < high != other\n",
        "ok = low <= value <= high != other\n",
        "ok = low <= value < high == other\n",
    ]


@pytest.mark.parametrize(
    ("path", "source"),
    [
        ("a.py", "ok = a is b\nok = a is not b\nok = a in b\nok = a not in b\n"),
        ("a.js", "const ok = a in b;\nconst is = a instanceof B;\n"),
        (
            "a.js",
            "const n = a % b;\nconst p = a ** b;\nconst s = a << b;\nconst o = a | b & c ^ d;\n",
        ),
        ("a.py", "n = a % b\np = a ** b\nf = a // b\nm = a @ b\no = a | b & c ^ d\n"),
        ("a.js", "let i = 0;\ni += 1;\ni -= 1;\ni *= 2;\ni /= 2;\ni++;\n--i;\n"),
        ("a.py", "i = 0\ni += 1\ni -= 1\ni *= 2\ni /= 2\n"),
        ("a.js", "const n = -a;\nconst p = +a;\nconst t = typeof a;\nconst b = ~a;\n"),
        ("a.py", "n = -a\np = +a\nb = ~a\n"),
        ("a.js", "const c = a ?? b;\na ||= b;\na &&= b;\na ??= b;\nconst d = a?.b;\n"),
        (
            "a.js",
            "const s = [...a];\nconst f = (...rest) => rest;\n"
            "const g = function* () { yield* a; };\n",
        ),
        (
            "a.py",
            "def f(*args, **options):\n    pass\n\n\nfirst, *rest = items\ncall(*items, **named)\n",
        ),
        ("a.js", "const n = null;\nconst u = undefined;\nconst z = 0;\n"),
        ("a.py", "n = None\nz = 0\n"),
    ],
)
def test_operators_outside_the_list_are_left_alone(path: str, source: str) -> None:
    assert changes(path, source) == []


@pytest.mark.parametrize(
    ("path", "source", "mutated"),
    [
        ("a.js", "const ok = a && b;\n", "const ok = a || b;\n"),
        ("a.js", "const ok = a || b;\n", "const ok = a && b;\n"),
        ("a.py", "ok = a and b\n", "ok = a or b\n"),
        ("a.py", "ok = a or b\n", "ok = a and b\n"),
    ],
)
def test_boolean_operators_are_swapped(path: str, source: str, mutated: str) -> None:
    (mutant,) = ast_engine.mutants(path, source, [1])

    assert mutant.kind == "boolean"
    assert mutant.apply() == mutated


@pytest.mark.parametrize(
    ("operator", "replacement"), [("+", "-"), ("-", "+"), ("*", "/"), ("/", "*")]
)
def test_arithmetic_operators_are_swapped(operator: str, replacement: str) -> None:
    script = f"const result = left {operator} right;\n"
    python = f"result = left {operator} right\n"

    (in_script,) = ast_engine.mutants("a.ts", script, [1])
    (in_python,) = ast_engine.mutants("a.py", python, [1])

    assert (in_script.kind, in_python.kind) == ("arithmetic", "arithmetic")
    assert in_script.apply() == f"const result = left {replacement} right;\n"
    assert in_python.apply() == f"result = left {replacement} right\n"


@pytest.mark.parametrize(
    ("path", "source"),
    [
        ("a.js", 'const text = "total: " + total;\n'),
        ("a.js", "const text = total + ' items';\n"),
        ("a.js", "const text = `total: ` + total;\n"),
        ("a.js", 'const text = "a" + "b";\n'),
        ("a.js", 'const text = first + " " + last;\n'),
        ("a.js", 'const text = first + (" " + last);\n'),
        ("a.js", 'const text = "(" + first + last + ")";\n'),
        ("a.py", 'text = "total: " + total\n'),
        ("a.py", "text = total + ' items'\n"),
        ("a.py", 'text = f"{total}" + suffix\n'),
        ("a.py", 'text = first + " " + last\n'),
        ("a.py", 'text = first + ("a" "b")\n'),
        ("a.py", 'text = prefix + (first + " ") + last\n'),
    ],
)
def test_a_plus_that_joins_a_string_literal_is_left_alone(path: str, source: str) -> None:
    assert changes(path, source) == []


@pytest.mark.parametrize(
    ("path", "source", "expected"),
    [
        ("a.js", "const sum = first + last;\n", [("+", "-")]),
        ("a.js", 'const text = "n: " + (count + 1);\n', [("+", "-")]),
        ("a.js", 'const text = "n: " + count * 2;\n', [("*", "/")]),
        ("a.js", 'const n = "5" - 2;\n', [("-", "+")]),
        ("a.js", "const text = `n: ${count + 1}`;\n", [("+", "-")]),
        ("a.js", "const text = first + String(last);\n", [("+", "-")]),
        ("a.py", "total = first + last\n", [("+", "-")]),
        ("a.py", 'text = "n: " + str(count + 1)\n', [("+", "-")]),
        ("a.py", 'text = "-" * width\n', [("*", "/")]),
        ("a.py", 'text = f"n: {count + 1}"\n', [("+", "-")]),
    ],
)
def test_arithmetic_beside_text_is_still_mutated(
    path: str, source: str, expected: list[tuple[str, str]]
) -> None:
    assert changes(path, source) == expected


@pytest.mark.parametrize(
    ("path", "source", "mutated"),
    [
        ("a.js", "const on = true;\n", "const on = false;\n"),
        ("a.js", "const on = false;\n", "const on = true;\n"),
        ("a.ts", "const on: boolean = true;\n", "const on: boolean = false;\n"),
        ("a.py", "on = True\n", "on = False\n"),
        ("a.py", "on = False\n", "on = True\n"),
        ("a.py", "call(flag=True)\n", "call(flag=False)\n"),
        ("a.js", "call({ on: false });\n", "call({ on: true });\n"),
    ],
)
def test_boolean_literals_are_flipped(path: str, source: str, mutated: str) -> None:
    (mutant,) = ast_engine.mutants(path, source, [1])

    assert mutant.kind == "literal"
    assert mutant.apply() == mutated


@pytest.mark.parametrize(
    ("path", "source", "mutated"),
    [
        ("a.js", "const off = !on;\n", "const off = on;\n"),
        ("a.js", "if (!isReady(a)) run();\n", "if (isReady(a)) run();\n"),
        ("a.js", "const off = !(a.b);\n", "const off = (a.b);\n"),
        ("a.js", "const on = !!value;\n", "const on = !value;\n"),
        ("a.js", "const f = () => {\n  return!on;\n};\n", "const f = () => {\n  return on;\n};\n"),
        ("a.js", "const t = typeof!on;\n", "const t = typeof on;\n"),
        ("a.py", "off = not on\n", "off = on\n"),
        ("a.py", "if not is_ready(a):\n    run()\n", "if is_ready(a):\n    run()\n"),
        ("a.py", "off = not(a.b)\n", "off = (a.b)\n"),
        ("a.py", "on = not not value\n", "on = not value\n"),
    ],
)
def test_a_negation_is_removed(path: str, source: str, mutated: str) -> None:
    found = [
        mutant for mutant in ast_engine.mutants(path, source, [1, 2]) if mutant.kind == "negation"
    ]

    assert [mutant.apply() for mutant in found] == [mutated]
    ast_engine.functions(path, mutated)


def test_a_negation_names_the_whole_negated_expression() -> None:
    (script,) = ast_engine.mutants("a.js", "const off = !cart.isEmpty();\n", [1])
    (python,) = ast_engine.mutants("a.py", "off = not cart.is_empty()\n", [1])

    assert (script.original, script.replacement) == ("!cart.isEmpty()", "cart.isEmpty()")
    assert (python.original, python.replacement) == ("not cart.is_empty()", "cart.is_empty()")


@pytest.mark.parametrize(
    ("path", "source", "mutated"),
    [
        ("a.js", "function f() {\n  return total;\n}\n", "function f() {\n  return null;\n}\n"),
        ("a.js", "function f() {\n  return undefined;\n}\n", "function f() {\n  return null;\n}\n"),
        (
            "a.js",
            "function f() {\n  return (\n    a\n  );\n}\n",
            "function f() {\n  return null;\n}\n",
        ),
        ("a.js", "function f() {\n  return a, b;\n}\n", "function f() {\n  return null;\n}\n"),
        ("a.tsx", "function f() {\n  return <b>x</b>;\n}\n", "function f() {\n  return null;\n}\n"),
        ("a.py", "def f():\n    return total\n", "def f():\n    return None\n"),
        ("a.py", "def f():\n    return a, b\n", "def f():\n    return None\n"),
        ("a.py", "def f():\n    return [\n        a,\n    ]\n", "def f():\n    return None\n"),
        ("a.py", "def f():\n    return null\n", "def f():\n    return None\n"),
    ],
)
def test_a_returned_value_becomes_nothing(path: str, source: str, mutated: str) -> None:
    (mutant,) = ast_engine.mutants(path, source, [2])

    assert (mutant.kind, mutant.line) == ("return", 2)
    assert mutant.apply() == mutated


@pytest.mark.parametrize(
    ("path", "source"),
    [
        ("a.js", "function f() {\n  return null;\n}\n"),
        ("a.js", "function f() {\n  return;\n}\n"),
        ("a.js", "function f() {\n  return /* nothing */;\n}\n"),
        ("a.js", "const f = () => total;\n"),
        ("a.py", "def f():\n    return None\n"),
        ("a.py", "def f():\n    return\n"),
        ("a.py", "def f():\n    return  # nothing\n"),
        ("a.py", "f = lambda: total\n"),
        ("a.py", "def f():\n    yield total\n"),
    ],
)
def test_a_return_without_a_value_or_with_nothing_already_is_left_alone(
    path: str, source: str
) -> None:
    assert changes(path, source) == []


def test_a_return_is_mutated_on_the_line_of_its_keyword() -> None:
    source = "function f() {\n  return (\n    a + b\n  );\n}\n"

    assert changes("a.js", source, 2) == [("(\n    a + b\n  )", "null")]
    assert changes("a.js", source, 3) == [("+", "-")]
    assert changes("a.js", source, 4) == []


def test_a_python_return_continued_on_the_next_line_belongs_to_its_keyword() -> None:
    source = "def f():\n    return \\\n        total\n"

    assert changes("a.py", source, 2) == [("total", "None")]
    assert changes("a.py", source, 3) == []


@pytest.mark.parametrize(
    ("source", "expected"),
    [
        ("const n = a+-b;\n", []),
        ("const n = a-+b;\n", []),
        ("const n = a + -b;\n", [("+", "-")]),
        ("!function () {}();\n", []),
        ("!async function () {}();\n", []),
        ("!class {}.name;\n", []),
        ("!{ done: 1 }.done || stop();\n", [("||", "&&")]),
        ("const f = () => !{}.done;\n", []),
        ("const f = () => !({}).done;\n", [("!({}).done", "({}).done")]),
        ("const f = (a = !{}.done) => a;\n", [("!{}.done", "{}.done")]),
        ("const off = !{}.done;\n", [("!{}.done", "{}.done")]),
        ("call(!function () {});\n", [("!function () {}", "function () {}")]),
        ("!done;\n", [("!done", "done")]),
        (
            "!done || !function () {}();\n",
            [("!done", "done"), ("||", "&&"), ("!function () {}()", "function () {}()")],
        ),
    ],
)
def test_a_change_that_would_not_parse_is_left_out(
    source: str, expected: list[tuple[str, str]]
) -> None:
    assert changes("a.js", source) == expected
    for mutant in ast_engine.mutants("a.js", source, [1]):
        ast_engine.functions("a.js", mutant.apply())


def test_the_same_spelling_is_kept_where_it_still_parses() -> None:
    (mutant,) = ast_engine.mutants("a.py", "n = a+-b\n", [1])

    assert mutant.apply() == "n = a--b\n"


def test_checking_the_mutants_does_not_push_the_source_out_of_the_cache() -> None:
    source = "".join(f"const n{index} = a{index} + b{index};\n" for index in range(40))
    before = syntax.parse("many.js", source).tree

    assert len(ast_engine.mutants("many.js", source, range(1, 41))) == 40
    assert syntax.parse("many.js", source).tree is before


def test_mutants_come_in_source_order_one_change_each() -> None:
    source = "const ok = a >= b && !c ? x + y : false;\n"

    found = ast_engine.mutants("a.js", source, [1])

    assert [mutant.apply() for mutant in found] == [
        "const ok = a > b && !c ? x + y : false;\n",
        "const ok = a >= b || !c ? x + y : false;\n",
        "const ok = a >= b && c ? x + y : false;\n",
        "const ok = a >= b && !c ? x - y : false;\n",
        "const ok = a >= b && !c ? x + y : true;\n",
    ]
    assert [mutant.start for mutant in found] == sorted(mutant.start for mutant in found)
    assert [source[mutant.start : mutant.end] for mutant in found] == [
        mutant.original for mutant in found
    ]


def test_only_the_given_lines_are_mutated() -> None:
    source = "a = b + c\nd = e - f\ng = h * i\n"

    assert changes("a.py", source, 2) == [("-", "+")]
    assert changes("a.py", source, 1, 3) == [("+", "-"), ("*", "/")]
    assert changes("a.py", source, 3, 1) == [("+", "-"), ("*", "/")]
    assert changes("a.py", source) == [("+", "-"), ("-", "+"), ("*", "/")]
    assert [mutant.line for mutant in ast_engine.mutants("a.py", source, [1, 2, 3])] == [1, 2, 3]
    assert ast_engine.mutants("a.py", source, []) == []
    assert ast_engine.mutants("a.py", source, [0, 4, 100]) == []
    assert ast_engine.mutants("a.py", source, iter([2]))[0].line == 2


def test_an_operator_counts_for_the_line_it_stands_on() -> None:
    source = "const total = first\n  + second\n  - third;\n"

    assert changes("a.js", source, 1) == []
    assert changes("a.js", source, 2) == [("+", "-")]
    assert changes("a.js", source, 3) == [("-", "+")]


def test_offsets_count_characters_when_the_source_is_not_ascii() -> None:
    source = 'const name = "žaba → frog";\nconst ok = a >= b; // ≥\n'

    (mutant,) = ast_engine.mutants("a.js", source, [2])

    assert source[mutant.start : mutant.end] == ">="
    assert mutant.apply() == source.replace(">=", ">")


def test_a_mutant_shows_its_change_without_the_whole_source() -> None:
    (mutant,) = ast_engine.mutants("a.py", "ok = a >= b\n", [1])

    assert repr(mutant) == (
        "Mutant(line=1, kind='comparison', original='>=', replacement='>', start=7, end=9)"
    )
    assert mutant.source == "ok = a >= b\n"


def test_a_return_without_a_space_before_parentheses_keeps_a_space_before_null_or_none() -> None:
    (js_mutant,) = ast_engine.mutants("a.js", "function f(x) { return(x); }\n", [1])
    (py_mutant,) = ast_engine.mutants("a.py", "def f(x):\n    return(x)\n", [2])

    assert js_mutant.apply() == "function f(x) { return null; }\n"
    assert py_mutant.apply() == "def f(x):\n    return None\n"


@pytest.mark.parametrize(
    ("path", "source"),
    [
        ("a.js", "// return a >= b && !c ? x + y : false;\n"),
        ("a.js", "/* a >= b\n   !c + true */\n"),
        ("a.js", "const el = <b>{/* a >= b */}</b>;\n"),
        ("a.py", "# return a >= b and not c or x + y is False\n"),
        ("a.py", "x = 1  # a >= b and True\n"),
    ],
)
def test_comments_are_never_mutated(path: str, source: str) -> None:
    assert changes(path, source) == []


@pytest.mark.parametrize(
    ("path", "source"),
    [
        ("a.js", 'const text = "a >= b && !c + true";\n'),
        ("a.js", "const text = 'return false;';\n"),
        ("a.js", "const text = `a >= b || true`;\n"),
        ("a.js", "const pattern = /a+b*c/;\n"),
        ("a.tsx", "const el = <p>a + b - true and !c</p>;\n"),
        ("a.tsx", 'const el = <p title="a + b">true</p>;\n'),
        ("a.py", 'text = "a >= b and not c + True"\n'),
        ("a.py", "text = 'return False'\n"),
        ("a.py", 'def f():\n    """Return True when a >= b."""\n'),
        ("a.py", 'text = f"a >= b and {name} is True"\n'),
        ("a.py", 'text = rb"a + b"\n'),
    ],
)
def test_the_text_of_strings_is_never_mutated(path: str, source: str) -> None:
    assert changes(path, source) == []


def test_code_inside_a_template_or_an_f_string_is_mutated() -> None:
    assert changes("a.js", "const text = `left: ${max - used} of ${max}`;\n") == [("-", "+")]
    assert changes("a.py", 'text = f"left: {limit - used} of {limit}"\n') == [("-", "+")]


@pytest.mark.parametrize(
    "source",
    [
        "let on: true;\n",
        "function f(flag: true | false, size: 1 | 2): false {}\n",
        "const x = y as true;\n",
        "const x = y satisfies Record<string, true>;\n",
        "const x = <true>y;\n",
        "const items = new Map<string, false>();\n",
        "const made = make<true>();\n",
        "function f<T extends true = false>(a: T) {}\n",
        "let x: typeof y[true extends T ? 1 : 2];\n",
        "let fn: (a: true) => false;\n",
        "class A {\n  on: true;\n  off?: false;\n  m(a: true): false;\n}\n",
        "function overload(a: true): false;\n",
    ],
)
def test_type_annotations_and_generics_are_never_mutated(source: str) -> None:
    assert changes("a.ts", source) == []


@pytest.mark.parametrize(
    "source",
    [
        "interface Cart {\n  open: true;\n  total(a: true): false;\n}\n",
        "type Open = true;\n",
        "type Pick<T> = T extends true ? 1 : false;\n",
        "export type { Cart } from './cart';\n",
        "declare const on: true;\n",
        "declare const on = true;\n",
        "declare enum Level {\n  Low = 1 + 1,\n}\n",
        "function f(a: unknown): asserts a is true {}\n",
        "declare function f(a?: true): false;\n",
        "declare module 'x' {\n  export const on: true;\n}\n",
        "abstract class A {\n  abstract on(): true;\n}\n",
    ],
)
def test_type_only_declarations_are_never_mutated(source: str) -> None:
    assert changes("a.ts", source) == []


def test_the_value_beside_a_type_is_still_mutated() -> None:
    source = dedent("""\
        const on: boolean = true;
        function f(flag: true | false = true, size = a + b): boolean {
          return (flag as boolean) && size > 1;
        }
        const made = make<true>(false);
        enum Level { Low = 1 + 1 }
        """)

    assert changes("a.ts", source) == [
        ("true", "false"),
        ("true", "false"),
        ("+", "-"),
        ("(flag as boolean) && size > 1", "null"),
        ("&&", "||"),
        (">", ">="),
        ("false", "true"),
        ("+", "-"),
    ]
    assert_all_parse("a.ts", source)


def test_python_annotations_are_never_mutated_but_defaults_are() -> None:
    source = dedent("""\
        from typing import Literal

        limit: Literal[True] = True
        size: "int + 1"


        def f(flag: Literal[True, False] = False, *, size: int = 1 + 2) -> Literal[False]:
            other: Literal[True]
            return flag


        type Flag = Literal[True]
        """)

    assert changes("a.py", source) == [
        ("True", "False"),
        ("False", "True"),
        ("+", "-"),
        ("flag", "None"),
    ]
    assert_all_parse("a.py", source)


@pytest.mark.parametrize(
    ("path", "source"),
    [
        ("a.js", 'import * as all from "./a-b";\n'),
        ("a.js", 'import a, { b as c } from "./a+b";\n'),
        ("a.js", 'export * from "./a/b";\n'),
        ("a.js", 'export * as all from "./a*b";\n'),
        ("a.js", "export { a as b, c };\n"),
        ("a.ts", 'import type { A } from "./a-b";\n'),
        ("a.ts", 'import legacy = require("./a-b");\n'),
        ("a.py", "from a import *\n"),
        ("a.py", "from .a import b as c, d\n"),
        ("a.py", "import a.b as c\n"),
        ("a.py", "from __future__ import annotations\n"),
    ],
)
def test_import_and_export_lists_are_never_mutated(path: str, source: str) -> None:
    assert changes(path, source) == []


def test_an_exported_value_is_still_mutated() -> None:
    assert changes("a.js", "export const on = true;\n") == [("true", "false")]
    assert changes("a.js", "export default a + b;\n") == [("+", "-")]
    assert changes("a.js", "export function f() {\n  return a;\n}\n") == [("a", "null")]


@pytest.mark.parametrize(
    ("path", "source", "expected"),
    [
        (
            "a.ts",
            "@Component({ standalone: true, size: 1 + 2 })\n"
            "class A {\n  @Input(!on) on = true;\n}\n",
            [("true", "false")],
        ),
        (
            "a.py",
            '@pytest.mark.parametrize("on", [True, False])\n@retry(times=1 + 2)\n'
            "def f(on=True):\n    pass\n",
            [("True", "False")],
        ),
        (
            "a.py",
            "class A:\n    @cache(not debug)\n    def f(self):\n        return a - b\n",
            [("a - b", "None"), ("-", "+")],
        ),
    ],
)
def test_decorators_are_never_mutated(
    path: str, source: str, expected: list[tuple[str, str]]
) -> None:
    assert changes(path, source) == expected


@pytest.mark.parametrize(
    "source",
    [
        "expect(a + b).toBe(true);\n",
        "expect(a >= b).not.toBe(!c);\n",
        "await expect(load(a - b)).resolves.toEqual({ ok: true });\n",
        "expect.soft(a * b).toBe(1);\n",
        "expect(() => total(a + b)).toThrow();\n",
        "expect(a)\n  .toBe(b - 1);\n",
        "assert(a >= b && !c);\n",
        "assert.equal(a + b, true);\n",
        "assert.strict.ok(a || b);\n",
    ],
)
def test_javascript_assertions_are_never_mutated(source: str) -> None:
    test = f'it("x", async () => {{\n  {source}}});\n'

    assert changes("a.test.ts", source) == []
    assert changes("a.test.ts", test) == []


@pytest.mark.parametrize(
    "source",
    [
        "assert a + b == c\n",
        "assert not done, a + b\n",
        "assert total >= 1 and ok is True\n",
        "self.assertEqual(a + b, True)\n",
        "self.assertTrue(a >= b or not c)\n",
        "pytest.raises(ValueError, total, a - b)\n",
        "with pytest.raises(ValueError, match=a + b):\n    pass\n",
        "from pytest import raises\nwith raises(ValueError, match=a + b):\n    pass\n",
        "with pytest.warns(UserWarning, match=a + b):\n    pass\n",
    ],
)
def test_python_assertions_are_never_mutated(source: str) -> None:
    assert changes("test_a.py", source) == []


def test_calls_that_only_resemble_assertions_are_still_mutated() -> None:
    script = dedent("""\
        this.expect(a + b);
        checks.assert(a - b);
        (expect)(a * b).toBe(1);
        expectation(a / b).toBe(1);
        """)
    python = dedent("""\
        other.assertEqual(a + b, 1)
        self.check(a - b)
        pytest.approx(a * b)
        raises(ValueError, a / b)
        """)

    assert changes("a.js", script) == [("+", "-"), ("-", "+"), ("*", "/"), ("/", "*")]
    assert changes("a.py", python) == [("+", "-"), ("-", "+"), ("*", "/"), ("/", "*")]


def test_the_code_around_an_assertion_is_still_mutated() -> None:
    script = dedent("""\
        it("adds", () => {
          const sum = a + b;
          expect(sum).toBe(3);
          expected(a - b);
          return sum;
        });
        """)
    python = dedent("""\
        def test_adds(self):
            total = a + b
            assert total == 3
            with pytest.raises(ValueError):
                divide(a - b)
            self.check(a * b)
            return total
        """)

    assert changes("a.test.js", script) == [("+", "-"), ("-", "+"), ("sum", "null")]
    assert changes("test_a.py", python) == [
        ("+", "-"),
        ("-", "+"),
        ("*", "/"),
        ("total", "None"),
    ]


def test_every_mutant_of_a_larger_file_still_parses() -> None:
    script = dedent("""\
        import { rate } from "./rate";

        export class Cart<T extends object = {}> {
          private open: boolean = true;

          total(prices: number[], vip?: boolean): number {
            let sum = 0;
            for (const price of prices) {
              if (price <= 0 || !this.open) {
                continue;
              }
              sum = sum + price * rate;
            }
            return vip && sum >= 100 ? sum - 10 : sum;
          }

          label = (): string => `${this.open ? "open" : "closed"}: ${1 + 1}`;
        }
        """)
    python = dedent("""\
        from .rate import rate


        class Cart:
            open: bool = True

            def total(self, prices: list[float], vip: bool = False) -> float:
                total = 0
                for price in prices:
                    if price <= 0 or not self.open:
                        continue
                    total = total + price * rate
                return total - 10 if vip and total >= 100 else total

            def label(self) -> str:
                return f"{'open' if self.open else 'closed'}: {1 + 1}"
        """)

    assert_all_parse("src/cart.ts", script)
    assert_all_parse("src/cart.py", python)
    assert len(ast_engine.mutants("src/cart.ts", script, range(1, 30))) == 11
    assert len(ast_engine.mutants("src/cart.py", python, range(1, 30))) == 13
