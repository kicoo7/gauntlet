"""The throwaway trees of HEAD the mutation check runs its tests in, and what keeps a test run
in one of them from reaching the checkout: its own `node_modules` folders, a clean tree between
runs, and a check that the tests of a file import the tree's copy of it."""

import re
import secrets
from collections.abc import Mapping, Sequence
from contextlib import suppress
from pathlib import Path, PurePosixPath

from gauntlet import git_ops
from gauntlet.config import Config
from gauntlet.errors import UsageError

NODE_MODULES = "node_modules"
BIN = ".bin"
# Caches tools write below node_modules, such as Vitest's results in `.vite` or `.vitest`,
# which must land in the tree and not in the checkout's folder.
_OWN_CACHES = (".vite", ".cache")
_IGNORE_SPECIAL = re.compile(r"([\\*?\[!#])")
_QUOTED_PATH = re.compile(r"""['"](/[^'"\n]+)['"]""")


def write(tree: Path, file: str, text: str) -> None:
    """Write `text` to `file` in the tree, never through a link that leads out of it."""
    path = tree / file
    if not git_ops.existing_parent(path.parent).resolve().is_relative_to(tree.resolve()):
        raise UsageError(f"{file} leads out of the throwaway tree {tree}")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def _homes(root: Path, dep_dirs: Sequence[str]) -> tuple[Path, ...]:
    return tuple((root / name).resolve() for name in dep_dirs if (root / name).exists())


def _lead(root: Path, tree: Path, entry: Path) -> Path:
    """Where the tree's entry for `entry` of a checkout's node_modules leads: to the tree's
    copy of what a link into the checkout leads to, such as a workspace package, and to the
    checkout's entry for everything else."""
    if entry.is_symlink():
        found = entry.resolve()
        if found.is_relative_to(root) and (tree / found.relative_to(root)).exists():
            return tree / found.relative_to(root)
    return entry


def _holds_links(entry: Path) -> bool:
    """Whether the entry is a folder of a node_modules that holds links of its own: a scope
    such as `@shop`, or `.bin` with the commands of the packages."""
    folder = entry.name.startswith("@") or entry.name == BIN
    return folder and entry.is_dir() and not entry.is_symlink()


def _fill(root: Path, tree: Path, source: Path, target: Path) -> None:
    target.mkdir()
    for entry in sorted(source.iterdir()):
        if entry.name.startswith(_OWN_CACHES):
            continue
        if _holds_links(entry):
            _fill(root, tree, entry, target / entry.name)
        else:
            (target / entry.name).symlink_to(_lead(root, tree, entry))


def own_dependencies(root: Path, tree: Path, dep_dirs: Sequence[str]) -> None:
    """Turn each `node_modules` link of the tree into a folder of its own that holds a link
    to each entry of the checkout's folder, and so do its scopes and `.bin`. Tools then write
    their caches into the tree, and a workspace package the checkout links in, or the command
    of one in `.bin`, leads to the tree's copy of that package."""
    real = root.resolve()
    for name in dep_dirs:
        folder = tree / name
        if PurePosixPath(name).name == NODE_MODULES and folder.is_symlink():
            source = folder.resolve()
            folder.unlink()
            _fill(real, tree, source, folder)


def _listed(folder: Path) -> list[Path]:
    try:
        return sorted(folder.iterdir())
    except OSError:
        return []


def _packages(folder: Path) -> list[Path]:
    entries: list[Path] = []
    for entry in _listed(folder):
        scoped = entry.name.startswith("@") and entry.is_dir() and not entry.is_symlink()
        entries += _listed(entry) if scoped else [entry]
    return entries


def _package_of(path: Path, root: Path) -> Path:
    """The folder of the package that holds `path`, the nearest with a package.json below the
    checkout's root, or `path` itself without one."""
    for folder in path.parents:
        if folder == root or not folder.is_relative_to(root):
            break
        if (folder / "package.json").is_file():
            return folder
    return path


def _leads(folder: Path, root: Path) -> list[tuple[Path, Path]]:
    """Each link of a node_modules folder with what it leads to: the packages, those pnpm
    hoists into `.pnpm/node_modules`, and the package of each command in `.bin`."""
    packages = [*_packages(folder), *_packages(folder / ".pnpm" / NODE_MODULES)]
    found = [(entry, entry.resolve()) for entry in packages if entry.is_symlink()]
    commands = [entry for entry in _listed(folder / BIN) if entry.is_symlink()]
    return found + [(entry, _package_of(entry.resolve(), root)) for entry in commands]


def _node_link(
    tree: Path, name: str, wanted: Path, root: Path, homes: Sequence[Path]
) -> str | None:
    if PurePosixPath(name).name != NODE_MODULES:
        return None
    for entry, found in _leads(tree / name, root):
        inside = found.is_relative_to(root) and not any(found.is_relative_to(h) for h in homes)
        if inside and wanted.is_relative_to(found):
            return entry.relative_to(tree).as_posix()
    return None


def _named_paths(file: Path) -> list[str]:
    try:
        text = file.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return []
    if file.suffix == ".pth":
        return [line.strip() for line in text.splitlines() if line.startswith("/")]
    return _QUOTED_PATH.findall(text)


def _editable(tree: Path, name: str, wanted: Path, root: Path) -> str | None:
    folder = tree / name
    if not folder.is_symlink():
        return None
    found = [*folder.glob("lib/python*/site-packages/*.pth")]
    found += folder.glob("lib/python*/site-packages/__editable__*finder.py")
    for file in sorted(found):
        for named in _named_paths(file):
            place = Path(named).resolve()
            if place.is_relative_to(root) and wanted.is_relative_to(place):
                return file.relative_to(tree).as_posix()
    return None


def stale_link(root: Path, tree: Path, file: str, dep_dirs: Sequence[str]) -> str | None:
    """The path in the tree through which the tests of `file` would import the checkout's copy
    of it instead of the tree's: a `node_modules` entry that leads into the checkout's folder of
    the file, a command in `.bin` of the checkout's package of the file, or an editable install
    in a linked virtual environment that puts such a folder on Python's path. None when there
    is none."""
    real = root.resolve()
    wanted = real / file
    homes = _homes(real, dep_dirs)
    for name in dep_dirs:
        found = _node_link(tree, name, wanted, real, homes) or _editable(tree, name, wanted, real)
        if found:
            return found
    return None


def _excluded(path: str) -> list[str]:
    return ["-e", "/" + _IGNORE_SPECIAL.sub(r"\\\1", path.strip("/"))]


def clean(tree: Path, settings: Config) -> None:
    """Delete every file of the tree git does not track, ignored files too, except the
    dependency folders and the copies of `linkPaths`."""
    kept = [part for path in (*settings.dep_dirs, *settings.link_paths) for part in _excluded(path)]
    git_ops.git("clean", "-ffdxq", *kept, cwd=tree)


def hide(tree: Path, files: Sequence[str]) -> None:
    """Have git in the tree take the tracked `files` as unchanged, so a test that asks git
    cannot tell a mutated file."""
    found = sorted(git_ops.tracked(tree, files))
    if found:
        git_ops.git(
            "--literal-pathspecs", "update-index", "--skip-worktree", "--", *found, cwd=tree
        )


def _make(root: Path, head: str, name: str, settings: Config, texts: Mapping[str, str]) -> Path:
    tree = git_ops.create_tree(root, head, name, settings.dep_dirs, settings.link_paths)
    try:
        own_dependencies(root, tree, settings.dep_dirs)
    except OSError as error:
        message = f"the dependency folders of the tree '{name}' could not be made: {error}"
        raise UsageError(message) from error
    for file, text in texts.items():
        write(tree, file, text)
    hide(tree, list(texts))
    return tree


def open_trees(
    root: Path, settings: Config, texts: Mapping[str, str], count: int, names: list[str]
) -> list[Path]:
    """Make `count` throwaway trees of HEAD with `texts`, {file: text}, written in, and add
    the name of each to `names` before it is made, so that a tree an interruption leaves half
    made is still removed."""
    head = git_ops.git("rev-parse", "HEAD", cwd=root).strip()
    made: list[Path] = []
    for number in range(1, count + 1):
        name = f"gate-mutant-{number}-{secrets.token_hex(3)}"
        names.append(name)
        made.append(_make(root, head, name, settings, texts))
    return made


def remove_trees(root: Path, names: Sequence[str], dep_dirs: Sequence[str]) -> None:
    """Remove every tree of `names` that is there, with its git worktree record."""
    for name in names:
        with suppress(UsageError, OSError):
            git_ops.remove_tree(root, name, dep_dirs)


def missing_dep_dirs(root: Path, files: Sequence[str], dep_dirs: Sequence[str]) -> list[str]:
    """The dependency folders the checkout has in a folder of `files`, named like an entry of
    `dep_dirs` but not one of them, which a throwaway tree therefore lacks: the `node_modules`
    of a pnpm workspace package, for one."""
    names = {PurePosixPath(name).name for name in dep_dirs}
    places = {
        (folder / name).as_posix()
        for file in files
        for folder in PurePosixPath(file).parents
        for name in names
    }
    return sorted(place for place in places if place not in dep_dirs and (root / place).is_dir())
