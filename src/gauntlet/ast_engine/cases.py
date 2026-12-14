import hashlib
import re
from collections.abc import Mapping
from dataclasses import dataclass, replace
from functools import lru_cache

from tree_sitter import Node

from gauntlet.ast_engine import assertions
from gauntlet.ast_engine.syntax import Parsed, StrPath, field, first_line, last_line, parse, walk

_TESTS = frozenset({"it", "test", "fit", "xit", "xtest"})
_SUITES = frozenset({"describe", "fdescribe", "xdescribe"})
_FOCUSED = frozenset({"fit", "fdescribe", "only"})
_SKIPPED = frozenset(
    {"xit", "xtest", "xdescribe", "skip", "todo", "skipIf", "runIf", "fails", "failing", "fixme"}
)
_TABLES = frozenset({"each", "for", "skipIf", "runIf"})
_MODIFIERS = (
    _FOCUSED
    | _SKIPPED
    | _TABLES
    | frozenset({"concurrent", "serial", "shuffle", "sequential", "parallel", "describe"})
)
_CHAIN = {"call_expression": "function", "member_expression": "object"}
_TITLE_LITERALS = frozenset({"string", "template_string"})
_ESCAPE = re.compile(r"\\(u[0-9a-fA-F]{4}|x[0-9a-fA-F]{2}|.)", re.DOTALL)
_ESCAPED = {"n": "\n", "t": "\t", "r": "\r"}

_PYTHON_SKIPS = frozenset({"skip", "skipif", "xfail", "skipIf", "skipUnless", "expectedFailure"})
_PYTHON_FIXTURES = frozenset({"fixture"})
_PYTEST_SKIP_CALL_NAMES = frozenset({"skip", "xfail", "importorskip"})
_PYTHON_SKIP_CALLS = frozenset(
    {"pytest.skip", "pytest.xfail", "pytest.importorskip", "self.skipTest"}
)
_JS_BODY_SKIP_METHODS = frozenset({"skip", "fixme"})
_JS_OPT_SKIPS = frozenset({"skip", "todo", "fails"})
_JS_FUNC_NODES = frozenset(
    {"arrow_function", "function_expression", "function_declaration", "method_definition"}
)
_PYTHON_SEPARATOR = "::"
_SCRIPT_SEPARATOR = " > "

_RAW_GAPS = frozenset({"string_content", "format_specifier"})


@dataclass(frozen=True)
class TestCase:
    """One test. `full_name` joins the titles of the enclosing `describe` blocks and the test's
    own with ` > `, or the enclosing classes and the function name with `::`. `assertions`
    counts `expect(...)` chains, `assert` statements, `assert(...)`, `self.assert*` and
    `pytest.raises` calls. `focus` and `skipped` also hold for a test whose `describe` block or
    class is focused or skipped."""

    full_name: str
    start_line: int
    end_line: int
    assertions: int
    focus: bool
    skipped: bool


@dataclass(frozen=True)
class _Scope:
    titles: tuple[str, ...] = ()
    focus: bool = False
    skipped: bool = False
    skips: frozenset[str] = _PYTHON_SKIPS

    def inside(
        self, title: str, focus: bool, skipped: bool, skips: frozenset[str] | None = None
    ) -> "_Scope":
        return _Scope(
            (*self.titles, title),
            self.focus or focus,
            self.skipped or skipped,
            self.skips if skips is None else skips,
        )

    def skipping(self, skipped: bool) -> "_Scope":
        return replace(self, skipped=self.skipped or skipped)


@dataclass(frozen=True)
class _Call:
    suite: bool
    title: str
    focus: bool
    skipped: bool


type _Found = list[tuple[TestCase, Node]]
type _Pending = list[tuple[Node, _Scope]]


def _unescape(found: re.Match[str]) -> str:
    code = found[1]
    return chr(int(code[1:], 16)) if len(code) > 1 else _ESCAPED.get(code, code)


def _title(parsed: Parsed, argument: Node) -> str:
    text = parsed.text(argument)
    if argument.type not in _TITLE_LITERALS:
        return text
    return _ESCAPE.sub(_unescape, text[1:-1])


type _Aliases = Mapping[str, tuple[str, ...]]


def _chain(parsed: Parsed, callee: Node, aliases: _Aliases | None = None) -> tuple[str, ...]:
    """The names of a callee from its first: (`test`, `skip`, `each`) for
    `test.skip.each(rows)`. Empty when it does not start from a plain name."""
    names: list[str] = []
    current: Node | None = callee
    while current is not None and current.type in _CHAIN:
        if current.type == "member_expression":
            names.append(parsed.text(field(current, "property")))
        current = current.child_by_field_name(_CHAIN[current.type])
    if current is None or current.type != "identifier":
        return ()
    first = parsed.text(current)
    prefix = aliases.get(first, (first,)) if aliases else (first,)
    return (*prefix, *reversed(names))


def _known_chain(chain: tuple[str, ...]) -> bool:
    return (
        bool(chain)
        and chain[0] in _TESTS | _SUITES
        and all(part in _MODIFIERS for part in chain[1:])
    )


def _alias_chain(parsed: Parsed, value: Node, aliases: _Aliases) -> tuple[str, ...]:
    chain = _chain(parsed, value, aliases)
    if not _known_chain(chain):
        return ()
    if value.type == "call_expression":
        if chain[-1] not in _TABLES:
            return ()
        return (*chain[:-1], "skip") if chain[-1] in _SKIPPED else chain[:-1]
    return chain if value.type in ("identifier", "member_expression") else ()


def _declarator_pair(node: Node) -> tuple[Node, Node] | None:
    name, value = node.child_by_field_name("name"), node.child_by_field_name("value")
    if node.type != "variable_declarator" or name is None or value is None:
        return None
    return (name, value) if name.type == "identifier" else None


def _script_aliases(parsed: Parsed) -> dict[str, tuple[str, ...]]:
    aliases: dict[str, tuple[str, ...]] = {}
    for node in walk(parsed.root):
        pair = _declarator_pair(node)
        if pair and (resolved := _alias_chain(parsed, pair[1], aliases)):
            aliases[parsed.text(pair[0])] = resolved
    return aliases


def _defines(callee: Node, chain: tuple[str, ...]) -> bool:
    """Whether a call with this callee defines a test or a block. `test.each(rows)` alone
    does not: it returns the function that takes the title."""
    return _known_chain(chain) and (callee.type == "call_expression" or chain[-1] not in _TABLES)


def _script_options(parsed: Parsed, args: list[Node]) -> tuple[bool, bool]:
    """(focus, skipped) from a Vitest-style options object in `test(name, { skip: true }, fn)`."""
    if len(args) < 2 or args[1].type != "object":
        return False, False
    focus, skipped = False, False
    for child in args[1].named_children:
        if child.type != "pair":
            continue
        key = parsed.text(field(child, "key")).strip("'\"")
        value = parsed.text(field(child, "value")).strip()
        if value in ("false", "0", "''", '""', "null", "undefined"):
            continue
        focus |= key == "only"
        skipped |= key in _JS_OPT_SKIPS
    return focus, skipped


def _script_call(parsed: Parsed, node: Node, aliases: _Aliases) -> _Call | None:
    if node.type != "call_expression":
        return None
    callee, arguments = field(node, "function"), field(node, "arguments")
    chain = _chain(parsed, callee, aliases)
    args = [child for child in arguments.named_children if not child.is_extra]
    if arguments.type != "arguments" or not args or not _defines(callee, chain):
        return None
    opt_focus, opt_skipped = _script_options(parsed, args)
    return _Call(
        suite=not _SUITES.isdisjoint(chain),
        title=_title(parsed, args[0]),
        focus=opt_focus or not _FOCUSED.isdisjoint(chain),
        skipped=opt_skipped or not _SKIPPED.isdisjoint(chain),
    )


def _script_callback(node: Node) -> Node | None:
    args = [child for child in field(node, "arguments").named_children if not child.is_extra]
    for arg in reversed(args):
        if arg.type in _JS_FUNC_NODES:
            return arg.child_by_field_name("body")
    return None


def _script_body_skips(parsed: Parsed, node: Node) -> bool:
    body = _script_callback(node)
    if body is None:
        return False
    for inner in walk(body, lambda child: child.type in _JS_FUNC_NODES):
        if inner.type == "return_statement" and not inner.named_children:
            return True
        if inner.type == "call_expression":
            callee = field(inner, "function")
            if (
                callee.type == "member_expression"
                and parsed.text(field(callee, "property")) in _JS_BODY_SKIP_METHODS
            ):
                return True
    return False


def _case(parsed: Parsed, scope: _Scope, node: Node, separator: str, counted: Node) -> TestCase:
    return TestCase(
        full_name=separator.join(scope.titles),
        start_line=first_line(node),
        end_line=last_line(node),
        assertions=assertions.count(parsed, counted),
        focus=scope.focus,
        skipped=scope.skipped,
    )


def _script_cases(parsed: Parsed) -> _Found:
    aliases = _script_aliases(parsed)
    found: _Found = []
    pending: _Pending = [(parsed.root, _Scope())]
    while pending:
        node, scope = pending.pop()
        if node.type == "if_statement":
            scope = scope.skipping(True)
        call = _script_call(parsed, node, aliases)
        if call is None:
            pending.extend((child, scope) for child in node.children[::-1])
            continue
        inner = scope.inside(call.title, call.focus, call.skipped)
        if call.suite:
            body = field(node, "arguments")
            pending.extend((child, inner) for child in body.children[::-1])
        else:
            inner = inner.skipping(_script_body_skips(parsed, node))
            found.append((_case(parsed, inner, node, _SCRIPT_SEPARATOR, node), node))
    return found


def _marks_skip(parsed: Parsed, node: Node, skips: frozenset[str]) -> bool:
    """Whether a decorator or a `pytestmark` value names a skipping mark, including
    `pytest.param(..., marks=...)` inside `@pytest.mark.parametrize`."""
    names = (node, *walk(node, lambda inner: inner.type == "argument_list"))
    if any(inner.type == "identifier" and parsed.text(inner) in skips for inner in names):
        return True
    return any(
        inner.type == "keyword_argument"
        and parsed.text(field(inner, "name")) == "marks"
        and _marks_skip(parsed, field(inner, "value"), skips)
        for inner in walk(node)
    )


def _raises_skip_test(parsed: Parsed, node: Node) -> bool:
    if node.type != "raise_statement":
        return False
    return any(
        inner.type == "identifier" and parsed.text(inner) == "SkipTest" for inner in walk(node)
    )


def _statement_skips_block(parsed: Parsed, statement: Node, calls: frozenset[str]) -> bool:
    if _raises_skip_test(parsed, statement):
        return True
    if statement.type == "expression_statement" and statement.named_children:
        expr = statement.named_children[0]
        if expr.type == "call" and parsed.text(field(expr, "function")) in calls:
            return True
    return False


def _assignment(statement: Node) -> tuple[Node, Node] | None:
    node = statement.named_children[0] if statement.named_children else statement
    if statement.type != "expression_statement" or node.type != "assignment":
        return None
    left, right = node.child_by_field_name("left"), node.child_by_field_name("right")
    return (left, right) if left is not None and right is not None else None


def _imported_skips(parsed: Parsed, statement: Node, skips: frozenset[str]) -> list[str]:
    if statement.type != "import_from_statement":
        return []
    return [
        parsed.text(field(child, "alias"))
        for child in statement.named_children
        if child.type == "aliased_import" and parsed.text(field(child, "name")) in skips
    ]


def _block_skips(
    parsed: Parsed, block: Node, known: frozenset[str], calls: frozenset[str]
) -> tuple[frozenset[str], bool]:
    skips = set(known)
    skipped = False
    for statement in block.named_children:
        skips.update(_imported_skips(parsed, statement, frozenset(skips)))
        skipped |= _statement_skips_block(parsed, statement, calls)
        pair = _assignment(statement)
        if pair and parsed.text(pair[0]) == "__test__" and parsed.text(pair[1]) == "False":
            skipped = True
        elif pair and _marks_skip(parsed, pair[1], frozenset(skips)):
            skipped |= parsed.text(pair[0]) == "pytestmark"
            skips.update([parsed.text(pair[0])] if pair[0].type == "identifier" else [])
    return frozenset(skips), skipped


def _has_decorator(parsed: Parsed, node: Node, names: frozenset[str]) -> bool:
    return any(
        _marks_skip(parsed, child, names)
        for child in node.named_children
        if child.type == "decorator"
    )


def _skips_itself(parsed: Parsed, definition: Node, calls: frozenset[str]) -> bool:
    body = field(definition, "body")
    for inner in walk(body, lambda child: child.type in ("function_definition", "lambda")):
        if inner.type == "return_statement" and not inner.named_children:
            return True
        if _raises_skip_test(parsed, inner):
            return True
        if inner.type == "call" and parsed.text(field(inner, "function")) in calls:
            return True
    return False


def _python_class(
    parsed: Parsed, definition: Node, scope: _Scope, pending: _Pending, calls: frozenset[str]
) -> None:
    body = field(definition, "body")
    name = parsed.text(field(definition, "name"))
    skips, skipped = _block_skips(parsed, body, scope.skips, calls)
    inner = scope.inside(name, False, skipped, skips)
    pending.extend((child, inner) for child in body.named_children[::-1])


def _python_test(
    parsed: Parsed, node: Node, definition: Node, scope: _Scope, calls: frozenset[str]
) -> _Found:
    name = parsed.text(field(definition, "name"))
    if not name.startswith("test") or _has_decorator(parsed, node, _PYTHON_FIXTURES):
        return []
    inner = scope.inside(name, False, _skips_itself(parsed, definition, calls))
    return [(_case(parsed, inner, definition, _PYTHON_SEPARATOR, definition), node)]


def _python_cases(parsed: Parsed) -> _Found:
    found: _Found = []
    calls = assertions.python_callables(
        parsed, "pytest", _PYTEST_SKIP_CALL_NAMES, _PYTHON_SKIP_CALLS
    )
    skips, skipped = _block_skips(parsed, parsed.root, _PYTHON_SKIPS, calls)
    top = _Scope(skipped=skipped, skips=skips)
    pending: _Pending = [(child, top) for child in parsed.root.named_children[::-1]]
    while pending:
        node, scope = pending.pop()
        if node.type == "if_statement":
            scope = scope.skipping(True)
        definition = node.child_by_field_name("definition") or node
        scope = scope.skipping(_has_decorator(parsed, node, scope.skips))
        if definition.type == "class_definition":
            _python_class(parsed, definition, scope, pending, calls)
        elif definition.type == "function_definition":
            found += _python_test(parsed, node, definition, scope, calls)
        else:
            pending.extend((child, scope) for child in node.named_children[::-1])
    return found


@lru_cache(maxsize=16)
def _collect(parsed: Parsed) -> tuple[tuple[TestCase, Node], ...]:
    """Every test with the node that `body_hash` covers. The last files are kept, so hashing
    the tests of one file one by one reads it once."""
    return tuple(_python_cases(parsed) if parsed.python else _script_cases(parsed))


def tests(path: StrPath, source: str) -> list[TestCase]:
    """The tests the source defines, in the order they are written.

    JavaScript and TypeScript: calls of `it` and `test` (also `fit`, `xit`, `xtest`) with any
    modifiers, such as `it.only`, `test.skip.each(rows)` or `test.concurrent`, inside `describe`
    blocks or not. The title is the first argument as written, so a `.each` title keeps its
    placeholders. A test is focused by `only`, `fit` or `fdescribe` and skipped by `skip`,
    `todo`, `xit`, `xtest`, `xdescribe`, `skipIf`, `runIf`, `fails` or `failing`.

    Python: functions whose name starts with `test`, at the top of the module or in a class.
    A test is skipped by a `skip`, `skipif`, `xfail`, `skipIf`, `skipUnless` or
    `expectedFailure` decorator on it or its class, by a `pytestmark` that holds such a mark,
    or by calling `pytest.skip`, `pytest.xfail` or `self.skipTest` in its body. Python has no
    focused tests.

    Raises ParseError when the source does not parse cleanly and UnsupportedFileError when no
    grammar fits the file's extension."""
    return [case for case, _ in _collect(parse(path, source))]


def _id_pattern(python: bool, scenario_id: str) -> re.Pattern[str]:
    if python:
        return re.compile(rf"(?<![A-Za-z0-9]){re.escape(scenario_id)}(?![A-Za-z0-9])", re.I)
    return re.compile(rf"(?<!\w){re.escape(scenario_id)}(?!\w)")


def scenario_tests(path: StrPath, source: str, scenario_id: str) -> list[TestCase]:
    """The tests whose full name carries the scenario id as a whole word: `S1` finds
    `S1 — applies discount`, never `S10` or `XS1`. In a Python name the underscores separate
    words and the letter case is free, so `test_S1_applies` and `test_s1_applies` both match.

    Raises ParseError when the source does not parse cleanly and UnsupportedFileError when no
    grammar fits the file's extension."""
    parsed = parse(path, source)
    word = _id_pattern(parsed.python, scenario_id)
    return [case for case, _ in _collect(parsed) if word.search(case.full_name)]


def _gap(parsed: Parsed, node: Node, start: int, end: int) -> bytes:
    """The source between two children. Only text nodes keep it as it is: anywhere else it is
    layout."""
    text = parsed.data[start:end]
    return text if node.type in _RAW_GAPS else b"".join(text.split())


def _parts(parsed: Parsed, node: Node) -> list[Node | bytes]:
    parts: list[Node | bytes] = []
    position = node.start_byte
    for child in node.children:
        parts.append(_gap(parsed, node, position, child.start_byte))
        if not child.is_extra:
            parts.append(child)
        position = child.end_byte
    if node.children:
        parts.append(_gap(parsed, node, position, node.end_byte))
    return [part for part in parts if part]


def _digest(parsed: Parsed, top: Node) -> str:
    digest = hashlib.sha256()
    pending: list[Node | bytes] = [top]
    while pending:
        item = pending.pop()
        if isinstance(item, bytes):
            digest.update(b"\x00" + item)
            continue
        parts = _parts(parsed, item)
        token = b"" if parts else parsed.data[item.start_byte : item.end_byte]
        digest.update(f"\x01{item.type}\x02{len(parts)}\x03".encode() + token)
        pending.extend(parts[::-1])
    return digest.hexdigest()


def body_hash(path: StrPath, source: str, test: TestCase) -> str:
    """A SHA-256 over the syntax tree of the test: its title, modifiers and body, and for a
    Python test its decorators. Whitespace, line breaks, indentation and comments change
    nothing. Any other token does, quotes and optional semicolons included.

    `test` must come from `tests` or `scenario_tests` for the same source, else ValueError is
    raised. Raises ParseError when the source does not parse cleanly and UnsupportedFileError
    when no grammar fits the file's extension."""
    parsed = parse(path, source)
    for case, node in _collect(parsed):
        if case == test:
            return _digest(parsed, node)
    raise ValueError(
        f"{parsed.path} has no test '{test.full_name}' on lines "
        f"{test.start_line} to {test.end_line}"
    )
