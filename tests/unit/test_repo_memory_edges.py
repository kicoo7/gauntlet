import json
import math

import pytest

from gauntlet.core.config import Memory
from gauntlet.core.errors import UsageError
from gauntlet.memory import episodes, repo_memory
from gauntlet.memory.episodes import Handoff
from tests.conftest import FakeTime, Repo


def _episode(branch: str, part: int = 1, lesson: str = "Note") -> repo_memory.CompactedEpisode:
    return repo_memory.CompactedEpisode(
        branch=branch,
        part=part,
        task_type="bugfix",
        files=("src/shop/cart.py",),
        outcome="pass",
        episodes_raw=1,
        changes=0,
        lessons=(lesson,),
    )


@pytest.mark.parametrize("bad_at", [True, "123", math.inf, -math.inf, math.nan])
def test_opt_num_rejects_bool_non_number_and_non_finite(bad_at: object) -> None:
    row = {**_episode("feat/a").to_dict(), "at": bad_at}
    with pytest.raises(UsageError):
        repo_memory.CompactedEpisode.from_dict(row, "row")


def test_upsert_preserves_order_updates_middle_in_place_and_sorts_json_keys(
    python_repo: Repo,
) -> None:
    root = python_repo.root
    a = repo_memory.upsert_compacted(root, _episode("feat/a", lesson="A"))
    b = repo_memory.upsert_compacted(root, _episode("feat/b", lesson="B"))
    c = repo_memory.upsert_compacted(root, _episode("feat/c", lesson="C"))
    assert repo_memory.read_compacted(root) == [a, b, c]

    b2 = repo_memory.upsert_compacted(root, _episode("feat/b", lesson="B2"))
    d = repo_memory.upsert_compacted(root, _episode("feat/d", lesson="D"))
    assert repo_memory.read_compacted(root) == [a, b2, c, d]

    raw_lines = repo_memory.episodes_file(root).read_text(encoding="utf-8").splitlines()
    assert raw_lines == [json.dumps(ep.to_dict(), sort_keys=True) for ep in (a, b2, c, d)]


def test_compact_counts_only_changes_verdicts(python_repo: Repo, fake_time: FakeTime) -> None:
    root = python_repo.root
    python_repo.story_branch("feat/no-changes")
    head = python_repo.head()
    mem = Memory()
    episodes.add_handoff(
        root,
        Handoff(1.0, "feat/no-changes", 1, "planner", "done", "s1", "ok", head, None, None),
        mem,
    )
    episodes.add_handoff(
        root,
        Handoff(
            2.0, "feat/no-changes", 1, "plan-reviewer", "approved", "s2", "ok", head, None, None
        ),
        mem,
    )
    episodes.add_handoff(
        root,
        Handoff(
            3.0, "feat/no-changes", 1, "code-reviewer", "approved", "s3", "ok", head, None, None
        ),
        mem,
    )

    clean = repo_memory.compact(root, branch="feat/no-changes", part=1, files=("src/shop/cart.py",))
    assert (clean.episodes_raw, clean.changes, clean.outcome) == (3, 0, "pass")

    episodes.add_handoff(
        root,
        Handoff(
            4.0, "feat/two-changes", 1, "plan-reviewer", "changes", "s4", "r1", head, None, None
        ),
        mem,
    )
    episodes.add_handoff(
        root,
        Handoff(
            5.0, "feat/two-changes", 1, "code-reviewer", "changes", "s5", "r2", head, None, None
        ),
        mem,
    )
    churned = repo_memory.compact(
        root, branch="feat/two-changes", part=1, files=("src/shop/cart.py",)
    )
    assert (churned.episodes_raw, churned.changes, churned.outcome) == (2, 2, "changes")
