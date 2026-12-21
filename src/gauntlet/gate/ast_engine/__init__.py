"""The syntax engine: Python, JavaScript and TypeScript sources read in-process with
tree-sitter. A file that does not parse cleanly is never skipped: every function here raises
ParseError for it, and `failed_check` turns that error into a failed check."""

from gauntlet.gate.ast_engine.cases import (
    TestCase,
    body_hash,
    conditional_skips,
    scenario_tests,
    tests,
)
from gauntlet.gate.ast_engine.complexity import ANONYMOUS, Function, functions
from gauntlet.gate.ast_engine.mutation import Mutant, mutants
from gauntlet.gate.ast_engine.resolve import Edge, resolve_imports
from gauntlet.gate.ast_engine.specifiers import Import, imports
from gauntlet.gate.ast_engine.syntax import (
    EXTENSIONS,
    ParseError,
    SyntaxEngineError,
    UnsupportedFileError,
    failed_check,
    supported,
)

__all__ = [
    "ANONYMOUS",
    "EXTENSIONS",
    "Edge",
    "Function",
    "Import",
    "Mutant",
    "ParseError",
    "SyntaxEngineError",
    "TestCase",
    "UnsupportedFileError",
    "body_hash",
    "conditional_skips",
    "failed_check",
    "functions",
    "imports",
    "mutants",
    "resolve_imports",
    "scenario_tests",
    "supported",
    "tests",
]
