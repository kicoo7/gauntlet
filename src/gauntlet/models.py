import shutil
import subprocess
import tempfile
import tomllib
from dataclasses import dataclass
from pathlib import Path
from typing import Any, cast

from gauntlet.errors import UsageError

ROLES = ("plan", "code", "review")
INHERIT = "inherit"
NO_FAMILY = "none"
LIST_TIMEOUT = 60

Table = dict[str, Any]


@dataclass(frozen=True)
class Role:
    name: str
    model: str
    effort: str
    user: bool


@dataclass(frozen=True)
class Choice:
    family: str
    origin: str
    roles: tuple[Role, ...]
    host: str | None = None
    settings: Table | None = None


def _read(path: Path) -> Table:
    try:
        return tomllib.loads(path.read_text(encoding="utf-8"))
    except OSError as error:
        raise UsageError(
            f"cannot read {path}: {error}", "fix the file, then run it again"
        ) from None
    except (tomllib.TOMLDecodeError, UnicodeDecodeError) as error:
        raise UsageError(
            f"{path} is not valid TOML: {error}", "correct the file or delete it, then run again"
        ) from None


def _merge(base: Table, extra: Table) -> Table:
    merged = dict(base)
    for key, value in extra.items():
        if isinstance(value, dict):
            merged[key] = _merge(_table(merged, key), cast(Table, value))
        else:
            merged[key] = value
    return merged


def _table(parent: Table, key: str) -> Table:
    found = parent.get(key, {})
    return cast(Table, found) if isinstance(found, dict) else {}


def load(home: Path) -> tuple[Table, Table]:
    """The packaged defaults with the developer's file laid over them value by value, and the
    developer's file on its own."""
    packaged = _read(Path(__file__).with_name("models.toml"))
    user_file = home / ".gauntlet" / "models.toml"
    own = _read(user_file) if user_file.is_file() else {}
    return _merge(packaged, own), own


def family_of(model: str, table: Table) -> str:
    """The family whose prefix is the longest start of the model id, else NO_FAMILY."""
    families = _table(table, "families")
    prefixes = {name: str(_table(families, name).get("prefix", name)) for name in families}
    matching = [name for name, prefix in prefixes.items() if model.startswith(prefix)]
    return max(matching, key=lambda name: len(prefixes[name]), default=NO_FAMILY)


def _text(value: object, where: str) -> str:
    if not isinstance(value, str):
        raise UsageError(f"{where} must be a text value", "correct ~/.gauntlet/models.toml")
    return value


def _role(name: str, family: str, table: Table, own: Table) -> Role:
    given = _table(_table(_table(table, "families"), family), name)
    mine = _table(_table(_table(own, "families"), family), name)
    where = f"families.{family}.{name}"
    return Role(
        name,
        _text(given.get("model"), f"{where}.model"),
        _text(given.get("effort"), f"{where}.effort"),
        "model" in mine or "effort" in mine,
    )


def _inherited(name: str, table: Table, own: Table) -> Role:
    effort = _text(_table(table, "inherit").get(name), f"inherit.{name}")
    return Role(name, INHERIT, effort, name in _table(own, "inherit"))


def _pick_family(family: str | None, model: str | None, table: Table) -> tuple[str, str]:
    """The family and where it came from."""
    if family is not None:
        if family != NO_FAMILY and family not in _table(table, "families"):
            raise UsageError(f"unknown model family '{family}'", "use a family the file knows")
        return family, f"--family {family}"
    return family_of(model or "", table), f"--model {model}"


def choose(family: str | None, model: str | None, home: Path, host: str | None = None) -> Choice:
    if family is None and model is None:
        raise UsageError(
            "no model family: give --family or the session's model id with --model",
            "ask which model this session runs on, then run gauntlet-next models --model "
            "<the session's model id>",
        )
    table, own = load(home)
    found, origin = _pick_family(family, model, table)
    roles = tuple(
        _inherited(name, table, own) if found == NO_FAMILY else _role(name, found, table, own)
        for name in ROLES
    )
    return Choice(found, origin, roles, host, _host_settings(table, host, found))


def _host_settings(table: Table, host: str | None, family: str) -> Table | None:
    if host is None:
        return None
    hosts = _table(table, "hosts")
    if host not in hosts:
        raise UsageError(f"unknown host '{host}'", f"use one of: {', '.join(hosts)}")
    settings = _table(hosts, host)
    if family != NO_FAMILY and family not in settings.get("families", []):
        raise UsageError(
            f"host '{host}' does not run the family '{family}'",
            f"use --host with one of the hosts that run {family}, or leave --host out",
        )
    return settings


def host_model(settings: Table, role: Role) -> str:
    """The model id as the host names it: with the effort joined on when the host has no
    effort setting of its own."""
    suffix = settings.get("effort_suffix")
    return f"{role.model}{suffix}{role.effort}" if suffix else role.model


def host_values(settings: Table, role: Role) -> dict[str, str]:
    """The role's model and effort under the host's own setting names. A role that keeps the
    session model has none."""
    if role.model == INHERIT:
        return {}
    values = {str(settings.get("model", "model")): host_model(settings, role)}
    if "effort" in settings:
        values[str(settings["effort"])] = role.effort
    return values


def host_form(settings: Table, role: Role) -> str:
    """The host's setting names and values as one line, empty for a role that has none."""
    return " ".join(f"{name}={value}" for name, value in host_values(settings, role).items())


def role_line(role: Role, choice: Choice) -> str:
    line = f"{role.name}: {role.model}, effort {role.effort}"
    if role.user:
        line += " (user)"
    form = host_form(choice.settings, role) if choice.settings is not None else ""
    return f"{line}; {choice.host}: {form}" if form else line


def render(choice: Choice) -> list[str]:
    return [
        f"family {choice.family} (from {choice.origin})",
        *(role_line(role, choice) for role in choice.roles),
    ]


def _role_json(role: Role, choice: Choice) -> Table:
    found: Table = {
        "model": role.model,
        "effort": role.effort,
        "source": "user" if role.user else "default",
    }
    if choice.settings is not None:
        found["host"] = host_values(choice.settings, role)
    return found


def as_json(choice: Choice) -> Table:
    """The family and each role; with --host each role also carries the host's setting names
    and values."""
    return {
        "family": choice.family,
        "roles": {role.name: _role_json(role, choice) for role in choice.roles},
    }


def _wanted(table: Table, own: Table, settings: Table) -> set[str]:
    """Every model id the host has to list: each role of each family it runs."""
    return {
        host_model(settings, _role(name, family, table, own))
        for family in settings.get("families", [])
        for name in ROLES
    }


def _run(command: list[str], shown: str) -> tuple[int, bytes] | str:
    """The exit code and stdout, or why it did not run. Stdout goes to a file, not a pipe, so
    a child the command leaves running does not hold the wait open."""
    with tempfile.TemporaryFile() as out:
        try:
            done = subprocess.run(
                command, stdout=out, stderr=subprocess.DEVNULL, timeout=LIST_TIMEOUT, check=False
            )
        except subprocess.TimeoutExpired:
            return f"{shown} did not finish in {LIST_TIMEOUT} seconds"
        except OSError as error:
            return f"{shown} could not run: {error}"
        out.seek(0)
        return done.returncode, out.read()


def _listed(command: list[str]) -> set[str] | str:
    """The ids the host's list command printed, or why it could not be read."""
    shown = f"'{' '.join(command)}'"
    done = _run(command, shown)
    if isinstance(done, str):
        return done
    if done[0] != 0:
        return f"{shown} failed with exit code {done[0]}"
    try:
        text = done[1].decode("utf-8")
    except UnicodeDecodeError:
        return f"{shown} printed output that is not UTF-8"
    return {line.split()[0] for line in text.splitlines() if line.strip()}


def _check_host(name: str, table: Table, own: Table) -> tuple[bool, str]:
    settings = _table(_table(table, "hosts"), name)
    command = settings.get("models_command")
    if not command:
        return True, f"SKIP {name}: it has no model list"
    if shutil.which(command[0]) is None:
        return True, f"SKIP {name}: {command[0]} is not installed"
    listed = _listed(command)
    if isinstance(listed, str):
        return False, f"FAIL {name}: {listed}"
    wanted = _wanted(table, own, settings)
    missing = sorted(wanted - listed)
    if missing:
        return False, f"FAIL {name}: its list lacks {', '.join(missing)}"
    return True, f"PASS {name}: {len(wanted)} models confirmed"


def check(home: Path) -> list[tuple[bool, str]]:
    """Confirm the defaults against the model list each host prints: one verdict per host."""
    table, own = load(home)
    return [_check_host(name, table, own) for name in _table(table, "hosts")]
