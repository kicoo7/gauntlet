import json
from pathlib import Path

import pytest

from gauntlet.core.config import Memory
from gauntlet.core.errors import UsageError
from gauntlet.gate.protocol.plan import parse
from gauntlet.memory import episodes, story
from gauntlet.memory.episodes import Episode, Handoff, StopAsk
from tests.conftest import Repo
from tests.stories import BRANCH, approve, plan_text, write_plan

SCENARIO = "  Scenario: S1 — adds discount\n    Given a cart\n    When total runs\n    Then 2\n"


def _episode(
    tried: str = "retry the parse with a regex",
    outcome: str = "fail",
    task: str | None = "TASK-03",
    at: float = 100.0,
    branch: str = BRANCH,
    part: int = 1,
) -> Episode:
    return Episode(
        at=at,
        branch=branch,
        part=part,
        role="coder",
        task=task,
        tried=tried,
        outcome=outcome,
        reason="timed out on nested group",
        head="a" * 40,
    )


def _handoff(
    role: str = "plan-reviewer",
    verdict: str = "changes",
    session: str = "rev-1",
    summary: str = "split task 2",
    approved_hash: str | None = None,
    plan_hash: str | None = "b" * 64,
    at: float = 200.0,
    branch: str = BRANCH,
    part: int = 1,
) -> Handoff:
    return Handoff(
        at=at,
        branch=branch,
        part=part,
        role=role,
        verdict=verdict,
        session=session,
        summary=summary,
        head="a" * 40,
        plan_hash=plan_hash,
        approved_hash=approved_hash,
    )


def test_s1_s2_repeated_failed_approach_stops_without_appending_but_other_tried_passes(
    js_repo: Repo,
) -> None:
    js_repo.story_branch(BRANCH)
    episodes.add_handoff(js_repo.root, _handoff(role="planner", verdict="done"), Memory())
    episodes.add_episode(js_repo.root, _episode(at=1.0), max_repeats=2)
    episodes.add_episode(js_repo.root, _episode(at=2.0), max_repeats=2)

    with pytest.raises(StopAsk) as stopped:
        episodes.add_episode(
            js_repo.root, _episode(tried="Retry the  parse with a regex", at=3.0), max_repeats=2
        )

    assert "stop and ask the user" in stopped.value.next_step
    assert len(episodes.read_all(js_repo.root)) == 3

    episodes.add_episode(
        js_repo.root, _episode(tried="switch to tree-sitter tokens", at=4.0), max_repeats=2
    )
    assert len(episodes.read_all(js_repo.root)) == 4


def test_s3_plan_round_cap_stops_on_initial_and_amended_plans_and_appends_verdict(
    js_repo: Repo,
) -> None:
    js_repo.story_branch(BRANCH)
    settings = Memory(max_plan_rounds=2)
    edited = "d" * 64

    assert episodes.add_handoff(js_repo.root, _handoff(approved_hash=None), settings) == 1
    second = _handoff(approved_hash=None, session="rev-2", plan_hash=edited)
    with pytest.raises(StopAsk, match="^2 plan rounds$") as initial_stop:
        episodes.add_handoff(js_repo.root, second, settings)
    assert initial_stop.value.next_step == "stop and ask the user (2 rounds)"
    assert len(episodes.handoffs(js_repo.root, BRANCH)) == 2

    h1, h2 = "1" * 64, "2" * 64
    assert episodes.add_handoff(js_repo.root, _handoff(approved_hash=h1), settings) == 1
    third = _handoff(approved_hash=h1, session="rev-3", plan_hash=edited)
    with pytest.raises(StopAsk):
        episodes.add_handoff(js_repo.root, third, settings)
    assert episodes.add_handoff(js_repo.root, _handoff(approved_hash=h2), settings) == 1


def test_plan_rounds_group_receipts_by_plan_hash_in_order_of_first_receipt() -> None:
    first, second = "1" * 64, "2" * 64
    a = _handoff(session="rev-1", plan_hash=first)
    b = _handoff(session="rev-2", plan_hash=second, verdict="approved")
    c = _handoff(session="rev-3", plan_hash=first, verdict="approved")

    assert episodes.plan_rounds([a, b, c], BRANCH, None) == [[a, c], [b]]
    assert episodes.plan_rounds([b, a, c], BRANCH, None) == [[b], [a, c]]
    assert episodes.plan_rounds([], BRANCH, None) == []


def test_plan_rounds_count_each_receipt_without_a_plan_hash_as_its_own_round() -> None:
    a, b = (_handoff(session=f"rev-{i}", plan_hash=None) for i in (1, 2))
    hashed = _handoff(session="rev-3")

    assert episodes.plan_rounds([a, b, hashed], BRANCH, None) == [[a], [b], [hashed]]


def test_plan_rounds_ignore_other_branches_cycles_roles_and_kinds() -> None:
    cycle = "1" * 64
    mine = _handoff(approved_hash=cycle)
    others = [
        _handoff(approved_hash=cycle, branch="feat/other"),
        _handoff(approved_hash=None),
        _handoff(approved_hash="2" * 64),
        _handoff(approved_hash=cycle, role="planner", verdict="done"),
        _handoff(approved_hash=cycle, role="code-reviewer"),
        _episode(),
    ]

    assert episodes.plan_rounds([*others, mine], BRANCH, cycle) == [[mine]]


def test_add_handoff_counts_a_second_reviewer_of_one_hash_in_the_same_round(js_repo: Repo) -> None:
    js_repo.story_branch(BRANCH)
    settings = Memory(max_plan_rounds=2)

    approved = _handoff(verdict="approved", session="rev-1")
    assert episodes.add_handoff(js_repo.root, approved, settings) == 0
    assert episodes.add_handoff(js_repo.root, _handoff(session="rev-2"), settings) == 1


def test_s4_s5_handoff_validates_summary_length_verdict_and_session(js_repo: Repo) -> None:
    js_repo.story_branch(BRANCH)
    settings = Memory(handoff_chars=3200)

    with pytest.raises(UsageError, match="3200"):
        episodes.add_handoff(js_repo.root, _handoff(summary="x" * 3201), settings)
    assert episodes.read_all(js_repo.root) == []

    with pytest.raises(UsageError, match="approved, changes, plan-blocker") as bad_verdict:
        episodes.add_handoff(js_repo.root, _handoff(role="code-reviewer", verdict="done"), settings)
    assert "stop and ask the user" not in bad_verdict.value.next_step
    assert episodes.read_all(js_repo.root) == []

    with pytest.raises(UsageError, match="session"):
        episodes.add_handoff(js_repo.root, _handoff(session="bad session!"), settings)


def test_s6_digest_returns_newest_first_within_character_limit() -> None:
    items = [_episode(tried=f"attempt-{i:02d}-" + ("a" * 140), at=float(i)) for i in range(1, 51)]

    lines = episodes.digest(items, 3200)

    assert lines
    assert "attempt-50-" in lines[0]
    assert "timed out on nested group" in lines[0]
    assert "attempt-49-" in lines[1]
    assert len("\n".join(lines)) <= 3200
    assert len(lines) < 50

    no_reason = Episode(
        at=1.0,
        branch=BRANCH,
        part=1,
        role="coder",
        task="TASK-01",
        tried="clean try",
        outcome="pass",
        reason="",
        head="a" * 40,
    )
    plain = episodes.digest([no_reason], 3200)
    assert plain == ["[try p1 TASK-01 coder pass] clean try"]

    max_handoff = _handoff(summary="x" * 3200)
    truncated = episodes.digest([_episode(), max_handoff], 3200)
    assert len(truncated) == 1
    assert len(truncated[0]) == 3200
    assert truncated[0].startswith("[handoff p1 plan-reviewer changes rev-1] ")


def test_s9_malformed_episodes_file_raises_usage_error_asking_user(js_repo: Repo) -> None:
    path = episodes.store_file(js_repo.root)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("{not json\n", encoding="utf-8")

    with pytest.raises(UsageError) as err:
        episodes.read_all(js_repo.root)

    assert "stop and ask the user" in err.value.next_step


def test_from_dict_roundtrip_and_field_validation(tmp_path: Path) -> None:
    ep = _episode()
    assert Episode.from_dict(ep.to_dict(), "episodes.jsonl:1") == ep
    ho = _handoff(role="coder", verdict="plan-blocker")
    assert Handoff.from_dict(ho.to_dict(), "episodes.jsonl:2") == ho

    bad = dict(ep.to_dict())
    bad["outcome"] = "unknown"
    with pytest.raises(UsageError, match="episodes.jsonl:1.*outcome"):
        Episode.from_dict(bad, "episodes.jsonl:1")

    bad_ho = dict(ho.to_dict())
    bad_ho["verdict"] = "nope"
    with pytest.raises(UsageError, match="episodes.jsonl:2.*verdict"):
        Handoff.from_dict(bad_ho, "episodes.jsonl:2")

    bad_sess = dict(ho.to_dict())
    bad_sess["session"] = "bad session!"
    with pytest.raises(UsageError, match="session"):
        Handoff.from_dict(bad_sess, "episodes.jsonl:3")

    with pytest.raises(UsageError, match="JSON object"):
        Episode.from_dict(["not", "a", "dict"], "episodes.jsonl:4")
    bad_str = dict(ep.to_dict())
    bad_str["branch"] = ""
    with pytest.raises(UsageError, match="branch"):
        Episode.from_dict(bad_str, "episodes.jsonl:5")
    bad_opt = dict(ep.to_dict())
    bad_opt["task"] = 123
    with pytest.raises(UsageError, match="task"):
        Episode.from_dict(bad_opt, "episodes.jsonl:6")
    bad_num = dict(ep.to_dict())
    bad_num["at"] = True
    with pytest.raises(UsageError, match="at"):
        Episode.from_dict(bad_num, "episodes.jsonl:7")
    bad_part = dict(ep.to_dict())
    bad_part["part"] = 0
    with pytest.raises(UsageError, match="part"):
        Episode.from_dict(bad_part, "episodes.jsonl:8")

    with pytest.raises(UsageError, match="exceeds"):
        episodes.add_episode(tmp_path, _episode(tried=" "), max_repeats=2)

    lines = episodes.digest([ep, ho], 3200)
    assert any("[handoff" in ln for ln in lines)


def test_parse_rejects_unknown_kind_and_unreadable_file(js_repo: Repo) -> None:
    path = episodes.store_file(js_repo.root)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"v": 1, "kind": "mystery"}) + "\n", encoding="utf-8")
    with pytest.raises(UsageError, match="kind"):
        episodes.read_all(js_repo.root)

    path.unlink()
    path.mkdir()
    with pytest.raises(UsageError, match="cannot read"):
        episodes.read_all(js_repo.root)
    path.rmdir()


def test_s10_story_key_follows_honest_branch_rename_and_refuses_detached_head(
    js_repo: Repo,
) -> None:
    js_repo.story_branch(BRANCH)
    text = plan_text(SCENARIO, ["src/cart.test.ts"], ["src/cart.ts"], branch=BRANCH)
    write_plan(js_repo, text)
    js_repo.write("src/cart.ts", "export const x = 1;\n")
    commit = js_repo.commit("Start story")
    approve(js_repo, branch=BRANCH, planHash=parse(text).content_hash, commit=commit)
    js_repo.git("branch", "-m", "feat/cart-renamed")

    assert story.key(js_repo.root, None) == (BRANCH, 1)

    js_repo.git("checkout", "--detach", "HEAD")
    with pytest.raises(UsageError, match="no branch"):
        story.key(js_repo.root, None)
