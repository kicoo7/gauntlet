"""The syntax engine: Python, JavaScript and TypeScript sources read in-process with
tree-sitter. A file that does not parse cleanly is never skipped: every function here raises
ParseError for it, and `failed_check` turns that error into a failed check."""

from gauntlet.ast_engine.cases import (
    TestCase,
    TestLock,
    body_hash,
    conditional_skips,
    file_digest,
    locked_hash,
    scenario_tests,
    test_lock,
    tests,
)
from gauntlet.ast_engine.complexity import ANONYMOUS, Function, functions
from gauntlet.ast_engine.mutation import Mutant, mutants
from gauntlet.ast_engine.resolve import Edge, resolve_imports
from gauntlet.ast_engine.specifiers import Import, imports
from gauntlet.ast_engine.syntax import (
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
    "TestLock",
    "UnsupportedFileError",
    "body_hash",
    "conditional_skips",
    "failed_check",
    "file_digest",
    "functions",
    "imports",
    "locked_hash",
    "mutants",
    "resolve_imports",
    "scenario_tests",
    "supported",
    "test_lock",
    "tests",
]
