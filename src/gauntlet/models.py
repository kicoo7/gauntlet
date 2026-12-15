import tomllib
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from gauntlet.errors import UsageError

ROLES = ("plan", "code", "review")
INHERIT = "inherit"
NO_FAMILY = "none"
USER_FILE = Path(".gauntlet") / "models.toml"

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
    except tomllib.TOMLDecodeError as error:
        raise UsageError(
            f"{path} is not valid TOML: {error}", "correct the file or delete it, then run again"
        ) from None


def _merge(base: Table, extra: Table) -> Table:
    merged = dict(base)
    for key, value in extra.items():
        found = merged.get(key)
        merged[key] = (
            _merge(found if isinstance(found, dict) else {}, value)
            if isinstance(value, dict)
            else value
        )
    return merged


def _table(parent: Table, key: str) -> Table:
    found = parent.get(key, {})
    return found if isinstance(found, dict) else {}


def load(home: Path) -> tuple[Table, Table]:
    """The packaged defaults with the developer's file laid over them value by value, and the
    developer's file on its own."""
    packaged = _read(Path(__file__).with_name("models.toml"))
    user_file = home / USER_FILE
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


def choose(family: str | None, model: str | None, home: Path, host: str | None = None) -> Choice:
    if family is None and model is None:
        raise UsageError(
            "no model family: give --family or the session's model id with --model",
            "ask which model this session runs on, then run gauntlet-next models --model "
            "<the session's model id>",
        )
    table, own = load(home)
    if family is None:
        assert model is not None
        found, origin = family_of(model, table), f"--model {model}"
    else:
        found, origin = family, f"--family {family}"
        if found != NO_FAMILY and found not in _table(table, "families"):
            raise UsageError(f"unknown model family '{found}'", "use a family the file knows")
    roles = tuple(
        _inherited(name, table, own) if found == NO_FAMILY else _role(name, found, table, own)
        for name in ROLES
    )
    settings = _host_settings(table, host, found)
    return Choice(found, origin, roles, host, settings)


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


def host_form(settings: Table, role: Role) -> str:
    """The role's model and effort under the host's own setting names. A role that keeps the
    session model has none."""
    if role.model == INHERIT:
        return ""
    parts = [f"{settings.get('model', 'model')}={host_model(settings, role)}"]
    if "effort" in settings:
        parts.append(f"{settings['effort']}={role.effort}")
    return " ".join(parts)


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


def as_json(choice: Choice) -> Table:
    return {
        "family": choice.family,
        "roles": {
            role.name: {
                "model": role.model,
                "effort": role.effort,
                "source": "user" if role.user else "default",
            }
            for role in choice.roles
        },
    }
