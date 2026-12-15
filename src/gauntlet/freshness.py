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
    if not path.is_file():
        return Freshness(MISSING, None, f"no {SETUP_FILE}", (), 0)
    first = path.read_text(encoding="utf-8-sig", errors="replace").partition("\n")[0].strip()
    found = _SCANNED.fullmatch(first)
    if found is None:
        reason = f"line 1 of {SETUP_FILE} is not '<!-- scanned: <40-character commit sha> -->'"
        return Freshness(MISSING, None, reason, (), 0)
    return found.group(1).lower()


def _commit(root: Path, name: str) -> str | None:
    """The full sha of the commit `name` stands for, or None."""
    found = git_ops.try_git("rev-parse", "--verify", "--quiet", f"{name}^{{commit}}", cwd=root)
    return found.strip() if found else None


def _is_ancestor(root: Path, older: str, newer: str) -> bool:
    return git_ops.try_git("merge-base", "--is-ancestor", older, newer, cwd=root) is not None


def _between_setup_and_head(root: Path, setup: str, commit: str) -> bool:
    return _is_ancestor(root, setup, commit) and _is_ancestor(root, commit, "HEAD")


def _recorded_scan(root: Path, setup: str) -> tuple[str, str]:
    """(the commit to count from, why a recorded scan was ignored or ''): the commit that
    `<git-common-dir>/gauntlet/last_scan` names when it lies between the setup commit and HEAD."""
    path = git_ops.common_dir(root) / "gauntlet" / "last_scan"
    if not path.is_file():
        return setup, ""
    written = path.read_text(encoding="utf-8", errors="replace").strip()
    shown = f"ignored last_scan {written[:12] or '(empty)'}"
    found = _commit(root, written) if written else None
    if found is None:
        return setup, f"{shown}: it names no commit in this repository"
    if _between_setup_and_head(root, setup, found):
        return found, ""
    return setup, f"{shown}: it is not between the setup commit and HEAD"


def _changed_paths(root: Path, since: str) -> list[tuple[str, str]]:
    """(old path, new path) of each file changed from `since` to HEAD, renames followed and
    the paths under `.gauntlet/` left out: a file moved into `.gauntlet/` counts as removed from
    its old path, one moved out of it as added at its new path."""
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
        "--",
        cwd=root,
    )
    return [kept for pair in _diff_pairs(out) if (kept := _outside_local(pair))]


def _diff_pairs(out: str) -> list[tuple[str, str]]:
    """(old path, new path) of each entry `git diff --name-status -z` printed."""
    fields = iter(out.split("\0"))
    pairs: list[tuple[str, str]] = []
    for status in fields:
        if not status:
            continue
        old = next(fields, "")
        pairs.append((old, next(fields, "") if status[0] in "RC" else old))
    return pairs


def _outside_local(pair: tuple[str, str]) -> tuple[str, str] | None:
    """The pair with a path under `.gauntlet/` replaced by the other path, None when both are."""
    kept = [path for path in pair if not path.startswith(LOCAL_FOLDER)]
    return (kept[0], kept[-1]) if kept else None


def _config_files(root: Path, entries: list[tuple[str, str]]) -> list[str]:
    """The changed paths that are manifests or files that change how the checks run: of a
    rename, the old path, the new one or both."""
    rule_dirs = rules.folders(root)

    def configures(path: str) -> bool:
        return manifests.is_manifest(path) or check_files.kind(path, rule_dirs) is not None

    return [path for pair in entries for path in dict.fromkeys(pair) if configures(path)]


def _age_seconds(root: Path, commit: str, now: float) -> float:
    """How long ago the commit was made, by its committer time, read so that no signature
    line `log.showSignature` adds can come before it."""
    stamp = git_ops.git(
        "log", "-1", "--no-show-signature", "--format=%ct", commit, "--", cwd=root
    ).strip()
    return now - int(stamp)


def _judge(root: Path, settings: Config, commit: str, note: str, now: float) -> Freshness:
    limit = settings.setup_max_age_days
    entries = _changed_paths(root, commit)
    changed = tuple(new for _, new in entries)
    configs = tuple(_config_files(root, entries))
    if configs:
        return Freshness(STALE, commit, "config changed", changed, limit, configs, note)
    age = _age_seconds(root, commit, now)
    if changed and age > limit * _SECONDS_PER_DAY:
        reason = f"setup is {int(age // _SECONDS_PER_DAY)} days old, limit {limit}"
        return Freshness(STALE, commit, reason, changed, limit, (), note)
    return Freshness(FRESH, commit, "", changed, limit, (), note)


def check(root: Path, settings: Config, clock: Callable[[], float] = time.time) -> Freshness:
    """Say whether setup still describes the code at HEAD."""
    limit = settings.setup_max_age_days
    named = _scanned_commit(root)
    if isinstance(named, Freshness):
        return Freshness(named.status, None, named.reason, (), limit)
    scanned = _commit(root, named)
    if scanned is None:
        reason = f"{SETUP_FILE} names commit {named[:12]}, which this repository does not have"
        return Freshness(MISSING, None, reason, (), limit)
    if _commit(root, "HEAD") is None:
        reason = f"{SETUP_FILE} names commit {named[:12]}, but HEAD has no commit yet"
        return Freshness(MISSING, None, reason, (), limit)
    commit, note = _recorded_scan(root, scanned)
    return _judge(root, settings, commit, note, clock())


def _head(found: Freshness) -> str:
    count = many(len(found.changed), "file")
    if found.status == FRESH:
        return f"{FRESH}: {count} changed since {(found.commit or '')[:12]}"
    if found.configs:
        return f"{STALE} ({found.reason}): {', '.join(found.configs)}"
    return f"{STALE} ({found.reason}): {count} changed"


def lines(found: Freshness) -> list[str]:
    """The text report: the status line, each changed file on its own line, then the note."""
    if found.status == MISSING:
        return [f"{MISSING}: {found.reason}"]
    note = [f"note: {found.note}"] if found.note else []
    return [_head(found), *(f"  {path}" for path in found.changed), *note]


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
