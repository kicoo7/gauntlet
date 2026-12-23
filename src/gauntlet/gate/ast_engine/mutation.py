from collections.abc import Callable, Iterable, Iterator
from dataclasses import dataclass, field
from functools import cache
from typing import NamedTuple

from tree_sitter import Node

from gauntlet.gate.ast_engine import assertions
from gauntlet.gate.ast_engine.syntax import (
    Parsed,
    StrPath,
    first_line,
    last_line,
    parse,
    parses,
    walk,
)

_SWAPS = {
    ">=": ("comparison", ">"),
    ">": ("comparison", ">="),
    "<=": ("comparison", "<"),
    "<": ("comparison", "<="),
    "==": ("comparison", "!="),
    "!=": ("comparison", "=="),
    "===": ("comparison", "!=="),
    "!==": ("comparison", "==="),
    "&&": ("boolean", "||"),
    "||": ("boolean", "&&"),
    "and": ("boolean", "or"),
    "or": ("boolean", "and"),
    "+": ("arithmetic", "-"),
    "-": ("arithmetic", "+"),
    "*": ("arithmetic", "/"),
    "/": ("arithmetic", "*"),
}
_LITERALS = {"true": "false", "false": "true", "True": "False", "False": "True"}
_NEGATIONS = frozenset({"!", "not"})
_STATEMENT_WORDS = frozenset({"{", "function", "class", "async"})
_STATEMENT_HOLDERS = frozenset({"expression_statement", "arrow_function"})
_TEXT = frozenset({"string", "template_string", "concatenated_string"})
_SUMS = frozenset({"binary_expression", "binary_operator"})
_NEVER = frozenset({"ambient_declaration", "decorator"})


@dataclass(frozen=True)
class Mutant:
    """One small change to the source. `line` is the line of the changed code, `kind` the
    operator that made it (`comparison`, `boolean`, `arithmetic`, `literal`, `negation` or
    `return`), and `start` and `end` are the character offsets of `original` in the source.
    `expression` is the code the change is made in: the whole comparison, sum or condition for
    an operator, and `original` itself for the other kinds."""

    line: int
    kind: str
    original: str
    replacement: str
    start: int
    end: int
    source: str = field(repr=False)
    expression: str = field(repr=False)

    def apply(self) -> str:
        """The whole source with this one change made."""
        return self.source[: self.start] + self.replacement + self.source[self.end :]


class _Site(NamedTuple):
    start_byte: int
    end_byte: int
    line: int
    kind: str
    replacement: str
    within: Node


@cache
def _never(kind: str) -> bool:
    """Whether nodes of this type hold no code to mutate: everything the grammars name a
    type, `declare` statements and decorators."""
    return "type" in kind.split("_") or kind in _NEVER


def _joins_text(parsed: Parsed, node: Node) -> bool:
    """Whether the node is a `+` that joins text: one of its operands is a string literal or
    a sum that holds one."""
    pending = [node]
    while pending:
        current = pending.pop()
        if current.type in _TEXT:
            return True
        operator = current.child_by_field_name("operator")
        if current.type == "parenthesized_expression" or (
            current.type in _SUMS and operator is not None and parsed.text(operator) == "+"
        ):
            pending.extend(current.named_children)
    return False


def _operators(parsed: Parsed, node: Node) -> Iterator[_Site]:
    tokens = (*node.children_by_field_name("operator"), *node.children_by_field_name("operators"))
    for token in tokens:
        text = parsed.text(token)
        if text in _SWAPS and not _joins_text(parsed, node):
            kind, replacement = _SWAPS[text]
            yield _Site(
                token.start_byte, token.end_byte, first_line(token), kind, replacement, node
            )


def _negates(parsed: Parsed, node: Node) -> bool:
    return bool(node.children) and parsed.text(node.children[0]) in _NEGATIONS


def _leads(node: Node) -> bool:
    """Whether the node stands first in an expression statement or is the body of an arrow
    function, where JavaScript reads `{`, `function` and `class` as a statement."""
    current = node
    while True:
        parent = current.parent
        if parent is None or parent.type in _STATEMENT_HOLDERS:
            return parent is not None
        if parent.start_byte != current.start_byte:
            return False
        current = parent


def _starts_statement(parsed: Parsed, argument: Node) -> bool:
    first = argument
    while first.children:
        first = first.children[0]
    return parsed.text(first) in _STATEMENT_WORDS


def _negation(parsed: Parsed, node: Node) -> Iterator[_Site]:
    argument = node.child_by_field_name("argument")
    if argument is None or not _negates(parsed, node) or _negates(parsed, argument):
        return
    if _leads(node) and _starts_statement(parsed, argument):
        return
    before = parsed.data[max(node.start_byte - 1, 0) : node.start_byte]
    glue = " " if before.isalnum() or before in (b"_", b"$") else ""
    kept = glue + parsed.text(argument)
    yield _Site(node.start_byte, node.end_byte, first_line(node), "negation", kept, node)


def _literal(parsed: Parsed, node: Node) -> Iterator[_Site]:
    flipped = _LITERALS[parsed.text(node)]
    yield _Site(node.start_byte, node.end_byte, first_line(node), "literal", flipped, node)


def _return(parsed: Parsed, node: Node) -> Iterator[_Site]:
    value = next((child for child in node.named_children if not child.is_extra), None)
    nothing = "None" if parsed.python else "null"
    if value is not None and parsed.text(value) != nothing:
        before = parsed.data[max(value.start_byte - 1, 0) : value.start_byte]
        glue = " " if before.isalnum() or before in (b"_", b"$") else ""
        line = first_line(node)
        yield _Site(value.start_byte, value.end_byte, line, "return", glue + nothing, value)


_FINDERS: dict[str, Callable[[Parsed, Node], Iterator[_Site]]] = {
    "binary_expression": _operators,
    "binary_operator": _operators,
    "boolean_operator": _operators,
    "comparison_operator": _operators,
    "unary_expression": _negation,
    "not_operator": _negation,
    "true": _literal,
    "false": _literal,
    "return_statement": _return,
}


def _sites(parsed: Parsed, lines: frozenset[int]) -> list[_Site]:
    first, last = min(lines), max(lines)

    def out_of_reach(node: Node) -> bool:
        outside = last_line(node) < first or first_line(node) > last
        return outside or _never(node.type) or assertions.guards(parsed, node)

    found: list[_Site] = []
    for node in walk(parsed.root, out_of_reach):
        finder = _FINDERS.get(node.type)
        if finder is not None:
            found += [site for site in finder(parsed, node) if site.line in lines]
    return sorted(found, key=lambda site: site[:5])


def _mutant(parsed: Parsed, source: str, site: _Site) -> Mutant:
    return Mutant(
        line=site.line,
        kind=site.kind,
        original=parsed.between(site.start_byte, site.end_byte),
        replacement=site.replacement,
        start=parsed.offset(site.start_byte),
        end=parsed.offset(site.end_byte),
        source=source,
        expression=parsed.between(site.within.start_byte, site.within.end_byte),
    )


def mutants(path: StrPath, source: str, lines: Iterable[int]) -> list[Mutant]:
    """Every single change the operators below can make to code on the given lines, in source
    order. Each mutant changes one place and nothing else.

    - comparison: `>=` and `>` swap, `<=` and `<` swap, `==` and `!=` swap, `===` and `!==` swap
    - boolean: `&&` and `||` swap, `and` and `or` swap
    - arithmetic: `+` and `-` swap, `*` and `/` swap; a `+` that joins a string literal stays
    - literal: `true` and `false` swap
    - negation: `!x` and `not x` become `x`
    - return: a returned value becomes `null`, or `None` in Python

    Nothing is changed inside comments, the text of strings, type annotations, type-only
    declarations, generics, import and export lists, decorators or assertions. The code inside
    a template literal's `${...}` or an f-string's `{...}` is code and is mutated. A change
    that would leave a source that no longer parses is left out: `a+-b` turned into `a--b` in
    JavaScript, or a `!` taken away in front of `function`, `class` or `{` at the start of a
    statement.

    Raises ParseError when the source does not parse cleanly and UnsupportedFileError when no
    grammar fits the file's extension."""
    parsed = parse(path, source)
    wanted = frozenset(lines)
    if not wanted:
        return []
    found = (_mutant(parsed, source, site) for site in _sites(parsed, wanted))
    return [mutant for mutant in found if parses(parsed, mutant.apply())]
