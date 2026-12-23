from textwrap import dedent, indent

import pytest

from gauntlet.gate import ast_engine


def script(body: str) -> str:
    return f"function f(a, b, c) {{\n{indent(dedent(body), '  ')}}}\n"


def python(body: str) -> str:
    return f"def f(a, b, c):\n{indent(dedent(body), '    ')}"


def complexity(path: str, source: str) -> dict[str, int]:
    return {found.name: found.complexity for found in ast_engine.functions(path, source)}


def names(path: str, source: str) -> list[str]:
    return [found.name for found in ast_engine.functions(path, source)]


def spans(path: str, source: str) -> dict[str, tuple[int, int]]:
    return {
        found.name: (found.start_line, found.end_line)
        for found in ast_engine.functions(path, source)
    }


@pytest.mark.parametrize(
    ("body", "expected"),
    [
        ("return a;\n", 1),
        ("if (a) {\n  b();\n}\n", 2),
        ("if (a) {\n  b();\n} else {\n  c();\n}\n", 2),
        ("if (a) {\n  b();\n} else if (c) {\n  b();\n}\n", 3),
        ("if (a) b();\nif (c) b();\n", 3),
        ("return a ? b : c;\n", 2),
        ("return a ? b : c ? 1 : 2;\n", 3),
        ("for (let i = 0; i < a; i++) {\n  b();\n}\n", 2),
        ("for (const item of a) {\n  b(item);\n}\n", 2),
        ("for (const key in a) {\n  b(key);\n}\n", 2),
        ("while (a) {\n  b();\n}\n", 2),
        ("do {\n  b();\n} while (a);\n", 2),
        ("switch (a) {\n  case 1:\n    b();\n    break;\n}\n", 2),
        ("switch (a) {\n  case 1:\n    b();\n    break;\n  default:\n    c();\n}\n", 2),
        ("switch (a) {\n  case 1:\n  case 2:\n    b();\n    break;\n  case 3:\n    c();\n}\n", 3),
        ("switch (a) {\n  default:\n    c();\n}\n", 1),
        ("try {\n  b();\n} catch (error) {\n  c();\n}\n", 2),
        ("try {\n  b();\n} catch {\n  c();\n}\n", 2),
        ("try {\n  b();\n} finally {\n  c();\n}\n", 1),
        ("return a && b;\n", 2),
        ("return a || b;\n", 2),
        ("return a ?? b;\n", 2),
        ("a &&= b;\nreturn a;\n", 2),
        ("a ||= b;\na ??= c;\nreturn a;\n", 3),
        ("a += b;\nreturn a;\n", 1),
        ("return (a && b) || c;\n", 3),
        ("return a?.b?.c;\n", 1),
        ("return a?.(b)?.[c];\n", 1),
        ("return a + b * c - 1 > 2 === !b;\n", 1),
        ("return a | b & c;\n", 1),
        ("return `${a ? b : c}`;\n", 2),
    ],
)
def test_each_branching_construct_of_javascript_adds_one(body: str, expected: int) -> None:
    for path in ("a.js", "a.ts", "a.tsx"):
        assert complexity(path, script(body)) == {"f": expected}


@pytest.mark.parametrize(
    ("body", "expected"),
    [
        ("return a\n", 1),
        ("if a:\n    b()\n", 2),
        ("if a:\n    b()\nelse:\n    c()\n", 2),
        ("if a:\n    b()\nelif c:\n    b()\n", 3),
        ("if a:\n    b()\nelif c:\n    b()\nelif b:\n    c()\nelse:\n    a()\n", 4),
        ("return b if a else c\n", 2),
        ("for item in a:\n    b(item)\n", 2),
        ("for item in a:\n    b(item)\nelse:\n    c()\n", 2),
        ("async for item in a:\n    b(item)\n", 2),
        ("while a:\n    b()\n", 2),
        ("while a:\n    b()\nelse:\n    c()\n", 2),
        ("try:\n    b()\nexcept ValueError:\n    c()\n", 2),
        (
            "try:\n    b()\nexcept ValueError:\n    c()\n"
            "except (KeyError, OSError) as error:\n    a()\n",
            3,
        ),
        ("try:\n    b()\nexcept* ValueError:\n    c()\n", 2),
        ("try:\n    b()\nfinally:\n    c()\n", 1),
        ("try:\n    b()\nexcept ValueError:\n    c()\nelse:\n    a()\n", 2),
        ("return a and b\n", 2),
        ("return a or b\n", 2),
        ("return (a and b) or c\n", 3),
        ("return [item for item in a]\n", 2),
        ("return [item for item in a if item]\n", 3),
        ("return [item for item in a if item if b]\n", 4),
        ("return [item for row in a for item in row]\n", 3),
        ("return {item for item in a}\n", 2),
        ("return {key: value for key, value in a if value}\n", 3),
        ("return sum(item for item in a)\n", 2),
        ("match a:\n    case 1:\n        b()\n", 2),
        ("match a:\n    case 1:\n        b()\n    case _:\n        c()\n", 2),
        ("match a:\n    case 1 | 2:\n        b()\n    case 3:\n        c()\n", 3),
        ("match a:\n    case [x, y] if x:\n        b()\n", 3),
        ("match a:\n    case _ if b:\n        c()\n", 3),
        ("match a:\n    case _:\n        c()\n", 1),
        ("with a as item:\n    b(item)\n", 1),
        ("assert a, b\nreturn not a\n", 1),
        ("return a + b * c - 1 > 2 == (not b)\n", 1),
        ("return a | b & c\n", 1),
        ('return f"{b if a else c}"\n', 2),
    ],
)
def test_each_branching_construct_of_python_adds_one(body: str, expected: int) -> None:
    assert complexity("a.py", python(body)) == {"f": expected}


@pytest.mark.parametrize(
    ("in_script", "in_python", "expected"),
    [
        ("return a;\n", "return a\n", 1),
        ("if (a) {\n  b();\n} else {\n  c();\n}\n", "if a:\n    b()\nelse:\n    c()\n", 2),
        (
            "if (a) {\n  b();\n} else if (c) {\n  b();\n} else {\n  c();\n}\n",
            "if a:\n    b()\nelif c:\n    b()\nelse:\n    c()\n",
            3,
        ),
        ("return a ? b : c;\n", "return b if a else c\n", 2),
        ("for (const item of a) {\n  b(item);\n}\n", "for item in a:\n    b(item)\n", 2),
        ("while (a && b) {\n  c();\n}\n", "while a and b:\n    c()\n", 3),
        ("return a || b || c;\n", "return a or b or c\n", 3),
        (
            "try {\n  b();\n} catch (error) {\n  c();\n} finally {\n  a();\n}\n",
            "try:\n    b()\nexcept Exception:\n    c()\nfinally:\n    a()\n",
            2,
        ),
        (
            "switch (a) {\n  case 1:\n  case 2:\n    b();\n    break;\n  case 3:\n    c();\n"
            "    break;\n  default:\n    a();\n}\n",
            "match a:\n    case 1 | 2:\n        b()\n    case 3:\n        c()\n    case _:\n"
            "        a()\n",
            3,
        ),
        (
            "for (const item of a) {\n  if (item > b || item < c) {\n    continue;\n  }\n"
            "  while (item) {\n    item = item ? b : c;\n  }\n}\n",
            "for item in a:\n    if item > b or item < c:\n        continue\n"
            "    while item:\n        item = b if item else c\n",
            6,
        ),
    ],
)
def test_equivalent_code_scores_the_same_in_typescript_and_python(
    in_script: str, in_python: str, expected: int
) -> None:
    assert complexity("a.ts", script(in_script)) == {"f": expected}
    assert complexity("a.py", python(in_python)) == {"f": expected}


def test_a_nested_function_is_scored_alone_and_adds_nothing_to_its_parent() -> None:
    source = dedent("""\
        function outer(a, b) {
          if (a) {
            return 1;
          }
          const inner = (c) => (c && b ? 1 : 2);
          function named() {
            for (const item of a) {
              if (item) return item;
            }
          }
          return [inner, named];
        }
        """)

    assert ast_engine.functions("a.ts", source) == [
        ast_engine.Function("outer", start_line=1, end_line=12, complexity=2),
        ast_engine.Function("inner", start_line=5, end_line=5, complexity=3),
        ast_engine.Function("named", start_line=6, end_line=10, complexity=3),
    ]


def test_a_nested_python_function_or_lambda_is_scored_alone() -> None:
    source = dedent("""\
        def outer(a, b):
            if a:
                return 1

            def inner(c):
                return 1 if c and b else 2

            pick = lambda item: item or b
            return inner, pick
        """)

    assert ast_engine.functions("a.py", source) == [
        ast_engine.Function("outer", start_line=1, end_line=9, complexity=2),
        ast_engine.Function("inner", start_line=5, end_line=6, complexity=3),
        ast_engine.Function("pick", start_line=8, end_line=8, complexity=2),
    ]


def test_a_default_value_belongs_to_its_function() -> None:
    assert complexity("a.ts", "function f(a, b = a || 1) {\n  return b;\n}\n") == {"f": 2}
    assert complexity("a.py", "def f(a, b=None or 1):\n    return b\n") == {"f": 2}


def test_code_outside_any_function_is_not_reported() -> None:
    assert ast_engine.functions("a.ts", "if (a && b) {\n  c();\n}\n") == []
    assert ast_engine.functions("a.py", "if a and b:\n    c()\n") == []


def test_declared_functions_and_methods_keep_their_own_names() -> None:
    source = dedent("""\
        function plain() {}
        function* generator() {}
        async function later() {}
        const kept = function own() {};
        class Cart extends Base {
          constructor() { super(); }
          static create() {}
          #secret() {}
          async *stream() {}
          get total() { return 1; }
          set total(value) {}
          "quoted name"() {}
          [computed]() {}
        }
        """)

    assert names("a.js", source) == [
        "plain",
        "generator",
        "later",
        "own",
        "Cart.constructor",
        "Cart.create",
        "Cart.#secret",
        "Cart.stream",
        "Cart.total",
        "Cart.total",
        "Cart.quoted name",
        "Cart.[computed]",
    ]


def test_an_anonymous_function_is_named_after_what_holds_it() -> None:
    source = dedent("""\
        const arrow = (a) => a;
        const expression = function () {};
        let assigned;
        assigned = () => {};
        api.handler = function () {};
        module.exports = () => {};
        const table = { key: () => {}, "quoted": function () {}, short() {} };
        items.map((item) => item).filter(function (item) { return item; });
        useEffect(() => {}, []);
        const memo = useCallback(() => {}, []);
        new Worker(() => {});
        test.each(rows)("title", () => {});
        const wrapped = ((a) => a);
        """)

    assert names("a.js", source) == [
        "arrow",
        "expression",
        "assigned",
        "handler",
        "exports",
        "key",
        "quoted",
        "short",
        "map",
        "filter",
        "useEffect",
        "useCallback",
        "Worker",
        "each",
        "wrapped",
    ]


def test_a_function_nothing_holds_is_anonymous() -> None:
    source = dedent("""\
        (function () {})();
        (() => {})();
        const picked = flag ? () => 1 : () => 2;
        const list = [() => 3];
        const { a, b } = () => 4;
        (function () {})(() => 5);
        export default function () {}
        """)

    assert names("a.js", source) == [ast_engine.ANONYMOUS] * 9
    assert ast_engine.ANONYMOUS == "(anonymous)"


def test_typescript_wrappers_and_class_fields_do_not_hide_the_name() -> None:
    source = dedent("""\
        const cast = ((a: number) => a) as Handler;
        const checked = ((a: number) => a) satisfies Handler;
        const sure = (() => 1)!;
        const old = <Handler>((a: number) => a);
        abstract class Shape {
          area = (): number => 1;
          static make = function () {};
          abstract name(): string;
          describe(): string { return "shape"; }
        }
        const Anonymous = class {
          run() {}
        };
        export default class {
          stop() {}
        }
        function overloaded(a: string): void;
        function overloaded(a: unknown): void {}
        interface Port { open(): void }
        declare function ambient(): void;
        """)

    assert names("a.ts", source) == [
        "cast",
        "checked",
        "sure",
        "old",
        "Shape.area",
        "Shape.make",
        "Shape.describe",
        "Anonymous.run",
        "(anonymous).stop",
        "overloaded",
    ]


def test_class_fields_are_named_in_plain_javascript_too() -> None:
    source = "class Cart {\n  add = (item) => item;\n  static empty = function () {};\n}\n"

    assert names("a.js", source) == ["Cart.add", "Cart.empty"]
    assert names("a.jsx", source) == ["Cart.add", "Cart.empty"]


def test_a_jsx_handler_is_named_after_its_attribute() -> None:
    source = dedent("""\
        const Button = ({ go }) => (
          <button onClick={() => go()}>
            {items.map((item) => <i key={item}>{item}</i>)}
            {() => null}
          </button>
        );
        """)

    for path in ("a.jsx", "a.tsx", "a.js"):
        assert names(path, source) == ["Button", "onClick", "map", "(anonymous)"]


def test_python_functions_methods_and_lambdas_are_named() -> None:
    source = dedent("""\
        def plain():
            pass


        async def later():
            pass


        class Cart:
            def total(self):
                return 1

            @staticmethod
            def create():
                return Cart()

            @property
            def size(self):
                def helper():
                    return 1
                return helper()

            class Line:
                def price(self):
                    return 1


        key = lambda item: item
        cart.on_change = lambda: None
        table = {"quoted": lambda: 1}
        ordered = sorted(items, key=lambda item: item.price)
        doubled = map(lambda item: item * 2, items)
        calls = [lambda: 1]
        handlers["save"] = lambda: 2
        """)

    assert names("a.py", source) == [
        "plain",
        "later",
        "Cart.total",
        "Cart.create",
        "Cart.size",
        "helper",
        "Line.price",
        "key",
        "on_change",
        "quoted",
        "sorted",
        "map",
        "(anonymous)",
        "(anonymous)",
    ]


def test_spans_are_those_of_the_function_itself() -> None:
    source = dedent("""\
        // a comment above

        export async function load(
          url: string,
        ): Promise<string> {
          return url;
        }

        export const pick = (
          a: number,
        ) => a;

        class Cart {
          @memo()
          total() {
            return 1;
          }
        }
        """)

    assert spans("a.ts", source) == {"load": (3, 7), "pick": (9, 11), "Cart.total": (15, 17)}


def test_python_spans_start_at_def_and_end_at_the_last_statement() -> None:
    source = dedent("""\
        # a comment above
        @decorator
        def first(
            a,
        ):
            return a


        class Cart:
            @property
            def total(self):

                return 1

            # a trailing comment

        def last(): return 1
        """)

    assert spans("a.py", source) == {"first": (3, 6), "Cart.total": (11, 13), "last": (17, 17)}


def test_functions_come_in_the_order_they_start() -> None:
    source = "const b = () => {\n  const a = () => 1;\n  return a;\n};\nfunction c() {}\n"

    found = ast_engine.functions("a.js", source)

    assert [entry.name for entry in found] == ["b", "a", "c"]
    assert [entry.start_line for entry in found] == [1, 2, 5]


def test_a_very_long_chain_of_operators_does_not_exhaust_the_stack() -> None:
    total = " || ".join(f"a{index}" for index in range(3000))

    assert complexity("a.js", f"function f() {{\n  return {total};\n}}\n") == {"f": 3000}
    assert complexity("a.py", f"def f():\n    return {total.replace('||', 'or')}\n") == {"f": 3000}
