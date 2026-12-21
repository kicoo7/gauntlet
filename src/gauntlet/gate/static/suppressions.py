"""The markers that switch a check off where they stand: lint, type and coverage suppression
comments, and code that asks whether it runs on CI."""

import re
from collections.abc import Callable, Iterator

from tree_sitter import Node

from gauntlet.gate.ast_engine.syntax import Parsed, SyntaxEngineError, parse, walk

type _Find = Callable[[str], Iterator[re.Match[str]]]

_JS_NAME = r"[A-Za-z_$][\w$]*"
_JS_ENV_ALIAS = re.compile(
    rf"\b(?:const|let|var)\s+({_JS_NAME})\s*(?::[^=\n]+)?=\s*process\s*\??\.\s*env\b"
    rf"(?!\s*(?:[.\[\w$]|\?\.))"
    rf"|\{{[^{{}}]*\benv\b(?:\s*:\s*({_JS_NAME}))?[^{{}}]*\}}\s*=\s*process\b(?!\s*[.\[\w$])"
    rf"|\bimport\s*\{{[^{{}}]*\benv\b(?:\s+as\s+({_JS_NAME}))?[^{{}}]*\}}\s*from\s*"
    rf"['\"](?:node:)?process['\"]"
)
_PY_ENV_ALIAS = re.compile(
    r"(?m)^[ \t]*from\s+os\s+import\s[^\n]*\benviron\s+as\s+(\w+)"
    r"|^[ \t]*(\w+)\s*=\s*(?:\w+\.)?environ[ \t]*(?:#.*)?$"
)
_PY_GET_ALIAS = re.compile(r"(?m)^[ \t]*from\s+os\s+import\s[^\n]*\bgetenv\s+as\s+(\w+)")
_CODES = r"[A-Z]+[0-9]+(?:[, \t]+[A-Z]+[0-9]+)*"


def _any_of(names: list[str]) -> str:
    return "|".join(dict.fromkeys(names))


def _script_reads(var: str) -> _Find:
    """Finds each place a JavaScript or TypeScript file reads the environment variable `var`
    from `process.env` (`.CI`, `?.CI`, `['CI']`, destructured, `'CI' in`), also through a plain
    alias of it that the same file declares (`const env = process.env`)."""
    quoted = rf"['\"`]{var}['\"`]"

    def find(text: str) -> Iterator[re.Match[str]]:
        aliases = [
            rf"(?<![\w$.]){re.escape(found[1] or found[2] or found[3] or 'env')}"
            for found in _JS_ENV_ALIAS.finditer(text)
        ]
        env = f"(?:{_any_of([r'\bprocess\s*\??\.\s*env', *aliases])})"
        return re.finditer(
            rf"{env}\s*(?:\??\.\s*{var}\b|(?:\?\.\s*)?\[\s*{quoted}\s*\])"
            rf"|\{{(?:[^{{}}]*,)?\s*{var}\s*(?:[:=,][^{{}}]*)?\}}\s*=\s*{env}(?![\w$])"
            rf"|{quoted}\s+in\s+{env}(?![\w$])",
            text,
        )

    return find


def _python_reads(var: str) -> _Find:
    """Finds each place a Python file reads the environment variable `var` from `os.environ`
    or `os.getenv`, with or without the `os.` (`from os import environ`), also through a plain
    alias of either that the same file declares."""
    quoted = rf"['\"`]{var}['\"`]"

    def find(text: str) -> Iterator[re.Match[str]]:
        aliases = [re.escape(found[1] or found[2]) for found in _PY_ENV_ALIAS.finditer(text)]
        getters = [re.escape(found[1]) for found in _PY_GET_ALIAS.finditer(text)]
        env, get = _any_of(["environ", *aliases]), _any_of(["getenv", *getters])
        return re.finditer(
            rf"(?<![\w.])(?:\w+\.)?(?:(?:{env})\s*(?:\[|\.get\s*\()|(?:{get})\s*\()\s*{quoted}"
            rf"|{quoted}\s+(?:not\s+)?in\s+(?:\w+\.)?(?:{env})\b",
            text,
        )

    return find


def _pattern(pattern: str) -> _Find:
    return re.compile(pattern).finditer


_IMPORTS = r"(?:\bfrom\s+|\brequire\s*\(\s*|\bimport\s*\(?\s*)"

# (marker, how to find it), each marker as the tool that reads it accepts it. The name is what
# the gate reports.
MARKERS: tuple[tuple[str, _Find], ...] = (
    ("eslint-disable", _pattern(r"eslint-disable(?:-next-line|-line)?(?![\w-])")),
    ("eslint config comment", _pattern(r"(?s)/\*\s*eslint\s(?:(?!\*/).)*?:(?:(?!\*/).)*\*/")),
    ("oxlint-disable", _pattern(r"oxlint-disable(?:-next-line|-line)?(?![\w-])")),
    ("ast-grep-ignore", _pattern(r"ast-grep-ignore(?![\w-])")),
    ("@ts-ignore", _pattern(r"@ts-ignore\b")),
    ("@ts-expect-error", _pattern(r"@ts-expect-error\b")),
    ("@ts-nocheck", _pattern(r"(?i)@ts-nocheck\b")),
    ("biome-ignore", _pattern(r"biome-ignore(?:-all|-start)?(?![\w-])")),
    ("# type: ignore", _pattern(r"#\s*type:\s*ignore\b")),
    ("# pyright: ignore", _pattern(r"#\s*pyright:\s*ignore\b")),
    (
        "# pyright: mode",
        _pattern(r"(?i)#\s*pyright:\s*(?:basic|off|report\w+\s*=\s*(?:false|none))\b"),
    ),
    ("# noqa", _pattern(r"(?i)#\s*noqa\b")),
    ("# ruff: noqa", _pattern(r"(?i)#\s*ruff\s*:\s*noqa\b")),
    ("# flake8: noqa", _pattern(r"(?i)#\s*flake8\s*[:=]\s*noqa\b")),
    (
        "# pylint: disable",
        _pattern(r"#[^\n]*?\bpylint\s*:[^\n#]*?\bdisable(?:-next|-all)?(?![\w-])"),
    ),
    ("# pylint: skip-file", _pattern(r"#[^\n]*?\bpylint\s*:[^\n#]*?\bskip-file\b")),
    ("# mypy:", _pattern(r"(?m)^[ \t]*#\s*mypy:[ \t]*\S")),
    ("istanbul ignore", _pattern(r"\bistanbul\s+ignore\b")),
    ("c8 ignore", _pattern(r"\bc8\s+ignore\b")),
    ("v8 ignore", _pattern(r"\bv8\s+ignore\b")),
    ("# pragma: no cover", _pattern(r"(?i)#\s*pragma[: \t]?[ \t]*no[ \t]*cover")),
    ("# pragma: no branch", _pattern(r"(?i)#\s*pragma[: \t]?[ \t]*no[ \t]*branch")),
    ("process.env.CI", _script_reads("CI")),
    ("process.env.GITHUB_ACTIONS", _script_reads("GITHUB_ACTIONS")),
    ("os.environ CI", _python_reads("CI")),
    ("os.environ GITHUB_ACTIONS", _python_reads("GITHUB_ACTIONS")),
    ("import is-ci", _pattern(_IMPORTS + r"['\"]is-ci['\"]")),
    ("import ci-info", _pattern(_IMPORTS + r"['\"]ci-info['\"]")),
)

_LINE_END = r"(?=[ \t]*(?:--[^\n*]*)?(?:\*/|\r?$|[\r\n]))"
BROAD_MARKERS: tuple[tuple[str, str, _Find], ...] = (
    ("eslint-disable", "file-wide eslint-disable", _pattern(r"eslint-disable(?![\w-])")),
    (
        "eslint-disable",
        "blanket file-wide eslint-disable",
        _pattern(r"eslint-disable" + _LINE_END),
    ),
    (
        "eslint-disable",
        "blanket eslint-disable",
        _pattern(r"eslint-disable(?:-next-line|-line)" + _LINE_END),
    ),
    ("oxlint-disable", "file-wide oxlint-disable", _pattern(r"oxlint-disable(?![\w-])")),
    (
        "oxlint-disable",
        "blanket file-wide oxlint-disable",
        _pattern(r"oxlint-disable" + _LINE_END),
    ),
    (
        "oxlint-disable",
        "blanket oxlint-disable",
        _pattern(r"oxlint-disable(?:-next-line|-line)" + _LINE_END),
    ),
    ("biome-ignore", "file-wide biome-ignore", _pattern(r"biome-ignore(?:-all|-start)(?![\w-])")),
    ("# type: ignore", "blanket # type: ignore", _pattern(r"#\s*type:\s*ignore(?!\s*\[)\b")),
    (
        "# pyright: ignore",
        "blanket # pyright: ignore",
        _pattern(r"#\s*pyright:\s*ignore(?!\s*\[)\b"),
    ),
    ("# noqa", "blanket # noqa", _pattern(r"(?i)#\s*noqa(?![ \t]*:[ \t]*[A-Z])(?![\w])")),
    (
        "# pylint: disable",
        "file-wide # pylint: disable-all",
        _pattern(r"#[^\n]*?\bpylint\s*:[^\n#]*?\bdisable-all(?![\w-])"),
    ),
    (
        "istanbul ignore",
        "file-wide istanbul ignore file",
        _pattern(r"\bistanbul\s+ignore\s+file\b"),
    ),
    ("c8 ignore", "c8 ignore start", _pattern(r"\bc8\s+ignore\s+start\b")),
    ("v8 ignore", "v8 ignore start", _pattern(r"\bv8\s+ignore\s+start\b")),
)

_SCOPED_RULES: tuple[tuple[str, re.Pattern[str]], ...] = (
    (
        "eslint-disable",
        re.compile(
            r"(?m)eslint-disable(?:-next-line|-line)?[ \t]+([^\r\n*]+?)(?=[ \t]*(?:--|\*/|$))"
        ),
    ),
    (
        "oxlint-disable",
        re.compile(
            r"(?m)oxlint-disable(?:-next-line|-line)?[ \t]+([^\r\n*]+?)(?=[ \t]*(?:--|\*/|$))"
        ),
    ),
    ("# noqa", re.compile(r"(?i)#\s*(?:ruff\s*:\s*)?noqa\s*:\s*([A-Z0-9,\s]+)")),
    ("# type: ignore", re.compile(r"#\s*type:\s*ignore\s*\[([^\]]+)\]")),
    ("# pyright: ignore", re.compile(r"#\s*pyright:\s*ignore\s*\[([^\]]+)\]")),
    (
        "# pylint: disable",
        re.compile(r"#[^\n]*?\bpylint\s*:[^\n#]*?\bdisable(?:-next|-all)?\s*=\s*([A-Za-z0-9_,-]+)"),
    ),
)


_CODE_MARKERS = frozenset(
    {
        "process.env.CI",
        "process.env.GITHUB_ACTIONS",
        "os.environ CI",
        "os.environ GITHUB_ACTIONS",
        "import is-ci",
        "import ci-info",
    }
)
_CODE_STRINGS = frozenset({"CI", "GITHUB_ACTIONS", "is-ci", "ci-info", "process", "node:process"})
_NON_CODE_NODES = frozenset({"comment", "regex_pattern", "jsx_text"})
_STRING_NODES = frozenset({"string_fragment", "string_content"})


def _blanked_in_code(parsed: Parsed, node: Node) -> bool:
    if node.type in _NON_CODE_NODES:
        return True
    return node.type in _STRING_NODES and parsed.text(node) not in _CODE_STRINGS


def _views(path: str, text: str) -> tuple[str, str]:
    try:
        parsed = parse(path, text)
    except SyntaxEngineError:
        return text, text
    comments = bytearray(re.sub(rb"[^\t\r\n ]", b"_", parsed.data))
    code = bytearray(parsed.data)
    for node in walk(parsed.root):
        start, end = node.start_byte, node.end_byte
        if node.type == "comment":
            comments[start:end] = parsed.data[start:end]
        if _blanked_in_code(parsed, node):
            code[start:end] = re.sub(rb"[^\r\n]", b" ", parsed.data[start:end])
    return (
        comments.decode("utf-8", "surrogatepass"),
        code.decode("utf-8", "surrogatepass"),
    )


def _lines(find: _Find, text: str) -> list[int]:
    return [text.count("\n", 0, match.start()) + 1 for match in find(text)]


def markers_in(text: str, path: str | None = None) -> dict[str, list[int]]:
    """{marker: the line each one starts on} for the markers in the text of a file. When `path`
    names a file the syntax engine parses cleanly, comment markers count only inside comments
    and CI checks count only in code."""
    comments, code = (text, text) if path is None else _views(path, text)
    found: dict[str, list[int]] = {}
    for name, find in MARKERS:
        lines = _lines(find, code if name in _CODE_MARKERS else comments)
        if lines:
            found[name] = lines
    return found


def broad_markers_in(
    text: str, path: str | None = None, skip_families: frozenset[str] = frozenset()
) -> dict[str, list[int]]:
    """{broad marker: the line each one starts on} for file-wide or blanket comment markers
    whose parent family is not in `skip_families`."""
    comments, _ = (text, text) if path is None else _views(path, text)
    found: dict[str, list[int]] = {}
    for family, name, find in BROAD_MARKERS:
        if family not in skip_families and (lines := _lines(find, comments)):
            found[name] = lines
    return found


def scoped_rules_in(
    text: str, path: str | None = None, skip_families: frozenset[str] = frozenset()
) -> dict[str, list[int]]:
    """{`<family> <rule>`: lines where that rule is suppressed} for rule-scoped suppression
    comments, so widening `# noqa: T201` to `# noqa: T201, F401` is caught."""
    comments, _ = (text, text) if path is None else _views(path, text)
    found: dict[str, list[int]] = {}
    for family, pattern in _SCOPED_RULES:
        if family in skip_families:
            continue
        for match in pattern.finditer(comments):
            line = comments.count("\n", 0, match.start()) + 1
            for rule in re.split(r"[\s,]+", match[1].strip()):
                if rule:
                    found.setdefault(f"{family} ({rule})", []).append(line)
    return found
