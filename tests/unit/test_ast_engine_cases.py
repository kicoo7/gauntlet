from dataclasses import replace
from textwrap import dedent

import pytest
from tree_sitter import Node

from gauntlet.gate import ast_engine
from gauntlet.gate.ast_engine import assertions, syntax

CART_SPEC = """\
import { total } from "./cart";

describe("Cart", () => {
  it("S1 — applies discount", () => {
    expect(total([100], "SAVE10")).toBe(90);
  });

  it("S10 — rounds total", () => {
    expect(total([0.1, 0.2])).toBe(0.3);
  });
});
"""


def named(path: str, source: str) -> list[str]:
    return [case.full_name for case in ast_engine.tests(path, dedent(source))]


def flags(path: str, source: str) -> dict[str, tuple[bool, bool]]:
    return {
        case.full_name: (case.focus, case.skipped)
        for case in ast_engine.tests(path, dedent(source))
    }


def counts(path: str, source: str) -> dict[str, int]:
    return {case.full_name: case.assertions for case in ast_engine.tests(path, dedent(source))}


def digest(path: str, source: str, index: int = 0) -> str:
    return ast_engine.body_hash(path, source, ast_engine.tests(path, source)[index])


def test_a_scenario_id_matches_as_a_whole_word_and_its_test_hashes_the_same_each_time() -> None:
    found = ast_engine.scenario_tests("src/cart.spec.ts", CART_SPEC, "S1")

    assert [case.full_name for case in found] == ["Cart > S1 — applies discount"]
    assert found == [
        ast_engine.TestCase(
            "Cart > S1 — applies discount",
            start_line=4,
            end_line=6,
            assertions=1,
            focus=False,
            skipped=False,
        )
    ]
    first = ast_engine.body_hash("src/cart.spec.ts", CART_SPEC, found[0])
    again = ast_engine.body_hash("src/cart.spec.ts", CART_SPEC, found[0])
    assert first == again

    (other,) = ast_engine.scenario_tests("src/cart.spec.ts", CART_SPEC, "S10")
    assert other.full_name == "Cart > S10 — rounds total"
    assert ast_engine.body_hash("src/cart.spec.ts", CART_SPEC, other) != first


def test_nested_describe_titles_are_joined_into_the_full_name() -> None:
    source = """\
        test("at the top", () => {});

        describe("Cart", () => {
          it("adds", () => {});

          describe("with a code", function () {
            test("applies it", () => {});

            describe('and a second one', () => {
              it(`refuses it`, async () => {});
            });
          });

          it("removes", () => {});
        });

        describe("Other", () => {
          it("works", () => {});
        });
        """

    for path in ("a.test.js", "a.test.ts", "a.test.tsx", "a.test.jsx", "a.test.mjs"):
        assert named(path, source) == [
            "at the top",
            "Cart > adds",
            "Cart > with a code > applies it",
            "Cart > with a code > and a second one > refuses it",
            "Cart > removes",
            "Other > works",
        ]


def test_a_test_spans_its_whole_call() -> None:
    source = dedent("""\
        describe("Cart", () => {
          it(
            "adds",
            () => {
              expect(1).toBe(1);
            },
          );

          it.each([1, 2])("takes %i", (count) => {
            expect(count).toBeGreaterThan(0);
          });
        });
        """)

    found = ast_engine.tests("a.test.ts", source)

    assert [(case.start_line, case.end_line) for case in found] == [(2, 7), (9, 11)]


def test_each_forms_keep_the_title_as_it_is_written() -> None:
    source = """\
        describe.each([["eur"], ["usd"]])("in %s", (currency) => {
          it.each([[1, 2], [3, 4]])("adds %i and %i", (a, b) => {});
          test.each`
            a    | b
            ${1} | ${2}
          `("sums $a and $b", ({ a, b }) => {});
          test.for([1, 2])("handles %i", (count) => {});
          it.concurrent.each([1])("runs %i at once", async (count) => {});
        });
        """

    assert named("a.test.ts", source) == [
        "in %s > adds %i and %i",
        "in %s > sums $a and $b",
        "in %s > handles %i",
        "in %s > runs %i at once",
    ]


def test_titles_are_read_from_every_kind_of_first_argument() -> None:
    source = """\
        it('single quotes', () => {});
        it('doesn\\'t break on an escaped quote', () => {});
        it("uses \\"double\\" \\\\ \\u00e9 \\x41", () => {});
        it("keeps\\ta tab,\\na line break\\r and a return", () => {});
        it(`a template`, () => {});
        it(`a template with ${count} parts`, () => {});
        it(Cart.name, () => {});
        it("joined " + suffix, () => {});
        describe(Cart, () => {
          it("has a class as its title", () => {});
        });
        """

    assert named("a.test.js", source) == [
        "single quotes",
        "doesn't break on an escaped quote",
        'uses "double" \\ é A',
        "keeps\ta tab,\na line break\r and a return",
        "a template",
        "a template with ${count} parts",
        "Cart.name",
        '"joined " + suffix',
        "Cart > has a class as its title",
    ]


def test_calls_that_only_look_like_tests_are_not_tests() -> None:
    source = """\
        const cases = test.each(rows);
        const skipped = test.skip.each(rows);
        const conditional = it.skipIf(isWindows);
        const matches = pattern.test(text);
        runner.it("is a method of something else", () => {});
        this.it("is a method of this", () => {});
        runners[0].test("is a method of an item", () => {});
        (0, it)("is called through a sequence", () => {});
        it();
        describe();
        it`tagged`;
        expect(it).toBeDefined();
        check("not a test", () => {
          expect(1).toBe(1);
        });
        """

    assert named("a.test.js", source) == []


def test_tests_inside_loops_and_helpers_are_found_once() -> None:
    source = """\
        describe("Cart", () => {
          for (const code of codes) {
            it(`accepts ${code}`, () => {});
          }
          codes.forEach((code) => {
            test("rejects " + code, () => {});
          });
          if (process.env.SLOW) {
            it("is slow", () => {});
          }
          it("outer", () => {
            it("never runs inside another test", () => {});
          });
        });
        """

    assert named("a.test.js", source) == [
        "Cart > accepts ${code}",
        'Cart > "rejects " + code',
        "Cart > is slow",
        "Cart > outer",
    ]


@pytest.mark.parametrize(
    ("call", "focus", "skipped"),
    [
        ('it("x", () => {})', False, False),
        ('test("x", () => {})', False, False),
        ('it.only("x", () => {})', True, False),
        ('test.only("x", () => {})', True, False),
        ('fit("x", () => {})', True, False),
        ('test.concurrent.only("x", () => {})', True, False),
        ('it.only.each([1])("x", () => {})', True, False),
        ('it.skip("x", () => {})', False, True),
        ('test.skip("x", () => {})', False, True),
        ('xit("x", () => {})', False, True),
        ('xtest("x", () => {})', False, True),
        ('it.todo("x")', False, True),
        ('test.todo("x")', False, True),
        ('test.skip.each([1])("x", () => {})', False, True),
        ('it.skipIf(isWindows)("x", () => {})', False, True),
        ('it.runIf(isLinux)("x", () => {})', False, True),
        ('it.fails("x", () => {})', False, True),
        ('it.failing("x", () => {})', False, True),
        ('it.concurrent("x", () => {})', False, False),
        ('it.each([1])("x", () => {})', False, False),
        ('it("only skip todo", () => {})', False, False),
    ],
)
def test_focus_and_skip_are_read_from_the_call(call: str, focus: bool, skipped: bool) -> None:
    (case,) = ast_engine.tests("a.test.ts", f"{call};\n")

    assert (case.focus, case.skipped) == (focus, skipped)


@pytest.mark.parametrize(
    ("block", "focus", "skipped"),
    [
        ("describe", False, False),
        ("describe.only", True, False),
        ("fdescribe", True, False),
        ("describe.skip", False, True),
        ("xdescribe", False, True),
        ("describe.todo", False, True),
        ("describe.skip.each([1])", False, True),
        ("describe.only.each([1])", True, False),
        ("describe.skipIf(isWindows)", False, True),
    ],
)
def test_a_focused_or_skipped_block_marks_every_test_inside_it(
    block: str, focus: bool, skipped: bool
) -> None:
    source = f"""\
        {block}("Cart", () => {{
          it("adds", () => {{}});
          describe("deeper", () => {{
            it("removes", () => {{}});
          }});
        }});
        it("outside", () => {{}});
        """

    assert flags("a.test.ts", source) == {
        "Cart > adds": (focus, skipped),
        "Cart > deeper > removes": (focus, skipped),
        "outside": (False, False),
    }


def test_a_test_keeps_its_own_mark_inside_a_marked_block() -> None:
    source = """\
        describe.skip("Cart", () => {
          it.only("adds", () => {});
        });
        describe.only("Total", () => {
          it.skip("rounds", () => {});
          it("sums", () => {});
        });
        """

    assert flags("a.test.ts", source) == {
        "Cart > adds": (True, True),
        "Total > rounds": (True, True),
        "Total > sums": (True, False),
    }


def test_aliased_javascript_test_and_suite_modifiers_keep_focus_and_skip() -> None:
    source = """\
        const skipIt = it.skip;
        const focusIt = test.only;
        const conditional = it.skipIf(isWindows);
        const skippedRows = test.skip.each([1]);
        const plainRows = test.each([1]);
        const focusSuite = describe.only;
        skipIt("skipped through a property alias", () => {});
        focusIt("focused through a property alias", () => {});
        conditional("skipped through skipIf", () => {});
        skippedRows("skipped through each", () => {});
        plainRows("runs through each", () => {});
        focusSuite("Suite", () => {
          it("focused inside an aliased suite", () => {});
        });
        """

    assert flags("a.test.ts", source) == {
        "skipped through a property alias": (False, True),
        "focused through a property alias": (True, False),
        "skipped through skipIf": (False, True),
        "skipped through each": (False, True),
        "runs through each": (False, False),
        "Suite > focused inside an aliased suite": (True, False),
    }


def test_playwright_suites_fixme_and_non_test_helpers_are_classified_accurately() -> None:
    source = """\
        test.use({ locale: "en-US" });
        test.beforeAll(async () => {});
        test.beforeEach(async () => {});
        test.afterEach(async () => {});
        const custom = test.extend({});
        test.describe.configure({ mode: "serial" });

        test.describe("Checkout", () => {
          test("pays", async () => {});
          test.fixme("refunds", async () => {});
          test.describe.only("VIP", () => {
            test("applies perk", async () => {});
          });
        });
        """

    assert flags("checkout.spec.ts", source) == {
        "Checkout > pays": (False, False),
        "Checkout > refunds": (False, True),
        "Checkout > VIP > applies perk": (True, False),
    }


def test_javascript_assertions_are_counted_per_chain() -> None:
    source = """\
        it("none", () => {
          total([1]);
        });
        it("chains", async () => {
          expect(total([1])).toBe(1);
          expect(total([1])).not.toBe(2);
          await expect(load()).resolves.toEqual({ total: 1 });
          expect(() => total(null)).toThrow();
          expect(total([1]))
            .toBeGreaterThan(0);
        });
        it("soft and polled", async () => {
          expect.soft(total([1])).toBe(1);
          await expect.poll(() => total([1])).toBe(1);
        });
        it("not assertions", () => {
          expect(total([1]));
          expect.assertions(0);
          expect.hasAssertions();
          const matcher = expect.any(Number);
          expected(1).toBe(1);
          unexpect(1).toBe(1);
        });
        it("matchers as arguments", () => {
          expect(spy).toHaveBeenCalledWith(expect.objectContaining({ id: expect.any(Number) }));
        });
        it("node and chai asserts", () => {
          assert(total([1]) === 1);
          assert.equal(total([1]), 1);
          assert.strict.deepEqual(total([1]), 1);
          expect(total([1])).to.equal(1);
        });
        it("inside a callback", () => {
          [1, 2].forEach((price) => {
            expect(total([price])).toBe(price);
          });
        });
        """

    assert counts("a.test.ts", source) == {
        "none": 0,
        "chains": 5,
        "soft and polled": 2,
        "not assertions": 0,
        "matchers as arguments": 1,
        "node and chai asserts": 4,
        "inside a callback": 1,
    }


def test_python_tests_are_named_by_class_and_function() -> None:
    source = """\
        import pytest


        def test_adds():
            assert total([1]) == 1


        async def test_loads():
            assert await load()


        def helper():
            def test_nested_in_a_helper():
                pass


        def testing_counts_too():
            pass


        class TestCart:
            def setup_method(self):
                pass

            def test_removes(self):
                def test_nested_in_a_test():
                    pass

            class TestWithCode:
                def test_applies(self):
                    pass

            @staticmethod
            def test_static():
                pass


        class CartCase(unittest.TestCase):
            def test_rounds(self):
                pass

            def runTest(self):
                pass


        if sys.version_info >= (3, 12):
            def test_only_on_new_python():
                pass


        @pytest.fixture
        def test_client():
            return object()


        @pytest.fixture(scope="module")
        def test_db():
            return object()
        """

    assert named("test_cart.py", source) == [
        "test_adds",
        "test_loads",
        "testing_counts_too",
        "TestCart::test_removes",
        "TestCart::TestWithCode::test_applies",
        "TestCart::test_static",
        "CartCase::test_rounds",
        "test_only_on_new_python",
    ]


def test_a_python_test_spans_its_def_without_its_decorators() -> None:
    source = dedent("""\
        @pytest.mark.slow
        @pytest.mark.parametrize("price", [1, 2])
        def test_adds(price):
            assert price

        # a comment between the tests


        class TestCart:
            def test_removes(self): assert True
        """)

    found = ast_engine.tests("test_cart.py", source)

    assert [(case.start_line, case.end_line) for case in found] == [(3, 4), (10, 10)]


def test_python_assertions_are_counted() -> None:
    source = """\
        def test_none():
            total([1])


        def test_asserts():
            assert total([1]) == 1
            assert total([2]) == 2, "two"
            for price in prices:
                assert price


        def test_raises():
            with pytest.raises(ValueError):
                total(None)
            with pytest.raises(TypeError, match="price") as raised:
                total("1")
            pytest.raises(KeyError, total, {})
            assert raised.value


        def test_not_assertions():
            pytest.approx(1.0)
            self.assertEqual(1, 1)
            asserts(1)
            other.assert_called_once()


        class CartCase(unittest.TestCase):
            def test_unittest(self):
                self.assertEqual(total([1]), 1)
                self.assertTrue(total([1]))
                with self.assertRaises(ValueError):
                    total(None)
                self.fail_later()
                self.mock.assert_called_once()
        """

    assert counts("test_cart.py", source) == {
        "test_none": 0,
        "test_asserts": 3,
        "test_raises": 4,
        "test_not_assertions": 1,
        "CartCase::test_unittest": 3,
    }


def test_imported_and_aliased_pytest_raises_and_warns_are_counted() -> None:
    source = """\
        from pytest import raises, warns as assert_warns
        import pytest

        expect_error = pytest.raises


        def test_checks():
            with raises(ValueError):
                total(None)
            with assert_warns(UserWarning):
                total([1])
            with pytest.warns(DeprecationWarning):
                total([2])
            with expect_error(TypeError):
                total("1")
        """

    assert counts("test_cart.py", source) == {"test_checks": 4}


@pytest.mark.parametrize(
    "decorator",
    [
        "@pytest.mark.skip",
        '@pytest.mark.skip(reason="later")',
        '@pytest.mark.skipif(sys.platform == "win32", reason="posix only")',
        "@pytest.mark.xfail",
        "@pytest.mark.xfail(strict=True)",
        "@mark.skip",
        '@unittest.skip("later")',
        '@unittest.skipIf(WINDOWS, "posix only")',
        '@unittest.skipUnless(LINUX, "linux only")',
        "@unittest.expectedFailure",
        "@skip",
        "@pytest.mark.slow\n@pytest.mark.skip",
    ],
)
def test_a_skipping_decorator_marks_a_python_test(decorator: str) -> None:
    function = f"{decorator}\ndef test_adds():\n    assert True\n"
    method = f"class TestCart:\n{dedent(function)}".replace("\n@", "\n    @").replace(
        "\ndef", "\n    def"
    )
    on_class = f"{decorator}\nclass TestCart:\n    def test_adds(self):\n        assert True\n"

    assert flags("test_cart.py", function) == {"test_adds": (False, True)}
    assert flags("test_cart.py", method.replace("    assert", "        assert")) == {
        "TestCart::test_adds": (False, True)
    }
    assert flags("test_cart.py", on_class) == {"TestCart::test_adds": (False, True)}


@pytest.mark.parametrize(
    "decorator",
    [
        "@pytest.mark.slow",
        '@pytest.mark.parametrize("skip", [1, 2])',
        '@pytest.mark.usefixtures("xfail")',
        "@patch.object(cart, skip)",
        "@skipper",
        "@staticmethod",
    ],
)
def test_other_decorators_do_not_skip_a_python_test(decorator: str) -> None:
    source = f"{decorator}\ndef test_adds():\n    assert True\n"

    assert flags("test_cart.py", source) == {"test_adds": (False, False)}


def test_a_skipped_class_marks_only_its_own_tests() -> None:
    source = """\
        @pytest.mark.skip
        class TestOld:
            def test_one(self):
                pass

            class TestInner:
                def test_two(self):
                    pass


        class TestNew:
            @unittest.skip("later")
            def test_three(self):
                pass

            def test_four(self):
                pass


        def test_five():
            pass
        """

    assert flags("test_cart.py", source) == {
        "TestOld::test_one": (False, True),
        "TestOld::TestInner::test_two": (False, True),
        "TestNew::test_three": (False, True),
        "TestNew::test_four": (False, False),
        "test_five": (False, False),
    }


@pytest.mark.parametrize(
    "mark",
    [
        "pytest.mark.skip",
        'pytest.mark.skip(reason="later")',
        '[pytest.mark.slow, pytest.mark.skipif(WINDOWS, reason="posix")]',
        "(pytest.mark.xfail,)",
    ],
)
def test_pytestmark_skips_a_module_or_a_class(mark: str) -> None:
    module = f"pytestmark = {mark}\n\n\ndef test_adds():\n    pass\n"
    in_class = (
        f"class TestCart:\n    pytestmark = {mark}\n\n    def test_adds(self):\n        pass\n"
        "\n\ndef test_outside():\n    pass\n"
    )

    assert flags("test_cart.py", module) == {"test_adds": (False, True)}
    assert flags("test_cart.py", in_class) == {
        "TestCart::test_adds": (False, True),
        "test_outside": (False, False),
    }


def test_other_module_marks_and_names_skip_nothing() -> None:
    source = """\
        'The tests of the cart, none of them skipped.'

        pytestmark = [pytest.mark.slow, pytest.mark.usefixtures("skip")]
        marks = pytest.mark.skip
        skip = True
        configure(pytestmark)
        pytestmark: list[object]


        def test_adds():
            pass
        """

    assert flags("test_cart.py", source) == {"test_adds": (False, False)}


def test_aliased_python_skip_marks_skip_decorated_tests_and_pytestmark() -> None:
    source = """\
        from unittest import skip as later
        import pytest

        needs_tool = pytest.mark.skipif(MISSING, reason="missing")
        chained = needs_tool


        @needs_tool
        def test_with_skipif_alias():
            pass


        @chained
        def test_with_chained_alias():
            pass


        @later("soon")
        def test_with_imported_alias():
            pass


        class TestSuite:
            class_skip = pytest.mark.xfail(reason="known")
            pytestmark = class_skip

            def test_in_aliased_pytestmark_class(self):
                pass


        def test_plain():
            pass
        """

    assert flags("test_cart.py", source) == {
        "test_with_skipif_alias": (False, True),
        "test_with_chained_alias": (False, True),
        "test_with_imported_alias": (False, True),
        "TestSuite::test_in_aliased_pytestmark_class": (False, True),
        "test_plain": (False, False),
    }


@pytest.mark.parametrize(
    "statement",
    ['pytest.skip("later")', 'pytest.xfail("known")', 'self.skipTest("later")'],
)
def test_a_python_test_that_skips_itself_is_skipped(statement: str) -> None:
    source = f"def test_adds(self):\n    if WINDOWS:\n        {statement}\n    assert True\n"

    assert flags("test_cart.py", source) == {"test_adds": (False, True)}


def test_python_calls_that_only_mention_skipping_skip_nothing() -> None:
    source = """\
        def test_adds():
            cart.skip(1)
            pytest.skipper()
            skip = pytest.importorskip
            assert True
        """

    assert flags("test_cart.py", source) == {"test_adds": (False, False)}


def test_imported_and_aliased_in_body_python_skip_calls_skip_their_test() -> None:
    source = """\
        from pytest import skip, xfail as known_bug
        import pytest

        stop_now = pytest.skip


        def test_imported_skip():
            skip("later")


        def test_imported_xfail():
            known_bug("known")


        def test_assigned_skip():
            stop_now("later")
        """

    assert flags("test_cart.py", source) == {
        "test_imported_skip": (False, True),
        "test_imported_xfail": (False, True),
        "test_assigned_skip": (False, True),
    }


@pytest.mark.parametrize(
    ("title", "matches"),
    [
        ("S1 — applies discount", True),
        ("S1: applies discount", True),
        ("applies discount [S1]", True),
        ("applies discount (S1)", True),
        ("applies discount S1", True),
        ("S1", True),
        ("S1, S2 — both", True),
        ("covers S2/S1.", True),
        ("S10 — rounds total", False),
        ("S11", False),
        ("XS1 — other", False),
        ("S1a — other", False),
        ("S1_applies", False),
        ("_S1 applies", False),
        ("s1 — lower case", False),
        ("S 1", False),
        ("applies discount", False),
    ],
)
def test_the_scenario_id_is_a_whole_word_of_a_javascript_title(title: str, matches: bool) -> None:
    source = f'describe("Cart", () => {{\n  it("{title}", () => {{}});\n}});\n'

    found = ast_engine.scenario_tests("a.test.ts", source, "S1")

    assert [case.full_name for case in found] == ([f"Cart > {title}"] if matches else [])


def test_an_id_in_a_describe_title_covers_the_tests_inside() -> None:
    source = """\
        describe("S2 — the cart", () => {
          it("adds", () => {});
          it("removes", () => {});
        });
        describe("S20 — the total", () => {
          it("rounds", () => {});
        });
        """

    found = ast_engine.scenario_tests("a.test.ts", dedent(source), "S2")

    assert [case.full_name for case in found] == [
        "S2 — the cart > adds",
        "S2 — the cart > removes",
    ]


@pytest.mark.parametrize(
    ("name", "matches"),
    [
        ("test_S1_applies_discount", True),
        ("test_s1_applies", True),
        ("test_S1", True),
        ("test_applies_s1", True),
        ("test_applies_S1_twice", True),
        ("test_S10_rounds_total", False),
        ("test_s10", False),
        ("test_xs1_other", False),
        ("test_S1a", False),
        ("testS1", False),
        ("test_s_1", False),
        ("test_applies", False),
    ],
)
def test_the_scenario_id_is_a_whole_word_of_a_python_name(name: str, matches: bool) -> None:
    source = f"def {name}():\n    assert True\n"

    found = ast_engine.scenario_tests("test_cart.py", source, "S1")

    assert [case.full_name for case in found] == ([name] if matches else [])


def test_a_python_class_name_can_carry_the_id() -> None:
    source = """\
        class Test_S3_Cart:
            def test_adds(self):
                pass


        class TestS3Cart:
            def test_removes(self):
                pass
        """

    found = ast_engine.scenario_tests("test_cart.py", dedent(source), "S3")

    assert [case.full_name for case in found] == ["Test_S3_Cart::test_adds"]


def test_the_id_is_matched_as_text_not_as_a_pattern() -> None:
    source = 'it("S11 — other", () => {});\nit("S.1 — dotted", () => {});\n'

    found = ast_engine.scenario_tests("a.test.ts", source, "S.1")

    assert [case.full_name for case in found] == ["S.1 — dotted"]


def test_scenario_tests_carry_everything_tests_do() -> None:
    source = (
        'describe.skip("Cart", () => {\n'
        '  it.only("S4 — adds", () => {\n    expect(1).toBe(1);\n  });\n'
        "});\n"
    )

    assert ast_engine.scenario_tests("a.test.ts", source, "S4") == ast_engine.tests(
        "a.test.ts", source
    )
    assert ast_engine.scenario_tests("a.test.ts", source, "S5") == []


SPEC_A = """\
describe("Cart", () => {
  it("S1 — applies discount", () => {
    const cart = build({ code: "SAVE10" });
    expect(total(cart)).toBe(90);
  });
});
"""
SPEC_A_REFORMATTED = """\
// The cart, reformatted.
describe( "Cart", () => {


      it(
        "S1 — applies discount",   // the scenario
        () => {
          /* build it */
          const cart = build( { code : "SAVE10" } );

          expect( total( cart ) )
            .toBe( 90 );
        }
      );
});
"""


def test_the_hash_ignores_whitespace_line_breaks_and_comments() -> None:
    assert digest("a.test.ts", SPEC_A) == digest("a.test.ts", SPEC_A_REFORMATTED)
    assert len(digest("a.test.ts", SPEC_A)) == 64
    assert set(digest("a.test.ts", SPEC_A)) <= set("0123456789abcdef")


def test_the_hash_does_not_depend_on_where_the_test_stands() -> None:
    moved = 'import x from "./x";\n\n\n' + SPEC_A.replace('describe("Cart"', 'describe("Basket"')

    assert ast_engine.tests("a.test.ts", moved)[0].start_line == 5
    assert digest("a.test.ts", moved) == digest("a.test.ts", SPEC_A)


@pytest.mark.parametrize(
    ("old", "new"),
    [
        ("S1 — applies discount", "S1 — applies a discount"),
        ("toBe(90)", "toBe(91)"),
        ("toBe(90)", "toEqual(90)"),
        ("toBe(90)", "not.toBe(90)"),
        ('"SAVE10"', '"SAVE20"'),
        ('"SAVE10"', '"SAVE10 "'),
        ('"SAVE10"', "'SAVE10'"),
        ("code:", "coupon:"),
        ("const cart", "let cart"),
        ("total(cart)", "total(cart, 1)"),
        ("expect(total(cart)).toBe(90);", "expect(total(cart)).toBe(90)"),
        ("expect(total(cart)).toBe(90);", ""),
        ("expect(total(cart)).toBe(90);", "// expect(total(cart)).toBe(90);"),
        ("it(", "it.skip("),
        ("it(", "it.only("),
        ("() => {\n    const", "async () => {\n    const"),
    ],
)
def test_the_hash_changes_with_any_token_of_the_title_or_body(old: str, new: str) -> None:
    changed = SPEC_A.replace(old, new)

    assert changed != SPEC_A
    assert digest("a.test.ts", changed) != digest("a.test.ts", SPEC_A)


def test_the_hash_tells_statements_apart_that_differ_only_in_a_line_break() -> None:
    one = 'it("x", () => {\n  return a\n  (b);\n});\n'
    two = 'it("x", () => {\n  return\n  a(b);\n});\n'

    assert digest("a.test.js", one) != digest("a.test.js", two)


def test_the_hash_keeps_the_text_of_template_literals_and_jsx() -> None:
    template = 'it("x", () => {\n  expect(`a ${b} c`).toBe(1);\n});\n'
    element = 'it("x", () => {\n  render(<b>some text</b>);\n});\n'

    assert digest("a.test.ts", template) == digest("a.test.ts", template.replace("${b}", "${ b }"))
    assert digest("a.test.ts", template) != digest("a.test.ts", template.replace("a $", "a  $"))
    assert digest("a.test.tsx", element) != digest("a.test.tsx", element.replace("some", "any"))


PY_TEST = """\
@pytest.mark.parametrize("code", ["SAVE10"])
def test_S1_applies_discount(code):
    cart = build(code=code)
    assert total(cart) == 90
"""
PY_TEST_REFORMATTED = """\
# The cart, reformatted.


@pytest.mark.parametrize( "code", [ "SAVE10" ] )  # one code
def test_S1_applies_discount( code ):

    # build it
    cart = build(
        code=code
    )

    assert total( cart ) \\
        == 90
"""


def test_the_python_hash_ignores_layout_comments_and_line_continuations() -> None:
    assert digest("test_cart.py", PY_TEST) == digest("test_cart.py", PY_TEST_REFORMATTED)


def test_the_python_hash_is_the_same_inside_a_class() -> None:
    in_class = "class TestCart:\n" + "".join(f"    {line}\n" for line in PY_TEST.splitlines())

    assert digest("test_cart.py", in_class) == digest("test_cart.py", PY_TEST)


@pytest.mark.parametrize(
    ("old", "new"),
    [
        ("test_S1_applies_discount", "test_S1_applies_a_discount"),
        ("== 90", "== 91"),
        ("== 90", ">= 90"),
        ("== 90", '== 90, "total"'),
        ("code=code", "coupon=code"),
        ('"SAVE10"', '"SAVE20"'),
        ('"SAVE10"', "'SAVE10'"),
        ("    assert total(cart) == 90\n", ""),
        ("    assert total(cart) == 90\n", "    # assert total(cart) == 90\n"),
        ("    assert total(cart) == 90\n", "    assert total(cart) == 90\n    return\n"),
        ("@pytest.mark.parametrize", "@pytest.mark.skip\n@pytest.mark.parametrize"),
        ('@pytest.mark.parametrize("code", ["SAVE10"])\n', ""),
        ("def test", "async def test"),
    ],
)
def test_the_python_hash_changes_with_any_token_or_decorator(old: str, new: str) -> None:
    changed = PY_TEST.replace(old, new)

    assert changed != PY_TEST
    assert digest("test_cart.py", changed) != digest("test_cart.py", PY_TEST)


def test_the_python_hash_tells_block_structure_apart() -> None:
    inside = "def test_x():\n    if a:\n        b()\n        c()\n"
    after = "def test_x():\n    if a:\n        b()\n    c()\n"

    assert digest("test_x.py", inside) != digest("test_x.py", after)


def test_the_python_hash_keeps_the_text_of_strings_with_escapes() -> None:
    source = 'def test_x():\n    assert text == "a\\n b {c}"\n    assert f"{a:>10} b" == d\n'

    assert digest("test_x.py", source) != digest("test_x.py", source.replace("\\n b", "\\n  b"))
    assert digest("test_x.py", source) != digest("test_x.py", source.replace("\\n b", "\\nb"))
    assert digest("test_x.py", source) != digest("test_x.py", source.replace(":>10", ":>11"))
    assert digest("test_x.py", source) != digest("test_x.py", source.replace("} b", "}  b"))
    assert digest("test_x.py", source) == digest("test_x.py", source.replace("{a:>10}", "{ a:>10}"))


def test_the_hash_is_pinned_so_stored_hashes_stay_valid() -> None:
    assert digest("a.test.ts", SPEC_A) == (
        "cd432b0e8fbb1827de8564d7dfce3f5b89cd8255849b947e4e8c8d17d146befb"
    )
    assert digest("test_cart.py", PY_TEST) == (
        "56d3e1fd9e8582279ad9a8270dfdeb0dfb31814495516c62be7ff0a51f15871e"
    )


def test_two_tests_of_one_file_hash_apart_and_each_is_found_by_its_place() -> None:
    source = (
        'it("a", () => {\n  expect(1).toBe(1);\n});\nit("a", () => {\n  expect(2).toBe(2);\n});\n'
    )
    first, second = ast_engine.tests("a.test.ts", source)

    assert first.full_name == second.full_name
    assert ast_engine.body_hash("a.test.ts", source, first) != ast_engine.body_hash(
        "a.test.ts", source, second
    )
    assert ast_engine.body_hash("a.test.ts", source, second) == digest(
        "a.test.ts", source.replace("expect(1).toBe(1)", "expect(3).toBe(3)"), 1
    )


def test_hashing_the_tests_of_a_file_one_by_one_reads_the_file_once(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    source = "".join(
        f'it("number {index}", () => {{\n  expect({index}).toBe(1);\n}});\n' for index in range(5)
    )
    counted: list[int] = []
    count = assertions.count

    def counting(parsed: syntax.Parsed, node: Node) -> int:
        counted.append(node.start_point.row)
        return count(parsed, node)

    monkeypatch.setattr(assertions, "count", counting)

    found = ast_engine.tests("once.test.ts", source)
    hashes = {ast_engine.body_hash("once.test.ts", source, case) for case in found}

    assert [case.assertions for case in found] == [1] * 5
    assert len(hashes) == 5
    assert counted == [0, 3, 6, 9, 12]


def test_a_test_from_another_source_is_refused() -> None:
    (case,) = ast_engine.tests("a.test.ts", SPEC_A)
    moved = replace(case, start_line=case.start_line + 1)

    with pytest.raises(ValueError, match=r"a\.test\.ts has no test 'Cart > S1 — applies discount'"):
        ast_engine.body_hash("a.test.ts", SPEC_A, moved)
    with pytest.raises(ValueError, match="on lines 2 to 5"):
        ast_engine.body_hash("a.test.ts", "const nothing = 1;\n", case)


def test_m2_non_test_skip_and_fixme_calls_in_body_do_not_flag_test() -> None:
    source = (
        'test("pagination", () => {\n'
        "  const rows = db.select().from(users).skip(10);\n"
        '  linter.fixme("x");\n'
        "  expect(rows).toBeDefined();\n"
        "});\n"
    )
    assert flags("query.test.ts", source) == {"pagination": (False, False)}


def test_m4_only_top_level_return_before_assertion_marks_skipped() -> None:
    js = (
        'test("trailing", () => { expect(1).toBe(1); return; });\n'
        'test("guard", () => { if (!ready) return; expect(1).toBe(1); });\n'
        'test("early-undef", () => { return undefined; expect(1).toBe(1); });\n'
        'test("early-zero", () => { return 0; expect(1).toBe(1); });\n'
    )
    assert flags("ret.test.ts", js) == {
        "trailing": (False, False),
        "guard": (False, False),
        "early-undef": (False, True),
        "early-zero": (False, True),
    }

    py = (
        "def test_trailing():\n    assert True\n    return\n"
        "def test_guard():\n    if not ready:\n        return\n    assert True\n"
        "def test_early_none():\n    return None\n    assert True\n"
    )
    assert flags("test_ret.py", py) == {
        "test_trailing": (False, False),
        "test_guard": (False, False),
        "test_early_none": (False, True),
    }


def test_m6_python_alias_importorskip_skiptest_dunder_test_and_module_if() -> None:
    assert flags(
        "test_alias.py",
        "import pytest as pt\nif True:\n    pt.skip('nope')\ndef test_a():\n    assert True\n",
    ) == {"test_a": (False, True)}
    imp_src = (
        "import pytest\nmod = pytest.importorskip('missing')\ndef test_b():\n    assert True\n"
    )
    assert flags("test_imp.py", imp_src) == {"test_b": (False, False)}
    assert len(ast_engine.conditional_skips("test_imp.py", imp_src)) == 1
    assert '"missing"' in ast_engine.conditional_skips("test_imp.py", imp_src)[0]
    assert flags(
        "test_ut.py",
        "import unittest\nraise unittest.SkipTest('no')\ndef test_c():\n    assert True\n",
    ) == {"test_c": (False, True)}
    assert flags(
        "test_off.py",
        "__test__ = False\ndef test_d():\n    assert True\n",
    ) == {"test_d": (False, True)}


def test_m6_js_options_destructured_playwright_annotations_fail_and_conditionals() -> None:
    source = (
        "const opts = { skip: true };\n"
        'test("opt-var", opts, () => { expect(1).toBe(1); });\n'
        'test("opt-spread", { ...opts }, () => { expect(1).toBe(1); });\n'
        'test("opt-short", { skip }, () => { expect(1).toBe(1); });\n'
        'test("destr", ({ skip }) => { skip(); expect(1).toBe(1); });\n'
        'test.fail("pw-fail", () => { expect(1).toBe(1); });\n'
        'cond && test("and-cond", () => { expect(1).toBe(1); });\n'
        'cond ? test("tern", () => { expect(1).toBe(1); }) : null;\n'
        'test.describe("pw-suite", () => {\n'
        "  test.fixme(true);\n"
        '  test("inside-pw", () => { expect(1).toBe(1); });\n'
        "});\n"
    )
    assert flags("m6.test.ts", source) == {
        "opt-var": (False, True),
        "opt-spread": (False, True),
        "opt-short": (False, True),
        "destr": (False, True),
        "pw-fail": (False, True),
        "and-cond": (False, True),
        "tern": (False, True),
        "pw-suite > inside-pw": (False, True),
    }


def test_n3_n4_n5_wrapped_returns_body_aliases_subscripts_and_hoisted_functions() -> None:
    js = (
        'test("if-true", () => { if (true) return; expect(1).toBe(1); });\n'
        'test("block-ret", () => { { return; } expect(1).toBe(1); });\n'
        'test("try-ret", () => { try { return; } finally {} expect(1).toBe(1); });\n'
        'test("alias-ctx", (ctx) => { const c = ctx; c.skip(); expect(1).toBe(1); });\n'
        'test("args0", function () { arguments[0].skip(); expect(1).toBe(1); });\n'
        'test("alias-test", () => { const T = test; T.skip(); expect(1).toBe(1); });\n'
        'test("sub-skip", (ctx) => { ctx["skip"](); expect(1).toBe(1); });\n'
        'test("destr-body", (ctx) => { const { skip } = ctx; skip(); expect(1).toBe(1); });\n'
        'test("hoisted", () => {\n'
        "  return run().then(verify);\n"
        "  function verify(r) { expect(r).toBe(1); }\n"
        "});\n"
    )
    assert flags("n345.test.ts", js) == {
        "if-true": (False, True),
        "block-ret": (False, True),
        "try-ret": (False, True),
        "alias-ctx": (False, True),
        "args0": (False, True),
        "alias-test": (False, True),
        "sub-skip": (False, True),
        "destr-body": (False, True),
        "hoisted": (False, False),
    }

    py = (
        "def test_if_true():\n    if True:\n        return\n    assert True\n"
        "def test_with_ret():\n    with ctx():\n        return\n    assert True\n"
        "def test_try_ret():\n    try:\n        return\n    finally:\n        pass\n"
        "    assert True\n"
    )
    assert flags("test_n3.py", py) == {
        "test_if_true": (False, True),
        "test_with_ret": (False, True),
        "test_try_ret": (False, True),
    }


def test_q1_q2_q3_q4_q6_structural_conditional_skip_keys_distinguish_bypasses() -> None:
    if_base = "if sys.platform == 'win32':\n    pytest.skip('r', allow_module_level=True)\n"
    if_else = if_base + "else:\n    pytest.skip('r', allow_module_level=True)\n"
    assert ast_engine.conditional_skips("t.py", if_base) != ast_engine.conditional_skips(
        "t.py", if_else
    )

    try_base = "try:\n    import x\nexcept ImportError:\n    pytest.skip('r')\n"
    try_else = try_base + "else:\n    pytest.skip('r')\n"
    assert ast_engine.conditional_skips("t.py", try_base) != ast_engine.conditional_skips(
        "t.py", try_else
    )

    assert ast_engine.conditional_skips(
        "t.py", "pytest.importorskip('numpy')\n"
    ) != ast_engine.conditional_skips("t.py", "pytest.importorskip('numpy', '999.0')\n")

    assert ast_engine.conditional_skips(
        "t.py", "if not os.environ.get('DATABASE_URL'):\n    pytest.skip('r')\n"
    ) != ast_engine.conditional_skips(
        "t.py", "if (not os.environ.get, 'DATABASE_URL'):\n    pytest.skip('r')\n"
    )
    assert ast_engine.conditional_skips(
        "t.py", "if not (A or B):\n    pytest.skip('r')\n"
    ) != ast_engine.conditional_skips("t.py", "if not A or B:\n    pytest.skip('r')\n")
    assert ast_engine.conditional_skips(
        "t.test.ts", "test.skip(!(a && b), 'r');\n"
    ) != ast_engine.conditional_skips("t.test.ts", "test.skip(!a && b, 'r');\n")

    nested = 'describe("a", () => { describe("b", () => { test.skip(cond); }); });\n'
    flat = 'describe("a > b", () => { test.skip(cond); });\n'
    assert ast_engine.conditional_skips("t.test.ts", nested) != ast_engine.conditional_skips(
        "t.test.ts", flat
    )


def test_s1_s2_nested_call_second_args_preserved_and_nested_defs_omitted() -> None:
    # S1: second string arg on nested calls inside a JS condition must not be dropped.
    assert ast_engine.conditional_skips(
        "t.test.ts",
        'test.skip(!fs.existsSync(path.join(__dirname, ".auth/user.json")), "needs auth");\n',
    ) != ast_engine.conditional_skips(
        "t.test.ts",
        'test.skip(!fs.existsSync(path.join(__dirname, ".auth/nope.json")), "needs auth");\n',
    )
    assert ast_engine.conditional_skips(
        "t.test.ts", 'test.skip(semver.lt(process.version, "18.0.0"));\n'
    ) != ast_engine.conditional_skips(
        "t.test.ts", 'test.skip(semver.lt(process.version, "999.0.0"));\n'
    )
    assert ast_engine.conditional_skips(
        "t.test.ts", 'test.skip(!Object.hasOwn(process.env, "DATABASE_URL"));\n'
    ) != ast_engine.conditional_skips(
        "t.test.ts", 'test.skip(!Object.hasOwn(process.env, "NOPE"));\n'
    )

    # S2: adding a test or editing a fixture inside an if/else-skip block keeps the same key.
    before = (
        "if HAS_DOCKER:\n"
        "    def test_a():\n"
        "        assert True\n"
        "else:\n"
        "    pytest.skip('no docker', allow_module_level=True)\n"
    )
    after = (
        "if HAS_DOCKER:\n"
        "    def test_a():\n"
        "        assert True\n"
        "    def test_b():\n"
        "        assert 1 + 1 == 2\n"
        "else:\n"
        "    pytest.skip('no docker', allow_module_level=True)\n"
    )
    assert ast_engine.conditional_skips("t.py", before) == ast_engine.conditional_skips(
        "t.py", after
    )
