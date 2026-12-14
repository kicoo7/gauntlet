"""What the user approved for a story branch, read from `.gauntlet/approvals.json`, a local file
that is never committed. This module only reads the file:

    {"<branch>": {"planHash": "<sha256>", "localFiles": {"<path>": "<sha256>"},
                  "items": ["<approval id>"]}}

`planHash` is the hash of the plan's scenarios and tasks as the user approved them, `localFiles`
holds the SHA-256 of each protected local file as it was when the plan was approved, and `items`
the ids of the exceptions the user approved since, such as `protected-path:package.json`."""

import json
import re
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import cast

from gauntlet.errors import UsageError

APPROVALS_FILE = ".gauntlet/approvals.json"
FIX = (
    f"correct {APPROVALS_FILE} in the repository root or delete it, then run the same command again"
)

_SHA256 = re.compile(r"[0-9a-f]{64}")
_COMMIT_SHA = re.compile(r"[0-9a-f]{7,64}")


@dataclass(frozen=True)
class Approvals:
    """The record of one branch. `local_files` is None when no plan approval is recorded, and
    `plan_hash` when the record holds no hash of the approved plan."""

    items: frozenset[str] = frozenset()
    local_files: Mapping[str, str] | None = None
    plan_hash: str | None = None


def _malformed(problem: str) -> UsageError:
    return UsageError(f"{APPROVALS_FILE} {problem}", FIX)


def _records(path: Path) -> dict[str, object]:
    try:
        raw = cast(object, json.loads(path.read_text(encoding="utf-8")))
    except FileNotFoundError:
        return {}
    except (OSError, ValueError) as error:
        raise _malformed(f"cannot be read as JSON: {error}") from error
    if not isinstance(raw, dict):
        raise _malformed("must hold one JSON object with a record for each branch")
    return cast(dict[str, object], raw)


def _items(branch: str, value: object) -> frozenset[str]:
    items = cast(list[object], value) if isinstance(value, list) else None
    if items is None or not all(isinstance(item, str) for item in items):
        raise _malformed(f"must hold a list of approval ids in 'items' of the branch '{branch}'")
    return frozenset(cast(list[str], items))


def _is_hash(value: object) -> bool:
    return isinstance(value, str) and _SHA256.fullmatch(value) is not None


def _local_files(branch: str, value: object) -> dict[str, str]:
    files = cast(dict[object, object], value) if isinstance(value, dict) else None
    if files is None or not all(_is_hash(digest) for digest in files.values()):
        raise _malformed(
            f"must hold an object of file paths with their SHA-256 in 'localFiles' of the branch "
            f"'{branch}'"
        )
    return cast(dict[str, str], files)


def _plan_hash(branch: str, value: object) -> str:
    if not _is_hash(value):
        raise _malformed(f"must hold a SHA-256 in 'planHash' of the branch '{branch}'")
    return cast(str, value)


def load(root: Path, branch: str | None) -> Approvals:
    """What `.gauntlet/approvals.json` of the checkout records for `branch`. A missing file, a
    branch without a record and a detached HEAD give a record that approves nothing. A file
    that cannot be read as that record stops the command."""
    records = _records(root / APPROVALS_FILE)
    if branch is None or branch not in records:
        return Approvals()
    record = records[branch]
    if not isinstance(record, dict):
        raise _malformed(f"must hold an object for the branch '{branch}'")
    fields = cast(dict[str, object], record)
    return Approvals(
        items=_items(branch, fields.get("items", [])),
        local_files=_local_files(branch, fields["localFiles"]) if "localFiles" in fields else None,
        plan_hash=_plan_hash(branch, fields["planHash"]) if "planHash" in fields else None,
    )


def plan_records(root: Path) -> dict[str, tuple[str, str | None]]:
    """{branch: (planHash, commit_sha)} for every valid branch record in
    `.gauntlet/approvals.json`. Malformed entries of other branches are ignored."""
    try:
        records = _records(root / APPROVALS_FILE)
    except UsageError:
        return {}
    found: dict[str, tuple[str, str | None]] = {}
    for branch, raw in records.items():
        if isinstance(raw, dict):
            fields = cast(dict[str, object], raw)
            digest = fields.get("planHash")
            commit = fields.get("commit")
            sha = commit if isinstance(commit, str) and _COMMIT_SHA.fullmatch(commit) else None
            if _is_hash(digest):
                found[branch] = (cast(str, digest), sha)
    return found


def plan_hashes(root: Path) -> dict[str, str]:
    """{branch: planHash} for every valid branch record in `.gauntlet/approvals.json`."""
    return {branch: digest for branch, (digest, _) in plan_records(root).items()}
