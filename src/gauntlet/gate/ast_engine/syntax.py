import os
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from functools import cache, lru_cache
from pathlib import PurePosixPath

import tree_sitter_javascript
import tree_sitter_python
import tree_sitter_typescript
from tree_sitter import Language, Node, Parser, Tree

from gauntlet.gate.gate_checks import Result

type StrPath = str | os.PathLike[str]

_GRAMMAR_OF = {
    ".py": "python",
    ".js": "javascript",
    ".mjs": "javascript",
    ".cjs": "javascript",
    ".ts": "typescript",
    ".mts": "typescript",
    ".cts": "typescript",
    ".tsx": "tsx",
    ".jsx": "tsx",
}
_LOADERS: dict[str, Callable[[], object]] = {
    "python": tree_sitter_python.language,
    "javascript": tree_sitter_javascript.language,
    "typescript": tree_sitter_typescript.language_typescript,
    "tsx": tree_sitter_typescript.language_tsx,
}
_ENCODING = ("utf-8", "surrogatepass")

EXTENSIONS = tuple(_GRAMMAR_OF)


class SyntaxEngineError(Exception):
    """A file the syntax engine cannot analyse. `path` is the file as the caller named it."""

    def __init__(self, path: str, message: str) -> None:
        super().__init__(message)
        self.path = path


class ParseError(SyntaxEngineError):
    """The file does not parse cleanly. `line` is the line of its first syntax error."""

    def __init__(self, path: str, line: int) -> None:
        super().__init__(path, f"{path} does not parse: syntax error on line {line}")
        self.line = line


class UnsupportedFileError(SyntaxEngineError):
    """The file's extension belongs to no language the engine parses."""

    def __init__(self, path: str) -> None:
        known = ", ".join(EXTENSIONS)
        super().__init__(path, f"{path} is not a file the syntax engine parses ({known})")


@dataclass(frozen=True)
class Parsed:
    """One source file with its syntax tree. `python` tells the Python grammar from the
    JavaScript and TypeScript ones, whose node types are the same for everything used here."""

    path: str
    data: bytes
    tree: Tree
    python: bool

    @property
    def root(self) -> Node:
        return self.tree.root_node

    def between(self, start_byte: int, end_byte: int) -> str:
        return self.data[start_byte:end_byte].decode(*_ENCODING)

    def text(self, node: Node) -> str:
        return self.between(node.start_byte, node.end_byte)

    def offset(self, byte: int) -> int:
        """The index in the source text of the character that starts at `byte`."""
        return len(self.between(0, byte))


def _grammar(path: StrPath) -> str | None:
    return _GRAMMAR_OF.get(PurePosixPath(os.fspath(path)).suffix.lower())


def supported(path: StrPath) -> bool:
    """Whether the engine has a grammar for the file, going by its extension."""
    return _grammar(path) is not None


@cache
def _parser(grammar: str) -> Parser:
    return Parser(Language(_LOADERS[grammar]()))


@lru_cache(maxsize=16)
def _tree(grammar: str, source: str) -> tuple[bytes, Tree]:
    data = source.encode(*_ENCODING)
    return data, _parser(grammar).parse(data)


def _first_error(node: Node) -> Node:
    while True:
        broken = next((child for child in node.children if child.has_error), None)
        if broken is None or node.is_error:
            return node
        node = broken


def parse(path: StrPath, source: str) -> Parsed:
    """The syntax tree of `source`, parsed with the grammar the extension of `path` selects.
    The last trees are kept, so asking again for the same source costs nothing. Raises
    UnsupportedFileError for an extension without a grammar and ParseError when the tree holds
    an error or a missing node."""
    name = os.fspath(path)
    grammar = _grammar(name)
    if grammar is None:
        raise UnsupportedFileError(name)
    data, tree = _tree(grammar, source)
    if tree.root_node.has_error:
        raise ParseError(name, first_line(_first_error(tree.root_node)))
    return Parsed(name, data, tree, grammar == "python")


def parses(parsed: Parsed, source: str) -> bool:
    """Whether `source`, a changed version of the parsed file, still parses cleanly. Its tree
    is not kept."""
    parser = _parser(_grammar(parsed.path) or "")
    return not parser.parse(source.encode(*_ENCODING)).root_node.has_error


def first_line(node: Node) -> int:
    return node.start_point.row + 1


def last_line(node: Node) -> int:
    return node.end_point.row + 1


def walk(node: Node, skip: Callable[[Node], bool] | None = None) -> Iterator[Node]:
    """Every node below `node` in source order. A node that `skip` accepts is left out together
    with everything below it."""
    stack = node.children[::-1]
    while stack:
        current = stack.pop()
        if skip is not None and skip(current):
            continue
        yield current
        stack.extend(current.children[::-1])


def field(node: Node, name: str) -> Node:
    """The child in the field `name`, for a field the grammar always fills."""
    child = node.child_by_field_name(name)
    if child is None:
        raise LookupError(f"a {node.type} node without the field '{name}'")
    return child


def failed_check(name: str, error: SyntaxEngineError) -> Result:
    """The result of the check `name` for a file the engine could not analyse: the check fails
    and its detail names the file, with the line of the first syntax error when there is one."""
    return Result(name, "fail", str(error))
