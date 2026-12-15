"""Where an `unlock-test` approval locked a scenario test again, kept in
`<git-common-dir>/gauntlet/relocks.json`:

    {"<branch>": {"<scenario>": {"given": "<sha>", "commit": "<sha>"}}}

`given` is the commit HEAD was on when the user approved `unlock-test:<scenario>`, and
`commit` the correction the gate first saw after it. Once saved, the correction holds like any
lock: a history rewritten after it cannot move it to another commit."""

import json
from pathlib import Path
from typing import NamedTuple, cast

from gauntlet import atomic, git_ops
from gauntlet.errors import UsageError

RELOCKS_FILE = "relocks.json"
LOCK_FILE = "relocks.lock"


class Relock(NamedTuple):
    given: str
    commit: str


def relocks_file(root: Path) -> Path:
    return git_ops.state_dir(root) / RELOCKS_FILE


def _malformed(path: Path, problem: str) -> UsageError:
    return UsageError(
        f"{path} {problem}",
        "stop and ask the user: deleting it lets every unlock-test approval of this clone "
        "allow one more correction",
    )


def _read(path: Path) -> dict[str, object]:
    try:
        raw = cast(object, json.loads(path.read_text(encoding="utf-8")))
    except FileNotFoundError:
        return {}
    except (OSError, ValueError) as error:
        raise _malformed(path, f"cannot be read as JSON: {error}") from error
    if not isinstance(raw, dict):
        raise _malformed(path, "must hold one JSON object with the corrections of each branch")
    return cast(dict[str, object], raw)


def _relock(path: Path, value: object) -> Relock:
    entry = cast(dict[str, object], value) if isinstance(value, dict) else {}
    given, commit = entry.get("given"), entry.get("commit")
    if not (isinstance(given, str) and isinstance(commit, str)):
        raise _malformed(path, 'must hold {"given": "<sha>", "commit": "<sha>"} for each scenario')
    return Relock(given, commit)


def load(root: Path, branch: str | None) -> dict[str, Relock]:
    """{scenario: where its correction was saved} for the branch."""
    path = relocks_file(root)
    value = _read(path).get(branch or "", {})
    scenarios = cast(dict[str, object], value) if isinstance(value, dict) else None
    if scenarios is None:
        raise _malformed(path, f"must hold an object of scenarios for the branch '{branch}'")
    return {scenario: _relock(path, entry) for scenario, entry in scenarios.items()}


def save(root: Path, branch: str, scenario: str, relock: Relock) -> None:
    """Record the correction of the scenario's locked test, replacing an earlier one."""
    path = relocks_file(root)
    with atomic.exclusive(path.with_name(LOCK_FILE)):
        records = _read(path)
        value = records.get(branch, {})
        scenarios = dict(cast(dict[str, object], value)) if isinstance(value, dict) else {}
        scenarios[scenario] = relock._asdict()
        records[branch] = scenarios
        try:
            atomic.write(path, json.dumps(records, indent=2) + "\n")
        except OSError as error:
            raise UsageError(f"{path} could not be saved: {error}") from error
