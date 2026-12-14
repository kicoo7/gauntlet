"""The security advisories an audit command reports, read from the JSON of `npm audit`,
`pnpm audit` and `pip-audit`."""

from collections.abc import Callable, Iterator, Mapping
from typing import NamedTuple, cast

from gauntlet import linters, manifests

SEVERE = ("high", "critical")

type _Table = Mapping[str, object]


class Advisory(NamedTuple):
    """One advisory on a package. `severity` is None where the tool does not grade its
    findings, as pip-audit."""

    ecosystem: str
    package: str
    severity: str | None
    title: str

    @property
    def severe(self) -> bool:
        """Whether the advisory fails the gate: graded high or critical, or not graded."""
        return self.severity is None or self.severity in SEVERE


def _table(value: object) -> _Table:
    return cast(_Table, value) if isinstance(value, dict) else {}


def _items(value: object) -> list[object]:
    return cast(list[object], value) if isinstance(value, list) else []


def _text(value: object) -> str:
    return value if isinstance(value, str) else ""


def _npm_title(via: object) -> str:
    """What an entry of npm's report is vulnerable through: the title of its first advisory,
    or the packages it inherits the advisories of."""
    titles = [_text(_table(item).get("title")) for item in _items(via)]
    through = [item for item in _items(via) if isinstance(item, str)]
    return next((title for title in titles if title), f"through {', '.join(through)}")


def _npm(data: _Table) -> Iterator[Advisory]:
    for name, entry in _table(data["vulnerabilities"]).items():
        found = _table(entry)
        yield Advisory(
            manifests.NPM, name, _text(found.get("severity")), _npm_title(found.get("via"))
        )


def _pnpm(data: _Table) -> Iterator[Advisory]:
    for entry in _table(data["advisories"]).values():
        found = _table(entry)
        title = _text(found.get("title")) or _text(found.get("url"))
        name = _text(found.get("module_name"))
        yield Advisory(manifests.NPM, name, _text(found.get("severity")), title)


def _pip_title(vulnerability: _Table) -> str:
    fixes = [_text(version) for version in _items(vulnerability.get("fix_versions"))]
    fixed = f", fixed in {', '.join(fixes)}" if fixes else ""
    return f"{_text(vulnerability.get('id'))}{fixed}"


def _pip(dependencies: object) -> Iterator[Advisory]:
    for dependency in _items(dependencies):
        found = _table(dependency)
        name = manifests.python_name(_text(found.get("name")))
        for vulnerability in _items(found.get("vulns")):
            yield Advisory(manifests.PYTHON, name, None, _pip_title(_table(vulnerability)))


_SHAPES: dict[str, Callable[[_Table], Iterator[Advisory]]] = {
    "vulnerabilities": _npm,
    "advisories": _pnpm,
    "dependencies": lambda data: _pip(data["dependencies"]),
}


def parse(text: str) -> list[Advisory]:
    """The advisories in what an audit command printed: the report of `npm audit --json`
    (`vulnerabilities`), of `pnpm audit --json` and older npm versions (`advisories`), or of
    `pip-audit --format json` (`dependencies`, or a bare list in older versions). Raises
    ValueError when `text` holds no JSON of one of those shapes."""
    data = linters.json_in(text)
    if isinstance(data, list):
        return list(_pip(cast(object, data)))
    table = _table(data)
    shape = next((read for key, read in _SHAPES.items() if key in table), None)
    if shape is None:
        raise ValueError("no report of npm audit, pnpm audit or pip-audit")
    return list(shape(table))
