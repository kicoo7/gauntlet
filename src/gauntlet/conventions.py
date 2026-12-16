"""The gate's checks of the repository's own conventions: the prefix of branch names, the form
of commit subjects and the headings of the pull request template.

Each convention is read from the repository and enforced only where the repository shows it
clearly, because a false alarm costs the agent an attempt: a check that finds no clear
convention is skipped and says why."""

import json
import os
import re
from collections.abc import Sequence
from pathlib import Path
from typing import NamedTuple, cast

from gauntlet import git_ops
from gauntlet.anticheat import Scope, many
from gauntlet.gate_checks import Context, Result

BRANCH_NAME = "branch-name"
COMMIT_FORMAT = "commit-format"
PR_TEMPLATE = "pr-template"
NAMES = (BRANCH_NAME, COMMIT_FORMAT, PR_TEMPLATE)

PR_BODY = ".gauntlet/pr.md"
SHARE = 0.8
MIN_SAMPLES = 10
SAMPLE = 50
MERGES = 200
NAMED = 10

CONVENTIONAL = (
    "'<type>(<scope>): <subject>' or '<type>: <subject>', such as 'feat(cart): add codes'"
)
_CONVENTIONAL = re.compile(r"[a-z]+(?:\([^()]+\))?!?: \S")
_TICKET = re.compile(r"\[?[A-Z][A-Z0-9]+-\d+\]?[:\s]")
_NEUTRAL = re.compile(r'Revert "|fixup! |squash! |amend! |Merge |Initial commit$')
_BOTS = ("dependabot/", "renovate/", "release-please--", "snyk-", "greenkeeper/", "imgbot/")
_SQUASHED = re.compile(r".*\(#\d+\)$")
_PREFIX = re.compile(r"([A-Za-z0-9._-]+)/.")
_MERGED = (
    re.compile(r"Merge pull request #\d+ from [^/\s]+/(\S+)"),
    re.compile(r"Merge (?:remote-tracking )?branch '(?:origin/)?([^']+)'"),
)
_COMMITLINT = (
    "commitlint.config.js",
    "commitlint.config.cjs",
    "commitlint.config.mjs",
    "commitlint.config.ts",
    "commitlint.config.cts",
    "commitlint.config.mts",
    ".commitlintrc",
    ".commitlintrc.json",
    ".commitlintrc.yaml",
    ".commitlintrc.yml",
    ".commitlintrc.js",
    ".commitlintrc.cjs",
    ".commitlintrc.mjs",
    ".commitlintrc.ts",
    ".commitlintrc.cts",
)
_CONVENTIONAL_PRESETS = ("config-conventional", "config-angular")
_EXTENDS = re.compile(r"""["']?extends["']?\s*[:=]\s*(\[[^\]]*\]|(?:\s*\n\s*-[^\n]*)+|[^\n,}]+)""")
_CODE_COMMENT = re.compile(r"/\*.*?\*/|//[^\n]*|#[^\n]*", re.DOTALL)
_CUSTOM = ("parserPreset", "type-case", "headerPattern")
_TEMPLATE = "pull_request_template.md"
_TEMPLATE_FOLDERS = (".github", "", "docs")
_HEADING = re.compile(r" {0,3}(#{1,6})\s+(.*?)(?:\s+#+)?\s*$")
_FENCE = re.compile(r" {0,3}(`{3,}|~{3,})\s*(.*?)\s*$")
_COMMENT = re.compile(r"<!--.*?-->", re.DOTALL)


def _lines(root: Path, *args: str) -> list[str]:
    return [line for line in git_ops.git(*args, cwd=root).splitlines() if line.strip()]


def _merged_names(root: Path, base: str) -> list[str]:
    subjects = _lines(
        root, "log", "--merges", "--first-parent", f"-n{MERGES}", "--format=%s", base, "--"
    )
    return [
        found[1] for subject in subjects for pattern in _MERGED if (found := pattern.match(subject))
    ]


def branch_names(root: Path, base: str, skip: Sequence[str]) -> list[str]:
    """The names of the branches the repository has had: those on `origin`, and those that
    merge commits of the base branch name, without the branches of bots. `skip` lists names to
    leave out."""
    remote = _lines(root, "for-each-ref", "--format=%(refname:strip=3)", "refs/remotes/origin")
    names = [*remote, *_merged_names(root, base)]
    return [
        name
        for name in dict.fromkeys(names)
        if name not in ("HEAD", *skip) and not name.startswith(_BOTS)
    ]


def branch_prefix(name: str) -> str | None:
    """The prefix of a branch name, like 'feat' of 'feat/cart', or None."""
    found = _PREFIX.match(name)
    return found[1] if found else None


def _branch_name(scope: Scope) -> Result:
    context = scope.context
    branch = git_ops.current_branch(context.root)
    if branch is None:
        return Result(BRANCH_NAME, "skip", "HEAD is on no branch")
    skip = (branch, context.settings.default_branch)
    names = branch_names(context.root, context.base, skip)
    if len(names) < MIN_SAMPLES:
        return Result(
            BRANCH_NAME,
            "skip",
            f"{many(len(names), 'other branch name')} known, {MIN_SAMPLES} needed",
        )
    prefixes = [prefix for name in names if (prefix := branch_prefix(name))]
    shown = f"{len(prefixes)} of {len(names)} branch names have one"
    if len(prefixes) < SHARE * len(names):
        return Result(BRANCH_NAME, "skip", f"no branch prefix convention: {shown}")
    known = ", ".join(f"{prefix}/" for prefix in sorted(set(prefixes)))
    if branch_prefix(branch) in prefixes:
        return Result(BRANCH_NAME, "pass", f"'{branch}' has a prefix the repository uses ({known})")
    said = f"'{branch}' has no prefix the repository uses"
    if BRANCH_NAME in scope.approved:
        return Result(BRANCH_NAME, "pass", f"{said}, 1 approved", approvals=(BRANCH_NAME,))
    detail = f"{said}: expected <prefix>/<name> with one of {known} ({shown}) [{BRANCH_NAME}]"
    return Result(BRANCH_NAME, "fail", detail)


def _commitlint_text(root: Path) -> tuple[str, str] | None:
    for name in _COMMITLINT:
        path = root / name
        if path.is_file():
            return name, path.read_text(encoding="utf-8", errors="replace")
    try:
        manifest = cast(object, json.loads((root / "package.json").read_text(encoding="utf-8")))
    except (OSError, ValueError):
        return None
    if isinstance(manifest, dict) and "commitlint" in manifest:
        return "package.json", json.dumps(cast(dict[str, object], manifest)["commitlint"])
    return None


def commitlint_preset(root: Path) -> tuple[str, str | None] | None:
    """(the commitlint config of the checkout, the setting of it that changes the commit
    format) when it sets one of `_CUSTOM` or extends a preset whose subjects follow
    Conventional Commits, else None."""
    found = _commitlint_text(root)
    if found is None:
        return None
    name, text = found[0], _CODE_COMMENT.sub("", found[1])
    custom = next((key for key in _CUSTOM if key in text), None)
    extended = " ".join(match[1] for match in _EXTENDS.finditer(text))
    if custom or any(preset in extended for preset in _CONVENTIONAL_PRESETS):
        return name, custom
    return None


class _Convention(NamedTuple):
    """Why commit subjects must follow Conventional Commits, or why the check is skipped."""

    source: str | None
    reason: str


def counted(subjects: Sequence[str]) -> list[str]:
    """The subjects that show a style: not a merge, revert, fixup or initial commit."""
    return [subject for subject in subjects if not _NEUTRAL.match(subject)]


def subject_style(subject: str) -> str:
    """The style of a commit subject: 'conventional' for Conventional Commits, 'ticket' for one
    that starts with a ticket key, like 'SHOP-12 Add refunds', else 'sentence'."""
    if _CONVENTIONAL.match(subject):
        return "conventional"
    return "ticket" if _TICKET.match(subject) else "sentence"


def subject_convention(root: Path, base: str) -> _Convention:
    """Whether the branch's commit subjects must follow Conventional Commits: when a commitlint
    config says so, or when at least 80% of the last 50 commits of the base branch do and the
    base branch does not squash-merge pull requests, whose branch subjects it would not keep."""
    config = commitlint_preset(root)
    if config and config[1]:
        reason = (
            f"the commitlint config {config[0]} sets {config[1]}, so commitlint checks the "
            "commit subjects"
        )
        return _Convention(None, reason)
    if config:
        return _Convention(f"the commitlint config {config[0]} requires", "")
    subjects = counted(_lines(root, "log", "--no-merges", f"-n{SAMPLE}", "--format=%s", base))
    if len(subjects) < MIN_SAMPLES:
        return _Convention(
            None, f"{many(len(subjects), 'commit')} on the base branch, {MIN_SAMPLES} needed"
        )
    squashed = sum(bool(_SQUASHED.match(subject)) for subject in subjects)
    if squashed >= SHARE * len(subjects):
        reason = (
            f"{squashed} of {len(subjects)} commits on the base branch are squashed pull "
            "requests, which do not keep the subjects of a branch"
        )
        return _Convention(None, reason)
    follow = sum(bool(_CONVENTIONAL.match(subject)) for subject in subjects)
    shown = f"{follow} of {len(subjects)} commits on the base branch"
    if follow < SHARE * len(subjects):
        return _Convention(None, f"no commit subject format: {shown} follow Conventional Commits")
    return _Convention(f"{shown} follow", "")


def _commit_format(context: Context) -> Result:
    root, base = context.root, context.base
    convention = subject_convention(root, base)
    if convention.source is None:
        return Result(COMMIT_FORMAT, "skip", convention.reason)
    commits = _lines(root, "log", "--no-merges", "--format=%H %s", f"{base}..HEAD")
    own = [(sha, subject) for sha, _, subject in (line.partition(" ") for line in commits)]
    wrong = [
        f"{sha[:12]} {subject}"
        for sha, subject in own
        if not (_NEUTRAL.match(subject) or _CONVENTIONAL.match(subject))
    ]
    if not own:
        return Result(COMMIT_FORMAT, "skip", "no commit on the branch")
    if wrong:
        named = "; ".join(wrong[:NAMED]) + (
            f"; and {len(wrong) - NAMED} more" if wrong[NAMED:] else ""
        )
        detail = (
            f"{many(len(wrong), 'commit subject')} of {len(own)} not in the Conventional "
            "Commits form, "
            f"which {convention.source}: expected {CONVENTIONAL}: {named}"
        )
        return Result(COMMIT_FORMAT, "fail", detail)
    return Result(
        COMMIT_FORMAT,
        "pass",
        f"no subject of the {many(len(own), 'commit')} on the branch breaks the Conventional "
        f"Commits form, which {convention.source}",
    )


def _named_in(folder: Path, wanted: str) -> Path | None:
    """The entry of `folder` whose name is `wanted` in any letter case."""
    if not folder.is_dir():
        return None
    return next((folder / name for name in os.listdir(folder) if name.lower() == wanted), None)


def pr_template(root: Path) -> tuple[str | None, str]:
    """(the path of the default pull request template, why there is none)."""
    for folder in _TEMPLATE_FOLDERS:
        found = _named_in(root / folder, _TEMPLATE)
        if found and found.is_file():
            return found.relative_to(root).as_posix(), ""
    several = _named_in(root / ".github", "pull_request_template")
    count = len(list(several.glob("*.md"))) if several else 0
    if count:
        return None, (
            f"{count} pull request templates in .github/PULL_REQUEST_TEMPLATE/ and no default one"
        )
    return None, "no pull request template"


def _next_fence(line: str, fence: str) -> str:
    """The fence open after `line`, when `fence` was open before it ("" for none). A fence
    closes only with a bare run of its own character at least as long as the one that opened
    it."""
    found = _FENCE.match(line)
    if not fence:
        return found[1] if found else ""
    closes = found and found[1][0] == fence[0] and len(found[1]) >= len(fence) and not found[2]
    return "" if closes else fence


def headings(text: str) -> list[str]:
    """The Markdown headings of the text, as written, outside code blocks and comments."""
    found: list[str] = []
    fence = ""
    for line in _COMMENT.sub("", text).splitlines():
        before, fence = fence, _next_fence(line, fence)
        if not (before or fence) and (heading := _HEADING.fullmatch(line)) and heading[2]:
            found.append(f"{heading[1]} {heading[2]}")
    return found


def _key(heading: str) -> str:
    return " ".join(heading.lstrip("#").split()).casefold().rstrip(":")


def _pr_template(context: Context) -> Result:
    root = context.root
    template, reason = pr_template(root)
    if template is None:
        return Result(PR_TEMPLATE, "skip", reason)
    wanted = headings((root / template).read_text(encoding="utf-8", errors="replace"))
    body = root / PR_BODY
    if not wanted:
        return Result(PR_TEMPLATE, "skip", f"{template} has no heading")
    if not body.is_file():
        return Result(PR_TEMPLATE, "skip", f"no {PR_BODY}, the pull request body is checked there")
    have = {
        _key(heading) for heading in headings(body.read_text(encoding="utf-8", errors="replace"))
    }
    missing = [heading for heading in wanted if _key(heading) not in have]
    if missing:
        shown = ", ".join(f"'{heading}'" for heading in missing)
        detail = f"{PR_BODY} lacks headings of {template}: expected {shown}"
        return Result(PR_TEMPLATE, "fail", detail)
    return Result(PR_TEMPLATE, "pass", f"{PR_BODY} has the {len(wanted)} headings of {template}")


def check(name: str, scope: Scope) -> Result:
    """Run the convention check `name`."""
    if name == BRANCH_NAME:
        return _branch_name(scope)
    if name == COMMIT_FORMAT:
        return _commit_format(scope.context)
    return _pr_template(scope.context)
