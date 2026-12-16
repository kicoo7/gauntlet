"""The conventions of a repository the setup skill reads: the prefixes of the branch names it
has used, the styles of the commit subjects of its default branch and its pull request
templates. Nothing here writes a file."""

from collections import Counter
from dataclasses import dataclass
from pathlib import Path
from typing import NamedTuple

from gauntlet import conventions, git_ops

STYLES = ("conventional", "ticket", "sentence")
_TEMPLATE_FOLDER = "pull_request_template"
_ORIGIN = "refs/remotes/origin/"
_USUAL_DEFAULTS = ("main", "master")


class Prefix(NamedTuple):
    """A branch name prefix, like "feat/", and how many branch names have it."""

    prefix: str
    branches: int


class Style(NamedTuple):
    name: str
    commits: int


@dataclass(frozen=True)
class Conventions:
    """The branch prefixes, the most used first, the number of branch names without one, and
    the subject styles of the last commits of `base`, in the order of `STYLES`."""

    prefixes: tuple[Prefix, ...]
    without_prefix: int
    base: str
    styles: tuple[Style, ...]

    @property
    def commits(self) -> int:
        return sum(style.commits for style in self.styles)


def _names_a_commit(root: Path, ref: str) -> bool:
    return (
        git_ops.try_git("rev-parse", "--verify", "--quiet", f"{ref}^{{commit}}", cwd=root)
        is not None
    )


def _prefixes(names: list[str]) -> tuple[tuple[Prefix, ...], int]:
    counts = Counter(conventions.branch_prefix(name) for name in names)
    without = counts.pop(None, 0)
    found = [Prefix(f"{prefix}/", branches) for prefix, branches in counts.items() if prefix]
    return tuple(sorted(found, key=lambda prefix: (-prefix.branches, prefix.prefix))), without


def _styles(root: Path, base: str) -> tuple[Style, ...]:
    log = git_ops.git(
        "log", "--no-merges", f"-n{conventions.SAMPLE}", "--format=%s", base, "--", cwd=root
    )
    subjects = conventions.counted([line for line in log.splitlines() if line.strip()])
    counts = Counter(conventions.subject_style(subject) for subject in subjects)
    return tuple(Style(name, counts[name]) for name in STYLES)


def _head_branches(root: Path) -> tuple[str, ...]:
    """The branch HEAD is on and the branch of origin it tracks, the names taken as the
    default branch when origin names none and has no main or master."""
    upstream = git_ops.try_git(
        "rev-parse", "--verify", "--quiet", "--symbolic-full-name", "@{upstream}", cwd=root
    )
    tracked = (upstream or "").strip()
    twin = tracked.removeprefix(_ORIGIN) if tracked.startswith(_ORIGIN) else None
    return tuple(name for name in (git_ops.current_branch(root), twin) if name)


def _default_branch(root: Path) -> str | None:
    """The default branch origin/HEAD names, when it names a commit, else the first of origin's
    main and master that names a commit. An origin set up by a push has no origin/HEAD."""
    named = git_ops.origin_default_branch(root)
    if named and _names_a_commit(root, f"{_ORIGIN}HEAD"):
        return named
    return next(
        (name for name in _USUAL_DEFAULTS if _names_a_commit(root, f"{_ORIGIN}{name}")), None
    )


def read(root: Path) -> Conventions:
    """The conventions of the checkout at `root`, read from `origin/<default branch>` when
    origin names its default branch and that names a commit, or else has a main or master,
    else from HEAD; none when HEAD names no commit."""
    default = _default_branch(root)
    if default:
        ref, base, skip = f"{_ORIGIN}{default}", f"origin/{default}", (default,)
    else:
        ref, base, skip = "HEAD", "HEAD", _head_branches(root)
    if not _names_a_commit(root, ref):
        return Conventions((), 0, base, tuple(Style(name, 0) for name in STYLES))
    prefixes, without = _prefixes(conventions.branch_names(root, ref, skip))
    return Conventions(prefixes, without, base, _styles(root, ref))


def _template_folders(github: Path) -> list[Path]:
    """The folders of .github named PULL_REQUEST_TEMPLATE in any letter case."""
    if not github.is_dir():
        return []
    return [path for path in github.iterdir() if path.name.lower() == _TEMPLATE_FOLDER]


def _markdown_files(folder: Path) -> list[Path]:
    if not folder.is_dir():
        return []
    return [path for path in folder.iterdir() if path.suffix.lower() == ".md" and path.is_file()]


def _folder_templates(root: Path) -> list[str]:
    """The Markdown files of .github/PULL_REQUEST_TEMPLATE/, sorted."""
    return sorted(
        path.relative_to(root).as_posix()
        for folder in _template_folders(root / ".github")
        for path in _markdown_files(folder)
    )


def pr_templates(root: Path) -> tuple[str, ...]:
    """The default pull request template, then the templates of .github/PULL_REQUEST_TEMPLATE/,
    sorted."""
    default = conventions.pr_template(root)[0]
    return (*([default] if default else []), *_folder_templates(root))
