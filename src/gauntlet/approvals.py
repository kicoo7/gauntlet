"""What the user approved for a story branch, kept in `.gauntlet/approvals.json`, a local file
that is never committed:

    {"<branch>": {"planHash": "<sha256>", "localFiles": {"<path>": "<sha256>"},
                  "commit": "<sha>",
                  "items": [{"id": "<approval id>", "commit": "<sha>"}]}}

`planHash` is the hash of the plan's scenarios and tasks as the user approved them, `localFiles`
holds the SHA-256 of each protected local file as it was then and `commit` is the commit HEAD
was on. `items` are the exceptions the user approved since, such as
`protected-path:package.json`, each with the commit HEAD was on when it was approved.
`extend-caps:<part>` appears once for each time the user extended the caps of a part.
The gate adds `correction` and `tests` to an `unlock-test` item the first time it sees the
commit that corrected the scenario's test after it.

The file stays writable for the agent, so what makes an approval visible is the gate: it names
each approval it used with the commit it was given at."""

import json
import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import cast

from gauntlet import git_ops
from gauntlet.core import atomic
from gauntlet.core.errors import UsageError

APPROVALS_FILE = ".gauntlet/approvals.json"
LOCK_FILE = "approvals.lock"
UNLOCK_TEST = "unlock-test:"
EXTEND_CAPS = "extend-caps:"
FIX = (
    f"stop and ask the user: {APPROVALS_FILE} holds what the user approved, so only the user "
    "corrects it"
)

_SHA256 = re.compile(r"[0-9a-f]{64}")
_COMMIT_SHA = re.compile(r"[0-9a-f]{7,64}")
_APPROVABLE = re.compile(
    r"(?:protected-path|test-file-removed|test-removed|assertions|new-dep|advisory|plan-drift"
    r"|mutant|secret|test-reads-source|test-runs-git):\S.*|part-size|branch-name|unlock-test:S\d+"
    r"|unattributed-commit:[0-9a-f]{12}"
)


@dataclass(frozen=True)
class Given:
    """One approval: its id and the commit HEAD was on when the user gave it. For an
    `unlock-test` approval, `correction` is the commit that corrected the locked test after it,
    as the gate first saw it, and `tests` the SHA-256 of the test and test-support files that
    differ between the approval's commit and the correction."""

    id: str
    commit: str
    correction: str | None = None
    tests: str | None = None


@dataclass(frozen=True)
class Approvals:
    """The record of one branch. `items` are the ids of its approvals and `given` every approval
    in the order it was given. `local_files` is None when no plan approval is recorded, and
    `plan_hash` when the record holds no hash of the approved plan."""

    items: frozenset[str] = frozenset()
    local_files: Mapping[str, str] | None = None
    plan_hash: str | None = None
    given: tuple[Given, ...] = ()

    def latest(self, item: str) -> Given | None:
        """The latest approval of `item`, None when it was never approved."""
        return next((g for g in reversed(self.given) if g.id == item), None)

    def commit_of(self, item: str) -> str | None:
        """The commit of the latest approval of `item`, None when it was never approved."""
        found = self.latest(item)
        return found.commit if found else None

    def extensions(self, part: int) -> tuple[Given, ...]:
        """Each `approve extend-caps` the user gave for the part."""
        return tuple(g for g in self.given if g.id == f"{EXTEND_CAPS}{part}")


def is_approvable(item: str) -> bool:
    """Whether `item` has the form of an approval id a check prints."""
    return _APPROVABLE.fullmatch(item) is not None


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


def _is_commit(value: object) -> bool:
    return isinstance(value, str) and _COMMIT_SHA.fullmatch(value) is not None


def _given(value: object) -> Given | None:
    entry = cast(dict[str, object], value) if isinstance(value, dict) else {}
    item, commit = entry.get("id"), entry.get("commit")
    correction, tests = entry.get("correction"), entry.get("tests")
    if not (isinstance(item, str) and item and _is_commit(commit)):
        return None
    if (correction is None) != (tests is None) or not all(
        _is_commit(value) for value in (correction, tests) if value is not None
    ):
        return None
    return Given(item, cast(str, commit), cast(str | None, correction), cast(str | None, tests))


def _items(branch: str, value: object) -> tuple[Given, ...]:
    entries = cast(list[object], value) if isinstance(value, list) else None
    if entries and all(isinstance(entry, str) for entry in entries):
        raise _malformed(
            f"lists the approvals of the branch '{branch}' as plain ids, as an earlier "
            "development version of gauntlet-next wrote them, without the commit each was given "
            "at: the user must approve each of them again with gauntlet-next approve"
        )
    found = [_given(entry) for entry in entries or ()]
    if entries is None or None in found:
        raise _malformed(
            f'must hold a list of approvals like {{"id": "part-size", "commit": "<sha>"}} in '
            f"'items' of the branch '{branch}'"
        )
    return tuple(cast(list[Given], found))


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


def _fields(records: Mapping[str, object], branch: str) -> dict[str, object]:
    record = records.get(branch, {})
    if not isinstance(record, dict):
        raise _malformed(f"must hold an object for the branch '{branch}'")
    return cast(dict[str, object], record)


def load(root: Path, branch: str | None) -> Approvals:
    """What `.gauntlet/approvals.json` of the checkout records for `branch`. A missing file, a
    branch without a record and a detached HEAD give a record that approves nothing. A file
    that cannot be read as that record stops the command."""
    records = _records(root / APPROVALS_FILE)
    if branch is None or branch not in records:
        return Approvals()
    fields = _fields(records, branch)
    given = _items(branch, fields.get("items", []))
    return Approvals(
        items=frozenset(g.id for g in given),
        local_files=_local_files(branch, fields["localFiles"]) if "localFiles" in fields else None,
        plan_hash=_plan_hash(branch, fields["planHash"]) if "planHash" in fields else None,
        given=given,
    )


def plan_records(root: Path, base: str | None = None) -> dict[str, tuple[str, str | None]]:
    """{branch: (planHash, commit_sha)} for every valid branch record in
    `.gauntlet/approvals.json`. Malformed entries of other branches are ignored. A plan
    approved while HEAD was on `base`, where a story branch starts, names no commit of its
    story, so its commit is given as None."""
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
            if sha and base and base.startswith(sha):
                sha = None
            if _is_hash(digest):
                found[branch] = (cast(str, digest), sha)
    return found


def plan_hashes(root: Path) -> dict[str, str]:
    """{branch: planHash} for every valid branch record in `.gauntlet/approvals.json`."""
    return {branch: digest for branch, (digest, _) in plan_records(root).items()}


def _update(root: Path, branch: str, change: Callable[[dict[str, object]], None]) -> None:
    """Change the record of the branch while the clone's approvals lock is held. The records
    of other branches are kept as they are."""
    git_ops.exclude_local_paths(root)
    path = root / APPROVALS_FILE
    with atomic.exclusive(git_ops.state_dir(root) / LOCK_FILE):
        records = _records(path)
        fields = _fields(records, branch)
        load(root, branch)
        change(fields)
        records[branch] = fields
        try:
            atomic.write(path, json.dumps(records, indent=2) + "\n")
        except OSError as error:
            raise UsageError(f"{path} could not be saved: {error}") from error


def _entries(fields: Mapping[str, object]) -> list[object]:
    return list(cast(list[object], fields.get("items", [])))


def approve_item(root: Path, branch: str, item: str, commit: str) -> None:
    """Record that the user approved `item` on the branch while HEAD was on `commit`. An
    earlier approval of the same id gives way to this one."""

    def add(fields: dict[str, object]) -> None:
        kept = [entry for entry in _entries(fields) if cast(dict[str, object], entry)["id"] != item]
        fields["items"] = [*kept, {"id": item, "commit": commit}]

    _update(root, branch, add)


def record_correction(root: Path, branch: str, given: Given, correction: str, tests: str) -> None:
    """Record on the approval `given` the commit that corrected its locked test and the digest
    of the test files around it. An approval given again since then is left as it is."""

    def add(fields: dict[str, object]) -> None:
        entries = [cast(dict[str, object], entry) for entry in _entries(fields)]
        for entry in reversed(entries):
            if entry["id"] == given.id:
                if entry["commit"] == given.commit:
                    entry.update(correction=correction, tests=tests)
                break
        fields["items"] = entries

    _update(root, branch, add)


def extend_caps(root: Path, branch: str, part: int, commit: str) -> int:
    """Record one more extension of the caps of the part and give how many it has now."""
    item = f"{EXTEND_CAPS}{part}"

    def add(fields: dict[str, object]) -> None:
        fields["items"] = [*_entries(fields), {"id": item, "commit": commit}]

    _update(root, branch, add)
    return len(load(root, branch).extensions(part))


def approve_plan(
    root: Path, branch: str, plan_hash: str, local_files: Mapping[str, str], commit: str
) -> None:
    """Record the plan the user approved, the SHA-256 of each protected local file and the
    commit HEAD was on. The approved items of the branch are kept."""

    def set_plan(fields: dict[str, object]) -> None:
        fields.update(planHash=plan_hash, localFiles=dict(local_files), commit=commit)

    _update(root, branch, set_plan)
