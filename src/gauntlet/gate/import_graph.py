"""The import graph of a repository as (importing file, imported file) pairs: its cycles, the
cycles a change adds, and the imports a layer rule forbids."""

from collections.abc import Collection, Iterable, Sequence
from typing import NamedTuple

from gauntlet.core.config import Layer
from gauntlet.gate.gate_checks import matches_any

type Edge = tuple[str, str]

NEW_CYCLE = "a new cycle"
SELF_IMPORT = "a self-import"
BOTH_CHANGED = "both files changed and import each other"


class Tangle(NamedTuple):
    """One import that closes a cycle the base commit did not have, and why it counts."""

    source: str
    target: str
    why: str


class Violation(NamedTuple):
    """One import a layer rule forbids, with the rule's reason."""

    source: str
    target: str
    why: str


class _Search:
    """Tarjan's search for strongly connected components, without recursion, so that a long
    chain of imports cannot exhaust the stack."""

    def __init__(self, edges: Iterable[Edge]) -> None:
        self.targets: dict[str, list[str]] = {}
        for source, target in edges:
            self.targets.setdefault(source, []).append(target)
            self.targets.setdefault(target, [])
        self.index: dict[str, int] = {}
        self.low: dict[str, int] = {}
        self.stack: list[str] = []
        self.on_stack: set[str] = set()
        self.found: list[set[str]] = []

    def _enter(self, node: str) -> None:
        self.index[node] = self.low[node] = len(self.index)
        self.stack.append(node)
        self.on_stack.add(node)

    def _unvisited(self, node: str, start: int) -> int | None:
        """The position of the first import of `node`, from `start` on, that leads to a file
        not visited yet, or None when every one is visited."""
        for position in range(start, len(self.targets[node])):
            target = self.targets[node][position]
            if target not in self.index:
                return position
            if target in self.on_stack:
                self.low[node] = min(self.low[node], self.index[target])
        return None

    def _close(self, node: str) -> None:
        if self.low[node] != self.index[node]:
            return
        component: set[str] = set()
        while node not in component:
            member = self.stack.pop()
            self.on_stack.discard(member)
            component.add(member)
        if len(component) > 1:
            self.found.append(component)

    def visit(self, start: str) -> None:
        work = [(start, 0)]
        while work:
            node, position = work.pop()
            if position == 0:
                self._enter(node)
            unvisited = self._unvisited(node, position)
            if unvisited is not None:
                work += [(node, unvisited + 1), (self.targets[node][unvisited], 0)]
                continue
            self._close(node)
            if work:
                parent = work[-1][0]
                self.low[parent] = min(self.low[parent], self.low[node])


def sccs(edges: Iterable[Edge]) -> list[set[str]]:
    """The strongly connected components of two or more files: the sets of files that all
    reach each other through imports."""
    search = _Search(edges)
    for start in search.targets:
        if start not in search.index:
            search.visit(start)
    return search.found


def _component_of(components: Sequence[Collection[str]]) -> dict[str, int]:
    return {node: number for number, component in enumerate(components) for node in component}


def tangle_edges(edges: Iterable[Edge]) -> list[Edge]:
    """The imports that take part in a cycle, sorted: the ones between two files of one
    component, and every import of a file by itself."""
    pairs = set(edges)
    component = _component_of(sccs(sorted(pairs)))
    return sorted(
        (source, target)
        for source, target in pairs
        if source == target or (source in component and component.get(target) == component[source])
    )


def _why(edge: Edge, olds: Collection[int], changed: Collection[str], edges: set[Edge]) -> str:
    """Why a new import inside a cycle fails, or "" when it only grows a cycle the base commit
    had. `olds` are the cycles of the base commit that the files of its cycle were part of."""
    source, target = edge
    if not olds:
        return NEW_CYCLE
    if len(olds) > 1:
        return f"joins {len(olds)} cycles of the base commit"
    if source in changed and target in changed and (target, source) in edges:
        return BOTH_CHANGED
    return ""


def new_tangles(
    edges: Iterable[Edge], base_edges: Iterable[Edge], changed: Collection[str]
) -> tuple[list[Tangle], int]:
    """(the imports that fail, how many only grow a cycle the base commit had), among the
    imports that take part in a cycle now, are not among `base_edges` and touch a changed file.

    A repository whose base commit has one large cycle would otherwise fail every story that
    wires a file into it. An import fails when no file of its cycle was in a cycle on the base
    commit, when its cycle joins two or more of the base commit's, when both its files are
    changed and import each other, and when a file imports itself."""
    pairs = set(edges)
    base = set(base_edges)
    now = tangle_edges(pairs)
    base_component = _component_of(sccs(tangle_edges(base)))
    components = sccs(now)
    component = _component_of(components)
    bad: list[Tangle] = []
    grown = 0
    for source, target in now:
        if (source, target) in base or not {source, target} & set(changed):
            continue
        if source == target:
            bad.append(Tangle(source, target, SELF_IMPORT))
            continue
        members = components[component[source]]
        olds = {base_component[node] for node in members if node in base_component}
        why = _why((source, target), olds, changed, pairs)
        bad += [Tangle(source, target, why)] if why else []
        grown += not why
    return bad, grown


def rule_violations(
    edges: Iterable[Edge], layers: Sequence[Layer], only_from: Collection[str] | None = None
) -> list[Violation]:
    """The imports a layer rule forbids: from a file that matches one of its `from` globs to a
    file that matches one of its `notTo` globs. With `only_from`, only the imports of those
    files count."""
    rules = [(matches_any(rule.sources), matches_any(rule.not_to), rule.why) for rule in layers]
    return [
        Violation(source, target, why)
        for source, target in edges
        if only_from is None or source in only_from
        for from_matches, target_matches, why in rules
        if from_matches(source) and target_matches(target)
    ]
