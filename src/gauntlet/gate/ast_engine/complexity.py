from collections.abc import Callable
from dataclasses import dataclass, field

from tree_sitter import Node

from gauntlet.gate.ast_engine.syntax import Parsed, StrPath, first_line, last_line, parse, walk

ANONYMOUS = "(anonymous)"

_SCRIPT_FUNCTIONS = frozenset(
    {
        "function_declaration",
        "generator_function_declaration",
        "function_expression",
        "generator_function",
        "arrow_function",
        "method_definition",
    }
)
_PYTHON_FUNCTIONS = frozenset({"function_definition", "lambda"})
_CLASSES = frozenset(
    {"class_declaration", "abstract_class_declaration", "class", "class_definition"}
)
_FIELDS = frozenset({"public_field_definition", "field_definition"})
_BRANCHES = frozenset(
    {
        "if_statement",
        "elif_clause",
        "ternary_expression",
        "conditional_expression",
        "for_statement",
        "for_in_statement",
        "while_statement",
        "do_statement",
        "catch_clause",
        "except_clause",
        "boolean_operator",
        "for_in_clause",
        "if_clause",
    }
)
_SHORT_CIRCUITS = frozenset({"&&", "||", "??", "&&=", "||=", "??="})
_WRAPPERS = frozenset(
    {
        "parenthesized_expression",
        "as_expression",
        "satisfies_expression",
        "non_null_expression",
        "type_assertion",
        "keyword_argument",
    }
)
_NAMES = frozenset(
    {
        "identifier",
        "property_identifier",
        "private_property_identifier",
        "computed_property_name",
        "string",
        "number",
        "integer",
    }
)
_NAME_INSIDE = {
    "member_expression": "property",
    "attribute": "attribute",
    "call_expression": "function",
    "call": "function",
    "new_expression": "constructor",
}


@dataclass(frozen=True)
class Function:
    """One function, method, arrow function, function expression or lambda. The lines are those
    of the function itself, so a decorator or an `export` in front of it is not counted. A
    method is named `Class.method`, and a function without a name of its own after the
    variable, property or call it is assigned or passed to."""

    name: str
    start_line: int
    end_line: int
    complexity: int
    statement_line: int = field(default=0, compare=False)


def is_function(parsed: Parsed, node: Node) -> bool:
    kinds = _PYTHON_FUNCTIONS if parsed.python else _SCRIPT_FUNCTIONS
    return node.is_named and node.type in kinds


def _short_circuits(parsed: Parsed, node: Node) -> bool:
    operator = node.child_by_field_name("operator")
    return operator is not None and parsed.text(operator) in _SHORT_CIRCUITS


def _has_body(parsed: Parsed, node: Node) -> bool:
    return node.child_by_field_name("body") is not None


def _is_guarded_or_specific(parsed: Parsed, node: Node) -> bool:
    """A `case` of a Python `match` counts unless it is the catch-all `case _:`, which stands
    where `default:` stands in a `switch`."""
    patterns = [child for child in node.named_children if child.type == "case_pattern"]
    catch_all = len(patterns) == 1 and parsed.text(patterns[0]) == "_"
    return not catch_all or node.child_by_field_name("guard") is not None


_CONDITIONAL_BRANCHES: dict[str, Callable[[Parsed, Node], bool]] = {
    "binary_expression": _short_circuits,
    "augmented_assignment_expression": _short_circuits,
    "switch_case": _has_body,
    "case_clause": _is_guarded_or_specific,
}


def _branches(parsed: Parsed, node: Node) -> bool:
    if node.type in _BRANCHES:
        return True
    decide = _CONDITIONAL_BRANCHES.get(node.type)
    return decide is not None and decide(parsed, node)


def _complexity(parsed: Parsed, function: Node) -> int:
    inside = walk(function, lambda node: is_function(parsed, node))
    return 1 + sum(_branches(parsed, node) for node in inside)


def _key(parsed: Parsed, node: Node) -> str:
    text = parsed.text(node)
    return text.strip("\"'`") if node.type == "string" else text


def _last_name(parsed: Parsed, node: Node | None) -> str | None:
    while node is not None and node.type in _NAME_INSIDE:
        node = node.child_by_field_name(_NAME_INSIDE[node.type])
    return _key(parsed, node) if node is not None and node.type in _NAMES else None


def _holder(node: Node) -> Node | None:
    parent = node.parent
    while parent is not None and parent.type in _WRAPPERS:
        parent = parent.parent
    return parent


def _named_by(name: str) -> Callable[[Parsed, Node], str | None]:
    return lambda parsed, holder: _last_name(parsed, holder.child_by_field_name(name))


def _callee(parsed: Parsed, arguments: Node) -> str | None:
    return _last_name(parsed, arguments.parent)


def _attribute(parsed: Parsed, expression: Node) -> str | None:
    attribute = expression.parent
    if attribute is None or attribute.type != "jsx_attribute":
        return None
    return _last_name(parsed, attribute.named_children[0])


_NAMERS: dict[str, Callable[[Parsed, Node], str | None]] = {
    "variable_declarator": _named_by("name"),
    "assignment_expression": _named_by("left"),
    "assignment": _named_by("left"),
    "pair": _named_by("key"),
    "public_field_definition": _named_by("name"),
    "field_definition": _named_by("property"),
    "arguments": _callee,
    "argument_list": _callee,
    "jsx_expression": _attribute,
}


def _given_name(parsed: Parsed, node: Node) -> str | None:
    holder = _holder(node)
    namer = _NAMERS.get(holder.type) if holder is not None else None
    return namer(parsed, holder) if namer is not None and holder is not None else None


def _member(node: Node) -> Node | None:
    """The node that would sit in a class body if `node` is a method or a function kept in a
    class field."""
    holder = _holder(node)
    if holder is not None and holder.type in (*_FIELDS, "decorated_definition"):
        return holder
    return node if node.type in ("method_definition", "function_definition") else None


def _class_of(parsed: Parsed, node: Node) -> str | None:
    member = _member(node)
    body = member.parent if member is not None else None
    owner = body.parent if body is not None and body.type in ("class_body", "block") else None
    if owner is None or owner.type not in _CLASSES:
        return None
    own = owner.child_by_field_name("name")
    return parsed.text(own) if own is not None else _given_name(parsed, owner) or ANONYMOUS


def _name(parsed: Parsed, node: Node) -> str:
    own = node.child_by_field_name("name")
    name = _key(parsed, own) if own is not None else _given_name(parsed, node) or ANONYMOUS
    owner = _class_of(parsed, node)
    return f"{owner}.{name}" if owner else name


_BLOCKS = frozenset({"module", "program", "block", "statement_block"})


def _statement_line(node: Node) -> int:
    cur = node
    while cur.parent is not None and cur.parent.type not in _BLOCKS:
        cur = cur.parent
    return first_line(cur)


def functions(path: StrPath, source: str) -> list[Function]:
    """Every function in the source, in the order they start, with its McCabe complexity: 1,
    plus one for each `if`, `elif`, conditional expression, loop, `case` with a body, `catch` or
    `except`, short-circuit operator (`&&`, `||`, `??`, `and`, `or`) and each `for` and `if` of
    a comprehension. Optional chaining does not count. A function inside another one is an
    entry of its own and adds nothing to the one around it.

    Raises ParseError when the source does not parse cleanly and UnsupportedFileError when no
    grammar fits the file's extension."""
    parsed = parse(path, source)
    return [
        Function(
            _name(parsed, node),
            first_line(node),
            last_line(node),
            _complexity(parsed, node),
            _statement_line(node),
        )
        for node in walk(parsed.root)
        if is_function(parsed, node)
    ]
