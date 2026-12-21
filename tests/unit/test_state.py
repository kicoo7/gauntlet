import json
from concurrent.futures import ThreadPoolExecutor

import pytest

from gauntlet import git_ops
from gauntlet.core import state
from gauntlet.core.errors import UsageError
from gauntlet.core.state import Attempts, Clock
from tests.conftest import FakeTime, Repo

BRANCH = "feat/cart"


def test_a_part_without_a_record_has_no_return_and_a_paused_empty_clock(js_repo: Repo) -> None:
    assert state.attempts(js_repo.root, BRANCH, 1) == Attempts()
    assert state.attempts(js_repo.root, BRANCH, 1).total == 0
    assert state.clock(js_repo.root, BRANCH, 1) == Clock()
    assert state.clocks(js_repo.root, BRANCH) == {}


def test_each_return_is_counted_per_step_and_in_all(js_repo: Repo) -> None:
    root = js_repo.root

    state.record_attempt(root, BRANCH, 1, "gate")
    state.record_attempt(root, BRANCH, 1, "review")
    found = state.record_attempt(root, BRANCH, 1, "gate")

    assert found == Attempts({"gate": 2, "review": 1})
    assert (found.of("gate"), found.of("qa"), found.total) == (2, 0, 3)
    assert state.attempts(root, BRANCH, 1) == found


def test_returns_are_kept_apart_per_branch_and_per_part(js_repo: Repo) -> None:
    root = js_repo.root

    state.record_attempt(root, BRANCH, 1, "gate")
    state.record_attempt(root, BRANCH, 2, "gate")
    state.record_attempt(root, "feat/other", 1, "ci")

    assert state.attempts(root, BRANCH, 1) == Attempts({"gate": 1})
    assert state.attempts(root, BRANCH, 2) == Attempts({"gate": 1})
    assert state.attempts(root, "feat/other", 1) == Attempts({"ci": 1})


def test_the_clock_counts_only_the_time_between_resume_and_pause(
    js_repo: Repo, fake_time: FakeTime
) -> None:
    root = js_repo.root

    state.resume_clock(root, BRANCH, 1)
    fake_time.wait(10)
    state.pause_clock(root, BRANCH, 1)
    fake_time.wait(95)
    running = state.resume_clock(root, BRANCH, 1)
    fake_time.wait(12)
    paused = state.pause_clock(root, BRANCH, 1)
    fake_time.wait(30)

    assert running.running
    assert paused == Clock(seconds=22 * 60, since=None, tokens=0, token_counts=0)
    assert state.clock(root, BRANCH, 1).working_seconds(fake_time()) == 22 * 60


def test_a_running_clock_counts_the_running_stretch_up_to_now(
    js_repo: Repo, fake_time: FakeTime
) -> None:
    root = js_repo.root
    state.resume_clock(root, BRANCH, 1)
    fake_time.wait(5)

    found = state.clock(root, BRANCH, 1)

    assert found.running
    assert found.working_seconds(fake_time()) == 5 * 60
    assert found.working_seconds(fake_time() - 3600) == 0


def test_a_second_resume_keeps_the_clock_running_from_the_first(
    js_repo: Repo, fake_time: FakeTime
) -> None:
    root = js_repo.root
    state.resume_clock(root, BRANCH, 1)
    fake_time.wait(7)

    state.resume_clock(root, BRANCH, 1)
    fake_time.wait(3)
    found = state.pause_clock(root, BRANCH, 1)

    assert found.seconds == 10 * 60


def test_a_pause_adds_the_tokens_it_is_given_and_counts_that_it_was_given_some(
    js_repo: Repo, fake_time: FakeTime
) -> None:
    root = js_repo.root
    state.resume_clock(root, BRANCH, 1)
    state.pause_clock(root, BRANCH, 1, 1200)
    state.pause_clock(root, BRANCH, 1)

    found = state.pause_clock(root, BRANCH, 1, 0)

    assert (found.tokens, found.token_counts, found.running) == (1200, 2, False)


def test_a_pause_of_a_paused_clock_adds_no_time(js_repo: Repo, fake_time: FakeTime) -> None:
    root = js_repo.root
    state.resume_clock(root, BRANCH, 1)
    fake_time.wait(4)
    state.pause_clock(root, BRANCH, 1)
    fake_time.wait(60)

    found = state.pause_clock(root, BRANCH, 1, 50)

    assert (found.seconds, found.tokens) == (4 * 60, 50)


def test_the_clocks_of_a_branch_are_listed_per_part(js_repo: Repo, fake_time: FakeTime) -> None:
    root = js_repo.root
    state.pause_clock(root, BRANCH, 2, 10)
    state.record_attempt(root, BRANCH, 1, "gate")

    assert state.clocks(root, BRANCH) == {1: Clock(), 2: Clock(tokens=10, token_counts=1)}


def test_the_token_notice_is_claimed_once_per_branch(js_repo: Repo) -> None:
    root = js_repo.root

    found = [state.claim_token_notice(root, BRANCH) for _ in range(3)]

    assert found == [True, False, False]
    assert state.claim_token_notice(root, "feat/other")


def test_the_counts_live_in_the_git_directory_and_linked_worktrees_share_them(
    js_repo: Repo,
) -> None:
    linked = js_repo.linked_worktree()

    state.record_attempt(js_repo.root, BRANCH, 1, "gate")
    state.record_attempt(linked, BRANCH, 1, "gate")

    assert state.state_file(js_repo.root) == git_ops.state_dir(js_repo.root) / "caps.json"
    assert state.state_file(linked) == state.state_file(js_repo.root)
    assert state.attempts(js_repo.root, BRANCH, 1).of("gate") == 2
    assert js_repo.git("status", "--porcelain") == ""


def test_the_file_is_json_another_tool_can_read(js_repo: Repo, fake_time: FakeTime) -> None:
    root = js_repo.root
    state.record_attempt(root, BRANCH, 1, "gate")
    state.resume_clock(root, BRANCH, 1)

    found = json.loads(state.state_file(root).read_text(encoding="utf-8"))

    assert found == {
        BRANCH: {
            "parts": {
                "1": {
                    "returns": {"gate": 1},
                    "seconds": 0.0,
                    "since": fake_time(),
                    "tokens": 0,
                    "tokenCounts": 0,
                }
            },
            "tokenNotice": False,
        }
    }


def test_returns_recorded_at_the_same_time_are_all_counted(js_repo: Repo) -> None:
    def record(_: int) -> None:
        state.record_attempt(js_repo.root, BRANCH, 1, "gate")

    with ThreadPoolExecutor(max_workers=12) as pool:
        list(pool.map(record, range(30)))

    assert state.attempts(js_repo.root, BRANCH, 1).of("gate") == 30


@pytest.mark.parametrize(
    ("content", "problem"),
    [
        ("{", "cannot be read as JSON"),
        ("[]", "must hold an object as the whole file"),
        ('{"feat/cart": 3}', "must hold an object as the record of a branch"),
        ('{"feat/cart": {"parts": []}}', "must hold an object as parts"),
        ('{"feat/cart": {"parts": {"one": {}}}}', "must name each part by its number, not 'one'"),
        ('{"feat/cart": {"parts": {"0": {}}}}', "must name each part by its number, not '0'"),
        ('{"feat/cart": {"parts": {"1": 5}}}', "must hold an object as the record of a part"),
        (
            '{"feat/cart": {"parts": {"1": {"returns": {"gate": -1}}}}}',
            "must hold a whole number of 0 or more as returns of gate",
        ),
        (
            '{"feat/cart": {"parts": {"1": {"returns": {"gate": true}}}}}',
            "must hold a whole number of 0 or more as returns of gate",
        ),
        (
            '{"feat/cart": {"parts": {"1": {"seconds": "5"}}}}',
            "must hold a finite number of 0 or more as seconds",
        ),
        (
            '{"feat/cart": {"parts": {"1": {"since": -3}}}}',
            "must hold a finite number of 0 or more as since",
        ),
        (
            '{"feat/cart": {"parts": {"1": {"seconds": NaN}}}}',
            "must hold a finite number of 0 or more as seconds",
        ),
        (
            '{"feat/cart": {"parts": {"1": {"since": Infinity}}}}',
            "must hold a finite number of 0 or more as since",
        ),
        (
            '{"feat/cart": {"parts": {"1": {"tokens": 2.5}}}}',
            "must hold a whole number of 0 or more as tokens",
        ),
        (
            '{"feat/cart": {"parts": {"1": {"tokenCounts": null}}}}',
            "must hold a whole number of 0 or more as tokenCounts",
        ),
    ],
)
def test_a_file_that_cannot_be_read_stops_the_command_and_names_itself(
    js_repo: Repo, content: str, problem: str
) -> None:
    path = state.state_file(js_repo.root)
    path.write_text(content, encoding="utf-8")

    with pytest.raises(UsageError) as stop:
        state.attempts(js_repo.root, BRANCH, 1)

    assert str(stop.value).startswith(f"{path} {problem}")
    assert "stop and ask the user" in stop.value.next_step
    assert path.read_text(encoding="utf-8") == content


def test_a_file_that_cannot_be_read_is_not_written_over(js_repo: Repo) -> None:
    path = state.state_file(js_repo.root)
    path.write_text("{", encoding="utf-8")

    with pytest.raises(UsageError):
        state.record_attempt(js_repo.root, BRANCH, 1, "gate")

    assert path.read_text(encoding="utf-8") == "{"
