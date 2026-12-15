"""`gauntlet-next check-freshness`: whether the setup of a repository still describes its code.
It compares the commit that setup scanned with HEAD and writes no file anywhere."""

import json
import re
import time
from collections.abc import Callable, Iterator, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path, PurePosixPath
from typing import NamedTuple

from gauntlet import check_files, git_ops, manifests, rules, secret_scan
from gauntlet.config import Config
from gauntlet.errors import UsageError
from gauntlet.gate_checks import matches_any

SETUP_FILE = ".gauntlet/setup.md"
LAST_SCAN = "last_scan"
LINE_ONE = "<!-- scanned: <full commit SHA> -->"
FIX = (
    f"make line 1 of {SETUP_FILE} read {LINE_ONE} with the 40-character SHA of the commit that "
    "setup scanned (the gauntlet-setup skill writes it), then run the same command again"
)
NO_COMMIT = "make the first commit of this repository, then run the same command again"
CONFIG_CHANGED = "config-changed"
SOURCES_OLD = "sources-changed-past-max-age"
HISTORY_REWRITTEN = "history-rewritten"
COMMIT_UNKNOWN = "setup-commit-unknown"
DAY = 86400

_SHA = re.compile(r"[0-9a-f]{40}")
_MARKED = re.compile(r"<!--\s*scanned:\s*(\S+)\s*-->")
_STATUS = {"A": "added", "D": "deleted", "R": "renamed"}
_is_tool_config = matches_any((*check_files.CI, *check_files.LINT, *check_files.TESTS))


class Change(NamedTuple):
    """One file that differs between the setup commit and HEAD. `was` is the old path of a
    renamed file, and `kind` is `config`, `source` or `other`."""

    path: str
    status: str
    kind: str
    was: str | None = None

    def as_json(self) -> dict[str, str]:
        shown = {"path": self.path, "status": self.status, "kind": self.kind}
        return {**shown, "from": self.was} if self.was else shown

    def line(self) -> str:
        moved = f"{self.was} -> " if self.was else ""
        return f"{self.status} {moved}{self.path} ({self.kind})"


class Stale(NamedTuple):
    rule: str
    detail: str
    files: tuple[str, ...] = ()


@dataclass(frozen=True)
class Report:
    """What `check` found. `state` is `fresh`, `stale` or `missing`, `commit` the setup commit
    with `source` as the file that names it and `commit_date` the day it was made, and
    `last_scan` what the local scan record holds and whether it was used (None without that
    file). `changed` is None when HEAD could not be compared with the setup commit."""

    state: str
    max_age_days: int
    head: str | None = None
    commit: str | None = None
    source: str | None = None
    commit_date: str | None = None
    age_days: float | None = None
    stale: tuple[Stale, ...] = ()
    changed: tuple[Change, ...] | None = None
    last_scan: dict[str, object] | None = None

    def as_json(self) -> dict[str, object]:
        changed = None if self.changed is None else [change.as_json() for change in self.changed]
        return {
            "state": self.state,
            "head": self.head,
            "setupCommit": self.commit,
            "setupSource": self.source,
            "setupCommitDate": self.commit_date,
            "ageDays": self.age_days,
            "setupMaxAgeDays": self.max_age_days,
            "stale": [
                {"rule": rule, "detail": detail, "files": list(files)}
                for rule, detail, files in self.stale
            ],
            "changed": changed,
            "lastScan": self.last_scan,
        }

    def lines(self) -> list[str]:
        if self.state == "missing":
            return [f"missing: this repository has no {SETUP_FILE}"]
        about = f"setup scanned {self.commit}"
        if self.changed is not None:
            about += (
                f" from {self.commit_date}, {_count(self.age_days or 0, 'day')} ago, and "
                f"{_count(len(self.changed), 'file')} changed since"
            )
        reasons = [f"stale by {rule}: {detail}" for rule, detail, _ in self.stale]
        files = [change.line() for change in self.changed or ()]
        return [f"{self.state}: {about}", *reasons, *files]

    def _pass_on(self) -> str:
        if self.changed is None:
            return "the files changed since setup are not known"
        if not self.changed:
            return "no file changed since setup"
        files = "file" if len(self.changed) == 1 else "files"
        return f"pass the {len(self.changed)} changed {files} to the Planner"

    @property
    def next_step(self) -> str:
        if self.state == "missing":
            return f"run the gauntlet-setup skill first: this repository has no {SETUP_FILE}"
        pass_on = self._pass_on()
        if self.state == "fresh":
            return f"continue with the story, setup is fresh; {pass_on}"
        rules_hit = ", ".join(rule for rule, _, _ in self.stale)
        return (
            f"tell the user that setup is stale ({rules_hit}) and that the gauntlet-setup skill "
            f"refreshes it, then continue with the story; {pass_on}"
        )


def setup_commit(root: Path) -> str | None:
    """The SHA on line 1 of `.gauntlet/setup.md`: inside `<!-- scanned: <sha> -->`, or as the
    first word of the line. None when the checkout has no such file."""
    path = root / SETUP_FILE
    if not path.exists():
        return None
    try:
        first = (path.read_text(encoding="utf-8").splitlines() or [""])[0].strip()
    except (OSError, UnicodeDecodeError) as error:
        raise UsageError(f"{SETUP_FILE} cannot be read: {error}", FIX) from error
    marked = _MARKED.fullmatch(first)
    word = (marked[1] if marked else (first.split() or [""])[0]).lower()
    if not _SHA.fullmatch(word):
        shown = secret_scan.redact(first[:80])
        raise UsageError(f"line 1 of {SETUP_FILE} names no commit, it reads: {shown}", FIX)
    return word


def _known(root: Path, sha: str) -> bool:
    return git_ops.try_git("cat-file", "-e", f"{sha}^{{commit}}", cwd=root) is not None


def _leads_to(root: Path, old: str, new: str) -> bool:
    return git_ops.try_git("merge-base", "--is-ancestor", old, new, cwd=root) is not None


def _refused(root: Path, word: str, setup: str, head: str) -> str | None:
    """Why the commit the local scan record names does not replace the setup commit."""
    if not _SHA.fullmatch(word):
        return "it does not hold a full commit SHA"
    if not _known(root, word):
        return "it names a commit that is not in this repository"
    if word == setup or not _leads_to(root, setup, word):
        return f"its commit does not come after the commit {SETUP_FILE} names"
    return None if _leads_to(root, word, head) else "its commit does not lead to HEAD"


def _last_scan(root: Path, setup: str, head: str) -> dict[str, object] | None:
    """What `<git-common-dir>/gauntlet/last_scan` holds, whether its commit is used in place of
    the setup commit, and the reason when it is not. None when there is no such file."""
    path = git_ops.common_dir(root) / "gauntlet" / LAST_SCAN
    try:
        word = (path.read_text(encoding="utf-8").split() or [""])[0].lower()
    except FileNotFoundError:
        return None
    except (OSError, UnicodeDecodeError) as error:
        return {"sha": None, "used": False, "reason": f"it cannot be read: {error}"}
    reason = _refused(root, word, setup, head)
    sha = word if _SHA.fullmatch(word) else None
    return {"sha": sha, "used": reason is None, "reason": reason}


def _entries(root: Path, commit: str, head: str) -> Iterator[tuple[str, str, str]]:
    """(status letter, old path, new path) of each file that differs between two commits."""
    out = git_ops.git(
        "diff",
        "--no-ext-diff",
        "--no-textconv",
        "--name-status",
        "-M",
        "-z",
        commit,
        head,
        cwd=root,
    )
    fields = iter(out.split("\0"))
    for status in fields:
        if status:
            old = next(fields, "")
            yield status[0], old, next(fields, "") if status[0] in "RC" else old


def _kind(paths: Sequence[str], source_exts: Sequence[str]) -> str:
    for path in paths:
        if manifests.is_manifest(path) or secret_scan.lock_file(path) or _is_tool_config(path):
            return "config"
    is_source = any(PurePosixPath(path).suffix in source_exts for path in paths)
    return "source" if is_source else "other"


def changes(root: Path, settings: Config, commit: str, head: str) -> list[Change]:
    """The files that differ between `commit` and `head`, a renamed file once under its new
    name, without the files that Gauntlet's own setup and learn skills write."""
    try:
        rule_dirs = rules.folders(root)
    except UsageError:
        rule_dirs = ("rules",)
    found: list[Change] = []
    for status, old, new in _entries(root, commit, head):
        paths = tuple(dict.fromkeys((old, new)))
        if not all(check_files.written_by_setup(path, rule_dirs) for path in paths):
            kind = _kind(paths, settings.source_exts)
            was = old if old != new else None
            found.append(Change(new, _STATUS.get(status, "modified"), kind, was))
    return sorted(found)


def _count(count: float, noun: str) -> str:
    return f"{count:g} {noun}" if count == 1 else f"{count:g} {noun}s"


def _paths(found: Sequence[Change], kind: str) -> tuple[str, ...]:
    return tuple(change.path for change in found if change.kind == kind)


def _stale(found: Sequence[Change], age: float, max_days: int) -> Iterator[Stale]:
    configs, sources = _paths(found, "config"), _paths(found, "source")
    if configs:
        detail = (
            "a manifest or a tool configuration changed since setup, in "
            f"{_count(len(configs), 'file')}"
        )
        yield Stale(CONFIG_CHANGED, detail, configs)
    if sources and age > max_days * DAY:
        detail = (
            f"{_count(len(sources), 'source file')} changed and the setup commit is "
            f"{age / DAY:.1f} days old, more than setupMaxAgeDays ({max_days})"
        )
        yield Stale(SOURCES_OLD, detail, sources)


def _committed_at(root: Path, commit: str) -> float:
    return float(git_ops.git("show", "--no-patch", "--format=%ct", commit, cwd=root).strip())


def _unusable(root: Path, setup: str, head: str) -> Stale | None:
    """Why HEAD cannot be compared with the setup commit, or None when it can."""
    if not _known(root, setup):
        detail = (
            f"the commit {setup} that {SETUP_FILE} names is not in this repository: history was "
            "rewritten, or the clone is shallow"
        )
        return Stale(COMMIT_UNKNOWN, detail)
    if not _leads_to(root, setup, head):
        detail = f"the commit {setup} that {SETUP_FILE} names does not lead to HEAD"
        return Stale(HISTORY_REWRITTEN, detail)
    return None


def _head(root: Path) -> str:
    out = git_ops.try_git("rev-parse", "--verify", "--quiet", "HEAD^{commit}", cwd=root)
    if not out:
        raise UsageError("HEAD names no commit: this repository has no commit yet", NO_COMMIT)
    return out.strip()


def check(root: Path, settings: Config, now: float) -> Report:
    """Compare the setup commit with HEAD at the time `now`, in seconds since the epoch. Stale
    when a manifest or a tool configuration changed, or when source files changed and the setup
    commit is more than `setupMaxAgeDays` days old."""
    max_days = settings.setup_max_age_days
    setup = setup_commit(root)
    if setup is None:
        return Report("missing", max_days)
    head = _head(root)
    broken = _unusable(root, setup, head)
    if broken:
        return Report("stale", max_days, head, setup, SETUP_FILE, stale=(broken,))
    scan = _last_scan(root, setup, head)
    used = scan is not None and scan["used"]
    commit, source = (str(scan["sha"]), LAST_SCAN) if scan and used else (setup, SETUP_FILE)
    found = changes(root, settings, commit, head)
    committed = _committed_at(root, commit)
    age = now - committed
    stale = tuple(_stale(found, age, max_days))
    return Report(
        "stale" if stale else "fresh",
        max_days,
        head,
        commit,
        source,
        datetime.fromtimestamp(committed, UTC).date().isoformat(),
        round(age / DAY, 1),
        stale,
        tuple(found),
        scan,
    )


def run(root: Path, settings: Config, as_json: bool, clock: Callable[[], float] = time.time) -> str:
    """Print what `check` finds and return the next step."""
    report = check(root, settings, clock())
    print(json.dumps(report.as_json()) if as_json else "\n".join(report.lines()))
    return report.next_step
