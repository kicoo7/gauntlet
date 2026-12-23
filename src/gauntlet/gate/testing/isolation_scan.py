"""The calls of a test or test helper that read product source text or run `git`, for the
`test-isolation` check: a test that reads the code it tests, or asks git about it, sees every
mutant of that code without running it. Python is read with `ast` and JavaScript and TypeScript
with the syntax engine, so text that only stands inside a string literal is never a call.

A path is followed through the variables in scope, each read standing for the value last
given to the variable before it, `/`, `Path(...)`, `join(...)` and the literal text of a
template string; a command line only up to the first substitution not known. One that starts
at a temporary folder (`tmp_path`, `tmpdir()`, `repo.root`) or passes through a fixture or
sample folder is no product file, and neither is a test file or a test helper; git run in one
(`cwd`, `-C`) reads no product history."""

import ast
import re
from bisect import bisect_right
from collections import defaultdict
from collections.abc import Callable, Container, Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass, replace
from functools import partial
from itertools import takewhile
from pathlib import PurePosixPath

from tree_sitter import Node

from gauntlet.core.config import Config
from gauntlet.gate.ast_engine import syntax
from gauntlet.gate.ast_engine.complexity import is_function
from gauntlet.gate.ast_engine.syntax import Parsed, ParseError
from gauntlet.gate.gate_checks import is_test_support, matches_any

READS_SOURCE = "reads-source"
RUNS_GIT = "runs-git"
_FIXTURE_DIRS = frozenset(
    {"fixtures", "fixture", "__fixtures__", "samples", "sample", "testdata", "__snapshots__"}
)
_WORDS = re.compile(r"[A-Z]+(?![a-z])|[A-Z]?[a-z]+")
_TEMP_WORD = re.compile(r"(?:mk[ds]?|get)?te?mp(?:dir|file)?")
_REPO_ROOT = re.compile(r"(?:^|_)repo\.root\b", re.IGNORECASE)
_GIT_DIRS = frozenset({"-C", "--git-dir", "--work-tree"})
_PY_PROCESS = ("run", "call", "check_call", "check_output", "Popen", "getoutput", "getstatusoutput")
_PY_RUNNERS = frozenset({"os.system", "os.popen", *(f"subprocess.{name}" for name in _PY_PROCESS)})
_PY_SCOPES = (ast.Module, ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda, ast.ClassDef)
_JS_RUNNERS = frozenset({"exec", "execSync", "execFile", "execFileSync", "spawn", "spawnSync"})
_JS_NAMED = _JS_RUNNERS | {"execa", "execaSync", "Bun.spawn", "Bun.spawnSync"}
_PY_SOURCE = frozenset({"getsource", "getsourcelines", "getsourcefile"})
_PY_READS = frozenset({"read_text", "read_bytes", "open"})
_PY_CHAINED = frozenset({"joinpath", "resolve", "absolute"})
_PY_JOINS = frozenset({"Path", "PurePath", "PosixPath", "PurePosixPath", "join"})
_JS_READS = frozenset({"readFileSync", "readFile", "readTextFile", "readTextFileSync"})
_JS_JOINS = frozenset({"join", "resolve", "URL", "require"})
_JS_CALLS = frozenset({"call_expression", "new_expression"})
_JS_IMPORTS = frozenset({"import_clause", "namespace_import"})
type _Words = tuple[list[str], bool]
type _Point = tuple[int, int]
_NO_WORDS: _Words = ([], False)


@dataclass(frozen=True)
class Finding:
    """One call: `kind` is READS_SOURCE or RUNS_GIT, `line` the line the call starts on, and
    `target` the product file it reads, the `inspect` call, or `git` with its subcommand."""

    kind: str
    line: int
    target: str


@dataclass(frozen=True)
class _Path:
    """What is known of a path: its literal parts in order, whether it starts at a temporary
    folder, and how many of the parts come before the first piece not known of a template
    (`None`: all of them). A path built from something unknown has no parts for that piece."""

    parts: tuple[str, ...] = ()
    temp: bool = False
    lead: int | None = None

    @property
    def command(self) -> tuple[str, ...]:
        """The parts a command line is read from: those before a piece not known."""
        return self.parts[: self.lead]


def _joined(paths: Iterable[_Path]) -> _Path:
    """The paths one after the other; a temporary folder after a template's piece not known
    says nothing of where the path starts."""
    found = list(paths)
    known = list(takewhile(lambda path: path.lead is None, found))
    parts = tuple(part for path in found for part in path.parts)
    lead = None if known == found else len(_joined(known).parts) + len(found[len(known)].command)
    return _Path(parts, any(path.temp for path in found[: len(known) + 1]), lead)


def _opaque(text: str) -> _Path:
    """Something not known, starting at a temporary folder when one of the words of its names,
    split at `_` and at camel case, is such as `tmp`, `temp`, `tmpdir` or `mkdtemp`, or when it
    is `repo.root`: `template` and `attempt` hold no such word."""
    words = (word.lower() for word in _WORDS.findall(text))
    temp = any(_TEMP_WORD.fullmatch(word) for word in words) or _REPO_ROOT.search(text) is not None
    return _Path(temp=temp)


def _template(paths: Sequence[_Path]) -> _Path:
    """A string with substitutions: its text up to the first piece not known, then the literal
    text after it as a relative path, starting at a temporary folder when that piece or one
    before it does. A later piece says nothing of the folder `-C`, `--git-dir` or
    `--work-tree` names, and a command line ends at the piece not known."""
    known = len(list(takewhile(lambda path: path.parts and path.lead is None, paths)))
    head, after = _joined(paths[: known + 1]), _joined(paths[known + 1 :])
    tail = "".join((*head.parts[len(head.command) :], *after.parts)).lstrip("/")
    parts = tuple(text for text in ("".join(head.command), tail) if text)
    return _Path(parts, head.temp, len(parts) - 1 if tail else None)


def _words(paths: Iterable[_Path]) -> _Words:
    """The words of a command line given as one string or as a list, up to the first piece
    that is not literal text, and whether `-C`, `--git-dir` or `--work-tree` names a temporary
    folder there."""
    found: list[str] = []
    for path in paths:
        last = found[-1:]
        found += "".join(path.command).split()
        if path.temp and _GIT_DIRS & {word.rstrip("=") for word in [*last, *found[-1:]]}:
            return found, True
        if not path.command:
            break
    return found, False


def _git(first: Sequence[str], second: Sequence[str]) -> str | None:
    """`git` and its subcommand, when the command the two first arguments name runs git."""
    words = [*first, *second[:1]] if len(first) == 1 else list(first)
    if words and PurePosixPath(words[0]).name == "git":
        return " ".join(words[:2])
    return None


def _run(line: int, words: Iterable[_Words], cwd: _Path) -> Finding | None:
    """A git call, unless it runs in a temporary folder: its `cwd` or the folder of `-C`."""
    (first, temp), (second, more), *_ = [*words, _NO_WORDS, _NO_WORDS]
    target = _git(first, second)
    if target is None or temp or more or cwd.temp:
        return None
    return Finding(RUNS_GIT, line, target)


def _variable[K](
    names: Container[tuple[K, str]], scopes: Iterable[K], name: str
) -> tuple[K, str] | None:
    """The variable `name` stands for: the one of the innermost scope that has it."""
    return next(((scope, name) for scope in scopes if (scope, name) in names), None)


def _bindings[K, V](found: Iterable[tuple[K, _Point, V]]) -> dict[K, list[tuple[_Point, V]]]:
    """The values given to each variable, with where each assignment ends, in that order."""
    grouped: defaultdict[K, list[tuple[_Point, V]]] = defaultdict(list)
    for key, end, value in sorted(found, key=lambda item: item[1]):
        grouped[key].append((end, value))
    return dict(grouped)


def _latest[V](values: Sequence[tuple[_Point, V]], at: _Point) -> V:
    """The value last given before `at`; with none before it, as in a loop that sets the
    variable after it reads it, the last value given."""
    before = bisect_right(values, at, key=lambda item: item[0])
    return values[before - 1 if before else -1][1]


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


def _py_end(node: ast.stmt | ast.arg) -> _Point:
    return (node.end_lineno or node.lineno, node.end_col_offset or 0)


def _py_assigned(node: ast.AST) -> list[tuple[ast.stmt | ast.arg, ast.expr, ast.expr]]:
    if isinstance(node, ast.arg):
        return [(node, ast.Name(node.arg), ast.Name(node.arg))]
    if isinstance(node, ast.Assign):
        return [(node, target, node.value) for target in node.targets]
    if isinstance(node, ast.AnnAssign) and node.value is not None:
        return [(node, node.target, node.value)]
    return []


def _py_scopes(parents: Mapping[ast.AST, ast.AST], node: ast.AST) -> list[ast.AST]:
    """The scopes a name used at `node` is looked up in, innermost first. The body of a class
    is seen only by the code directly in it."""
    above = parents.get(node)
    if above is None:
        return []
    outer = _py_scopes(parents, above)
    if not isinstance(above, _PY_SCOPES):
        return outer
    return [above, *(scope for scope in outer if not isinstance(scope, ast.ClassDef))]


def _py_names(
    tree: ast.Module, parents: Mapping[ast.AST, ast.AST]
) -> dict[tuple[ast.AST, str], list[tuple[_Point, ast.expr]]]:
    """The values given to the variables of each scope; a parameter stands for itself."""
    found = (assigned for node in ast.walk(tree) for assigned in _py_assigned(node))
    return _bindings(
        ((_py_scopes(parents, node)[0], target.id), _py_end(node), value)
        for node, target, value in found
        if isinstance(target, ast.Name)
    )


def _py_imports(tree: ast.Module) -> dict[str, str]:
    """The dotted name of each module or name the file imports, by the name it uses."""
    found: dict[str, str] = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.Import | ast.ImportFrom):
            module = f"{node.module}." if isinstance(node, ast.ImportFrom) else ""
            found.update({alias.asname or alias.name: module + alias.name for alias in node.names})
    return found


def _py_name(func: ast.expr) -> str:
    if isinstance(func, ast.Name):
        return func.id
    return func.attr if isinstance(func, ast.Attribute) else ""


@dataclass(frozen=True)
class _PyScope:
    """The values given to the variables of each scope of a Python file, the node each node is
    in, the names the file imports, and the values already followed."""

    names: Mapping[tuple[ast.AST, str], Sequence[tuple[_Point, ast.expr]]]
    parents: Mapping[ast.AST, ast.AST]
    imports: Mapping[str, str]
    seen: frozenset[ast.expr] = frozenset()

    def resolved(self, node: ast.expr) -> tuple["_PyScope", ast.expr]:
        name = node.id if isinstance(node, ast.Name) else ""
        key = _variable(self.names, _py_scopes(self.parents, node), name)
        if key is None:
            return self, node
        value = _latest(self.names[key], (node.lineno, node.col_offset))
        if value in self.seen:
            return self, node
        return replace(self, seen=self.seen | {value}).resolved(value)

    def path(self, node: ast.expr) -> _Path:
        scope, node = self.resolved(node)
        if isinstance(node, ast.Constant):
            return _Path((node.value,)) if isinstance(node.value, str) else _Path()
        if isinstance(node, ast.JoinedStr):
            return scope.formatted(node)
        if isinstance(node, ast.BinOp):
            return _joined([scope.path(node.left), scope.path(node.right)])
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

    def formatted(self, node: ast.JoinedStr) -> _Path:
        pieces = (
            part.value if isinstance(part, ast.FormattedValue) else part for part in node.values
        )
        return _template([self.path(piece) for piece in pieces])

    def words(self, node: ast.expr) -> _Words:
        scope, node = self.resolved(node)
        items = node.elts if isinstance(node, ast.List | ast.Tuple) else [node]
        return _words(scope.path(item) for item in items)

    def command(self, call: ast.Call) -> list[_Words]:
        return [self.words(arg) for arg in call.args[:2]]

    def runs(self, call: ast.Call) -> bool:
        """Whether the call runs a command of `subprocess` or `os`, by any name imported."""
        head, dot, rest = ast.unparse(call.func).partition(".")
        return self.imports.get(head, head) + dot + rest in _PY_RUNNERS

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
    if scope.runs(call):
        return _run(call.lineno, scope.command(call), scope.cwd(call))
    return None


def _py_tree(path: str, source: str) -> ast.Module:
    try:
        return ast.parse(source, filename=path)
    except SyntaxError as error:
        raise ParseError(path, error.lineno or 1) from error


def _py_scope(tree: ast.Module) -> _PyScope:
    parents = {child: node for node in ast.walk(tree) for child in ast.iter_child_nodes(node)}
    return _PyScope(_py_names(tree, parents), parents, _py_imports(tree))


def _python(path: str, source: str, product: _Product) -> list[Finding]:
    tree = _py_tree(path, source)
    scope = _py_scope(tree)
    calls = (node for node in ast.walk(tree) if isinstance(node, ast.Call))
    found = [finding for call in calls if (finding := _py_finding(call, scope, product))]
    return sorted(found, key=lambda finding: finding.line)


def _js_scopes(parsed: Parsed, node: Node) -> Iterator[int]:
    """The blocks and functions a name used at `node` is looked up in, innermost first."""
    above = node.parent
    while above is not None:
        if above.type in ("program", "statement_block") or is_function(parsed, above):
            yield above.id
        above = above.parent


def _js_variable(node: Node) -> list[tuple[Node, Node]]:
    value = node.child_by_field_name("value")
    return [] if value is None else [(syntax.field(node, "name"), value)]


def _js_import(node: Node) -> list[tuple[Node, Node]]:
    """The default and namespace names of an import, each standing for the module."""
    source = syntax.field(node, "source")
    return [
        (name, source)
        for part in syntax.walk(node)
        if part.type in _JS_IMPORTS
        for name in part.named_children
        if name.type == "identifier"
    ]


def _js_renamed(node: Node, old: str, new: str) -> list[tuple[Node, Node]]:
    """A renamed import or destructured property, `{ execSync as run }` or `{ execSync: run }`:
    the new name stands for the name it renames."""
    alias = node.child_by_field_name(new)
    return [] if alias is None else [(alias, syntax.field(node, old))]


_JS_BINDS: Mapping[str, Callable[[Node], list[tuple[Node, Node]]]] = {
    "variable_declarator": _js_variable,
    "import_statement": _js_import,
    "import_specifier": partial(_js_renamed, old="name", new="alias"),
    "pair_pattern": partial(_js_renamed, old="key", new="value"),
}


def _js_assigned(node: Node) -> list[tuple[Node, Node]]:
    """The variable an assignment such as `p = ...` gives a new value."""
    if node.type != "assignment_expression":
        return []
    left = syntax.field(node, "left")
    return [(left, syntax.field(node, "right"))] if left.type == "identifier" else []


def _js_bound(parsed: Parsed, node: Node) -> list[tuple[Node, Node]]:
    """The names a node binds with their values; a parameter stands for itself."""
    if is_function(parsed, node):
        params = node.child_by_field_name("parameters") or syntax.field(node, "parameter")
        return [
            (name, name) for name in (params, *syntax.walk(params)) if name.type == "identifier"
        ]
    binds = _JS_BINDS.get(node.type)
    return [] if binds is None else binds(node)


def _js_key(parsed: Parsed, declared: Container[tuple[int, str]], name: Node) -> tuple[int, str]:
    """The variable `name` stands for: the one declared nearest, or one of its own block."""
    text = parsed.text(name)
    found = _variable(declared, _js_scopes(parsed, name), text)
    return found or (next(_js_scopes(parsed, name)), text)


def _js_found(
    nodes: Iterable[Node], find: Callable[[Node], list[tuple[Node, Node]]]
) -> list[tuple[Node, tuple[Node, Node]]]:
    """Each node with each (name, value) pair `find` gives for it."""
    return [(node, pair) for node in nodes for pair in find(node)]


def _js_names(parsed: Parsed) -> dict[tuple[int, str], list[tuple[_Point, Node]]]:
    """The values given to the variables of each block and function, by their declarations
    and by later assignments."""
    nodes = list(syntax.walk(parsed.root))
    bound = _js_found(nodes, partial(_js_bound, parsed))
    declared = {(next(_js_scopes(parsed, name)), parsed.text(name)) for _, (name, _) in bound}
    assigned = _js_found(nodes, _js_assigned)
    return _bindings(
        (_js_key(parsed, declared, name), node.end_point, value)
        for node, (name, value) in bound + assigned
    )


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


@dataclass(frozen=True)
class _JsScope:
    """The values given to the variables of each block and function of a JavaScript or
    TypeScript file, and the values already followed."""

    parsed: Parsed
    names: Mapping[tuple[int, str], Sequence[tuple[_Point, Node]]]
    seen: frozenset[int] = frozenset()

    def resolved(self, node: Node) -> tuple["_JsScope", Node]:
        name = self.parsed.text(node) if node.type == "identifier" else ""
        key = _variable(self.names, _js_scopes(self.parsed, node), name)
        if key is None:
            return self, node
        value = _latest(self.names[key], node.start_point)
        if value.id in self.seen:
            return self, node
        return replace(self, seen=self.seen | {value.id}).resolved(value)

    def path(self, node: Node) -> _Path:
        scope, node = self.resolved(node)
        if node.type in ("string", "template_string"):
            return scope.literal(node)
        if node.type == "binary_expression":
            return _joined(scope.path(side) for side in node.named_children)
        if node.type in _JS_CALLS:
            return scope.call(node)
        return _opaque(scope.parsed.text(node))

    def call(self, node: Node) -> _Path:
        if _js_callee(self.parsed, node)[0] in _JS_JOINS:
            return _joined(self.path(arg) for arg in _js_args(node))
        return _opaque(self.parsed.text(node))

    def literal(self, node: Node) -> _Path:
        """A string or template literal; escape sequences are left out."""
        pieces = (child for child in node.named_children if child.type != "escape_sequence")
        return _template(
            [
                self.path(piece.named_children[0])
                if piece.type == "template_substitution"
                else _Path((self.parsed.text(piece),))
                for piece in pieces
            ]
        )

    def words(self, node: Node) -> _Words:
        scope, node = self.resolved(node)
        items = node.named_children if node.type == "array" else [node]
        return _words(scope.path(item) for item in items)

    def command(self, args: Sequence[Node]) -> list[_Words]:
        return [self.words(arg) for arg in args[:2]]

    def runs(self, func: Node) -> bool:
        """Whether calling `func` runs a command: a runner by its name, by the name it renames
        or wrapped in `promisify(...)`, or one of the module `child_process`."""
        text = self.parsed.text(func)
        if func.type != "member_expression":
            scope, value = self.resolved(func)
            return text in _JS_NAMED or scope.wrapped(value)
        module = "".join(self.path(syntax.field(func, "object")).parts).removeprefix("node:")
        method = self.parsed.text(syntax.field(func, "property"))
        return text in _JS_NAMED or (module == "child_process" and method in _JS_RUNNERS)

    def wrapped(self, node: Node) -> bool:
        """Whether `node` is a runner by its name, or `promisify(...)` of a runner."""
        if node.type != "call_expression":
            return self.parsed.text(node) in _JS_NAMED
        args = _js_args(node)
        return _js_callee(self.parsed, node)[0] == "promisify" and bool(args) and self.runs(args[0])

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
    if scope.runs(syntax.field(call, "function")):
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
