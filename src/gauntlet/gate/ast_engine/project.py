import json
import os
import re
from collections.abc import Iterable, Iterator, Mapping
from dataclasses import dataclass
from functools import cached_property
from pathlib import Path
from typing import cast

import yaml

from gauntlet.core.config import Json
from gauntlet.core.errors import UsageError
from gauntlet.gate.gate_checks import glob_pattern

_CONFIGS = ("tsconfig.json", "jsconfig.json")
_STRING = r'"(?:\\.|[^"\\])*"'
_COMMENT = re.compile(rf"({_STRING})|//[^\n]*|/\*.*?\*/", re.DOTALL)
_TRAILING_COMMA = re.compile(rf"({_STRING})|,(\s*[}}\]])")


def join(folder: Path, relative: str) -> Path:
    return Path(os.path.normpath(folder / relative))


def loose_json(text: str) -> Json:
    """Parse JSON that may hold `//` and `/* */` comments and trailing commas, as
    tsconfig.json files do. Raises ValueError for anything else that is not JSON."""
    text = _COMMENT.sub(lambda found: found[1] or " ", text.removeprefix("\ufeff"))
    text = _TRAILING_COMMA.sub(lambda found: found[1] or found[2], text)
    return cast(Json, json.loads(text))


def read_object(path: Path) -> dict[str, Json]:
    try:
        raw = loose_json(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as error:
        raise UsageError(f"{path} cannot be read as JSON: {error}") from error
    if not isinstance(raw, dict):
        raise UsageError(f"{path} must hold one JSON object")
    return raw


def _strings(value: object) -> list[str]:
    items = cast(list[object], value) if isinstance(value, list) else []
    return [item for item in items if isinstance(item, str)]


def _fits(pattern: str, name: str) -> str | None:
    """What the `*` of the pattern stands for in `name`: empty for a pattern without one, None
    when the pattern does not fit."""
    prefix, star, suffix = pattern.partition("*")
    if not star:
        return "" if name == pattern else None
    long_enough = len(name) >= len(prefix) + len(suffix)
    if not (long_enough and name.startswith(prefix) and name.endswith(suffix)):
        return None
    return name[len(prefix) : len(name) - len(suffix)]


def best_fit(patterns: Iterable[str], name: str) -> tuple[str, str] | None:
    """The pattern that fits `name` best, with what its `*` stands for: an exact one first,
    then the one with the longest text before its `*`."""
    fits = [(pattern, found) for pattern in patterns if (found := _fits(pattern, name)) is not None]
    return max(
        fits, key=lambda fit: ("*" not in fit[0], len(fit[0].partition("*")[0])), default=None
    )


@dataclass(frozen=True)
class Aliases:
    """What a tsconfig.json or jsconfig.json says about module names. `base_url` is a folder,
    and the targets of `paths` start from it, or from `paths_from` (the folder of the file
    that defines `paths`) when there is none."""

    base_url: Path | None = None
    paths: Mapping[str, tuple[str, ...]] | None = None
    paths_from: Path | None = None

    def over(self, parent: "Aliases") -> "Aliases":
        mine = self.paths is not None
        return Aliases(
            self.base_url or parent.base_url,
            self.paths if mine else parent.paths,
            self.paths_from if mine else parent.paths_from,
        )

    def candidates(self, specifier: str) -> Iterator[Path]:
        """The places the specifier may stand for, best first."""
        start = self.base_url or self.paths_from
        fit = best_fit(self.paths or (), specifier)
        if fit is not None and start is not None and self.paths is not None:
            for target in self.paths[fit[0]]:
                yield join(start, target.replace("*", fit[1]))
        if self.base_url is not None:
            yield join(self.base_url, specifier)


def _paths(value: Json) -> dict[str, tuple[str, ...]] | None:
    if not isinstance(value, dict):
        return None
    return {pattern: tuple(_strings(targets)) for pattern, targets in value.items()}


def _own(config: Path, raw: Mapping[str, Json]) -> Aliases:
    options = raw.get("compilerOptions")
    if not isinstance(options, dict):
        return Aliases()
    base_url = options.get("baseUrl")
    return Aliases(
        join(config.parent, base_url) if isinstance(base_url, str) else None,
        _paths(options.get("paths")),
        config.parent,
    )


def _extended(config: Path, raw: Mapping[str, Json]) -> list[Path]:
    named = raw.get("extends")
    found: list[Path] = []
    for value in _strings(named) or [named]:
        if isinstance(value, str) and value.startswith("."):
            target = join(config.parent, value)
            found.append(target if target.suffix == ".json" else Path(f"{target}.json"))
    return found


def _load(config: Path, seen: frozenset[Path]) -> Aliases:
    raw = read_object(config)
    merged = Aliases()
    for parent in _extended(config, raw):
        if parent not in seen and parent.is_file():
            merged = _load(parent, seen | {config}).over(merged)
    return _own(config, raw).over(merged)


def _nearest_config(root: Path, folder: Path) -> Path | None:
    top = Path(os.path.realpath(root))
    for current in (folder, *folder.parents):
        if not Path(os.path.realpath(current)).is_relative_to(top):
            break
        for name in _CONFIGS:
            if (current / name).is_file():
                return current / name
    return None


@dataclass(frozen=True)
class Package:
    """One workspace package: its folder and its package.json."""

    folder: Path
    manifest: Mapping[str, Json]

    def candidates(self, inner: str) -> Iterator[Path]:
        """The places `<name>/<inner>` may stand for, or the package's entry for an empty
        `inner`, best first."""
        exported = _exported(self.manifest.get("exports"), f"./{inner}" if inner else ".")
        if inner:
            yield from self._targets(*exported)
            yield self.folder / inner
            yield self.folder / "src" / inner
        else:
            entries = (self.manifest.get("source"), self.manifest.get("main"), *exported)
            yield from self._targets(*entries)
            yield self.folder / "src" / "index"
            yield self.folder / "index"

    def _targets(self, *names: Json) -> Iterator[Path]:
        for name in names:
            if isinstance(name, str):
                yield join(self.folder, name)


def _entry_strings(value: Json) -> Iterator[str]:
    if isinstance(value, str):
        yield value
    for inner in value.values() if isinstance(value, dict) else _list(value):
        yield from _entry_strings(inner)


def _list(value: Json) -> list[Json]:
    return value if isinstance(value, list) else []


def _exported(exports: Json, key: str) -> Iterator[str]:
    """The files the `exports` of a package.json give for the subpath `key`, in the order
    they are written. An `exports` without subpath keys is the entry `.` itself."""
    table: Mapping[str, Json] = {".": exports}
    if isinstance(exports, dict) and any(name.startswith(".") for name in exports):
        table = exports
    fit = best_fit(table, key)
    if fit is not None:
        for target in _entry_strings(table[fit[0]]):
            yield target.replace("*", fit[1])


def _pnpm_patterns(root: Path) -> list[str]:
    path = root / "pnpm-workspace.yaml"
    if not path.is_file():
        return []
    try:
        raw = cast(object, yaml.safe_load(path.read_text(encoding="utf-8")))
    except (OSError, yaml.YAMLError) as error:
        raise UsageError(f"{path} cannot be read as YAML: {error}") from error
    packages = cast(dict[str, object], raw).get("packages") if isinstance(raw, dict) else None
    return _strings(packages)


def _workspace_patterns(root: Path) -> list[str]:
    manifest = root / "package.json"
    spaces = read_object(manifest).get("workspaces") if manifest.is_file() else None
    if isinstance(spaces, dict):
        spaces = spaces.get("packages")
    found = [*_strings(spaces), *_pnpm_patterns(root)]
    return [pattern.removeprefix("./").rstrip("/") for pattern in found]


def _package_folders(root: Path) -> Iterator[Path]:
    for current, folders, files in os.walk(root):
        folders[:] = sorted(
            name for name in folders if name != "node_modules" and not name.startswith(".")
        )
        if "package.json" in files:
            yield Path(current)


def _packages(root: Path) -> dict[str, Package]:
    patterns = _workspace_patterns(root)
    wanted = [glob_pattern(pattern) for pattern in patterns if not pattern.startswith("!")]
    unwanted = [glob_pattern(pattern[1:]) for pattern in patterns if pattern.startswith("!")]
    found: dict[str, Package] = {}
    for folder in _package_folders(root) if wanted else ():
        place = folder.relative_to(root).as_posix()
        if any(glob.fullmatch(place) for glob in unwanted):
            continue
        if any(glob.fullmatch(place) for glob in wanted):
            manifest = read_object(folder / "package.json")
            name = manifest.get("name")
            if isinstance(name, str):
                found.setdefault(name, Package(folder, manifest))
    return found


class Project:
    """What one run of the resolver has read about a checkout: its tsconfig.json and
    jsconfig.json files and its workspace packages, each read once."""

    def __init__(self, root: Path) -> None:
        self.root = root
        self._aliases: dict[Path, Aliases] = {}

    @cached_property
    def packages(self) -> Mapping[str, Package]:
        return _packages(self.root)

    def aliases(self, folder: Path) -> Aliases:
        """The aliases of the nearest tsconfig.json or jsconfig.json at or above `folder`."""
        config = _nearest_config(self.root, folder)
        if config is None:
            return Aliases()
        if config not in self._aliases:
            self._aliases[config] = _load(config, frozenset())
        return self._aliases[config]

    def package_candidates(self, specifier: str) -> Iterator[Path]:
        """The places a workspace package name, with or without a path inside the package,
        may stand for."""
        for name, package in self.packages.items():
            if specifier == name or specifier.startswith(f"{name}/"):
                yield from package.candidates(specifier[len(name) + 1 :])
