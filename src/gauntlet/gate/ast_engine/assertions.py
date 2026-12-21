from functools import lru_cache

from tree_sitter import Node

from gauntlet.gate.ast_engine.syntax import Parsed, field, walk

_ROOTS = frozenset({"expect", "assert"})
_CHAIN = {"call_expression": "function", "member_expression": "object"}
_PYTEST_ASSERTION_NAMES = frozenset({"raises", "warns", "deprecated_call"})
_PYTEST_ASSERTION_CALLS = frozenset(f"pytest.{name}" for name in _PYTEST_ASSERTION_NAMES)


def _bound_pair(parsed: Parsed, item: Node) -> tuple[str, str]:
    if item.type == "aliased_import":
        return parsed.text(field(item, "name")), parsed.text(field(item, "alias"))
    text = parsed.text(item)
    return text, text


def _from_module(parsed: Parsed, node: Node, module: str) -> bool:
    source = node.child_by_field_name("module_name")
    return (
        node.type == "import_from_statement"
        and source is not None
        and parsed.text(source) == module
    )


def _assigned_alias(parsed: Parsed, node: Node, known: set[str]) -> str | None:
    left, right = node.child_by_field_name("left"), node.child_by_field_name("right")
    if node.type != "assignment" or left is None or right is None or left.type != "identifier":
        return None
    return parsed.text(left) if parsed.text(right) in known else None


def _module_aliases(parsed: Parsed, node: Node, module: str) -> list[str]:
    if node.type != "import_statement":
        return []
    return [
        parsed.text(field(item, "alias"))
        for item in node.children_by_field_name("name")
        if item.type == "aliased_import" and parsed.text(field(item, "name")) == module
    ]


def python_callables(
    parsed: Parsed, module: str, names: frozenset[str], base: frozenset[str]
) -> frozenset[str]:
    """`base` plus any local names bound in `parsed` by `import <module> as <alias>`,
    `from <module> import <name>` or by assigning one of the known callables to a variable."""
    known = set(base)
    for node in walk(parsed.root):
        if _from_module(parsed, node, module):
            pairs = (_bound_pair(parsed, item) for item in node.children_by_field_name("name"))
            known.update(local for original, local in pairs if original in names)
        elif aliases := _module_aliases(parsed, node, module):
            known.update(f"{alias}.{name}" for alias in aliases for name in names)
        elif alias := _assigned_alias(parsed, node, known):
            known.add(alias)
    return frozenset(known)


@lru_cache(maxsize=16)
def _python_assertions(parsed: Parsed) -> frozenset[str]:
    return python_callables(parsed, "pytest", _PYTEST_ASSERTION_NAMES, _PYTEST_ASSERTION_CALLS)


def _chain_root(parsed: Parsed, node: Node) -> str | None:
    """The name a chain of calls and property reads starts from: `expect` for
    `expect(a).not.toBe(b)`."""
    current: Node | None = node
    while current is not None and current.type in _CHAIN:
        current = current.child_by_field_name(_CHAIN[current.type])
    if current is None or current.type != "identifier":
        return None
    return parsed.text(current)


def _starts_chain(parsed: Parsed, node: Node) -> bool:
    """Whether the call is the first of an assertion: `expect(a)` or `expect.soft(a)` with a
    matcher after it, `assert(a)` or `assert.equal(a, b)`."""
    if node.type != "call_expression":
        return False
    callee = field(node, "function")
    while callee.type == "member_expression":
        callee = field(callee, "object")
    name = parsed.text(callee) if callee.type == "identifier" else ""
    parent = node.parent
    matched = parent is not None and parent.type == "member_expression"
    return name == "assert" or (name == "expect" and matched)


def _python(parsed: Parsed, node: Node) -> bool:
    if node.type == "assert_statement":
        return True
    if node.type != "call":
        return False
    callee = parsed.text(field(node, "function"))
    return callee in _python_assertions(parsed) or callee.startswith("self.assert")


def guards(parsed: Parsed, node: Node) -> bool:
    """Whether the node is an assertion or part of one: an `assert` statement, a `self.assert*`
    or `pytest.raises` call, or a call in an `expect(...)` or `assert(...)` chain."""
    if parsed.python:
        return _python(parsed, node)
    return node.type == "call_expression" and _chain_root(parsed, node) in _ROOTS


def count(parsed: Parsed, node: Node) -> int:
    """How many assertions the code below `node` makes. A chain such as
    `expect(a).not.toBe(b)` is one, and an `expect(a)` without a matcher is none."""
    counts = _python if parsed.python else _starts_chain
    return sum(counts(parsed, inner) for inner in walk(node))
