"""`gauntlet-next check-freshness`: whether the setup of a repository still describes its code.
Setup scans one commit and names it on line 1 of `.gauntlet/setup.md`. The commit that brought
that line into the file is the setup commit: the changed files and the age of setup are counted
from it, so what setup itself committed is no change, and what a developer changes afterwards
is one. The check writes no file anywhere."""

import json
import re
import time
from collections.abc import Callable, Iterator, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path, PurePosixPath
from typing import NamedTuple

from gauntlet.core import atomic, git_ops
from gauntlet.core.config import Config
from gauntlet.core.errors import UsageError
from gauntlet.gate import check_files, manifests
from gauntlet.gate.gate_checks import matches_any
from gauntlet.gate.static import rules, secret_scan

SETUP_FILE = ".gauntlet/setup.md"
LAST_SCAN = "last_scan"
LINE_ONE = "<!-- scanned: <full commit SHA> -->"
FIX = (
    f"make line 1 of {SETUP_FILE} read {LINE_ONE} with the full SHA of the commit that setup "
    "scanned (the gauntlet-setup skill writes it), then run the same command again"
)
NO_COMMIT = "make the first commit of this repository, then run the same command again"
CONFIG_CHANGED = "config-changed"
SOURCES_OLD = "sources-changed-past-max-age"
AGE_UNKNOWN = "setup-age-unknown"
HISTORY_REWRITTEN = "history-rewritten"
COMMIT_UNKNOWN = "setup-commit-unknown"
DAY = 86400

_SHA = re.compile(r"[0-9a-f]{40}|[0-9a-f]{64}")
_MARKED = re.compile(r"<!--\s*scanned:\s*(\S+)\s*-->")
_STATUS = {"A": "added", "D": "deleted", "R": "renamed"}
_is_tool_config = matches_any(
    (*check_files.CI, *check_files.LINT, *check_files.TESTS, *check_files.HOOKS)
)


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


class _Start(NamedTuple):
    """Where the comparison starts: the commit, the file that decides it, and the time setup
    ran, in seconds since the epoch. `own` says that setup has no commit of its own yet, so the
    commits after `commit` may be the ones setup made."""

    commit: str
    source: str
    at: float
    own: bool = False


class _Record(NamedTuple):
    """What the local scan record holds: its commit, why that commit is not used (None when it
    is), and the time of the scan."""

    sha: str | None
    reason: str | None
    at: float = 0.0

    def as_json(self) -> dict[str, object]:
        return {"sha": self.sha, "used": self.reason is None, "reason": self.reason}


@dataclass(frozen=True)
class Report:
    """What `check` found. `state` is `fresh`, `stale` or `missing`. `scanned` is the commit
    that setup scanned, `commit` the setup commit the comparison starts from, `source` the file
    that names them and `commit_date` the day setup ran. `age_days` is None when that day lies
    in the future. `last_scan` is what the local scan record holds and whether it was used
    (None without that file). `changed` is None when HEAD could not be compared with the setup
    commit."""

    state: str
    max_age_days: int
    head: str | None = None
    scanned: str | None = None
    source: str | None = None
    commit: str | None = None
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
            "scannedCommit": self.scanned,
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
        about = f"setup scanned {self.scanned}"
        if self.changed is not None:
            ago = "in the future" if self.age_days is None else f"{_days(self.age_days)} ago"
            about += (
                f" on {self.commit_date}, {ago}, and "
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


def scanned_commit(root: Path) -> str | None:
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
        shown = secret_scan.redact_secrets(secret_scan.redact(first))[:80]
        raise UsageError(f"line 1 of {SETUP_FILE} names no commit, it reads: {shown}", FIX)
    return word


def _known(root: Path, sha: str) -> bool:
    return git_ops.try_git("cat-file", "-e", f"{sha}^{{commit}}", cwd=root) is not None


def _leads_to(root: Path, old: str, new: str) -> bool:
    return git_ops.try_git("merge-base", "--is-ancestor", old, new, cwd=root) is not None


def _committed(root: Path, head: str) -> bool:
    """Whether the setup file of the checkout is the one HEAD holds."""
    held = git_ops.try_git("rev-parse", "--verify", "--quiet", f"{head}:{SETUP_FILE}", cwd=root)
    return held == git_ops.git("hash-object", "--", SETUP_FILE, cwd=root)


def _recorded(root: Path, scanned: str, head: str) -> _Start:
    """The setup commit and its time: the commit that brought the scanned SHA into
    `.gauntlet/setup.md`, else the last one that changed the file. While the file of the
    checkout is not committed, setup has no commit yet: then the scanned commit stands in, with
    the time the file was written."""
    for search in (("-i", f"-S{scanned}"), ()) if _committed(root, head) else ():
        found = git_ops.git(
            "log", "-1", *search, "--format=%H %ct", head, "--", SETUP_FILE, cwd=root
        ).split()
        if found:
            return _Start(found[0], SETUP_FILE, float(found[1]))
    return _Start(scanned, SETUP_FILE, (root / SETUP_FILE).stat().st_mtime, own=True)


def _refused(root: Path, word: str, setup: str, head: str) -> str | None:
    """Why the commit the local scan record names does not replace the setup commit."""
    if not _SHA.fullmatch(word):
        return "it does not hold a full commit SHA"
    if not _known(root, word):
        return "it names a commit that is not in this repository"
    if not _leads_to(root, setup, word):
        return "its commit is neither the setup commit nor one after it"
    return None if _leads_to(root, word, head) else "its commit does not lead to HEAD"


def _scan_time(path: Path, words: Sequence[str]) -> float | None:
    """When the scan of the record ran: the ISO 8601 time after the SHA, read as UTC when it
    names no zone, else the time the file was written. None for a second word that is no
    time."""
    if len(words) < 2:
        return path.stat().st_mtime
    try:
        when = datetime.fromisoformat(words[1])
    except ValueError:
        return None
    return (when if when.tzinfo else when.replace(tzinfo=UTC)).timestamp()


def _bad_time(words: Sequence[str], at: float | None, now: float) -> str | None:
    """Why the time of the local scan record cannot be used, or None when it can. A time later
    than `now` would make setup look younger than it can be."""
    if at is None:
        shown = secret_scan.redact(words[1])[:40]
        return f"the time after its SHA, {shown}, is no ISO 8601 time"
    if at > now:
        when = datetime.fromtimestamp(at, UTC).isoformat(timespec="seconds")
        return f"its time, {when}, lies in the future"
    return None


def _last_scan(root: Path, setup: str, head: str, now: float) -> _Record | None:
    """What `<git-common-dir>/gauntlet/last_scan` holds, whether its commit is used in place of
    the setup commit, and the reason when it is not. None when there is no such file."""
    path = git_ops.common_dir(root) / "gauntlet" / LAST_SCAN
    try:
        words = path.read_text(encoding="utf-8").split()
        at = _scan_time(path, words)
    except FileNotFoundError:
        return None
    except (OSError, UnicodeDecodeError) as error:
        return _Record(None, f"it cannot be read: {error}")
    word = (words or [""])[0].lower()
    reason = _refused(root, word, setup, head) or _bad_time(words, at, now)
    return _Record(word if _SHA.fullmatch(word) else None, reason, at or 0.0)


def _start(root: Path, scanned: str, head: str, now: float) -> tuple[_Start, _Record | None]:
    """Where the comparison starts and what the local scan record holds. A record that is used
    gives the commit, and the later of its time and the time of the setup commit."""
    start = _recorded(root, scanned, head)
    record = _last_scan(root, start.commit, head, now)
    if record and record.sha and record.reason is None:
        start = _Start(record.sha, LAST_SCAN, max(start.at, record.at))
    return start, record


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


def _only_setup_parts(root: Path, commit: str, head: str, path: str) -> bool:
    """Whether the file is a `package.json` or a `pyproject.toml` that both commits hold under
    this path and that differs between them only in the parts that setup writes."""
    if not check_files.in_part(path):
        return False
    then = git_ops.try_git("cat-file", "blob", f"{commit}:{path}", cwd=root)
    now = git_ops.try_git("cat-file", "blob", f"{head}:{path}", cwd=root)
    if then is None or now is None:
        return False
    return check_files.only_setup_parts_changed(path, then, now)


def _by_setup(
    root: Path, commit: str, head: str, paths: Sequence[str], rule_dirs: Sequence[str]
) -> bool:
    """Whether a file that changed while setup had no commit of its own is one setup wrote: a
    lint configuration, a git hook, or a manifest that differs only in the parts setup writes."""
    if all(check_files.written_by_setup(path, rule_dirs) for path in paths):
        return True
    return _only_setup_parts(root, commit, head, paths[-1])


def changes(root: Path, settings: Config, commit: str, head: str, own: bool) -> list[Change]:
    """The files that differ between `commit` and `head`, a renamed file once under its new
    name. What only Gauntlet's setup and learn skills write is never among them. With `own`,
    for the commits setup itself made, what setup writes beside that is left out as well."""
    try:
        rule_dirs = rules.folders(root)
    except UsageError:
        rule_dirs = ("rules",)
    found: list[Change] = []
    for status, old, new in _entries(root, commit, head):
        paths = tuple(dict.fromkeys((old, new)))
        ignored = all(check_files.written_by_gauntlet(path, rule_dirs) for path in paths)
        if not ignored and not (own and _by_setup(root, commit, head, paths, rule_dirs)):
            kind = _kind(paths, settings.source_exts)
            was = old if old != new else None
            found.append(Change(new, _STATUS.get(status, "modified"), kind, was))
    return sorted(found)


def _count(count: float, noun: str) -> str:
    return f"{count:g} {noun}" if count == 1 else f"{count:g} {noun}s"


def _days(count: float) -> str:
    return _count(count, "day")


def _paths(found: Sequence[Change], kind: str) -> tuple[str, ...]:
    return tuple(change.path for change in found if change.kind == kind)


def _too_old(age: float | None, max_days: int) -> tuple[str, str] | None:
    """(rule, why) when changed source files make a setup of this age stale. `age` is None when
    the time setup ran lies in the future: then its age cannot be known, and changed source
    files count as they do for an old setup."""
    if age is None:
        return AGE_UNKNOWN, "the age of setup is not known: the time it ran lies in the future"
    if age > max_days * DAY:
        old = f"setup is {age / DAY:.1f} days old, more than setupMaxAgeDays ({max_days})"
        return SOURCES_OLD, old
    return None


def _stale(found: Sequence[Change], age: float | None, max_days: int) -> Iterator[Stale]:
    configs, sources = _paths(found, "config"), _paths(found, "source")
    if configs:
        detail = (
            "a manifest or a tool configuration changed since setup, in "
            f"{_count(len(configs), 'file')}"
        )
        yield Stale(CONFIG_CHANGED, detail, configs)
    old = _too_old(age, max_days)
    if sources and old:
        detail = f"{_count(len(sources), 'source file')} changed and {old[1]}"
        yield Stale(old[0], detail, sources)


def _unusable(root: Path, scanned: str, head: str) -> Stale | None:
    """Why HEAD cannot be compared with setup, or None when it can."""
    if not _known(root, scanned):
        detail = (
            f"the commit {scanned} that {SETUP_FILE} names is not in this repository: history "
            "was rewritten, or the clone is shallow"
        )
        return Stale(COMMIT_UNKNOWN, detail)
    if not _leads_to(root, scanned, head):
        detail = f"the commit {scanned} that {SETUP_FILE} names does not lead to HEAD"
        return Stale(HISTORY_REWRITTEN, detail)
    return None


def _head(root: Path) -> str:
    out = git_ops.try_git("rev-parse", "--verify", "--quiet", "HEAD^{commit}", cwd=root)
    if not out:
        raise UsageError("HEAD names no commit: this repository has no commit yet", NO_COMMIT)
    return out.strip()


def check(root: Path, settings: Config, now: float) -> Report:
    """Compare setup with HEAD at the time `now`, in seconds since the epoch. Stale when a
    manifest or a tool configuration changed since the setup commit, or when source files
    changed and setup ran more than `setupMaxAgeDays` days ago."""
    max_days = settings.setup_max_age_days
    scanned = scanned_commit(root)
    if scanned is None:
        return Report("missing", max_days)
    head = _head(root)
    broken = _unusable(root, scanned, head)
    if broken:
        return Report("stale", max_days, head, scanned, SETUP_FILE, stale=(broken,))
    start, record = _start(root, scanned, head, now)
    found = changes(root, settings, start.commit, head, start.own)
    age = now - start.at if start.at <= now else None
    stale = tuple(_stale(found, age, max_days))
    return Report(
        state="stale" if stale else "fresh",
        max_age_days=max_days,
        head=head,
        scanned=start.commit if start.source == LAST_SCAN else scanned,
        source=start.source,
        commit=start.commit,
        commit_date=datetime.fromtimestamp(start.at, UTC).date().isoformat(),
        age_days=None if age is None else round(age / DAY, 1),
        stale=stale,
        changed=tuple(found),
        last_scan=record.as_json() if record else None,
    )


def run(root: Path, settings: Config, as_json: bool, clock: Callable[[], float] = time.time) -> str:
    """Print what `check` finds, with the secrets in a file name hidden, and return the next
    step."""
    report = check(root, settings, clock())
    if as_json:
        print(json.dumps(secret_scan.redact_secrets_in(report.as_json())))
    else:
        print("\n".join(map(secret_scan.redact_secrets, report.lines())))
    return report.next_step


@dataclass(frozen=True)
class ScanRecord:
    """What `record_scan` wrote to `<git-common-dir>/gauntlet/last_scan`."""

    head: str
    recorded_at: str

    def as_json(self) -> dict[str, str]:
        return {"head": self.head, "recordedAt": self.recorded_at}

    def line(self) -> str:
        return f"recorded scan at {self.head} ({self.recorded_at})"


def _format_utc(now: float) -> str:
    return datetime.fromtimestamp(int(now), UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def record_scan(root: Path, now: float) -> ScanRecord:
    """Validate setup state and atomically write `<HEAD> <UTC ISO-8601>\n` to `last_scan`."""
    head = _head(root)
    scanned = scanned_commit(root)
    if scanned is None:
        raise UsageError(
            f"this repository has no {SETUP_FILE}",
            "run the gauntlet-setup skill first to set up this repository",
        )
    broken = _unusable(root, scanned, head)
    if broken is not None:
        raise UsageError(
            broken.detail,
            f"run the gauntlet-setup skill to refresh {SETUP_FILE} for this history",
        )
    recorded_at = _format_utc(now)
    path = git_ops.state_dir(root) / LAST_SCAN
    atomic.write(path, f"{head} {recorded_at}\n")
    return ScanRecord(head, recorded_at)


def run_record_scan(root: Path, as_json: bool, clock: Callable[[], float] = time.time) -> str:
    """Write `last_scan` for HEAD, print the record, and return the next step."""
    record = record_scan(root, clock())
    print(json.dumps(record.as_json()) if as_json else record.line())
    return "run gauntlet-next check-freshness to verify setup is fresh"
