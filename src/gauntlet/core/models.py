"""`gauntlet-next models`: the model and the effort each role runs on, for the model family of
the session. The defaults come from the packaged `models.toml`, a developer's own values from
`~/.gauntlet/models.toml` replace them one at a time, `--host` adds the form a host takes them
in, and `--check` looks every model up in the list a host prints."""

import argparse
import importlib.resources
import json
import os
import re
import selectors
import shutil
import signal
import subprocess
import time
import tomllib
from collections.abc import Callable, Iterator, Mapping, Sequence
from contextlib import suppress
from pathlib import Path
from typing import NamedTuple, cast

from gauntlet.core.errors import UsageError
from gauntlet.gate.static import secret_scan

ROLES = ("plan", "plan_review", "code", "review")
ALIASES = {"verifier": "review", "qa": "code"}
_FOLLOWS = {"plan_review": "review"}
EFFORTS = ("low", "medium", "high")
INHERIT = "inherit"
USER_FILE = "~/.gauntlet/models.toml"
BUILT_IN = "the built-in models.toml"
LIST_TIMEOUT = 60.0
LIST_LIMIT = 1024 * 1024
LONGEST_NAME = 200
_LONGEST_SHOWN = 500
_CHUNK = 65536
_POLL = 0.05
_AGAIN = "gauntlet-next models"

type Key = tuple[str, ...]
type Value = str | tuple[str, ...]

_FAMILY, _HOST, _ROLE = "<family>", "<host>", "<role>"
_SETTINGS: tuple[tuple[Key, str], ...] = (
    (("families", _FAMILY, "prefix"), "name"),
    (("families", _FAMILY, _ROLE, "model"), "name"),
    (("families", _FAMILY, _ROLE, "effort"), "effort"),
    (("inherit", _ROLE), "effort"),
    (("hosts", _HOST, "model"), "name"),
    (("hosts", _HOST, "effort"), "name"),
    (("hosts", _HOST, "effort_suffix"), "suffix"),
    (("hosts", _HOST, "models_command"), "words"),
    (("hosts", _HOST, "families"), "words"),
)
_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:/@\[\]+-]*")
_SUFFIX = re.compile(r"[._:/@-]")
_LABELS = {"pass": "PASS", "fail": "FAIL", "unread": "FAIL", "skip": "SKIP"}


class Options(NamedTuple):
    family: str | None
    model: str | None
    host: str | None
    json: bool
    check: bool


class Verdict(NamedTuple):
    ok: bool
    next_step: str


class Role(NamedTuple):
    """What one role runs on. `model` is INHERIT when its subagent keeps the session model, and
    `source` says where the values came from: default, user or inherit."""

    model: str
    effort: str
    source: str


class Table(NamedTuple):
    """Every setting of the built-in file with the developer's own laid over it, one value at a
    time. `user` holds the keys the developer's file set."""

    values: Mapping[Key, Value]
    user: frozenset[Key]

    def text(self, *key: str) -> str | None:
        value = self.values.get(key)
        return value if isinstance(value, str) else None

    def words(self, *key: str) -> tuple[str, ...] | None:
        value = self.values.get(key)
        return value if isinstance(value, tuple) else None

    def names(self, group: str) -> list[str]:
        """The families or the hosts that have a setting, in the order the files name them."""
        return list(dict.fromkeys(key[1] for key in self.values if key[0] == group))


class _Checked(NamedTuple):
    """What `--check` found for one host. `status` is pass, fail (a model is missing), unread
    (its list could not be read) or skip."""

    host: str
    status: str
    details: list[str]


class _Unread(Exception):
    """The command that prints a host's models gave no list."""


class _TooLong(Exception):
    """A command wrote more than LIST_LIMIT bytes to one of its streams."""


def _safe(text: str) -> str:
    """`text` with its credentials hidden. A long text is not shown at all: the search for
    credentials takes time that grows with the square of its length."""
    if len(text) > _LONGEST_SHOWN:
        return f"[{len(text)} characters, not shown]"
    return secret_scan.redact(text)


def _shown(value: object) -> str:
    return _safe(json.dumps(value, default=str))


def _bad(file: str, message: str, fix: str) -> UsageError:
    return UsageError(f"{file}: {message}", f"{fix} in {file}, then run the same command again")


def _is_name(value: object) -> bool:
    if not isinstance(value, str) or len(value) > LONGEST_NAME or not _NAME.fullmatch(value):
        return False
    return secret_scan.redact(value) == value


def _is_effort(value: object) -> bool:
    return isinstance(value, str) and value in EFFORTS


def _is_suffix(value: object) -> bool:
    return isinstance(value, str) and bool(_SUFFIX.fullmatch(value))


def _is_word(value: object) -> bool:
    if not isinstance(value, str) or len(value) > LONGEST_NAME:
        return False
    return bool(value.strip()) and value.isprintable()


def _is_words(value: object) -> bool:
    if not isinstance(value, list) or not value:
        return False
    return all(_is_word(word) for word in cast(list[object], value))


_KINDS: dict[str, tuple[Callable[[object], bool], str]] = {
    "name": (
        _is_name,
        f"a name of at most {LONGEST_NAME} letters, digits and . _ : / @ + - [ ]",
    ),
    "effort": (_is_effort, f"one of {', '.join(EFFORTS)}"),
    "suffix": (_is_suffix, "one of the characters . _ : / @ -"),
    "words": (_is_words, f"a list of words of at most {LONGEST_NAME} characters"),
}


def _leaves(value: object, trail: Key = ()) -> Iterator[tuple[Key, object]]:
    if isinstance(value, dict):
        for name, inner in cast(dict[str, object], value).items():
            yield from _leaves(inner, (*trail, name))
    else:
        yield trail, value


def _slot(part: str, slot: str) -> str | None:
    """`part` as a setting's key holds it, or None when it does not fit `slot`. A role's other
    name becomes the role, and a family's name is held in lower case."""
    if slot == _ROLE:
        role = ALIASES.get(part, part)
        return role if role in ROLES else None
    if slot == _FAMILY:
        return part.lower() if _is_name(part) else None
    if slot == _HOST:
        return part if _is_name(part) else None
    return part if part == slot else None


def _placed(key: Key, shape: Key) -> Key | None:
    if len(key) != len(shape):
        return None
    parts = [_slot(part, slot) for part, slot in zip(key, shape, strict=True)]
    return None if None in parts else tuple(part for part in parts if part)


def _setting(key: Key) -> tuple[Key, str] | None:
    """The key a file's key stands for and the kind of its value, or None for a key that is no
    setting."""
    for shape, kind in _SETTINGS:
        placed = _placed(key, shape)
        if placed:
            return placed, kind
    return None


def _names_no_role(key: Key) -> bool:
    if len(key) < 3 or key[0] != "families" or key[2] == "prefix":
        return False
    return _slot(key[2], _ROLE) is None


def _unknown(file: str, key: Key) -> UsageError:
    name = _shown(".".join(key))
    if _names_no_role(key):
        others = ", ".join(f"{alias} for {role}" for alias, role in ALIASES.items())
        roles = f"the roles are {', '.join(ROLES)} (and {others})"
        return _bad(file, f"{name} names no role: {roles}", f"name one of the roles in {name}")
    settings = ", ".join(".".join(shape) for shape, _ in _SETTINGS)
    return _bad(
        file, f"{name} is not a setting: the settings are {settings}", f"correct or delete {name}"
    )


def _twice(file: str, first: Key, second: Key) -> UsageError:
    names = f"{_shown('.'.join(first))} and {_shown('.'.join(second))}"
    return _bad(
        file,
        f"{names} set the same value: the case of a family's name does not count, and "
        f"{', '.join(ALIASES)} are other names of {', '.join(ALIASES.values())}",
        f"keep one of {names}",
    )


def _checked(file: str, key: Key, kind: str, value: object) -> Value:
    fits, expected = _KINDS[kind]
    if not fits(value):
        name = _shown(".".join(key))
        raise _bad(file, f"{name} must be {expected}, not {_shown(value)}", f"correct {name}")
    return tuple(cast(list[str], value)) if isinstance(value, list) else cast(str, value)


def _settings(text: str, file: str) -> dict[Key, Value]:
    try:
        raw = tomllib.loads(text)
    except ValueError as error:
        why = _safe(str(error))
        raise _bad(file, f"it cannot be read as TOML: {why}", "correct the TOML") from error
    found: dict[Key, Value] = {}
    named: dict[Key, Key] = {}
    for key, value in _leaves(raw):
        setting = _setting(key)
        if setting is None:
            raise _unknown(file, key)
        placed, kind = setting
        if placed in named:
            raise _twice(file, named[placed], key)
        named[placed] = key
        found[placed] = _checked(file, key, kind, value)
    return found


def _user_text() -> str | None:
    path = Path.home() / ".gauntlet" / "models.toml"
    try:
        return path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return None
    except (OSError, ValueError) as error:
        why = secret_scan.redact(str(error))
        raise _bad(USER_FILE, f"it cannot be read: {why}", "make it a readable file") from error


def load() -> Table:
    """The settings of the packaged `models.toml` with those of the developer's own file laid
    over them."""
    packaged = importlib.resources.files("gauntlet.core").joinpath("models.toml")
    values = _settings(packaged.read_text(encoding="utf-8"), BUILT_IN)
    text = _user_text()
    own = _settings(text, USER_FILE) if text is not None else {}
    return Table({**values, **own}, frozenset(own))


def _by_prefix(table: Table, model: str) -> str | None:
    """The family whose prefix starts the model ID, whatever the case of the two: the one with
    the longest prefix when several do."""
    found = [
        (len(prefix), family)
        for family in table.names("families")
        if (prefix := table.text("families", family, "prefix"))
        and model.lower().startswith(prefix.lower())
    ]
    return max(found)[1] if found else None


def _named(family: str | None) -> str:
    if family is None:
        raise UsageError(
            "the model family of the session is not known: neither --model nor --family is given",
            f"run {_AGAIN} --model <the model ID of your session>, with the options you gave",
        )
    return family


def _refuse_unusable(table: Table, options: Options) -> None:
    if options.family is not None and not _is_name(options.family):
        raise UsageError(
            f"--family {_shown(options.family)} is not the name of a model family",
            f"run {_AGAIN} with --family and one of {', '.join(table.names('families'))}, or with "
            "--model <the model ID of your session>",
        )
    if options.model is not None and not options.model.strip():
        raise UsageError(
            "--model is empty: it takes the model ID of the session",
            f"run {_AGAIN} --model <the model ID of your session>, with the options you gave",
        )


def _family(table: Table, options: Options) -> str | None:
    """The family of the session in lower case, or None when the model ID names none."""
    _refuse_unusable(table, options)
    asked = options.family.lower() if options.family is not None else None
    if options.model is None:
        return _named(asked)
    inferred = _by_prefix(table, options.model)
    if inferred is None or asked in (None, inferred):
        return asked or inferred
    raise UsageError(
        f"--family {_shown(options.family)} and --model {_shown(options.model)} disagree: the "
        f"prefix of the model ID names the family {inferred}",
        f"pass --model alone, or --family alone to take another family's models, and run "
        f"{_AGAIN} again",
    )


def _source(table: Table, used: Sequence[Key], model: str | None) -> str:
    if any(key in table.user for key in used):
        return "user"
    return "default" if model else INHERIT


def _sets(table: Table, *place: str) -> bool:
    """Whether the developer's file sets a value at `place` or under it."""
    return any(key[: len(place)] == place for key in table.user)


def _follows(table: Table, role: str, *stem: str) -> str:
    """The role whose values `role` takes at `stem`: the role it follows when the developer's
    file sets that one there and nothing of `role`, as a file written before `role` existed
    does, and else `role` itself."""
    followed = _FOLLOWS.get(role, role)
    return followed if _sets(table, *stem, followed) and not _sets(table, *stem, role) else role


def _role(table: Table, family: str | None, role: str) -> Role:
    """What the role runs on. Where the developer's file sets `review` and no `plan_review`,
    in a family or in [inherit], plan_review takes the whole `review` value of that place."""
    cell = ("families", family or "", _follows(table, role, "families", family or ""))
    model, effort = table.text(*cell, "model"), table.text(*cell, "effort")
    inherit = ("inherit", _follows(table, cell[2], "inherit"))
    used = ((*cell, "model"), (*cell, "effort") if effort else inherit)
    kept = cast(str, table.values[inherit])
    return Role(model or INHERIT, effort or kept, _source(table, used, model))


def _host_id(table: Table, host: str, role: Role) -> str:
    """The model of the role as the host names it."""
    suffix = table.text("hosts", host, "effort_suffix")
    return f"{role.model}{suffix}{role.effort}" if suffix else role.model


def _host_form(table: Table, host: str, role: Role) -> dict[str, str]:
    """{setting of the host's subagent: value} for the role. A role that keeps the session
    model sets no model."""
    model_key, effort_key = table.text("hosts", host, "model"), table.text("hosts", host, "effort")
    form: dict[str, str] = {}
    if model_key and role.model != INHERIT:
        form[model_key] = _host_id(table, host, role)
    if effort_key:
        form[effort_key] = role.effort
    return form


def _known_host(table: Table, host: str) -> str:
    hosts = table.names("hosts")
    if host not in hosts:
        raise UsageError(
            f"{_shown(host)} is not a host this version knows: the hosts are {', '.join(hosts)}",
            "pass one of those hosts with --host, or leave --host out, and run the command again",
        )
    return host


def _runs(table: Table, host: str) -> list[str] | None:
    """The families the host runs, in lower case, or None for a host that names none."""
    families = table.words("hosts", host, "families")
    return None if families is None else [family.lower() for family in families]


def _foreign(table: Table, host: str | None, family: str | None) -> bool:
    """Whether the host names the families it runs and the family is not one of them."""
    if host is None or family is None:
        return False
    runs = _runs(table, host)
    return runs is not None and family not in runs


def _notes(table: Table, host: str | None, family: str | None) -> list[str]:
    if host is None:
        return []
    if _foreign(table, host, family):
        runs = ", ".join(_runs(table, host) or ())
        return [
            f"{host} does not run the models of the family {family} (it runs {runs}): its "
            "subagents keep the session model"
        ]
    if table.text("hosts", host, "effort") or table.text("hosts", host, "effort_suffix"):
        return []
    return [f"{host} has no effort setting: give a subagent its model only"]


def _with_defaults(table: Table) -> list[str]:
    return [
        family
        for family in table.names("families")
        if any(table.text("families", family, role, "model") for role in ROLES)
    ]


def _defaults_hint(table: Table) -> str:
    defaults = _with_defaults(table)
    if defaults:
        return f"the families with defaults are {', '.join(defaults)}"
    return f"set per-role models in {USER_FILE} to override"


def _next(table: Table, options: Options, family: str | None, roles: Mapping[str, Role]) -> str:
    kept = [name for name, role in roles.items() if role.model == INHERIT]
    given = [name for name in roles if name not in kept]
    if given and _foreign(table, options.host, family):
        return (
            f"keep the session model for every subagent and say so: {options.host} does not run "
            f"the models of the family {family}"
        )
    if not kept:
        return (
            "give each subagent the model and the effort of its role; where the host cannot set "
            "them, keep the session model and say so"
        )
    if given:
        return (
            f"give the subagents of {', '.join(given)} their model and effort, and keep the "
            f"session model for {', '.join(kept)}"
        )
    if family:
        what = f"the family {_shown(family)} has no default model"
    else:
        what = f"the prefix of the model {_shown(options.model)} names no family with defaults"
    return f"keep the session model for every subagent and say so: {what} ({_defaults_hint(table)})"


def _forms(
    table: Table, host: str | None, family: str | None, roles: Mapping[str, Role]
) -> dict[str, dict[str, str]]:
    """{role: its settings on the host}, and nothing without a host or on a host that does not
    run the family."""
    if host is None or _foreign(table, _known_host(table, host), family):
        return {}
    return {name: _host_form(table, host, role) for name, role in roles.items()}


def resolve(model: str | None, family: str | None, host: str) -> dict[str, dict[str, str]]:
    """{role: its settings on the host} for the session's model or family, as `models --host`
    shows them; a role without a model sets no model."""
    table = load()
    found = _family(table, Options(family, model, host, False, False))
    return _forms(table, host, found, {name: _role(table, found, name) for name in ROLES})


def ensure_host_runs(model: str | None, family: str | None, host: str) -> None:
    """Raise UsageError when `host` names the families it runs and the session's family is
    not among them."""
    table = load()
    known = _known_host(table, host)
    found = _family(table, Options(family, model, known, False, False))
    runs = _runs(table, known)
    if found is None or runs is None or found in runs:
        return
    raise UsageError(
        f"--host {known} only installs Claude Code hooks and runs {', '.join(runs)}, not {found}",
        "non-Claude hosts use agent-mode receipts via gauntlet-next receipt record",
    )


def _entry(role: Role, host: str | None, form: Mapping[str, str] | None) -> dict[str, object]:
    """The role as `--json` shows it. With a host it has a `host`, which is null when the host
    gives no form."""
    entry: dict[str, object] = dict(role._asdict())
    if host is not None:
        entry["host"] = form
    return entry


def _line(name: str, role: Role, host: str | None, form: Mapping[str, str] | None) -> str:
    line = f"{name}: model={role.model} effort={role.effort} source={role.source}"
    if form is None:
        return line
    settings = " ".join(f"{key}={value}" for key, value in form.items())
    return f"{line} | {host}: {settings or 'nothing to set'}"


def _show(table: Table, options: Options) -> Verdict:
    family = _family(table, options)
    roles = {name: _role(table, family, name) for name in ROLES}
    forms = _forms(table, options.host, family, roles)
    notes = _notes(table, options.host, family)
    if options.json:
        entries = {
            name: _entry(role, options.host, forms.get(name)) for name, role in roles.items()
        }
        print(json.dumps({"family": family, "roles": entries, "notes": notes}))
    else:
        lines = [_line(name, role, options.host, forms.get(name)) for name, role in roles.items()]
        print("\n".join([*lines, *(f"note: {note}" for note in notes)]))
    return Verdict(True, _next(table, options, family, roles))


def _release(process: subprocess.Popen[bytes]) -> None:
    for stream in (process.stdout, process.stderr):
        if stream is not None:
            stream.close()


def _stop(process: subprocess.Popen[bytes]) -> None:
    """Kill the command with everything in its process group and let go of its pipes: a process
    that left the group may hold them open, and nobody waits for it."""
    with suppress(OSError):
        os.killpg(process.pid, signal.SIGKILL)
    _release(process)
    process.wait()


def _left(command: Sequence[str], deadline: float) -> float:
    left = deadline - time.monotonic()
    if left <= 0:
        raise subprocess.TimeoutExpired(list(command), LIST_TIMEOUT)
    return left


def _take(selector: selectors.BaseSelector, key: selectors.SelectorKey) -> None:
    """Move what the stream has ready into its buffer, and let go of a stream that ended."""
    chunk = os.read(key.fd, _CHUNK)
    if not chunk:
        selector.unregister(key.fileobj)
    buffer = cast(bytearray, key.data)
    buffer.extend(chunk)
    if len(buffer) > LIST_LIMIT:
        raise _TooLong


def _read(
    process: subprocess.Popen[bytes], command: Sequence[str], deadline: float
) -> tuple[bytes, bytes]:
    """What the command wrote to stdout and stderr until both ended, or until it exited and
    nothing more was ready: a process it left behind may hold them open for ever."""
    out, err = bytearray(), bytearray()
    with selectors.DefaultSelector() as selector:
        for stream, buffer in ((process.stdout, out), (process.stderr, err)):
            if stream is not None:
                selector.register(stream, selectors.EVENT_READ, buffer)
        while selector.get_map():
            exited = process.poll() is not None
            ready = selector.select(min(_left(command, deadline), _POLL))
            if exited and not ready:
                break
            for key, _ in ready:
                _take(selector, key)
    return bytes(out), bytes(err)


def _answer(command: Sequence[str]) -> tuple[int, str, str]:
    """The exit code, stdout and stderr of the command. It runs in a process group of its own,
    so that a time limit also stops what the command started."""
    process = subprocess.Popen(
        list(command),
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        start_new_session=True,
    )
    deadline = time.monotonic() + LIST_TIMEOUT
    try:
        out, err = _read(process, command, deadline)
        code = process.wait(timeout=_left(command, deadline))
    except BaseException:
        _stop(process)
        raise
    _release(process)
    return code, out.decode("utf-8", "replace"), err.decode("utf-8", "replace")


def _last_line(*outputs: str) -> str:
    lines = [line.strip() for output in outputs for line in output.splitlines() if line.strip()]
    return _safe(lines[-1]) if lines else "it printed nothing"


def _ids(out: str) -> set[str]:
    """The model IDs in a list that holds one model per line, its ID first."""
    first = (line.split()[0] for line in out.splitlines() if line.strip())
    return {word for word in first if _NAME.fullmatch(word)}


def _listed(command: Sequence[str], shown: str) -> set[str]:
    try:
        code, out, err = _answer(command)
    except subprocess.TimeoutExpired:
        raise _Unread(f"'{shown}' did not answer within {LIST_TIMEOUT:g} seconds") from None
    except _TooLong:
        why = f"printed more than {LIST_LIMIT} bytes, too much for a model list"
        raise _Unread(f"'{shown}' {why}") from None
    except OSError as error:
        raise _Unread(f"'{shown}' could not start: {error}") from error
    if code != 0:
        raise _Unread(f"'{shown}' exited with {code}: {_last_line(out, err)}")
    if not _ids(out):
        raise _Unread(f"'{shown}' printed no model: {_last_line(err, out)}")
    return _ids(out)


def _cells(table: Table, host: str) -> list[tuple[str, str, Role]]:
    """(family, role, what it runs on) for each role that has a model, in the families the
    host runs."""
    families = _runs(table, host) or table.names("families")
    cells = [(family, name, _role(table, family, name)) for family in families for name in ROLES]
    return [cell for cell in cells if cell[2].model != INHERIT]


def _compared(table: Table, host: str, listed: set[str], shown: str) -> _Checked:
    cells = _cells(table, host)
    if not cells:
        why = "no role has a model in the families it runs, so nothing was compared"
        return _Checked(host, "skip", [why])
    missing = [
        f"{family} {name}: '{_host_id(table, host, role)}' ({role.model} at {role.effort}, "
        f"source {role.source}) is not in the list '{shown}' printed; set another model for the "
        f"role in {USER_FILE}"
        for family, name, role in cells
        if _host_id(table, host, role) not in listed
    ]
    if missing:
        return _Checked(host, "fail", missing)
    families = ", ".join(dict.fromkeys(family for family, _, _ in cells))
    found = f"'{shown}' lists the model of each of the {len(cells)} roles of {families}"
    return _Checked(host, "pass", [found])


def _check_host(table: Table, host: str) -> _Checked:
    command = table.words("hosts", host, "models_command")
    if command is None:
        why = "it has no command that prints its models, so nothing was compared"
        return _Checked(host, "skip", [why])
    if shutil.which(command[0]) is None:
        why = f"'{command[0]}' is not installed here, so its model list was not read"
        return _Checked(host, "skip", [why])
    shown = _safe(" ".join(command))
    try:
        listed = _listed(command, shown)
    except _Unread as error:
        return _Checked(host, "unread", [str(error)])
    return _compared(table, host, listed, shown)


def _hosts(done: Sequence[_Checked], *statuses: str) -> list[str]:
    return [one.host for one in done if one.status in statuses]


def _check_next(done: Sequence[_Checked]) -> str:
    checked, failed = _hosts(done, "pass", "fail"), _hosts(done, "fail")
    unread = _hosts(done, "unread")
    counts = f"hosts checked: {len(checked)} of {len(done)}, skipped: {len(_hosts(done, 'skip'))}"
    steps: list[str] = []
    if failed:
        steps.append(
            f"tell the user which models {', '.join(failed)} no longer offers, and put a model "
            f"it does offer into {USER_FILE} for each role named above"
        )
    if unread:
        steps.append(
            f"make the command that prints the models of {', '.join(unread)} work (sign in to "
            "the host if it asks)"
        )
    if steps:
        return f"{'; '.join(steps)}; then run {_AGAIN} --check again ({counts})"
    if not checked:
        return f"treat no model as confirmed: no host printed a model list here ({counts})"
    return (
        "continue: every model of a checked host is on offer, and a skipped host is not "
        f"confirmed ({counts})"
    )


def _check(table: Table, options: Options) -> Verdict:
    hosts = [_known_host(table, options.host)] if options.host else table.names("hosts")
    done = [_check_host(table, host) for host in hosts]
    for one in done:
        for detail in one.details:
            print(secret_scan.redact(f"{_LABELS[one.status]} {one.host}: {detail}"))
    return Verdict(not _hosts(done, "fail", "unread"), _check_next(done))


def run(options: Options) -> Verdict:
    if not options.check:
        return _show(load(), options)
    if options.family or options.model or options.json:
        raise UsageError(
            "--check takes no other option than --host",
            f"run {_AGAIN} --check, or {_AGAIN} --check --host <name> for one host",
        )
    return _check(load(), options)


def add_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--family", metavar="NAME", help="the model family of the session")
    parser.add_argument(
        "--model", metavar="ID", help="the model ID of the session: its prefix names the family"
    )
    parser.add_argument(
        "--host",
        metavar="NAME",
        help="add each role in the form this host takes it; with --check, check this host only",
    )
    parser.add_argument(
        "--json", action="store_true", help="print one JSON object instead of a line per role"
    )
    parser.add_argument(
        "--check",
        action="store_true",
        help="look every role's model up in the model list each host prints",
    )
