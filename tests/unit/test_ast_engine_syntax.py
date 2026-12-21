import os
import subprocess
from pathlib import Path, PurePosixPath

import pytest

from gauntlet.gate import ast_engine
from gauntlet.gate.ast_engine import syntax

TS_DISCOUNT = """\
export function discount(total: number, vip: boolean): number {
  if (total >= 100 && vip) {
    return total * 0.8;
  } else if (total >= 100) {
    return total * 0.9;
  }
  for (const step of [50, 20]) {
    if (total > step) {
      return total - 1;
    }
  }
  return vip ? total - 2 : total;
}

export const label = (total: number): string => {
  try {
    return format(total) || "free";
  } catch (error) {
    return "unknown";
  }
};
"""
PY_DISCOUNT = """\
def discount(total, vip):
    if total >= 100 and vip:
        return total * 0.8
    elif total >= 100:
        return total * 0.9
    for step in [50, 20]:
        if total > step:
            return total - 1
    return total - 2 if vip else total


def label(total):
    try:
        return format(total) or "free"
    except ValueError:
        return "unknown"
"""
TS_TESTS = """\
import { discount } from "./discount";

describe("Cart", () => {
  it("S1 — applies discount", () => {
    expect(discount(100, true)).toBe(80);
  });
});
"""
PY_TESTS = """\
from .discount import discount


def test_S1_applies_discount():
    assert discount(100, True) == 80
"""
BROKEN = "export const ok = 1;\n\nexport function broken( {\n  return 1;\n}\n"

_SPAWNERS = ("system", "posix_spawn", "posix_spawnp", "fork", "execv", "execve", "execvp")


@pytest.fixture
def spawned(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> list[str]:
    """The names of the process-starting calls made during the test. No program can be found
    on PATH either, so nothing that needs `node` could work."""
    calls: list[str] = []

    def record(name: str) -> object:
        def started(*args: object, **options: object) -> object:
            calls.append(name)
            raise AssertionError(f"{name} was called")

        return started

    monkeypatch.setattr(subprocess, "Popen", record("Popen"))
    for name in _SPAWNERS:
        monkeypatch.setattr(os, name, record(name), raising=False)
    monkeypatch.setenv("PATH", str(tmp_path))
    return calls


def test_spans_and_complexity_agree_across_languages_without_starting_node(
    spawned: list[str],
) -> None:
    script = ast_engine.functions("src/discount.ts", TS_DISCOUNT)
    python = ast_engine.functions("app/discount.py", PY_DISCOUNT)

    assert script == [
        ast_engine.Function("discount", start_line=1, end_line=13, complexity=7),
        ast_engine.Function("label", start_line=15, end_line=21, complexity=3),
    ]
    assert python == [
        ast_engine.Function("discount", start_line=1, end_line=9, complexity=7),
        ast_engine.Function("label", start_line=12, end_line=16, complexity=3),
    ]
    assert [found.complexity for found in script] == [found.complexity for found in python]
    assert spawned == []


def test_no_part_of_the_engine_starts_a_process(spawned: list[str], tmp_path: Path) -> None:
    (tmp_path / "discount.ts").write_text(TS_DISCOUNT, encoding="utf-8")
    (tmp_path / "discount.test.ts").write_text(TS_TESTS, encoding="utf-8")
    (tmp_path / "discount.py").write_text(PY_DISCOUNT, encoding="utf-8")
    (tmp_path / "test_discount.py").write_text(PY_TESTS, encoding="utf-8")

    for path, source in (("discount.test.ts", TS_TESTS), ("test_discount.py", PY_TESTS)):
        assert ast_engine.imports(path, source)
        (case,) = ast_engine.scenario_tests(path, source, "S1")
        assert ast_engine.tests(path, source) == [case]
        assert ast_engine.body_hash(path, source, case)
    assert ast_engine.mutants("discount.ts", TS_DISCOUNT, [2])
    assert ast_engine.mutants("discount.py", PY_DISCOUNT, [2])
    edges = ast_engine.resolve_imports(tmp_path, ["discount.test.ts", "test_discount.py"])

    assert [(edge.source, edge.target) for edge in edges] == [
        ("discount.test.ts", "discount.ts"),
        ("test_discount.py", "discount.py"),
    ]
    assert spawned == []


@pytest.mark.parametrize(
    ("path", "source"),
    [
        ("a.py", "def f(a: int) -> int:\n    return a\n"),
        ("a.js", "const f = (a) => <b>{a}</b>;\n"),
        ("a.mjs", "export const f = (a) => a;\n"),
        ("a.cjs", "const f = (a) => a;\nmodule.exports = f;\n"),
        ("a.ts", "const f = (a: number): number => <number>a;\n"),
        ("a.mts", "export const f = (a: number): number => a;\n"),
        ("a.cts", "export const f = (a: number): number => a;\n"),
        ("a.tsx", "const f = (a: number) => <b>{a}</b>;\n"),
        ("a.jsx", "const f = (a) => <b>{a}</b>;\n"),
        ("A.TSX", "const f = (a: number) => <b>{a}</b>;\n"),
    ],
)
def test_each_extension_is_read_with_its_own_grammar(path: str, source: str) -> None:
    assert ast_engine.supported(path)
    assert [found.name for found in ast_engine.functions(path, source)] == ["f"]


def test_a_jsx_file_is_read_with_the_tsx_grammar_so_typed_jsx_parses() -> None:
    source = "const f = (a: number) => <b>{a}</b>;\n"

    assert ast_engine.functions("a.jsx", source) == ast_engine.functions("a.tsx", source)
    with pytest.raises(ast_engine.ParseError):
        ast_engine.functions("a.js", source)


def test_a_type_assertion_in_angle_brackets_is_typescript_but_not_tsx() -> None:
    source = "const f = (a: unknown) => <number>a;\n"

    assert ast_engine.functions("a.ts", source)
    with pytest.raises(ast_engine.ParseError):
        ast_engine.functions("a.tsx", source)


def test_a_path_object_names_the_file_as_well_as_a_string() -> None:
    assert ast_engine.supported(PurePosixPath("src/a.ts"))
    with pytest.raises(ast_engine.ParseError) as raised:
        ast_engine.functions(PurePosixPath("src/broken.ts"), BROKEN)

    assert raised.value.path == "src/broken.ts"


@pytest.mark.parametrize("path", ["a.go", "a.json", "Makefile", "a.py.txt", "a.pyi"])
def test_a_file_without_a_grammar_is_refused_by_name(path: str) -> None:
    assert not ast_engine.supported(path)
    with pytest.raises(ast_engine.UnsupportedFileError) as raised:
        ast_engine.functions(path, "x = 1\n")

    assert raised.value.path == path
    assert str(raised.value).startswith(f"{path} is not a file the syntax engine parses")
    assert ".tsx" in str(raised.value)


@pytest.mark.parametrize(
    ("path", "source", "line"),
    [
        ("src/broken.ts", BROKEN, 3),
        ("a.ts", "const x = ;\n", 1),
        ("a.js", "let a = 1;\nlet b = 'open\nlet c = 2;\n", 2),
        ("a.tsx", "const a = 1;\n\n\nconst b = <div>;\n", 4),
        ("a.py", "x = 1\ndef f(:\n    pass\n", 2),
        ("a.py", "\n\n\nif x\n    pass\n", 4),
        ("a.py", "def f():\n    return 1\n\ndef g():\n    return 1 +\n", 5),
        ("a.py", "class A:\n    def f(self):\n        x = = 1\n", 3),
    ],
)
def test_a_syntax_error_is_reported_with_the_file_and_the_first_bad_line(
    path: str, source: str, line: int
) -> None:
    with pytest.raises(ast_engine.ParseError) as raised:
        ast_engine.functions(path, source)

    assert (raised.value.path, raised.value.line) == (path, line)
    assert str(raised.value) == f"{path} does not parse: syntax error on line {line}"


def test_a_missing_token_counts_as_a_syntax_error() -> None:
    parsed = syntax.parse("a.js", "f(1);\n")
    assert not parsed.root.has_error

    with pytest.raises(ast_engine.ParseError) as raised:
        syntax.parse("a.js", "f(1;\n")

    assert raised.value.line == 1


def test_every_function_of_the_engine_refuses_a_file_that_does_not_parse(tmp_path: Path) -> None:
    path = "src/broken.ts"
    (tmp_path / "src").mkdir()
    (tmp_path / path).write_text(BROKEN, encoding="utf-8")
    (case,) = ast_engine.tests("a.test.ts", TS_TESTS)
    calls = {
        "functions": lambda: ast_engine.functions(path, BROKEN),
        "imports": lambda: ast_engine.imports(path, BROKEN),
        "tests": lambda: ast_engine.tests(path, BROKEN),
        "scenario_tests": lambda: ast_engine.scenario_tests(path, BROKEN, "S1"),
        "body_hash": lambda: ast_engine.body_hash(path, BROKEN, case),
        "mutants": lambda: ast_engine.mutants(path, BROKEN, [3]),
        "resolve_imports": lambda: ast_engine.resolve_imports(tmp_path, [path]),
    }

    for name, call in calls.items():
        with pytest.raises(ast_engine.ParseError) as raised:
            call()
        assert (name, raised.value.path, raised.value.line) == (name, path, 3)


def test_a_check_turns_the_error_into_a_failure_that_names_the_file() -> None:
    with pytest.raises(ast_engine.SyntaxEngineError) as raised:
        ast_engine.mutants("src/broken.ts", BROKEN, [3])

    result = ast_engine.failed_check("mutation", raised.value)

    assert (result.name, result.status) == ("mutation", "fail")
    assert result.detail == "src/broken.ts does not parse: syntax error on line 3"
    assert result.output is None


def test_a_file_without_a_grammar_fails_a_check_too() -> None:
    with pytest.raises(ast_engine.SyntaxEngineError) as raised:
        ast_engine.functions("src/main.go", "package main\n")

    result = ast_engine.failed_check("crap", raised.value)

    assert result.status == "fail"
    assert result.detail.startswith("src/main.go is not a file the syntax engine parses")


def test_text_and_offsets_follow_characters_not_bytes() -> None:
    parsed = syntax.parse("a.py", 'name = "žaba"\ntotal = 1\n')
    last = parsed.root.named_children[-1]

    assert parsed.text(last) == "total = 1"
    assert parsed.offset(last.start_byte) == 'name = "žaba"\ntotal = 1\n'.index("total")
    assert last.start_byte == parsed.offset(last.start_byte) + 1


def test_walk_goes_in_source_order_and_leaves_skipped_branches_out() -> None:
    parsed = syntax.parse("a.py", "a = [b, (c, d)]\ne = f\n")

    names = [parsed.text(node) for node in syntax.walk(parsed.root) if node.type == "identifier"]
    pruned = [
        parsed.text(node)
        for node in syntax.walk(parsed.root, lambda node: node.type == "tuple")
        if node.type == "identifier"
    ]

    assert names == ["a", "b", "c", "d", "e", "f"]
    assert pruned == ["a", "b", "e", "f"]


def test_a_field_the_grammar_always_fills_is_read_or_reported() -> None:
    parsed = syntax.parse("a.py", "def f():\n    pass\n")
    function = parsed.root.named_children[0]

    assert parsed.text(syntax.field(function, "name")) == "f"
    with pytest.raises(LookupError, match="a function_definition node without the field 'value'"):
        syntax.field(function, "value")


def test_lines_are_counted_from_one() -> None:
    parsed = syntax.parse("a.py", "\ndef f():\n\n    pass\n")
    function = parsed.root.named_children[0]

    assert (syntax.first_line(function), syntax.last_line(function)) == (2, 4)


def test_the_same_source_is_parsed_once() -> None:
    source = "def once():\n    return 1\n"

    first = syntax.parse("a.py", source)
    again = syntax.parse("b.py", source)
    other = syntax.parse("a.py", source + "\n")

    assert first.tree is again.tree
    assert first.tree is not other.tree
    assert (first.path, again.path) == ("a.py", "b.py")


def test_the_same_text_is_not_shared_between_grammars() -> None:
    source = "const f = (a) => a;\n"

    assert syntax.parse("a.js", source).tree is not syntax.parse("a.ts", source).tree
