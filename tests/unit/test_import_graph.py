from itertools import pairwise

import pytest

from gauntlet.core.config import Layer
from gauntlet.gate import import_graph
from gauntlet.gate.import_graph import Tangle, Violation

RING = [("a", "b"), ("b", "c"), ("c", "a")]
PAIR = [("x", "y"), ("y", "x")]


def components(edges: list[tuple[str, str]]) -> list[list[str]]:
    return sorted(sorted(component) for component in import_graph.sccs(edges))


def test_a_graph_without_a_cycle_has_no_component() -> None:
    assert import_graph.sccs([]) == []
    assert components([("a", "b"), ("b", "c"), ("a", "c")]) == []


def test_each_cycle_is_one_component_of_its_files() -> None:
    edges = [*RING, *PAIR, ("c", "x"), ("y", "z"), ("q", "a")]

    assert components(edges) == [["a", "b", "c"], ["x", "y"]]


def test_two_cycles_that_share_a_file_are_one_component() -> None:
    assert components([*RING, ("c", "d"), ("d", "c")]) == [["a", "b", "c", "d"]]


def test_a_cycle_reached_through_a_later_import_of_a_visited_file_is_found() -> None:
    edges = [("a", "b"), ("a", "c"), ("c", "d"), ("d", "a"), ("b", "e")]

    assert components(edges) == [["a", "c", "d"]]


def test_an_import_of_a_finished_component_does_not_join_it() -> None:
    edges = [("a", "b"), ("b", "a"), ("c", "a"), ("c", "d"), ("d", "c")]

    assert components(edges) == [["a", "b"], ["c", "d"]]


def test_a_file_that_imports_itself_is_no_component_of_two_files() -> None:
    assert components([("a", "a"), ("a", "b")]) == []


def test_a_long_chain_of_imports_does_not_exhaust_the_stack() -> None:
    names = [f"file{number}" for number in range(5000)]
    chain = list(pairwise(names))

    assert import_graph.sccs(chain) == []
    assert import_graph.sccs([*chain, (names[-1], names[0])]) == [set(names)]


def test_the_tangle_edges_are_the_imports_inside_a_cycle_and_the_self_imports() -> None:
    edges = [*RING, ("c", "x"), *PAIR, ("y", "z"), ("s", "s"), ("b", "c")]

    assert import_graph.tangle_edges(edges) == [
        ("a", "b"),
        ("b", "c"),
        ("c", "a"),
        ("s", "s"),
        ("x", "y"),
        ("y", "x"),
    ]


def test_a_cycle_of_new_files_is_a_new_cycle() -> None:
    assert import_graph.new_tangles(PAIR, [], {"x", "y"}) == (
        [Tangle("x", "y", "a new cycle"), Tangle("y", "x", "a new cycle")],
        0,
    )


def test_one_changed_file_is_enough_for_a_new_cycle_to_count() -> None:
    bad, grown = import_graph.new_tangles(PAIR, [("x", "y")], {"y"})

    assert bad == [Tangle("y", "x", "a new cycle")]
    assert grown == 0


def test_a_cycle_that_touches_no_changed_file_is_left_alone() -> None:
    assert import_graph.new_tangles(PAIR, [], {"z"}) == ([], 0)
    assert import_graph.new_tangles(PAIR, [], set()) == ([], 0)


def test_a_cycle_the_base_commit_has_already_is_left_alone() -> None:
    assert import_graph.new_tangles([*RING, ("a", "z")], RING, {"a", "b", "c", "z"}) == ([], 0)


def test_an_import_that_only_grows_a_cycle_of_the_base_commit_is_counted_as_grown() -> None:
    now = [*RING, ("c", "d"), ("d", "a")]

    assert import_graph.new_tangles(now, RING, {"c", "d"}) == ([], 2)
    assert import_graph.new_tangles(now, RING, {"d"}) == ([], 2)


def test_a_cycle_that_joins_two_cycles_of_the_base_commit_fails() -> None:
    base = [*RING, *PAIR]
    now = [*base, ("a", "x"), ("y", "a")]

    assert import_graph.new_tangles(now, base, {"a"}) == (
        [
            Tangle("a", "x", "joins 2 cycles of the base commit"),
            Tangle("y", "a", "joins 2 cycles of the base commit"),
        ],
        0,
    )


def test_two_changed_files_of_a_cycle_that_now_import_each_other_fail() -> None:
    now = [*RING, ("b", "a")]

    assert import_graph.new_tangles(now, RING, {"a", "b"}) == (
        [Tangle("b", "a", "both files changed and import each other")],
        0,
    )
    assert import_graph.new_tangles(now, RING, {"b"}) == ([], 1)
    assert import_graph.new_tangles(now, RING, {"a"}) == ([], 1)


def test_a_new_self_import_fails_also_inside_a_cycle_of_the_base_commit() -> None:
    assert import_graph.new_tangles([("s", "s")], [], {"s"}) == (
        [Tangle("s", "s", "a self-import")],
        0,
    )
    assert import_graph.new_tangles([*RING, ("a", "a")], RING, {"a"}) == (
        [Tangle("a", "a", "a self-import")],
        0,
    )
    assert import_graph.new_tangles([("s", "s")], [("s", "s")], {"s"}) == ([], 0)
    assert import_graph.new_tangles([("s", "s")], [], {"t"}) == ([], 0)


def test_an_import_given_twice_counts_once() -> None:
    assert import_graph.new_tangles([*PAIR, *PAIR], [], {"x"})[0] == [
        Tangle("x", "y", "a new cycle"),
        Tangle("y", "x", "a new cycle"),
    ]
    assert import_graph.new_tangles([*RING, ("c", "d"), ("d", "a"), ("d", "a")], RING, {"d"}) == (
        [],
        2,
    )


UI_TO_DB = Layer(("src/ui/**",), ("src/db/**", "src/sql/*.ts"), "The UI asks the API.")
NO_TESTS = Layer(("src/**",), ("**/*.test.ts",), "Product code never imports a test.")
EDGES = [
    ("src/ui/list.ts", "src/db/client.ts"),
    ("src/ui/list.ts", "src/api/cart.ts"),
    ("src/api/cart.ts", "src/db/client.ts"),
    ("src/ui/deep/row.ts", "src/sql/rows.ts"),
    ("src/ui/row.ts", "src/sql/deep/rows.ts"),
    ("src/ui/row.ts", "src/ui/row.test.ts"),
]


def test_a_layer_forbids_the_imports_from_its_sources_to_its_targets() -> None:
    assert import_graph.rule_violations(EDGES, [UI_TO_DB]) == [
        Violation("src/ui/list.ts", "src/db/client.ts", "The UI asks the API."),
        Violation("src/ui/deep/row.ts", "src/sql/rows.ts", "The UI asks the API."),
    ]


def test_every_layer_is_checked_and_an_import_may_break_several() -> None:
    both = Layer(("src/ui/row.ts",), ("src/ui/*",), "A row stands alone.")

    assert import_graph.rule_violations(EDGES, [UI_TO_DB, NO_TESTS, both])[2:] == [
        Violation("src/ui/row.ts", "src/ui/row.test.ts", "Product code never imports a test."),
        Violation("src/ui/row.ts", "src/ui/row.test.ts", "A row stands alone."),
    ]


@pytest.mark.parametrize(
    ("only_from", "expected"),
    [
        (None, ["src/ui/list.ts", "src/ui/deep/row.ts"]),
        ({"src/ui/list.ts"}, ["src/ui/list.ts"]),
        ({"src/db/client.ts", "src/sql/rows.ts"}, []),
        (set[str](), []),
    ],
)
def test_only_the_imports_of_the_named_files_count(
    only_from: set[str] | None, expected: list[str]
) -> None:
    found = import_graph.rule_violations(EDGES, [UI_TO_DB], only_from)

    assert [violation.source for violation in found] == expected


def test_no_layer_forbids_nothing() -> None:
    assert import_graph.rule_violations(EDGES, []) == []
