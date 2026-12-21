"""How a repository names its branches, writes its commit subjects and lays out its pull
requests, read from git and from the pull-request templates it tracks."""

import re
from collections import Counter
from collections.abc import Iterator
from pathlib import Path

from gauntlet.core import git_ops
from gauntlet.setup.scan_files import Checkout

HISTORY = 100
STYLES = ("conventional", "ticket", "sentence")

_CONVENTIONAL = re.compile(r"[a-z]+(?:\([^)]*\))?!?: \S")
_TICKET = re.compile(r"\[?[A-Z][A-Z0-9]+-\d+\]?[:\s]")
_MERGED = (
    re.compile(r"Merge pull request #\d+ from [^/\s]+/(\S+)"),
    re.compile(r"Merge (?:remote-tracking )?branch '(?:origin/)?([^']+)'"),
)
_REFS = ("refs/heads/", "refs/remotes/origin/")
_TEMPLATE = re.compile(r"(?:\.github/|docs/)?pull_request_template(?:\.md|/[^/]+\.md)")
_HEADING = re.compile(r"#{1,6}\s+\S")
_FENCE = re.compile(r"\s*(?:```|~~~)")


def _log(root: Path, *options: str) -> list[str]:
    out = git_ops.try_git("log", f"--max-count={HISTORY}", "--format=%s", *options, cwd=root)
    return (out or "").splitlines()


def style_of(subject: str) -> str:
    """How a commit subject is written: `conventional` for `type(scope): text`, `ticket` for
    one that starts with an issue key such as `SHOP-12`, else `sentence`."""
    if _CONVENTIONAL.match(subject):
        return "conventional"
    return "ticket" if _TICKET.match(subject) else "sentence"


def _commit_subjects(root: Path) -> dict[str, object]:
    subjects = _log(root, "--no-merges")
    counts = Counter(style_of(subject) for subject in subjects)
    styles = [
        {
            "style": style,
            "commits": count,
            "share": round(count / len(subjects), 2),
            "example": next(subject for subject in subjects if style_of(subject) == style),
        }
        for style, count in sorted(counts.items(), key=lambda item: (-item[1], item[0]))
    ]
    return {"read": len(subjects), "styles": styles}


def _ref_names(root: Path) -> Iterator[str]:
    out = git_ops.try_git("for-each-ref", "--format=%(refname)", *_REFS, cwd=root) or ""
    for ref in out.splitlines():
        yield next(ref.removeprefix(prefix) for prefix in _REFS if ref.startswith(prefix))


def _merged_names(root: Path) -> Iterator[str]:
    for subject in _log(root, "--merges"):
        for pattern in _MERGED:
            found = pattern.match(subject)
            if found:
                yield found[1]


def _branches(root: Path, default: str | None) -> dict[str, object]:
    names = {*_ref_names(root), *_merged_names(root)} - {"HEAD", default}
    prefixes = Counter(name.split("/", 1)[0] for name in names if "/" in name)
    return {
        "read": len(names),
        "prefixes": [
            {"prefix": prefix, "branches": count}
            for prefix, count in sorted(prefixes.items(), key=lambda item: (-item[1], item[0]))
        ],
        "unprefixed": sum("/" not in name for name in names),
    }


def headings(text: str) -> list[str]:
    """The Markdown headings of a text, as written, without the ones inside a code block."""
    found: list[str] = []
    fenced = False
    for line in text.splitlines():
        if _FENCE.match(line):
            fenced = not fenced
        elif not fenced and _HEADING.match(line):
            found.append(line.strip())
    return found


def _pr_templates(tree: Checkout) -> list[dict[str, object]]:
    paths = [path for path in tree.tracked if _TEMPLATE.fullmatch(path.lower())]
    return [{"path": path, "headings": headings(tree.text(path) or "")} for path in paths]


def facts(tree: Checkout) -> dict[str, object]:
    """The default branch `origin/HEAD` names (None when it is not set), the branch HEAD is on
    (None when it is on none), the prefixes of the branch names in use, how the last `HISTORY`
    commit subjects are written, and each pull-request template with its headings."""
    default = git_ops.origin_default_branch(tree.root)
    return {
        "defaultBranch": default,
        "currentBranch": git_ops.current_branch(tree.root),
        "branches": _branches(tree.root, default),
        "commitSubjects": _commit_subjects(tree.root),
        "prTemplates": _pr_templates(tree),
    }
