"""Whether `.gauntlet/setup.md` still describes the code: the commit setup scanned, the files
changed since, and the age of that scan. Nothing here writes a file."""

import re
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from gauntlet import check_files, git_ops, manifests, rules
from gauntlet.anticheat import many
from gauntlet.config import Config

SETUP_FILE = ".gauntlet/setup.md"
LOCAL_FOLDER = ".gauntlet/"
FRESH = "fresh"
STALE = "stale"
MISSING = "missing"

_SECONDS_PER_DAY = 86_400
_SCANNED = re.compile(r"(?:<!--\s*scanned:\s*)?([0-9a-fA-F]{40})(?:\s*-->)?")


@dataclass(frozen=True)
class Freshness:
    """The verdict: `status`, the commit counted from (None when setup names none), the `reason`
    inside the parentheses of a stale line or the whole reason of a missing one, the files
    `changed` since, and the `limit_days` of age. `note` says why a recorded scan was ignored."""

    status: str
    commit: str | None
    reason: str
    changed: tuple[str, ...]
    limit_days: int
    configs: tuple[str, ...] = ()
    note: str = ""


def _scanned_commit(root: Path) -> str | Freshness:
    """The commit line 1 of setup.md names, or the verdict when there is none."""
    path = root / SETUP_FILE
    try:
        first = path.read_text(encoding="utf-8").partition("\n")[0].strip()
    except FileNotFoundError:
        return Freshness(MISSING, None, f"no {SETUP_FILE}", (), 0)
    except (OSError, UnicodeDecodeError) as error:
        return Freshness(MISSING, None, f"{SETUP_FILE} cannot be read: {error}", (), 0)
    found = _SCANNED.fullmatch(first)
    if found is None:
        reason = f"line 1 of {SETUP_FILE} is not '<!-- scanned: <40-character commit sha> -->'"
        return Freshness(MISSING, None, reason, (), 0)
    return found.group(1).lower()


def _is_commit(root: Path, sha: str) -> bool:
    return (
        git_ops.try_git("rev-parse", "--verify", "--quiet", f"{sha}^{{commit}}", cwd=root)
        is not None
    )


def _is_ancestor(root: Path, older: str, newer: str) -> bool:
    return git_ops.try_git("merge-base", "--is-ancestor", older, newer, cwd=root) is not None


def _recorded_scan(root: Path, setup: str) -> tuple[str, str]:
    """(the commit to count from, why a recorded scan was ignored or ''): the commit that
    `<git-common-dir>/gauntlet/last_scan` names when it lies between the setup commit and HEAD."""
    path = git_ops.common_dir(root) / "gauntlet" / "last_scan"
    try:
        written = path.read_text(encoding="utf-8").strip()
    except (FileNotFoundError, NotADirectoryError):
        return setup, ""
    except (OSError, UnicodeDecodeError) as error:
        return setup, f"ignored last_scan: it cannot be read: {error}"
    shown = written[:12] or "(empty)"
    if not written or not _is_commit(root, written):
        return setup, f"ignored last_scan {shown}: it names no commit in this repository"
    found = git_ops.git("rev-parse", f"{written}^{{commit}}", cwd=root).strip()
    if _is_ancestor(root, setup, found) and _is_ancestor(root, found, "HEAD"):
        return found, ""
    return setup, f"ignored last_scan {shown}: it is not between the setup commit and HEAD"


def _changed_paths(root: Path, since: str) -> list[tuple[str, str]]:
    """(old path, new path) of each file changed from `since` to HEAD, renames followed and
    the paths under `.gauntlet/` left out."""
    out = git_ops.git(
        "--literal-pathspecs",
        "diff",
        "--no-color",
        "--no-ext-diff",
        "--no-textconv",
        "--name-status",
        "-z",
        "-M",
        since,
        "HEAD",
        cwd=root,
    )
    fields = iter(out.split("\0"))
    entries: list[tuple[str, str]] = []
    for status in fields:
        if not status:
            continue
        old = next(fields, "")
        new = next(fields, "") if status[0] in "RC" else old
        if not new.startswith(LOCAL_FOLDER):
            entries.append((old, new))
    return entries


def _config_files(root: Path, entries: list[tuple[str, str]]) -> list[str]:
    rule_dirs = rules.folders(root)

    def configures(path: str) -> bool:
        return manifests.is_manifest(path) or check_files.kind(path, rule_dirs) is not None

    return [new for old, new in entries if configures(old) or configures(new)]


def _age_days(root: Path, commit: str, now: float) -> int:
    stamp = git_ops.git("show", "--no-patch", "--format=%ct", commit, cwd=root).strip()
    return max(0, int((now - int(stamp)) // _SECONDS_PER_DAY))


def check(root: Path, settings: Config, clock: Callable[[], float] = time.time) -> Freshness:
    """Say whether setup still describes the code at HEAD."""
    limit = settings.setup_max_age_days
    named = _scanned_commit(root)
    if isinstance(named, Freshness):
        return Freshness(named.status, None, named.reason, (), limit)
    if not _is_commit(root, named):
        reason = f"{SETUP_FILE} names commit {named[:12]}, which this repository does not have"
        return Freshness(MISSING, None, reason, (), limit)
    commit, note = _recorded_scan(root, named)
    entries = _changed_paths(root, commit)
    changed = tuple(new for _, new in entries)
    configs = _config_files(root, entries)
    if configs:
        return Freshness(STALE, commit, "config changed", changed, limit, tuple(configs), note)
    age = _age_days(root, commit, clock())
    if changed and age > limit:
        reason = f"setup is {age} days old, limit {limit}"
        return Freshness(STALE, commit, reason, changed, limit, (), note)
    return Freshness(FRESH, commit, "", changed, limit, (), note)


def lines(found: Freshness) -> list[str]:
    """The text report: the status line, each changed file on its own line, then the note."""
    if found.status == MISSING:
        return [f"{MISSING}: {found.reason}"]
    count = many(len(found.changed), "file")
    if found.status == FRESH:
        head = f"{FRESH}: {count} changed since {(found.commit or '')[:12]}"
    elif found.configs:
        head = f"{STALE} ({found.reason}): {', '.join(found.configs)}"
    else:
        head = f"{STALE} ({found.reason}): {count} changed"
    note = [f"note: {found.note}"] if found.note else []
    return [head, *(f"  {path}" for path in found.changed), *note]


def as_json(found: Freshness) -> dict[str, object]:
    """The verdict as the object `--json` prints."""
    reason = "; ".join(part for part in (found.reason, found.note) if part)
    return {
        "status": found.status,
        "setupCommit": found.commit,
        "reason": reason,
        "changed": list(found.changed),
        "limitDays": found.limit_days,
    }


def next_step(found: Freshness) -> str:
    if found.status == FRESH:
        return "continue, setup still describes the code"
    if found.status == STALE:
        return "tell the user setup is stale and rescan the repository before you plan from it"
    return f"tell the user there is no usable {SETUP_FILE} and scan the repository to write it"
