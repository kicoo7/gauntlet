"""Credentials in text: the patterns that find them, `redact`, which hides them in the output of
a tool, `redact_secrets`, which hides them in a text that has to stay what it is, such as a
command, and `scan`, which finds them on the added lines of a file."""

import re
from collections.abc import Iterable, Iterator, Sequence
from pathlib import PurePosixPath
from typing import NamedTuple, cast

REDACTED = "[redacted]"
PRIVATE_KEY = "private-key"
SHOWN_CHARS = 160
APPROVABLE_KINDS = frozenset({"assigned-secret", "url-credentials"})

_NAMED = (
    r"(?i)(?:(?<![a-z])pass(?:w(?:or)?d)?|pwd|secret(?:[_-]?key)?"
    r"|access[_-]?key(?:[_-]?id)?|private[_-]?key|api[_-]?key|token|credentials?)"
)

# A pattern with a group finds a place where a secret may stand: the group is the value, and it
# counts only when it looks random. A pattern without a group finds a credential by its format.
PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    (
        PRIVATE_KEY,
        re.compile(
            r"-----BEGIN (?:RSA |EC |DSA |OPENSSH |PGP |ENCRYPTED )?PRIVATE KEY(?: BLOCK)?-----"
        ),
    ),
    ("aws-access-key", re.compile(r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b")),
    (
        "aws-secret",
        re.compile(r"(?i)aws(?:.{0,20})?(?:secret|key)['\"\s:=]+[A-Za-z0-9/+=]{40}\b"),
    ),
    ("gcp-key", re.compile(r"\bAIza[0-9A-Za-z_\-]{35}\b")),
    (
        "github-token",
        re.compile(
            r"\b(?:ghp|gho|ghu|ghs|ghr)_[A-Za-z0-9]{36,}\b|\bgithub_pat_[A-Za-z0-9_]{60,}\b"
        ),
    ),
    ("npm-token", re.compile(r"\bnpm_[A-Za-z0-9]{36,}\b")),
    ("slack-token", re.compile(r"\bxox[abprs]-[A-Za-z0-9-]{10,}\b")),
    ("stripe-key", re.compile(r"\b(?:sk|rk)_live_[A-Za-z0-9]{20,}\b")),
    ("openai-key", re.compile(r"\bsk-(?:proj-|ant-)?[A-Za-z0-9_\-]{32,}\b")),
    ("gitlab-token", re.compile(r"\bglpat-[A-Za-z0-9_-]{20,}\b")),
    ("sendgrid-key", re.compile(r"\bSG\.[A-Za-z0-9_-]{20,}\.[A-Za-z0-9_-]{40,}\b")),
    ("huggingface-token", re.compile(r"\bhf_[A-Za-z0-9]{30,}\b")),
    (
        "jwt",
        re.compile(r"\beyJ[A-Za-z0-9_-]{10,}\.eyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\b"),
    ),
    (
        "assigned-secret",
        re.compile(
            _NAMED + r"[\"']?\s*(?::\s*[\w.\[\]| ]+?\s*=|[:=])\s*[\"'`]([^\"'`\s]{8,})[\"'`]"
        ),
    ),
    ("url-credentials", re.compile(r"\b[a-z][a-z0-9+.-]*://[^/\s:@]+:([^/\s:@]{6,})@")),
)
# What the output of a tool holds that source code seldom does, for `redact` only: a secret in
# an unquoted assignment or a header, and the value of any environment variable. The name before
# it stays.
_SECRET_NAME = r"[\w.-]*(?:passw(?:or)?d|pwd|secret|token|api[_-]?key|credential)[\w.-]*"
_VALUE = r"(\"[^\"]*\"|'[^']*'|[^\s,;)]+)"
_ENV_VALUE = re.compile(r"\b([A-Z][A-Z0-9_]*=)(?!\[redacted\]|\$\{)" + _VALUE)
_BEARER_VALUE = re.compile(r"(?i)(\bbearer\s+)(?!\[redacted\])([A-Za-z0-9._~+/=-]{8,})")
IN_LOGS = (
    re.compile(r"(?i)(" + _SECRET_NAME + r"\s*[:=]\s*)(?!\[redacted\])" + _VALUE),
    _ENV_VALUE,
    _BEARER_VALUE,
)
# For `redact_secrets` only, each with the value as its last group. The password of a URL may
# be of any length and follow an empty user name, which `url-credentials` above does not find.
# A name that says secret is set with `=` or with a colon and a space, so that the script name
# `secrets:scan` stays. `pass` says secret only as a whole word at the end of a name and with
# `=`, so that `--passWithNoTests`, `BYPASS=1` and "make the tests pass: " stay. An option
# hands a secret over as its next word only when its name ends in the word that says secret:
# `--password-stdin` does not.
_SECRET_WORD = r"passw(?:or)?d|pwd|secret|token|credential|(?:api|private|access)[_-]?key"
_PASS = r"(?<![a-z])pass"
_SET = r"(?:\s*=\s*|:\s+)"
_IN_TEXT = (
    re.compile(r"\b[a-z][a-z0-9+.-]*://[^/\s:@]*:([^/\s]+)@"),
    re.compile(
        r"(?i)([\w.-]*(?:(?:"
        + _SECRET_WORD
        + r")[\w.-]*"
        + _SET
        + "|"
        + _PASS
        + r"\s*=\s*))"
        + _VALUE
    ),
    re.compile(r"(?i)(--[\w-]*(?:" + _SECRET_WORD + "|" + _PASS + r")\s+)(?!-)" + _VALUE),
    _BEARER_VALUE,
    re.compile(r"(?i)(\bauthorization:\s*basic\s+)([A-Za-z0-9+/=]{8,})"),
    re.compile(r"(\bcurl\b[^|;&\n]*?\s(?:-u|--user)[\s=]+[\"']?[^\s:\"']+:)([^\s\"']+)"),
)
# What a random value looks like: 20 or more letters and digits, with both among them.
_RANDOM = re.compile(r"(?=[^0-9]*[0-9])(?=[^A-Za-z]*[A-Za-z])[A-Za-z0-9+=]{20,}")

# In a file that is not source code, such as a YAML or an env file, a value needs no quotes.
_UNQUOTED = ("assigned-secret", re.compile(_NAMED + r"\s*[:=]\s*([^\s\"'`,;()=]{8,})"))
_BEARER = ("bearer-token", re.compile(r"(?i)\bbearer\s+([A-Za-z0-9._~+/=-]{20,})"))
_STAND_IN = re.compile(
    r"(?i)x{4,}|\*{3,}|<[^<>]*>|example|sample|changeme|change[-_]me|placeholder|dummy|fake"
    r"|redacted|your[-_]"
)
_ENV_REFERENCE = re.compile(
    r"^\$\w+$|\$\{|\$\(|\{\{|process\.env|import\.meta\.env|os\.environ|os\.getenv"
)
# A line of a key: 40 or more base64 characters with a digit among them, which a long name or
# a path seldom is.
_KEY_BODY = re.compile(r"(?=[A-Za-z+/]*[0-9])[A-Za-z0-9+/]{40,}")
_KEY_LINES = 2
_LOCK_FILES = frozenset(
    {
        "package-lock.json",
        "npm-shrinkwrap.json",
        "yarn.lock",
        "pnpm-lock.yaml",
        "pnpm-lock.yml",
        "bun.lock",
        "bun.lockb",
        "uv.lock",
        "poetry.lock",
        "Pipfile.lock",
        "pdm.lock",
        "Cargo.lock",
        "Gemfile.lock",
        "composer.lock",
        "flake.lock",
        "Podfile.lock",
        "mix.lock",
        "pubspec.lock",
        "go.sum",
    }
)


class Hit(NamedTuple):
    """One credential on a line. `shown` is that line with every secret hidden."""

    line: int
    kind: str
    shown: str


def redact(text: str) -> str:
    """`text` with every secret the patterns find replaced by `[redacted]` and the rest kept."""
    for _, pattern in PATTERNS:
        text = pattern.sub(REDACTED, text)
    for pattern in IN_LOGS:
        text = pattern.sub(lambda found: found[1] + REDACTED, text)
    return text


def _value_hidden(found: re.Match[str]) -> str:
    """The match with its last group, the value, hidden, unless that value says itself that it
    is no secret."""
    value = found[found.re.groups]
    if _stands_in(value.strip("\"'")):
        return found[0]
    start = found.start(found.re.groups) - found.start()
    return found[0][:start] + REDACTED + found[0][start + len(value) :]


def _random_hidden(found: re.Match[str]) -> str:
    return found[1] + REDACTED if _RANDOM.fullmatch(found[2].strip("\"'")) else found[0]


def redact_secrets(text: str) -> str:
    """`text` with its secrets replaced by `[redacted]` and every other value kept, so that a
    command stays the command it is: `NODE_ENV=test jest`. A secret is a credential of a known
    format, the password of a URL or of `curl --user`, the value after a name or an option that
    says secret, what follows `Bearer` or `Basic`, and the value of an environment variable that
    looks random. A placeholder and a reference to an environment variable, as in
    `TOKEN=$TOKEN`, are no secrets."""
    for _, pattern in PATTERNS:
        text = pattern.sub(_value_hidden if pattern.groups else REDACTED, text)
    for pattern in _IN_TEXT:
        text = pattern.sub(_value_hidden, text)
    return _ENV_VALUE.sub(_random_hidden, text)


def redact_secrets_in(value: object) -> object:
    """A JSON value with `redact_secrets` applied to every text in it, the keys of its tables
    included."""
    if isinstance(value, str):
        return redact_secrets(value)
    if isinstance(value, dict):
        entries = cast(dict[str, object], value).items()
        return {redact_secrets(key): redact_secrets_in(inner) for key, inner in entries}
    if isinstance(value, list | tuple):
        return [redact_secrets_in(item) for item in cast(list[object], value)]
    return value


def lock_file(path: str) -> bool:
    """Whether the file is the lock file of a package manager: its hashes are no secrets."""
    return PurePosixPath(path).name in _LOCK_FILES


def _stands_in(value: str) -> bool:
    """Whether the value says itself that it is no secret: a placeholder such as `<your-token>`,
    `xxxx` or `changeme`, or a reference to an environment variable."""
    return bool(_STAND_IN.search(value) or _ENV_REFERENCE.search(value))


def _looks_random(value: str) -> bool:
    return any(char.isalpha() for char in value) and any(char.isdigit() for char in value)


def _key_body(found: re.Match[str], after: Sequence[str]) -> str | None:
    """What follows the header of a private key when a key follows it, on its line or on the
    next ones. A header alone, as in code that looks for one, is no key."""
    rest = found.string[found.end() :].strip()
    if any(_KEY_BODY.search(text) for text in (rest, *after)):
        return rest
    return None


def _secret(kind: str, found: re.Match[str], after: Sequence[str]) -> str | None:
    """The secret text of a match, or None for a match that is no secret."""
    if kind == PRIVATE_KEY:
        return _key_body(found, after)
    if not found.re.groups:
        return None if _stands_in(found[0]) else found[0]
    value = found[1]
    return value if _looks_random(value) and not _stands_in(value) else None


def _found(line: str, after: Sequence[str], code: bool) -> Iterator[tuple[str, str]]:
    patterns = (*PATTERNS, _BEARER) if code else (*PATTERNS, _BEARER, _UNQUOTED)
    for kind, pattern in patterns:
        for found in pattern.finditer(line):
            secret = _secret(kind, found, after)
            if secret is not None:
                yield kind, secret


def _shown(line: str, secrets: Iterable[str]) -> str:
    # The secrets found go first, so that nothing of one stays where `redact` reads the line
    # another way, as it does for a key that follows its header on the same line.
    for secret in secrets:
        line = line.replace(secret, REDACTED) if secret else line
    return redact(line.strip())[:SHOWN_CHARS]


def scan(lines: Sequence[str], added: Iterable[int], code: bool) -> list[Hit]:
    """The credentials on the lines `added` of a file, counted from 1: one hit for each kind a
    line holds. `code` tells a source file, where only a quoted value is a secret, from any
    other file."""
    hits: list[Hit] = []
    for number in added:
        if not 0 < number <= len(lines):
            continue
        line = lines[number - 1]
        found = list(_found(line, lines[number : number + _KEY_LINES], code))
        shown = _shown(line, [secret for _, secret in found])
        hits += [Hit(number, kind, shown) for kind in dict.fromkeys(kind for kind, _ in found)]
    return hits
