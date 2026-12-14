from collections.abc import Callable, Iterator
from dataclasses import dataclass

from tree_sitter import Node

from gauntlet.ast_engine.syntax import Parsed, StrPath, field, first_line, parse, walk

_LITERALS = frozenset({"string", "template_string"})


@dataclass(frozen=True)
class Import:
    """One imported module as the source spells it. `names` are the names a Python
    `from ... import` statement takes from the module, `*` included."""

    specifier: str
    line: int
    names: tuple[str, ...] = ()


def _literal(parsed: Parsed, node: Node | None) -> str | None:
    """The text of a string literal, or None for anything whose value is not written out."""
    if node is None or node.type not in _LITERALS:
        return None
    if any(child.type == "template_substitution" for child in node.children):
        return None
    return parsed.text(node)[1:-1]


def _source(parsed: Parsed, node: Node) -> Iterator[Import]:
    holder = next((child for child in node.children if child.type == "import_require_clause"), node)
    specifier = _literal(parsed, holder.child_by_field_name("source"))
    if specifier is not None:
        yield Import(specifier, first_line(node))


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
        yield Import(specifier, first_line(node))


def _dotted(parsed: Parsed, node: Node) -> str:
    name = node.child_by_field_name("name") if node.type == "aliased_import" else node
    return parsed.text(name or node)


def _python_import(parsed: Parsed, node: Node) -> Iterator[Import]:
    for name in node.children_by_field_name("name"):
        yield Import(_dotted(parsed, name), first_line(node))


def _python_from(parsed: Parsed, node: Node) -> Iterator[Import]:
    module = node.child_by_field_name("module_name")
    names = [_dotted(parsed, name) for name in node.children_by_field_name("name")]
    if any(child.type == "wildcard_import" for child in node.children):
        names.append("*")
    specifier = "".join(parsed.text(module).split()) if module is not None else "__future__"
    yield Import(specifier, first_line(node), tuple(names))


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
