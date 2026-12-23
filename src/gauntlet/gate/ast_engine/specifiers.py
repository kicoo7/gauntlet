from collections.abc import Callable, Iterator
from dataclasses import dataclass

from tree_sitter import Node

from gauntlet.gate.ast_engine.syntax import Parsed, StrPath, field, first_line, parse, walk

_LITERALS = frozenset({"string", "template_string"})
_TYPE_QUERIES = frozenset({"type_alias_declaration", "type_annotation", "interface_declaration"})
_SPECIFIERS = frozenset({"import_specifier", "export_specifier"})
_VALUE_CLAUSES = frozenset({"identifier", "namespace_import"})
_TYPE_GUARDS = frozenset({"TYPE_CHECKING", "typing.TYPE_CHECKING"})


@dataclass(frozen=True)
class Import:
    """One imported module as the source spells it. `names` are the names a Python
    `from ... import` statement takes from the module, `*` included, and `type_only` holds when
    the import runs only for type checking."""

    specifier: str
    line: int
    names: tuple[str, ...] = ()
    type_only: bool = False


def _literal(parsed: Parsed, node: Node | None) -> str | None:
    """The text of a string literal, or None for anything whose value is not written out."""
    if node is None or node.type not in _LITERALS:
        return None
    if any(child.type == "template_substitution" for child in node.children):
        return None
    return parsed.text(node)[1:-1]


def _has_type_token(node: Node) -> bool:
    return any(child.type == "type" for child in node.children)


def _inline_type_only(node: Node) -> bool:
    clause = next((child for child in node.children if child.type == "import_clause"), None)
    if clause is not None and any(child.type in _VALUE_CLAUSES for child in clause.children):
        return False
    specs = [inner for inner in walk(node) if inner.type in _SPECIFIERS]
    return bool(specs) and all(_has_type_token(spec) for spec in specs)


def _script_type_only(node: Node) -> bool:
    return _has_type_token(node) or _inline_type_only(node)


def _call_type_only(node: Node) -> bool:
    current = node.parent
    while current is not None:
        if current.type in _TYPE_QUERIES:
            return True
        current = current.parent
    return False


def _is_type_guard(parsed: Parsed, block: Node) -> bool:
    parent = block.parent
    if parent is None or parent.type != "if_statement":
        return False
    if parent.child_by_field_name("consequence") != block:
        return False
    condition = parent.child_by_field_name("condition")
    return condition is not None and parsed.text(condition).strip() in _TYPE_GUARDS


def _in_type_checking(parsed: Parsed, node: Node) -> bool:
    current = node.parent
    while current is not None:
        if current.type == "block" and _is_type_guard(parsed, current):
            return True
        current = current.parent
    return False


def _source(parsed: Parsed, node: Node) -> Iterator[Import]:
    holder = next((child for child in node.children if child.type == "import_require_clause"), node)
    specifier = _literal(parsed, holder.child_by_field_name("source"))
    if specifier is not None:
        yield Import(specifier, first_line(node), type_only=_script_type_only(node))


def _loads_module(parsed: Parsed, callee: Node) -> bool:
    return callee.type == "import" or (
        callee.type == "identifier" and parsed.text(callee) == "require"
    )


def _call(parsed: Parsed, node: Node) -> Iterator[Import]:
    arguments = [child for child in field(node, "arguments").named_children if not child.is_extra]
    if not arguments or not _loads_module(parsed, field(node, "function")):
        return
    specifier = _literal(parsed, arguments[0])
    if specifier is not None:
        yield Import(specifier, first_line(node), type_only=_call_type_only(node))


def _dotted(parsed: Parsed, node: Node) -> str:
    name = node.child_by_field_name("name") if node.type == "aliased_import" else node
    return parsed.text(name or node)


def _python_import(parsed: Parsed, node: Node) -> Iterator[Import]:
    type_only = _in_type_checking(parsed, node)
    for name in node.children_by_field_name("name"):
        yield Import(_dotted(parsed, name), first_line(node), type_only=type_only)


def _python_from(parsed: Parsed, node: Node) -> Iterator[Import]:
    module = node.child_by_field_name("module_name")
    names = [_dotted(parsed, name) for name in node.children_by_field_name("name")]
    if any(child.type == "wildcard_import" for child in node.children):
        names.append("*")
    specifier = "".join(parsed.text(module).split()) if module is not None else "__future__"
    type_only = _in_type_checking(parsed, node)
    yield Import(specifier, first_line(node), tuple(names), type_only=type_only)


_SCRIPT: dict[str, Callable[[Parsed, Node], Iterator[Import]]] = {
    "import_statement": _source,
    "export_statement": _source,
    "call_expression": _call,
}
_PYTHON: dict[str, Callable[[Parsed, Node], Iterator[Import]]] = {
    "import_statement": _python_import,
    "import_from_statement": _python_from,
    "future_import_statement": _python_from,
}


def of(parsed: Parsed) -> list[Import]:
    readers = _PYTHON if parsed.python else _SCRIPT
    found: list[Import] = []
    for node in walk(parsed.root):
        reader = readers.get(node.type)
        if reader is not None:
            found += reader(parsed, node)
    return found


def imports(path: StrPath, source: str) -> list[Import]:
    """The modules the source imports, anywhere in the file, in the order they are written.
    JavaScript and TypeScript: `import`, `export ... from`, `require("x")` and `import("x")`
    with a literal specifier. Python: `import x` and `from x import y`, where a relative
    module keeps its leading dots.

    Raises ParseError when the source does not parse cleanly and UnsupportedFileError when no
    grammar fits the file's extension."""
    return of(parse(path, source))
