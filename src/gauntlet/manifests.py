"""The dependencies a repository declares and locks: the names and versions in its manifests
(`package.json`, `pyproject.toml`, `requirements*.txt`) and in the lock files of npm, pnpm,
Yarn, uv and Poetry."""

import json
import re
import tomllib
from collections.abc import Callable, Iterable, Iterator, Mapping
from fnmatch import fnmatchcase
from pathlib import PurePosixPath
from typing import cast

import yaml

NPM = "npm"
PYTHON = "python"

PACKAGE_FIELDS = ("dependencies", "devDependencies", "peerDependencies", "optionalDependencies")

type _Table = Mapping[str, object]
type _Found = Iterator[tuple[str, str]]

_REQUIREMENT = re.compile(r"\s*([A-Za-z0-9][A-Za-z0-9._-]*)\s*(?=$|[\[<>=!~;@(])(.*)")
_COMMENT = re.compile(r"(^|\s)#.*")
_SEPARATORS = re.compile(r"[-_.]+")
_YARN_VERSION = re.compile(r"""\s+version:?\s+["']?([^"'\s]+)""")


def python_name(name: str) -> str:
    """The name PyPI knows a package by: lower case, with `-` for each run of `-`, `_`, `.`."""
    return _SEPARATORS.sub("-", name).lower()


def _table(value: object) -> _Table:
    return cast(_Table, value) if isinstance(value, dict) else {}


def _strings(value: object) -> list[str]:
    items = cast(list[object], value) if isinstance(value, list) else []
    return [item for item in items if isinstance(item, str)]


def _object(text: str, load: Callable[[str], object]) -> _Table:
    loaded = load(text)
    if not isinstance(loaded, dict):
        raise ValueError("it does not hold one object")
    return cast(_Table, loaded)


def _requirement(written: str) -> _Found:
    found = _REQUIREMENT.fullmatch(written)
    if found:
        yield python_name(found[1]), found[2].strip()


def _package_json(text: str) -> _Found:
    data = _object(text, json.loads)
    for field in PACKAGE_FIELDS:
        for name, spec in _table(data.get(field)).items():
            yield name, str(spec)


def _poetry_tables(poetry: _Table) -> Iterator[_Table]:
    yield _table(poetry.get("dependencies"))
    yield _table(poetry.get("dev-dependencies"))
    for group in _table(poetry.get("group")).values():
        yield _table(_table(group).get("dependencies"))


def _poetry(poetry: _Table) -> _Found:
    for table in _poetry_tables(poetry):
        for name, spec in table.items():
            if name != "python":
                yield python_name(name), json.dumps(spec, sort_keys=True, default=str)


def _requirement_lists(data: _Table) -> Iterator[object]:
    project, tool = _table(data.get("project")), _table(data.get("tool"))
    yield project.get("dependencies")
    yield from _table(project.get("optional-dependencies")).values()
    yield from _table(data.get("dependency-groups")).values()
    yield _table(tool.get("uv")).get("dev-dependencies")


def _pyproject(text: str) -> _Found:
    data = _object(text, tomllib.loads)
    for requirements in _requirement_lists(data):
        for written in _strings(requirements):
            yield from _requirement(written)
    yield from _poetry(_table(_table(data.get("tool")).get("poetry")))


def _requirements(text: str) -> _Found:
    for line in text.replace("\\\n", " ").splitlines():
        # An option line such as "-r base.txt" and a path or URL start with no name.
        written = _COMMENT.sub("", line).strip()
        yield from _requirement(written)


def _version(entry: object) -> str:
    """The version an entry of a lock file pins, or "" for one without, such as a link."""
    version = _table(entry).get("version")
    return version if isinstance(version, str) else ""


def _npm_nested(dependencies: _Table) -> _Found:
    for name, entry in dependencies.items():
        yield name, _version(entry)
        yield from _npm_nested(_table(_table(entry).get("dependencies")))


def _package_lock(text: str) -> _Found:
    data = _object(text, json.loads)
    if "packages" not in data:
        yield from _npm_nested(_table(data.get("dependencies")))
        return
    for place, entry in _table(data["packages"]).items():
        _, inside, name = place.rpartition("node_modules/")
        if inside:
            yield name, _version(entry)


def _pnpm_key(key: str) -> tuple[str, str]:
    """(name, version) of a key of `packages` in a pnpm lock file: `/name/1.0.0` in its oldest
    form, then `/name@1.0.0` and `name@1.0.0`, each with the peers in brackets after it."""
    plain = key.removeprefix("/").partition("(")[0]
    separator = "@" if plain.rfind("@") > 0 else "/"
    name, _, version = plain.rpartition(separator)
    return name, version


def _pnpm_lock(text: str) -> _Found:
    data = _object(text, yaml.safe_load)
    for key in _table(data.get("packages")):
        yield _pnpm_key(key)


def _yarn_lock(text: str) -> _Found:
    name = ""
    for line in text.splitlines():
        version = _YARN_VERSION.match(line)
        if version and name:
            yield name, version[1]
        elif line[:1] not in ("", " ", "#") and line.endswith(":"):
            first = line.split(",")[0].strip("\"':")
            name = first[: max(first.find("@", 1), 0)]


def _toml_lock(text: str) -> _Found:
    packages = _object(text, tomllib.loads).get("package")
    for package in cast(list[object], packages) if isinstance(packages, list) else []:
        name = _table(package).get("name")
        if isinstance(name, str):
            yield python_name(name), _version(package)


_MANIFESTS: dict[str, tuple[str, Callable[[str], _Found]]] = {
    "package.json": (NPM, _package_json),
    "pyproject.toml": (PYTHON, _pyproject),
    "requirements*.txt": (PYTHON, _requirements),
}
_LOCKS: dict[str, tuple[str, Callable[[str], _Found]]] = {
    "package-lock.json": (NPM, _package_lock),
    "npm-shrinkwrap.json": (NPM, _package_lock),
    "pnpm-lock.yaml": (NPM, _pnpm_lock),
    "yarn.lock": (NPM, _yarn_lock),
    "uv.lock": (PYTHON, _toml_lock),
    "poetry.lock": (PYTHON, _toml_lock),
}


def _in_requirements(path: PurePosixPath) -> bool:
    return path.parent.name == "requirements" and path.suffix == ".txt"


def _reader(
    path: str, readers: Mapping[str, tuple[str, Callable[[str], _Found]]]
) -> tuple[str, Callable[[str], _Found]] | None:
    pure = PurePosixPath(path)
    if "requirements*.txt" in readers and _in_requirements(pure):
        return readers["requirements*.txt"]
    return next((found for glob, found in readers.items() if fnmatchcase(pure.name, glob)), None)


def is_manifest(path: str) -> bool:
    """Whether the file declares dependencies: a `package.json`, a `pyproject.toml` or a
    `requirements*.txt`, in any folder."""
    return _reader(path, _MANIFESTS) is not None


def is_lock(path: str) -> bool:
    """Whether the file is a lock file this module reads."""
    return _reader(path, _LOCKS) is not None


def _read(
    path: str, text: str, readers: Mapping[str, tuple[str, Callable[[str], _Found]]]
) -> dict[tuple[str, str], str]:
    found = _reader(path, readers)
    if found is None:
        return {}
    ecosystem, read = found
    try:
        pairs = list(read(text))
    except (ValueError, yaml.YAMLError, RecursionError) as error:
        raise ValueError(f"{path} cannot be read: {error}") from error
    return merged((ecosystem, name, spec) for name, spec in pairs)


def merged(found: Iterable[tuple[str, str, str]]) -> dict[tuple[str, str], str]:
    """{(ecosystem, name): every version written for it, sorted and joined}."""
    specs: dict[tuple[str, str], set[str]] = {}
    for ecosystem, name, spec in found:
        specs.setdefault((ecosystem, name), set()).add(spec)
    return {key: ", ".join(sorted(values)) for key, values in specs.items()}


def declared(path: str, text: str) -> dict[tuple[str, str], str]:
    """{(ecosystem, name): version specs} of the dependencies a manifest declares, where the
    ecosystem is `NPM` or `PYTHON`. A `package.json` gives `dependencies`, `devDependencies`,
    `peerDependencies` and `optionalDependencies`. A `pyproject.toml` gives
    `project.dependencies`, `project.optional-dependencies`, `dependency-groups`,
    `tool.uv.dev-dependencies` and the dependencies of `tool.poetry` with its groups. A
    requirements file gives each requirement that starts with a name. Python names come back
    as `python_name` writes them. Raises ValueError for a file that does not parse."""
    return _read(path, text, _MANIFESTS)


def locked(path: str, text: str) -> dict[tuple[str, str], str]:
    """{(ecosystem, name): versions} of the packages a lock file pins: `package-lock.json`,
    `npm-shrinkwrap.json`, `pnpm-lock.yaml`, `yarn.lock`, `uv.lock` or `poetry.lock`. Raises
    ValueError for a file that does not parse."""
    return _read(path, text, _LOCKS)
