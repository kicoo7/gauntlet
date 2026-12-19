"""The calls of a test or test helper that read product source text or run `git`, for the
`test-isolation` check: a test that reads the code it tests, or asks git about it, sees every
mutant of that code without running it. Python is read with `ast` and JavaScript and TypeScript
with the syntax engine, so text that only stands inside a string literal is never a call.

A path is followed through the variables of the file, `/`, `Path(...)` and `join(...)`. One
that starts at a temporary folder (`tmp_path`, `tmpdir()`, `repo.root`) or passes through a
fixture or sample folder is no product file, and neither is a test file or a test helper."""

import ast
import re
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import PurePosixPath

from tree_sitter import Node

from gauntlet.ast_engine import syntax
from gauntlet.ast_engine.syntax import Parsed, ParseError
from gauntlet.config import Config
from gauntlet.gate_checks import is_test_support, matches_any

READS_SOURCE = "reads-source"
RUNS_GIT = "runs-git"
_FIXTURE_DIRS = frozenset(
    {"fixtures", "fixture", "__fixtures__", "samples", "sample", "testdata", "__snapshots__"}
)
_TEMP = re.compile(r"tmp|temp|(?:^|_)repo\.root\b", re.IGNORECASE)
_GIT_RUNNERS = frozenset(
    {
        "run",
        "call",
        "check_call",
        "check_output",
        "Popen",
        "system",
        "popen",
        "getoutput",
        "getstatusoutput",
        "exec",
        "execSync",
        "execFile",
        "execFileSync",
        "spawn",
        "spawnSync",
        "execa",
        "execaSync",
    }
)
_PY_SOURCE = frozenset({"getsource", "getsourcelines", "getsourcefile"})
_PY_READS = frozenset({"read_text", "read_bytes", "open"})
_PY_CHAINED = frozenset({"joinpath", "resolve", "absolute"})
_PY_JOINS = frozenset({"Path", "PurePath", "PosixPath", "PurePosixPath", "join"})
_JS_READS = frozenset({"readFileSync", "readFile", "readTextFile", "readTextFileSync"})
_JS_JOINS = frozenset({"join", "resolve", "URL"})
_JS_CALLS = frozenset({"call_expression", "new_expression"})


@dataclass(frozen=True)
class Finding:
    """One call: `kind` is READS_SOURCE or RUNS_GIT, `line` the line the call starts on, and
    `target` the product file it reads, the `inspect` call, or `git` with its subcommand."""

    kind: str
    line: int
    target: str


@dataclass(frozen=True)
class _Path:
    """What is known of a path: its literal parts in order, and whether it starts at a
    temporary folder. A path built from something unknown has no parts for that piece."""

    parts: tuple[str, ...] = ()
    temp: bool = False


def _joined(paths: Iterable[_Path]) -> _Path:
    found = list(paths)
    parts = tuple(part for path in found for part in path.parts)
    return _Path(parts, any(path.temp for path in found))


def _opaque(text: str) -> _Path:
    return _Path(temp=_TEMP.search(text) is not None)


def _words(paths: Iterable[_Path]) -> list[str]:
    """The words of a command line given as one string or as a list, up to the first piece
    that is not literal text."""
    found: list[str] = []
    for path in paths:
        if not path.parts:
            break
        found += "".join(path.parts).split()
    return found


def _git(first: Sequence[str], second: Sequence[str]) -> str | None:
    """`git` and its subcommand, when the command the two first arguments name runs git."""
    words = [*first, *second[:1]] if len(first) == 1 else list(first)
    if words and PurePosixPath(words[0]).name == "git":
        return " ".join(words[:2])
    return None


def _run(line: int, target: str | None, cwd: _Path) -> Finding | None:
    """A git call, unless it runs in a temporary folder."""
    if target is None or cwd.temp:
        return None
    return Finding(RUNS_GIT, line, target)


def _in_fixtures(path: PurePosixPath) -> bool:
    return any(part.lower() in _FIXTURE_DIRS for part in path.parts[:-1])


@dataclass(frozen=True)
class _Product:
    """Which paths are product source files: `exts` are the source extensions and `is_test`
    tells test files."""

    exts: frozenset[str]
    is_test: Callable[[str], bool]

    def read(self, line: int, path: _Path) -> Finding | None:
        pure = PurePosixPath(*path.parts)
        if path.temp or pure.suffix not in self.exts or _in_fixtures(pure):
            return None
        name = pure.as_posix()
        if is_test_support(name) or self.is_test(name):
            return None
        return Finding(READS_SOURCE, line, name)


def _py_assigned(node: ast.AST) -> list[tuple[ast.expr, ast.expr]]:
    if isinstance(node, ast.Assign):
        return [(target, node.value) for target in node.targets]
    if isinstance(node, ast.AnnAssign) and node.value is not None:
        return [(node.target, node.value)]
    return []


def _py_names(tree: ast.Module) -> dict[str, ast.expr]:
    pairs = (pair for node in ast.walk(tree) for pair in _py_assigned(node))
    return {target.id: value for target, value in pairs if isinstance(target, ast.Name)}


def _py_name(func: ast.expr) -> str:
    if isinstance(func, ast.Name):
        return func.id
    return func.attr if isinstance(func, ast.Attribute) else ""


@dataclass(frozen=True)
class _PyScope:
    """The variables of a Python file, and those already followed to reach a value."""

    names: Mapping[str, ast.expr]
    seen: frozenset[str] = frozenset()

    def resolved(self, node: ast.expr) -> tuple["_PyScope", ast.expr]:
        name = node.id if isinstance(node, ast.Name) else ""
        if name in self.names and name not in self.seen:
            return _PyScope(self.names, self.seen | {name}).resolved(self.names[name])
        return self, node

    def path(self, node: ast.expr) -> _Path:
        scope, node = self.resolved(node)
        if isinstance(node, ast.Constant):
            return _Path((node.value,)) if isinstance(node.value, str) else _Path()
        if isinstance(node, ast.BinOp):
            return _joined(scope.path(side) for side in (node.left, node.right))
        if isinstance(node, ast.Call):
            return scope.call(node)
        return _opaque(ast.unparse(node))

    def call(self, node: ast.Call) -> _Path:
        func, args = node.func, [self.path(arg) for arg in node.args]
        if isinstance(func, ast.Attribute) and func.attr in _PY_CHAINED:
            return _joined([self.path(func.value), *args])
        if _py_name(func) in _PY_JOINS:
            return _joined(args)
        return _opaque(ast.unparse(node))

    def words(self, node: ast.expr) -> list[str]:
        scope, node = self.resolved(node)
        items = node.elts if isinstance(node, ast.List | ast.Tuple) else [node]
        return _words(scope.path(item) for item in items)

    def command(self, call: ast.Call) -> str | None:
        first, second, *_ = [*(self.words(arg) for arg in call.args[:2]), [], []]
        return _git(first, second)

    def cwd(self, call: ast.Call) -> _Path:
        found = next((word.value for word in call.keywords if word.arg == "cwd"), None)
        return _Path() if found is None else self.path(found)


def _py_read(call: ast.Call) -> ast.expr | None:
    """The path a Python call reads the text of, if it is `open(path)` or `path.read_text()`."""
    func = call.func
    if isinstance(func, ast.Attribute) and func.attr in _PY_READS:
        return func.value
    if isinstance(func, ast.Name) and func.id == "open" and call.args:
        return call.args[0]
    return None


def _py_finding(call: ast.Call, scope: _PyScope, product: _Product) -> Finding | None:
    name = _py_name(call.func)
    if name in _PY_SOURCE:
        return Finding(READS_SOURCE, call.lineno, ast.unparse(call))
    read = _py_read(call)
    if read is not None:
        return product.read(call.lineno, scope.path(read))
    if name in _GIT_RUNNERS and call.args:
        return _run(call.lineno, scope.command(call), scope.cwd(call))
    return None


def _py_tree(path: str, source: str) -> ast.Module:
    try:
        return ast.parse(source, filename=path)
    except SyntaxError as error:
        raise ParseError(path, error.lineno or 1) from error


def _python(path: str, source: str, product: _Product) -> list[Finding]:
    tree = _py_tree(path, source)
    scope = _PyScope(_py_names(tree))
    calls = (node for node in ast.walk(tree) if isinstance(node, ast.Call))
    found = [finding for call in calls if (finding := _py_finding(call, scope, product))]
    return sorted(found, key=lambda finding: finding.line)


def _js_names(parsed: Parsed) -> dict[str, Node]:
    found: dict[str, Node] = {}
    for node in syntax.walk(parsed.root):
        name, value = node.child_by_field_name("name"), node.child_by_field_name("value")
        if node.type == "variable_declarator" and name is not None and value is not None:
            found[parsed.text(name)] = value
    return found


def _js_args(call: Node) -> list[Node]:
    args = call.child_by_field_name("arguments")
    named = args.named_children if args is not None else []
    return [arg for arg in named if arg.type != "comment"]


def _js_callee(parsed: Parsed, call: Node) -> tuple[str, str]:
    """(the name of the called function or method, the whole callee as written)."""
    func = call.child_by_field_name("function") or syntax.field(call, "constructor")
    name = func.child_by_field_name("property") if func.type == "member_expression" else func
    return parsed.text(name or func), parsed.text(func)


def _js_pairs(args: Sequence[Node]) -> list[Node]:
    objects = (arg for arg in args if arg.type == "object")
    return [pair for found in objects for pair in found.named_children if pair.type == "pair"]


def _js_literal(parsed: Parsed, node: Node) -> _Path:
    if any(child.type == "template_substitution" for child in node.named_children):
        return _Path()
    fragments = (child for child in node.named_children if child.type == "string_fragment")
    return _Path(("".join(parsed.text(child) for child in fragments),))


@dataclass(frozen=True)
class _JsScope:
    """The variables of a JavaScript or TypeScript file, and those already followed."""

    parsed: Parsed
    names: Mapping[str, Node]
    seen: frozenset[str] = frozenset()

    def resolved(self, node: Node) -> tuple["_JsScope", Node]:
        name = self.parsed.text(node) if node.type == "identifier" else ""
        if name in self.names and name not in self.seen:
            scope = _JsScope(self.parsed, self.names, self.seen | {name})
            return scope.resolved(self.names[name])
        return self, node

    def path(self, node: Node) -> _Path:
        scope, node = self.resolved(node)
        if node.type in ("string", "template_string"):
            return _js_literal(scope.parsed, node)
        if node.type == "binary_expression":
            return _joined(scope.path(side) for side in node.named_children)
        if node.type in _JS_CALLS:
            return scope.call(node)
        return _opaque(scope.parsed.text(node))

    def call(self, node: Node) -> _Path:
        if _js_callee(self.parsed, node)[0] in _JS_JOINS:
            return _joined(self.path(arg) for arg in _js_args(node))
        return _opaque(self.parsed.text(node))

    def words(self, node: Node) -> list[str]:
        scope, node = self.resolved(node)
        items = node.named_children if node.type == "array" else [node]
        return _words(scope.path(item) for item in items)

    def command(self, args: Sequence[Node]) -> str | None:
        first, second, *_ = [*(self.words(arg) for arg in args[:2]), [], []]
        return _git(first, second)

    def cwd(self, args: Sequence[Node]) -> _Path:
        pairs = _js_pairs(args)
        keys = (pair for pair in pairs if self.parsed.text(syntax.field(pair, "key")) == "cwd")
        found = next(keys, None)
        return _Path() if found is None else self.path(syntax.field(found, "value"))


def _js_finding(call: Node, scope: _JsScope, product: _Product) -> Finding | None:
    name, callee = _js_callee(scope.parsed, call)
    args, line = _js_args(call), syntax.first_line(call)
    if not args:
        return None
    if name in _JS_READS or callee == "Bun.file":
        return product.read(line, scope.path(args[0]))
    if name in _GIT_RUNNERS:
        return _run(line, scope.command(args), scope.cwd(args))
    return None


def _script(path: str, source: str, product: _Product) -> list[Finding]:
    parsed = syntax.parse(path, source)
    scope = _JsScope(parsed, _js_names(parsed))
    calls = (node for node in syntax.walk(parsed.root) if node.type == "call_expression")
    return [finding for call in calls if (finding := _js_finding(call, scope, product))]


def scan(path: str, source: str, settings: Config) -> list[Finding]:
    """The calls of the test or test helper `path`, whose text is `source`, that read product
    source text or run git, in line order. Raises ParseError for a file that does not parse."""
    product = _Product(frozenset(settings.source_exts), matches_any(settings.test_globs))
    if PurePosixPath(path).suffix == ".py":
        return _python(path, source, product)
    return _script(path, source, product)
