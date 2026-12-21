"""`gauntlet-next approve unlock-test <id>` drops the corrections mirrored for that id on the
branch, so the new approval allows a new correction. Other ids, other branches and other
approvals keep theirs."""

import json
from pathlib import Path

from gauntlet.core import git_ops
from gauntlet.gate.protocol import locks
from tests.conftest import Repo, RunCli
from tests.stories import BRANCH

OTHER = "feat/other"


def entry(item: str, commit: str) -> dict[str, str]:
    return {"id": item, "commit": commit, "correction": commit, "tests": "0" * 64}


def mirror(repo: Repo) -> Path:
    return git_ops.state_dir(repo.root) / locks.CORRECTIONS_FILE


def mirrored(repo: Repo) -> dict[str, list[dict[str, str]]]:
    """A story branch whose mirror holds corrections of S1 and S2, next to one of S1 on
    another branch."""
    repo.story_branch(BRANCH)
    head = repo.head()
    saved = {
        BRANCH: [entry("unlock-test:S1", head), entry("unlock-test:S2", head)],
        OTHER: [entry("unlock-test:S1", head)],
    }
    mirror(repo).parent.mkdir(parents=True, exist_ok=True)
    mirror(repo).write_text(json.dumps(saved), encoding="utf-8")
    return saved


def test_approving_unlock_test_drops_only_the_mirrored_corrections_of_its_id(
    js_repo: Repo, run_cli: RunCli
) -> None:
    saved = mirrored(js_repo)

    result = run_cli("approve", "unlock-test", "S1", cwd=js_repo.root)

    assert result.code == 0
    assert json.loads(mirror(js_repo).read_text(encoding="utf-8")) == {
        BRANCH: [saved[BRANCH][1]],
        OTHER: saved[OTHER],
    }


def test_approving_another_item_keeps_the_mirror_as_it_is(js_repo: Repo, run_cli: RunCli) -> None:
    mirrored(js_repo)
    before = mirror(js_repo).read_text(encoding="utf-8")

    result = run_cli("approve", "unlock-test:S3", cwd=js_repo.root)
    other = run_cli("approve", "extend-caps", cwd=js_repo.root)

    assert (result.code, other.code) == (0, 0)
    assert mirror(js_repo).read_text(encoding="utf-8") == before


def test_approving_unlock_test_writes_no_mirror_when_there_is_none(
    js_repo: Repo, run_cli: RunCli
) -> None:
    js_repo.story_branch(BRANCH)

    result = run_cli("approve", "unlock-test:S1", cwd=js_repo.root)

    assert result.code == 0
    assert not mirror(js_repo).exists()
