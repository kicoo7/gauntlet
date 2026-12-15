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


def choose(family: str | None, model: str | None, home: Path) -> Choice:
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
    return Choice(found, origin, roles)


def role_line(role: Role) -> str:
    line = f"{role.name}: {role.model}, effort {role.effort}"
    return f"{line} (user)" if role.user else line


def render(choice: Choice) -> list[str]:
    return [
        f"family {choice.family} (from {choice.origin})",
        *(role_line(role) for role in choice.roles),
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
