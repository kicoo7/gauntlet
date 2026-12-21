import os
import re
from collections.abc import Iterable, Iterator
from dataclasses import dataclass
from functools import partial
from itertools import chain
from pathlib import Path

from gauntlet.core.errors import UsageError
from gauntlet.gate.ast_engine import specifiers
from gauntlet.gate.ast_engine.project import Project, join
from gauntlet.gate.ast_engine.specifiers import Import
from gauntlet.gate.ast_engine.syntax import StrPath, parse, supported

_RELATIVE = re.compile(r"\.\.?(/|$)")
_SOURCE_OF = {
    ".js": (".ts", ".tsx", ".d.ts"),
    ".jsx": (".tsx",),
    ".mjs": (".mts",),
    ".cjs": (".cts",),
}
_EXTENSIONS = (".ts", ".tsx", ".d.ts", ".mts", ".cts", ".js", ".jsx", ".mjs", ".cjs", ".json")


@dataclass(frozen=True)
class Edge:
    """One import that leads to a file of the checkout. `source` and `target` are paths from
    the root with forward slashes, `specifier`, `line` and `type_only` are those of the import."""

    source: str
    target: str
    specifier: str
    line: int
    type_only: bool = False


def _spellings(path: Path) -> Iterator[Path]:
    """The files a module path without or with an extension may mean, best first: the
    TypeScript source behind a `.js` name, the path itself, the path with an extension, and
    the index file of a folder."""
    for extension in _SOURCE_OF.get(path.suffix, ()):
        yield path.with_suffix(extension)
    yield path
    for extension in _EXTENSIONS:
        yield path.with_name(path.name + extension)
    for extension in _EXTENSIONS:
        yield path / f"index{extension}"


def _file(root: Path, spellings: Iterable[Path]) -> str | None:
    for path in spellings:
        if path.is_relative_to(root) and path.is_file():
            return path.relative_to(root).as_posix()
    return None


def _script_targets(project: Project, importer: Path, found: Import) -> list[str]:
    if _RELATIVE.match(found.specifier):
        places = iter([join(importer.parent, found.specifier)])
    else:
        places = chain(
            project.aliases(importer.parent).candidates(found.specifier),
            project.package_candidates(found.specifier),
        )
    hits = (_file(project.root, _spellings(place)) for place in places)
    first = next((hit for hit in hits if hit is not None), None)
    return [first] if first is not None else []


def _folders_up(root: Path, importer: Path) -> Iterator[Path]:
    """Each folder from the importing file's folder up to the root, nearest first, inside the
    real root."""
    top = Path(os.path.realpath(root))
    for folder in importer.parents:
        if not Path(os.path.realpath(folder)).is_relative_to(top):
            break
        yield folder


def _python_bases(root: Path, importer: Path) -> Iterator[Path]:
    """The folders an absolute Python import may start from: the root, then the `src` folder
    of every folder between the importing file and the root."""
    yield root
    for folder in _folders_up(root, importer):
        yield folder / "src"


def _python_start(root: Path, importer: Path, module: str, nearest: bool) -> list[Path]:
    dots = len(module) - len(module.lstrip("."))
    if dots:
        return [join(importer.parent, "/".join([".."] * (dots - 1)) or ".")]
    near = list(_folders_up(root, importer)) if nearest else []
    return [*near, *_python_bases(root, importer)]


def _module_files(root: Path, place: Path, names: tuple[str, ...]) -> list[str]:
    """The files `from <place> import <names>` reads: the module file, or for a package each
    name that is a module of it, and the package's own file for the names that are not."""
    module = _file(root, [place.with_name(f"{place.name}.py")])
    if module is not None or not place.is_dir():
        return [module] if module is not None else []
    inner = [_file(root, [place / f"{name}.py", place / name / "__init__.py"]) for name in names]
    whole = _file(root, [place / "__init__.py"]) if None in inner or not inner else None
    return [found for found in dict.fromkeys([*inner, whole]) if found is not None]


def _module_path(specifier: str) -> str:
    """The relative path of a dotted module name, or `.` for a bare relative import."""
    return "/".join(part for part in specifier.split(".") if part) or "."


def _start_targets(root: Path, start: Path, found: Import, own: str) -> list[str]:
    """The files the import `found` reads when its module path starts at `start`, without the
    importing file `own`."""
    place = join(start, _module_path(found.specifier))
    return [name for name in _module_files(root, place, found.names) if name != own]


def _python_targets(project: Project, importer: Path, found: Import, *, nearest: bool) -> list[str]:
    """The targets of the first start that has any; with `nearest`, those of every start, as
    the lock path cannot tell which same-named module pytest loads and over-locking is safe."""
    own = importer.relative_to(project.root).as_posix()
    starts = _python_start(project.root, importer, found.specifier, nearest)
    hits = (_start_targets(project.root, start, found, own) for start in starts)
    if nearest:
        return list(dict.fromkeys(chain.from_iterable(hits)))
    for targets in hits:
        if targets:
            return targets
    return []


def _read(project: Project, name: str) -> str:
    try:
        return (project.root / name).read_text(encoding="utf-8", errors="replace")
    except OSError as error:
        raise UsageError(f"{name} cannot be read: {error}") from error


def _edges(project: Project, name: str, nearest: bool) -> Iterator[Edge]:
    importer = join(project.root, name)
    if not importer.is_relative_to(project.root):
        raise UsageError(f"{name} is not inside {project.root}")
    parsed = parse(name, _read(project, name))
    targets = partial(_python_targets, nearest=nearest) if parsed.python else _script_targets
    for found in specifiers.of(parsed):
        for target in targets(project, importer, found):
            yield Edge(name, target, found.specifier, found.line, found.type_only)


def resolve_imports(root: StrPath, files: Iterable[str], *, nearest: bool = False) -> list[Edge]:
    """The imports of `files` (paths from `root`) that lead to a file inside `root`. An import
    that leads nowhere in the checkout is an outside package and is left out, and so is a file
    without a grammar, which has no imports to read.

    JavaScript and TypeScript:
    - a relative specifier, tried as written, with each source extension and as a folder with
      an index file; a `.js`, `.jsx`, `.mjs` or `.cjs` specifier finds the TypeScript source
      beside it first
    - `paths` and `baseUrl` of the nearest tsconfig.json or jsconfig.json at or above the
      importing file, with its relative `extends` followed; the first target that exists wins
    - the name of a workspace package (the `workspaces` of the root package.json and the
      `packages` of pnpm-workspace.yaml), alone or with a path inside the package: its
      `source`, `main` and `exports`, then `src/index.*` and `index.*`

    Python:
    - a relative import, from the folder of the importing file
    - an absolute import of a module that exists under the root or under a `src` folder at or
      above the importing file
    - with `nearest`, an absolute import also tries each folder from the importing file's
      folder up to the root, as pytest's rootdir import path lets a test import a module
      beside it, and leads to the matching module in every one of those folders and bases,
      not only the first; it is off by default, as the resolver for product imports is #23's

    `from package import name` leads to `package/name.py` when that is a module, else to
    `package/__init__.py`.

    Raises ParseError when one of the files does not parse cleanly, and UsageError when a
    file lies outside `root` or when a file, a tsconfig.json, a jsconfig.json, a package.json
    or pnpm-workspace.yaml cannot be read."""
    project = Project(Path(os.path.abspath(root)))
    edges: list[Edge] = []
    for name in files:
        if supported(name):
            edges += _edges(project, name, nearest)
    return edges
