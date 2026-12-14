import ast
import hashlib
import json
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from functools import lru_cache
from typing import NamedTuple

from tree_sitter import Node

from gauntlet.ast_engine import assertions
from gauntlet.ast_engine.syntax import Parsed, StrPath, field, first_line, last_line, parse, walk

_TESTS = frozenset({"it", "test", "fit", "xit", "xtest"})
_SUITES = frozenset({"describe", "fdescribe", "xdescribe"})
_FOCUSED = frozenset({"fit", "fdescribe", "only"})
_SKIPPED = frozenset(
    {
        "xit",
        "xtest",
        "xdescribe",
        "skip",
        "todo",
        "skipIf",
        "runIf",
        "fail",
        "fails",
        "failing",
        "fixme",
    }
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


_FALSY_LITERALS = frozenset({"false", "0", "''", '""', "null", "undefined"})
type _OptionVars = Mapping[str, tuple[bool, bool]]


def _object_options(parsed: Parsed, obj: Node, opt_vars: _OptionVars) -> tuple[bool, bool]:
    focus, skipped = False, False
    for child in obj.named_children:
        if child.type == "pair":
            key = parsed.text(field(child, "key")).strip("'\"")
            if parsed.text(field(child, "value")).strip() not in _FALSY_LITERALS:
                focus |= key == "only"
                skipped |= key in _JS_OPT_SKIPS
        elif child.type == "shorthand_property_identifier":
            key = parsed.text(child)
            focus |= key == "only"
            skipped |= key in _JS_OPT_SKIPS
        elif child.type == "spread_element" and child.named_children:
            spread = opt_vars.get(parsed.text(child.named_children[0]), (False, False))
            focus |= spread[0]
            skipped |= spread[1]
    return focus, skipped


def _script_option_vars(parsed: Parsed) -> dict[str, tuple[bool, bool]]:
    found: dict[str, tuple[bool, bool]] = {}
    for node in walk(parsed.root):
        pair = _declarator_pair(node)
        if pair and pair[1].type == "object":
            opts = _object_options(parsed, pair[1], found)
            if any(opts):
                found[parsed.text(pair[0])] = opts
    return found


def _script_options(parsed: Parsed, args: list[Node], opt_vars: _OptionVars) -> tuple[bool, bool]:
    """(focus, skipped) from a Vitest/node:test options object or variable in
    `test(name, { skip: true }, fn)`."""
    if len(args) < 2:
        return False, False
    if args[1].type == "object":
        return _object_options(parsed, args[1], opt_vars)
    if args[1].type == "identifier":
        return opt_vars.get(parsed.text(args[1]), (False, False))
    return False, False


def _is_playwright_annotation(chain: tuple[str, ...], args: list[Node]) -> bool:
    if not chain or chain[0] not in ("test", "it") or not _JS_BODY_SKIP_METHODS & set(chain[1:]):
        return False
    if any(arg.type in _JS_FUNC_NODES for arg in args):
        return False
    return not args or args[0].type not in _TITLE_LITERALS


def _script_call(
    parsed: Parsed, node: Node, aliases: _Aliases, opt_vars: _OptionVars
) -> _Call | None:
    if node.type != "call_expression":
        return None
    callee, arguments = field(node, "function"), field(node, "arguments")
    chain = _chain(parsed, callee, aliases)
    args = [child for child in arguments.named_children if not child.is_extra]
    if arguments.type != "arguments" or not args or not _defines(callee, chain):
        return None
    if _is_playwright_annotation(chain, args):
        return None
    opt_focus, opt_skipped = _script_options(parsed, args, opt_vars)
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
            return arg
    return None


def _first_param_node(callback: Node) -> Node | None:
    param = callback.child_by_field_name("parameter")
    if param is not None:
        return param
    params = callback.child_by_field_name("parameters")
    if params is None or not params.named_children:
        return None
    first = params.named_children[0]
    return first.child_by_field_name("pattern") or first


def _destructured_skips(parsed: Parsed, pattern: Node) -> set[str]:
    direct: set[str] = set()
    for child in pattern.named_children:
        if child.type == "shorthand_property_identifier_pattern" and parsed.text(child) == "skip":
            direct.add("skip")
        elif child.type == "pair_pattern" and parsed.text(field(child, "key")) == "skip":
            direct.add(parsed.text(field(child, "value")))
    return direct


def _callback_skip_targets(
    parsed: Parsed, callback: Node, test_root: str
) -> tuple[set[str], set[str]]:
    receivers = {"this", test_root}
    direct: set[str] = set()
    first = _first_param_node(callback)
    if first is None:
        return receivers, direct
    if first.type == "identifier":
        receivers.add(parsed.text(first))
    elif first.type == "object_pattern":
        direct.update(_destructured_skips(parsed, first))
    return receivers, direct


_TRUTHY_LITERALS = frozenset({"true", "True", "1"})
_HOISTED_FUNCS = frozenset({"function_declaration", "function_definition"})
_PYTEST_IMPORTORSKIP_NAMES = frozenset({"importorskip"})
_PYTEST_IMPORTORSKIP_CALLS = frozenset({"pytest.importorskip"})


def _is_literal_truthy(parsed: Parsed, node: Node | None) -> bool:
    if node is None:
        return False
    text = parsed.text(node).strip()
    while text.startswith("(") and text.endswith(")"):
        text = text[1:-1].strip()
    return text in _TRUTHY_LITERALS


def _guarantees_return(parsed: Parsed, stmt: Node) -> bool:
    if stmt.type == "return_statement":
        return True
    if stmt.type in ("statement_block", "block"):
        return any(_guarantees_return(parsed, child) for child in stmt.named_children)
    if stmt.type in ("try_statement", "with_statement"):
        body = stmt.child_by_field_name("body")
        return body is not None and _guarantees_return(parsed, body)
    if stmt.type == "if_statement" and _is_literal_truthy(
        parsed, stmt.child_by_field_name("condition")
    ):
        consequence = stmt.child_by_field_name("consequence")
        return consequence is not None and _guarantees_return(parsed, consequence)
    return False


def _has_dead_assertion(parsed: Parsed, stmt: Node) -> bool:
    if stmt.type in _HOISTED_FUNCS:
        return False
    return assertions.guards(parsed, stmt) or assertions.count(parsed, stmt) > 0


def _has_early_return(parsed: Parsed, statements: Sequence[Node]) -> bool:
    for idx, stmt in enumerate(statements):
        if _guarantees_return(parsed, stmt) and any(
            _has_dead_assertion(parsed, later) for later in statements[idx + 1 :]
        ):
            return True
    return False


def _is_skip_receiver(parsed: Parsed, node: Node, receivers: set[str]) -> bool:
    if parsed.text(node) in receivers:
        return True
    return (
        node.type == "subscript_expression" and parsed.text(node).replace(" ", "") == "arguments[0]"
    )


def _collect_body_aliases(
    parsed: Parsed, body: Node, receivers: set[str], direct: set[str]
) -> None:
    for inner in walk(body, lambda child: child.type in _JS_FUNC_NODES):
        if inner.type != "variable_declarator":
            continue
        name, value = inner.child_by_field_name("name"), inner.child_by_field_name("value")
        if name is None or value is None or not _is_skip_receiver(parsed, value, receivers):
            continue
        if name.type == "identifier":
            receivers.add(parsed.text(name))
        elif name.type == "object_pattern":
            direct.update(_destructured_skips(parsed, name))


def _is_skip_call(parsed: Parsed, inner: Node, receivers: set[str], direct: set[str]) -> bool:
    if inner.type != "call_expression":
        return False
    callee = field(inner, "function")
    if callee.type == "identifier":
        return parsed.text(callee) in direct
    if callee.type == "member_expression":
        return parsed.text(
            field(callee, "property")
        ) in _JS_BODY_SKIP_METHODS and _is_skip_receiver(parsed, field(callee, "object"), receivers)
    if callee.type == "subscript_expression":
        prop = parsed.text(field(callee, "index")).strip("'\"`")
        return prop in _JS_BODY_SKIP_METHODS and _is_skip_receiver(
            parsed, field(callee, "object"), receivers
        )
    return False


def _script_body_skips(parsed: Parsed, node: Node, test_root: str) -> bool:
    callback = _script_callback(node)
    body = callback.child_by_field_name("body") if callback is not None else None
    if callback is None or body is None:
        return False
    if body.type == "statement_block" and _has_early_return(parsed, body.named_children):
        return True
    receivers, direct = _callback_skip_targets(parsed, callback, test_root)
    _collect_body_aliases(parsed, body, receivers, direct)
    return any(
        _is_skip_call(parsed, inner, receivers, direct)
        for inner in walk(body, lambda child: child.type in _JS_FUNC_NODES)
    )


def _playwright_annotation_call(parsed: Parsed, stmt: Node, aliases: _Aliases) -> Node | None:
    if stmt.type != "expression_statement" or not stmt.named_children:
        return None
    call = stmt.named_children[0]
    if call.type != "call_expression":
        return None
    chain = _chain(parsed, field(call, "function"), aliases)
    args = [child for child in field(call, "arguments").named_children if not child.is_extra]
    return call if _is_playwright_annotation(chain, args) else None


def _is_unconditional_pw_call(parsed: Parsed, call: Node) -> bool:
    args = [child for child in field(call, "arguments").named_children if not child.is_extra]
    return not args or _is_literal_truthy(parsed, args[0])


def _block_has_playwright_skip(parsed: Parsed, block: Node, aliases: _Aliases) -> bool:
    for stmt in block.named_children:
        call = _playwright_annotation_call(parsed, stmt, aliases)
        if call is not None and _is_unconditional_pw_call(parsed, call):
            return True
    return False


def _is_conditional_js(parsed: Parsed, node: Node) -> bool:
    if node.type in ("if_statement", "ternary_expression"):
        return True
    if node.type == "binary_expression":
        op = node.child_by_field_name("operator")
        return op is not None and parsed.text(op) in ("&&", "||")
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
    opt_vars = _script_option_vars(parsed)
    found: _Found = []
    top = _Scope(skipped=_block_has_playwright_skip(parsed, parsed.root, aliases))
    pending: _Pending = [(parsed.root, top)]
    while pending:
        node, scope = pending.pop()
        if _is_conditional_js(parsed, node):
            scope = scope.skipping(True)
        call = _script_call(parsed, node, aliases, opt_vars)
        if call is None:
            pending.extend((child, scope) for child in node.children[::-1])
            continue
        inner = scope.inside(call.title, call.focus, call.skipped)
        if call.suite:
            cb = _script_callback(node)
            body = cb.child_by_field_name("body") if cb is not None else None
            if body is not None and body.type == "statement_block":
                inner = inner.skipping(_block_has_playwright_skip(parsed, body, aliases))
            pending.extend((child, inner) for child in field(node, "arguments").children[::-1])
        else:
            chain = _chain(parsed, field(node, "function"), aliases)
            test_root = chain[0] if chain else "test"
            inner = inner.skipping(_script_body_skips(parsed, node, test_root))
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


def _contains_skip_call(parsed: Parsed, node: Node, calls: frozenset[str]) -> bool:
    stop = ("function_definition", "class_definition", "lambda")
    for inner in (node, *walk(node, lambda child: child.type in stop)):
        if _raises_skip_test(parsed, inner):
            return True
        if inner.type == "call" and parsed.text(field(inner, "function")) in calls:
            return True
    return False


def _statement_skips_block(parsed: Parsed, statement: Node, calls: frozenset[str]) -> bool:
    """Whether `statement` unconditionally skips every test in its enclosing module or class."""
    if statement.type in ("function_definition", "class_definition", "decorated_definition"):
        return False
    if statement.type == "try_statement":
        return False
    if statement.type == "if_statement":
        if not _is_literal_truthy(parsed, statement.child_by_field_name("condition")):
            return False
        consequence = statement.child_by_field_name("consequence")
        return consequence is not None and _contains_skip_call(parsed, consequence, calls)
    unconditional_calls = calls - assertions.python_callables(
        parsed, "pytest", _PYTEST_IMPORTORSKIP_NAMES, _PYTEST_IMPORTORSKIP_CALLS
    )
    return _contains_skip_call(parsed, statement, unconditional_calls)


_TRIVIA_PUNCT = frozenset({",", ";", "(", ")"})
_SKIPPED_DEF_NODES = frozenset({"function_definition", "class_definition", "decorated_definition"})


def _plain_string_value(parsed: Parsed, node: Node) -> str | None:
    if node.type != "string":
        return None
    if any(child.type == "interpolation" for child in node.named_children):
        return None
    raw = parsed.text(node)
    if parsed.python:
        try:
            value = ast.literal_eval(raw)
        except (SyntaxError, ValueError):
            return None
        return json.dumps(value) if isinstance(value, str) else None
    return json.dumps(_title(parsed, node))


def _is_reason_arg(
    parsed: Parsed,
    call: Node,
    arg: Node,
    idx: int,
    skip_calls: frozenset[str],
    imp_calls: frozenset[str],
    top_pw_call: Node | None = None,
) -> bool:
    if call.type == "call_expression":
        return call == top_pw_call and idx == 1 and arg.type == "string"
    fn = parsed.text(field(call, "function"))
    if arg.type == "keyword_argument":
        return fn in (skip_calls | imp_calls) and parsed.text(field(arg, "name")) == "reason"
    if fn in imp_calls:
        return idx == 2 and arg.type == "string"
    if fn in skip_calls:
        return idx == 0 and arg.type == "string"
    return False


def _call_sexp(
    parsed: Parsed,
    node: Node,
    skip_calls: frozenset[str],
    imp_calls: frozenset[str],
    top_pw_call: Node | None = None,
) -> str:
    fn_sexp = _ast_sexp(parsed, field(node, "function"), skip_calls, imp_calls)
    args_node = field(node, "arguments")
    raw_args = [c for c in args_node.named_children if not c.is_extra and c.type != "comment"]
    kept = [
        _ast_sexp(parsed, arg, skip_calls, imp_calls)
        for idx, arg in enumerate(raw_args)
        if not _is_reason_arg(parsed, node, arg, idx, skip_calls, imp_calls, top_pw_call)
    ]
    return f"({node.type} {fn_sexp} (args {' '.join(kept)}))"


def _ast_sexp(
    parsed: Parsed,
    node: Node,
    skip_calls: frozenset[str],
    imp_calls: frozenset[str],
    top_pw_call: Node | None = None,
) -> str:
    """Structural AST key preserving node types, branches, clauses, tuples, operator precedence,
    and template literals, while normalising whitespace, comments, trailing commas, redundant
    parenthesized_expression wrappers, plain-string quote styles, and skip reason strings."""
    if node.type == "parenthesized_expression" and len(node.named_children) == 1:
        return _ast_sexp(parsed, node.named_children[0], skip_calls, imp_calls)
    if (plain := _plain_string_value(parsed, node)) is not None:
        return f"(str {plain})"
    if node.type in ("call", "call_expression"):
        return _call_sexp(parsed, node, skip_calls, imp_calls, top_pw_call)
    children = [
        child
        for child in node.children
        if child.type != "comment"
        and child.type not in _TRIVIA_PUNCT
        and not (node.type == "block" and child.type in _SKIPPED_DEF_NODES)
    ]
    if not children:
        return (
            "(block)" if node.type == "block" else f"({node.type} {json.dumps(parsed.text(node))})"
        )
    parts = " ".join(_ast_sexp(parsed, child, skip_calls, imp_calls) for child in children)
    return f"({node.type} {parts})"


def _is_py_cond_stmt(
    parsed: Parsed, stmt: Node, all_calls: frozenset[str], imp_calls: frozenset[str]
) -> bool:
    if stmt.type in ("function_definition", "class_definition", "decorated_definition"):
        return False
    if stmt.type == "try_statement":
        return _contains_skip_call(parsed, stmt, all_calls)
    if stmt.type == "if_statement" and not _is_literal_truthy(
        parsed, stmt.child_by_field_name("condition")
    ):
        return _contains_skip_call(parsed, stmt, all_calls)
    return _contains_skip_call(parsed, stmt, imp_calls)


def _collect_py_cond_block(
    parsed: Parsed,
    block: Node,
    scope: tuple[str, ...],
    all_calls: frozenset[str],
    imp_calls: frozenset[str],
    found: list[str],
) -> None:
    skip_calls = all_calls - imp_calls
    for stmt in block.named_children:
        defn = stmt.child_by_field_name("definition") or stmt
        if defn.type == "class_definition":
            name = parsed.text(field(defn, "name"))
            _collect_py_cond_block(
                parsed, field(defn, "body"), (*scope, name), all_calls, imp_calls, found
            )
        elif _is_py_cond_stmt(parsed, stmt, all_calls, imp_calls):
            found.append(
                f"{json.dumps(list(scope))}: {_ast_sexp(parsed, stmt, skip_calls, imp_calls)}"
            )


def _python_conditional_skips(parsed: Parsed) -> list[str]:
    all_calls = assertions.python_callables(
        parsed, "pytest", _PYTEST_SKIP_CALL_NAMES, _PYTHON_SKIP_CALLS
    )
    imp_calls = assertions.python_callables(
        parsed, "pytest", _PYTEST_IMPORTORSKIP_NAMES, _PYTEST_IMPORTORSKIP_CALLS
    )
    found: list[str] = []
    _collect_py_cond_block(parsed, parsed.root, (), all_calls, imp_calls, found)
    return sorted(found)


def _script_conditional_skips(parsed: Parsed) -> list[str]:
    aliases = _script_aliases(parsed)
    opt_vars = _script_option_vars(parsed)
    empty: frozenset[str] = frozenset()
    found: list[str] = []
    pending: list[tuple[Node, tuple[str, ...]]] = [(parsed.root, ())]
    while pending:
        node, titles = pending.pop()
        if node.type == "expression_statement":
            pw = _playwright_annotation_call(parsed, node, aliases)
            if pw is not None and not _is_unconditional_pw_call(parsed, pw):
                sexp = _ast_sexp(parsed, pw, empty, empty, top_pw_call=pw)
                found.append(f"{json.dumps(list(titles))}: {sexp}")
                continue
        call = _script_call(parsed, node, aliases, opt_vars)
        if call is not None:
            inner_titles = (*titles, call.title)
            pending.extend(
                (child, inner_titles) for child in field(node, "arguments").children[::-1]
            )
            continue
        pending.extend((child, titles) for child in node.children[::-1])
    return sorted(found)


def conditional_skips(path: StrPath, source: str) -> list[str]:
    """Scope-qualified, structural AST keys for conditional scope-level skip statements in
    `source` (module and class-level `pytest.importorskip`, conditional `if`/`try` skips, and
    Playwright `test.skip(cond)` / `test.fixme(cond)`). Preserves every branch, clause,
    precedence and argument while ignoring only formatting, quote style and reason text."""
    parsed = parse(path, source)
    return _python_conditional_skips(parsed) if parsed.python else _script_conditional_skips(parsed)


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
    if _has_early_return(parsed, body.named_children):
        return True
    for inner in walk(body, lambda child: child.type in ("function_definition", "lambda")):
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


def _parts(parsed: Parsed, node: Node, omitted: frozenset[int] = frozenset()) -> list[Node | bytes]:
    parts: list[Node | bytes] = []
    position = node.start_byte
    for child in node.children:
        parts.append(_gap(parsed, node, position, child.start_byte))
        if not child.is_extra and child.id not in omitted:
            parts.append(child)
        position = child.end_byte
    if node.children:
        parts.append(_gap(parsed, node, position, node.end_byte))
    return [part for part in parts if part]


def _digest(parsed: Parsed, top: Node, omitted: frozenset[int] = frozenset()) -> str:
    digest = hashlib.sha256()
    pending: list[Node | bytes] = [top]
    while pending:
        item = pending.pop()
        if isinstance(item, bytes):
            digest.update(b"\x00" + item)
            continue
        parts = _parts(parsed, item, omitted)
        token = b"" if item.children else parsed.data[item.start_byte : item.end_byte]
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


def _omitted_tests(parsed: Parsed) -> frozenset[int]:
    ids: set[int] = set()
    for _, node in _collect(parsed):
        ids.add(node.id)
        if node.parent is not None and node.parent.type == "expression_statement":
            ids.add(node.parent.id)
    return frozenset(ids)


_NORM_PUNCT = frozenset({",", ";"})
_HOOK_TOKENS = frozenset(
    {
        "mock",
        "doMock",
        "spyOn",
        "stubGlobal",
        "stubEnv",
        "beforeEach",
        "beforeAll",
        "afterEach",
        "afterAll",
        "setup_function",
        "setup_module",
        "setup_method",
        "setUp",
        "setUpClass",
        "monkeypatch",
        "patch",
    }
)


class TestLock(NamedTuple):
    """Formatter-independent lock components for a scenario test: `body` is the test's own
    normalised digest, `setup` is the sorted unique digests of non-test setup statements in the
    file, and `hooks` is the sorted digests of mock/spy/hook statements."""

    body: str
    setup: tuple[str, ...]
    hooks: tuple[str, ...]


def _norm_digest(parsed: Parsed, top: Node) -> str:
    """SHA-256 over `top` normalizing whitespace, comments, plain string quote style, and
    optional semicolons/trailing commas so Prettier/Black formatting never breaks a lock."""
    digest = hashlib.sha256()
    pending: list[Node] = [top]
    while pending:
        cur = pending.pop()
        if cur.type == "comment" or cur.type in _NORM_PUNCT:
            continue
        if (plain := _plain_string_value(parsed, cur)) is not None:
            digest.update(f"\x01str\x02{plain}\x03".encode())
            continue
        children = [c for c in cur.children if c.type != "comment" and c.type not in _NORM_PUNCT]
        if not children:
            digest.update(f"\x01{cur.type}\x02{parsed.text(cur)}\x03".encode())
            continue
        digest.update(f"\x01{cur.type}\x02{len(children)}\x03".encode())
        pending.extend(children[::-1])
    return digest.hexdigest()


def _is_hook_stmt(parsed: Parsed, stmt: Node) -> bool:
    for inner in (stmt, *walk(stmt)):
        if (
            inner.type in ("identifier", "property_identifier")
            and parsed.text(inner) in _HOOK_TOKENS
        ):
            return True
    return False


def _js_suite_stmts(
    parsed: Parsed, call: Node, aliases: _Aliases, opt_vars: _OptionVars
) -> list[Node]:
    if (sc := _script_call(parsed, call, aliases, opt_vars)) is None or not sc.suite:
        return []
    cb = _script_callback(call)
    body = cb.child_by_field_name("body") if cb is not None else None
    return list(body.named_children) if body is not None and body.type == "statement_block" else []


def _suite_body_stmts(
    parsed: Parsed, node: Node, aliases: _Aliases, opt_vars: _OptionVars
) -> list[Node]:
    if node.type == "expression_statement" and node.named_children:
        return _js_suite_stmts(parsed, node.named_children[0], aliases, opt_vars)
    defn = node.child_by_field_name("definition") or node
    if defn.type == "class_definition":
        return list(field(defn, "body").named_children)
    return []


def _setup_and_hooks(parsed: Parsed) -> tuple[tuple[str, ...], tuple[str, ...]]:
    test_ids = _omitted_tests(parsed)
    aliases: _Aliases = {} if parsed.python else _script_aliases(parsed)
    opt_vars: _OptionVars = {} if parsed.python else _script_option_vars(parsed)
    setup: set[str] = set()
    hooks: list[str] = []
    pending = list(parsed.root.named_children[::-1])
    while pending:
        stmt = pending.pop()
        if stmt.id in test_ids or stmt.type == "comment":
            continue
        nested = _suite_body_stmts(parsed, stmt, aliases, opt_vars)
        if nested:
            pending.extend(nested[::-1])
            continue
        sig = _norm_digest(parsed, stmt)
        setup.add(sig)
        if _is_hook_stmt(parsed, stmt):
            hooks.append(sig)
    return tuple(sorted(setup)), tuple(sorted(hooks))


@lru_cache(maxsize=32)
def _cached_setup_and_hooks(parsed: Parsed) -> tuple[tuple[str, ...], tuple[str, ...]]:
    return _setup_and_hooks(parsed)


def test_lock(path: StrPath, source: str, test: TestCase) -> TestLock:
    """Formatter-independent lock of `test` and its file's setup/hook statements."""
    parsed = parse(path, source)
    for case, node in _collect(parsed):
        if case == test:
            setup, hooks = _cached_setup_and_hooks(parsed)
            return TestLock(_norm_digest(parsed, node), setup, hooks)
    raise ValueError(
        f"{parsed.path} has no test '{test.full_name}' on lines "
        f"{test.start_line} to {test.end_line}"
    )


def file_digest(path: StrPath, source: str) -> str:
    """Formatter-independent AST digest of a whole file (for locking imported test helpers)."""
    parsed = parse(path, source)
    return _norm_digest(parsed, parsed.root)


def locked_hash(path: StrPath, source: str, test: TestCase) -> str:
    """Formatter-independent SHA-256 of the test's own syntax tree."""
    return test_lock(path, source, test).body
