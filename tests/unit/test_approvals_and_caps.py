import json

import pytest

from gauntlet.core import approvals, caps, state
from gauntlet.core.approvals import APPROVALS_FILE, Given
from gauntlet.core.caps import NOTICE
from gauntlet.core.errors import UsageError
from gauntlet.gate.protocol import plan as plan_file
from tests.conftest import FakeTime, Repo, Result, RunCli, check_lines
from tests.stories import (
    BRANCH,
    approve,
    checks,
    plan_text,
    prove_loop,
    publish,
    sha256,
    with_loop_sections,
    write_plan,
)

TEST = "tests/discount.test.ts"
MODULE = "src/discount.ts"
ONE_PART = plan_text(
    "  Scenario: S1 — applies discount\n    Then the total is lower\n", [TEST], [MODULE]
)
PLAN = with_loop_sections(ONE_PART)
TWO_PARTS = ONE_PART.replace("### Part 1 of 1", "### Part 1 of 2") + (
    "\n### Part 2 of 2 · More · [S1]\n\n<details>\n<summary><strong>TASK-03</strong> · [S1] · "
    "Commit tests</summary>\n\n- **Change:** `tests/more.test.ts`\n\n</details>\n"
)
UNENFORCED = " (no pause passed --tokens yet, so the token cap is not enforced)"
STOP = "next: stop and ask the user: show each open finding, and offer to go on after the user "


def story(repo: Repo, plan: str | None = PLAN, branch: str = BRANCH) -> None:
    repo.story_branch(branch)
    if plan is not None:
        write_plan(repo, plan)


def proven_story(repo: Repo) -> None:
    """A story whose plan went through its loop, so that `approve plan` accepts it."""
    repo.story_branch(BRANCH)
    prove_loop(repo, PLAN)


def run(run_cli: RunCli, repo: Repo, *args: str) -> Result:
    return run_cli(*args, cwd=repo.root)


def source(repo: Repo) -> str:
    """The line that says where the caps come from, for a story off origin/main."""
    base = repo.git("merge-base", "HEAD", "origin/main").strip()
    return f"caps from .gauntlet.json at {base[:12]} (origin/main)"


def saved(repo: Repo) -> dict[str, dict[str, object]]:
    return json.loads((repo.root / APPROVALS_FILE).read_text(encoding="utf-8"))


# The three scenarios of the feature


def test_scenario_the_coder_clock_counts_only_the_coder_turns(
    js_repo: Repo, run_cli: RunCli, fake_time: FakeTime
) -> None:
    story(js_repo)
    run(run_cli, js_repo, "clock", "resume")
    fake_time.wait(10)
    run(run_cli, js_repo, "clock", "pause")
    fake_time.wait(95)
    run(run_cli, js_repo, "clock", "resume")
    fake_time.wait(12)
    run(run_cli, js_repo, "clock", "pause")
    fake_time.wait(40)

    status = run(run_cli, js_repo, "clock", "status")

    assert status.code == 0
    assert status.out == (
        f"Coder clock of part 1 of '{BRANCH}': paused, 22.0 of 60 minutes, 0 of 1000000 "
        f"tokens{UNENFORCED}\n{source(js_repo)}\n"
    )
    assert status.next_lines == ["next: continue with the next step of the story"]


def test_scenario_the_third_return_from_one_step_stops_and_nothing_resets_it(
    js_repo: Repo, run_cli: RunCli
) -> None:
    story(js_repo)
    first, second = (run(run_cli, js_repo, "attempt", "gate") for _ in range(2))

    third = run(run_cli, js_repo, "attempt", "gate")
    fourth = run(run_cli, js_repo, "attempt", "gate")

    assert (first.code, second.code) == (0, 0)
    assert second.out == (
        f"return 2 of 3 from gate on part 1 of '{BRANCH}', 2 of 6 returns in all\n"
        f"{source(js_repo)}\n"
    )
    assert second.next_lines == [
        "next: return to the Coder with what gate found, then run gauntlet-next gate again"
    ]
    assert third.code == 3
    assert third.out == (
        f"return 3 of 3 from gate on part 1 of '{BRANCH}', 3 of 6 returns in all\n"
        f"{source(js_repo)}\nSTOP: gate reached 3 (maxStepReturns) returns\n"
    )
    assert third.next_lines[0].startswith(STOP)
    assert "restart part 1 with a fresh Coder" in third.next_lines[0]
    assert fourth.code == 3
    assert state.attempts(js_repo.root, BRANCH, 1).of("gate") == 4


def test_scenario_the_token_cap_stops_and_is_said_once_not_to_be_enforced(
    js_repo: Repo, run_cli: RunCli, fake_time: FakeTime
) -> None:
    story(js_repo)
    run(run_cli, js_repo, "clock", "resume")
    run(run_cli, js_repo, "clock", "pause", "--tokens", "950000")
    run(run_cli, js_repo, "clock", "resume")

    over = run(run_cli, js_repo, "clock", "pause", "--tokens", "80000")
    js_repo.git("switch", "main")
    story(js_repo, branch="feat/other")
    js_repo.write("src/other.ts", "export const other = 1;\n")
    js_repo.commit("Add other")
    run(run_cli, js_repo, "clock", "resume")
    run(run_cli, js_repo, "clock", "pause")
    first = run(run_cli, js_repo, "gate", "--fast")
    again = run(run_cli, js_repo, "gate", "--fast")

    assert over.code == 3
    assert over.out == (
        f"Coder clock of part 1 of '{BRANCH}': paused, 0.0 of 60 minutes, 1030000 of 1000000 "
        f"tokens\n{source(js_repo)}\n"
        "STOP: the Coder used 1030000 tokens, more than 1000000 (coderTokenCap)\n"
    )
    assert over.next_lines[0].startswith(STOP)
    assert first.out.splitlines()[3] == f"note: {NOTICE}"
    assert check_lines(first)[0] == f"note: {NOTICE}"
    assert "note:" not in again.out
    assert first.code == again.code == 0


# Returns


def test_returns_from_several_steps_stop_at_the_total_cap(js_repo: Repo, run_cli: RunCli) -> None:
    story(js_repo)
    for step in ("gate", "gate", "review", "review", "qa"):
        assert run(run_cli, js_repo, "attempt", step).code == 0

    sixth = run(run_cli, js_repo, "attempt", "ci")

    assert sixth.code == 3
    assert sixth.out.splitlines() == [
        f"return 1 of 3 from ci on part 1 of '{BRANCH}', 6 of 6 returns in all",
        source(js_repo),
        "STOP: part 1 reached 6 (maxTotalReturns) returns",
    ]


def test_the_caps_come_from_the_settings(js_repo: Repo, run_cli: RunCli) -> None:
    publish(js_repo, {".gauntlet.json": '{"maxStepReturns": 1, "maxTotalReturns": 9}'})
    story(js_repo)

    result = run(run_cli, js_repo, "attempt", "review")

    assert result.code == 3
    assert "STOP: review reached 1 (maxStepReturns) returns" in result.out


def test_the_caps_come_from_the_base_commit_not_the_branch(js_repo: Repo, run_cli: RunCli) -> None:
    story(js_repo)
    for _ in range(3):
        run(run_cli, js_repo, "attempt", "gate")
    lifted = '{"maxStepReturns": 100, "maxTotalReturns": 100}'
    js_repo.write(".gauntlet.json", lifted)
    uncommitted = run(run_cli, js_repo, "attempt", "gate")
    js_repo.commit("Lift the caps")
    committed = run(run_cli, js_repo, "attempt", "gate")

    assert uncommitted.code == committed.code == 3
    assert uncommitted.out.startswith("return 4 of 3 from gate")
    assert committed.out.startswith("return 5 of 3 from gate")


def test_counts_follow_the_branch_the_plan_names_when_it_is_renamed(
    js_repo: Repo, run_cli: RunCli
) -> None:
    proven_story(js_repo)
    js_repo.write(TEST, 'test("S1 — applies discount", () => {});\n')
    js_repo.commit("Add the scenario test")
    run(run_cli, js_repo, "approve", "plan")
    for _ in range(2):
        run(run_cli, js_repo, "attempt", "gate")
    js_repo.git("branch", "--move", BRANCH, "feat/cart-v2")

    third = run(run_cli, js_repo, "attempt", "gate")

    assert third.code == 3
    assert third.out.startswith(f"return 3 of 3 from gate on part 1 of '{BRANCH}'")


def test_a_copy_of_a_story_branch_that_still_exists_is_refused(
    js_repo: Repo, run_cli: RunCli
) -> None:
    proven_story(js_repo)
    js_repo.write(TEST, 'test("S1 — applies discount", () => {});\n')
    js_repo.commit("Add the scenario test")
    run(run_cli, js_repo, "approve", "plan")
    for _ in range(3):
        run(run_cli, js_repo, "attempt", "gate")
    js_repo.git("switch", "--quiet", "--create", "copy")

    attempt = run(run_cli, js_repo, "attempt", "gate")
    clock = run(run_cli, js_repo, "clock", "resume")
    gate = run(run_cli, js_repo, "gate", "--fast")

    assert attempt.code == clock.code == 2
    assert gate.code == 1
    assert "FAIL plan-unchanged: " in gate.out
    assert "is the plan of the branch 'feat/cart', which still exists" in attempt.err
    assert "counts and caps stay with 'feat/cart'" in clock.err
    assert not state.has_counts(js_repo.root, "copy")


def test_a_branch_with_counts_of_its_own_keeps_them_whatever_the_plan_names(
    js_repo: Repo, run_cli: RunCli
) -> None:
    story(js_repo)
    js_repo.write(TEST, 'test("S1 — applies discount", () => {});\n')
    js_repo.commit("Add the scenario test")
    for _ in range(3):
        run(run_cli, js_repo, "attempt", "gate")
    js_repo.git("switch", "--quiet", "--create", "x")
    write_plan(js_repo, PLAN.replace(f"`{BRANCH}`", "`x`"))
    assert run(run_cli, js_repo, "gate", "--only", "scenario-tests-locked").code == 0
    js_repo.git("switch", "--quiet", BRANCH)
    js_repo.git("branch", "--quiet", "--delete", "--force", "x")

    result = run(run_cli, js_repo, "attempt", "gate")

    assert result.code == 3
    assert result.out.startswith(f"return 4 of 3 from gate on part 1 of '{BRANCH}'")


def test_a_branch_with_a_lock_record_of_its_own_keeps_its_counts_whatever_the_plan_names(
    js_repo: Repo, run_cli: RunCli
) -> None:
    story(js_repo)
    js_repo.write(TEST, 'test("S1 — applies discount", () => {});\n')
    js_repo.commit("Add the scenario test")
    assert run(run_cli, js_repo, "gate", "--only", "scenario-tests-locked").code == 0
    js_repo.git("switch", "--quiet", "--create", "x")
    write_plan(js_repo, PLAN.replace(f"`{BRANCH}`", "`x`"))
    assert run(run_cli, js_repo, "gate", "--only", "scenario-tests-locked").code == 0
    js_repo.git("switch", "--quiet", BRANCH)
    js_repo.git("branch", "--quiet", "--delete", "--force", "x")

    result = run(run_cli, js_repo, "attempt", "gate")

    assert result.out.startswith(f"return 1 of 3 from gate on part 1 of '{BRANCH}'")


def test_a_plan_left_from_another_story_does_not_take_its_counts(
    js_repo: Repo, run_cli: RunCli
) -> None:
    story(js_repo)
    for _ in range(3):
        run(run_cli, js_repo, "attempt", "gate")
    js_repo.git("switch", "--quiet", "main")
    js_repo.story_branch("feat/other")

    result = run(run_cli, js_repo, "attempt", "gate")

    assert result.code == 0
    assert result.out.startswith("return 1 of 3 from gate on part 1 of 'feat/other'")


def test_a_return_counts_for_the_part_it_names(js_repo: Repo, run_cli: RunCli) -> None:
    story(js_repo, TWO_PARTS)

    run(run_cli, js_repo, "attempt", "gate", "--part", "2")
    default = run(run_cli, js_repo, "attempt", "gate")
    unknown = run(run_cli, js_repo, "attempt", "gate", "--part", "3")

    assert state.attempts(js_repo.root, BRANCH, 2).of("gate") == 1
    assert "on part 1 of" in default.out
    assert unknown.code == 2
    assert "has no part 3" in unknown.err


@pytest.mark.parametrize(
    "args",
    [
        ("attempt", "qa", "--part", "2"),
        ("clock", "resume", "--part", "2"),
        ("approve", "extend-caps", "--part", "2"),
    ],
)
def test_a_story_without_a_plan_has_only_part_1(
    js_repo: Repo, run_cli: RunCli, args: tuple[str, ...]
) -> None:
    story(js_repo, plan=None)

    refused = run(run_cli, js_repo, *args)
    named = run(run_cli, js_repo, "attempt", "qa", "--part", "1")
    default = run(run_cli, js_repo, "attempt", "qa")

    assert refused.code == 2
    assert "there is no .gauntlet/plan.md, so the story has only part 1" in refused.err
    assert "on part 1 of" in named.out
    assert "return 2 of 3 from qa on part 1 of" in default.out


@pytest.mark.parametrize("args", [("attempt", "deploy"), ("attempt",), ("clock", "stop")])
def test_an_unknown_step_or_action_is_a_usage_error(
    js_repo: Repo, run_cli: RunCli, args: tuple[str, ...]
) -> None:
    story(js_repo)

    assert run(run_cli, js_repo, *args).code == 2


@pytest.mark.parametrize("args", [("attempt", "gate"), ("clock", "status")])
def test_returns_and_the_clock_need_a_branch(
    js_repo: Repo, run_cli: RunCli, args: tuple[str, ...]
) -> None:
    js_repo.git("switch", "--detach")

    result = run(run_cli, js_repo, *args)

    assert result.code == 2
    assert "HEAD is on no branch" in result.err


# The clock


def test_a_resume_beyond_the_time_cap_stops_and_leaves_the_clock_paused(
    js_repo: Repo, run_cli: RunCli, fake_time: FakeTime
) -> None:
    story(js_repo)
    run(run_cli, js_repo, "clock", "resume")
    fake_time.wait(59)
    within = run(run_cli, js_repo, "clock", "status")
    fake_time.wait(2)
    paused = run(run_cli, js_repo, "clock", "pause")

    resumed = run(run_cli, js_repo, "clock", "resume")

    assert within.code == 0
    assert within.out.startswith(f"Coder clock of part 1 of '{BRANCH}': running, 59.0 of 60")
    assert paused.code == 3
    assert "STOP: the Coder worked 61.0 minutes, more than 60 (coderTimeboxMin)" in paused.out
    assert resumed.code == 3
    assert not state.clock(js_repo.root, BRANCH, 1).running


def test_a_running_clock_past_the_cap_stops_a_status(
    js_repo: Repo, run_cli: RunCli, fake_time: FakeTime
) -> None:
    publish(js_repo, {".gauntlet.json": '{"coderTimeboxMin": 5}'})
    story(js_repo)
    run(run_cli, js_repo, "clock", "resume")
    fake_time.wait(6)

    result = run(run_cli, js_repo, "clock", "status")

    assert result.code == 3
    assert "more than 5 (coderTimeboxMin)" in result.out


def test_the_caps_are_reached_only_beyond_them(
    js_repo: Repo, run_cli: RunCli, fake_time: FakeTime
) -> None:
    story(js_repo)
    run(run_cli, js_repo, "clock", "resume")
    fake_time.wait(60)

    at_the_caps = run(run_cli, js_repo, "clock", "pause", "--tokens", "1000000")
    one_more = run(run_cli, js_repo, "clock", "pause", "--tokens", "1")

    assert at_the_caps.code == 0
    assert at_the_caps.out.startswith(
        f"Coder clock of part 1 of '{BRANCH}': paused, 60.0 of 60 minutes, 1000000 of 1000000"
    )
    assert one_more.code == 3
    assert "more than 1000000 (coderTokenCap)" in one_more.out
    resumed = run(run_cli, js_repo, "clock", "resume")
    assert resumed.code == 3
    assert "STOP: the Coder used 1000001 tokens" in resumed.out
    assert not state.clock(js_repo.root, BRANCH, 1).running


def test_tokens_must_be_a_whole_number_and_go_with_a_pause_only(
    js_repo: Repo, run_cli: RunCli
) -> None:
    story(js_repo)

    assert run(run_cli, js_repo, "clock", "pause", "--tokens", "-5").code == 2
    assert run(run_cli, js_repo, "clock", "pause", "--tokens", "1.5").code == 2
    assert run(run_cli, js_repo, "clock", "pause", "--tokens", "\u0663").code == 2
    assert run(run_cli, js_repo, "clock", "resume", "--tokens", "5").code == 2
    assert run(run_cli, js_repo, "clock", "pause", "--tokens", "0").code == 0


def test_a_resume_tells_the_agent_to_pause_after_the_coder_turn(
    js_repo: Repo, run_cli: RunCli
) -> None:
    story(js_repo)

    result = run(run_cli, js_repo, "clock", "resume")

    assert result.code == 0
    assert "clock pause as soon as it ends" in result.next_lines[0]


# Extending the caps


def test_extend_caps_adds_one_more_of_every_cap_and_is_listed_where_it_counts(
    js_repo: Repo, run_cli: RunCli, fake_time: FakeTime
) -> None:
    story(js_repo)
    for _ in range(3):
        run(run_cli, js_repo, "attempt", "gate")
    run(run_cli, js_repo, "clock", "resume")
    fake_time.wait(61)
    run(run_cli, js_repo, "clock", "pause")
    head = js_repo.head()

    extended = run(run_cli, js_repo, "approve", "extend-caps")
    fourth = run(run_cli, js_repo, "attempt", "gate")
    resumed = run(run_cli, js_repo, "clock", "resume")

    assert extended.code == 0
    assert extended.out == (
        f"extended the caps of part 1 of '{BRANCH}' at {head[:12]}, 1 time in all: 6 returns "
        f"per step, 12 in all, 120 Coder minutes, 2000000 Coder tokens\n{source(js_repo)}\n"
    )
    assert "without recording that return again" in extended.next_lines[0]
    assert fourth.code == 0
    assert fourth.out.splitlines() == [
        f"return 4 of 6 from gate on part 1 of '{BRANCH}', 4 of 12 returns in all",
        source(js_repo),
        "Approvals used:",
        f"  extend-caps:1 (given at {head[:12]})",
    ]
    assert resumed.code == 0
    assert "61.0 of 120 minutes" in resumed.out


def test_each_extension_counts_and_belongs_to_its_part(js_repo: Repo, run_cli: RunCli) -> None:
    publish(js_repo, {".gauntlet.json": '{"maxStepReturns": 1}'})
    story(js_repo, TWO_PARTS)
    run(run_cli, js_repo, "approve", "extend-caps")
    run(run_cli, js_repo, "approve", "extend-caps", "--part", "1")

    first = run(run_cli, js_repo, "attempt", "gate")
    second = run(run_cli, js_repo, "attempt", "gate", "--part", "2")

    assert first.code == 0
    assert "return 1 of 3 from gate" in first.out
    assert "STOP: gate reached 1 (maxStepReturns) returns" in second.out
    assert len(approvals.load(js_repo.root, BRANCH).extensions(1)) == 2


def test_the_gate_lists_the_extensions_of_its_part(js_repo: Repo, run_cli: RunCli) -> None:
    story(js_repo, plan=None)
    js_repo.write(js_repo.source, "export const total = 1;\n")
    js_repo.commit("Change the cart")
    run(run_cli, js_repo, "approve", "extend-caps")

    result = run(run_cli, js_repo, "gate", "--fast", "--json")

    assert json.loads(result.out)["approvalsUsed"] == [
        {"id": "extend-caps:1", "commit": js_repo.head()}
    ]


# The gate and the caps


def failing_story(repo: Repo) -> None:
    publish(repo, {".gauntlet.json": json.dumps({"commands": {"lint": "exit 1"}})})
    story(repo, plan=None)
    repo.write(repo.source, "export const total = 1;\n")
    repo.commit("Change the cart")


def test_a_failing_gate_beyond_the_time_cap_stops(
    js_repo: Repo, run_cli: RunCli, fake_time: FakeTime
) -> None:
    failing_story(js_repo)
    run(run_cli, js_repo, "clock", "resume")
    fake_time.wait(75)
    run(run_cli, js_repo, "clock", "pause", "--tokens", "10")

    result = run(run_cli, js_repo, "gate", "--fast")
    as_json = run(run_cli, js_repo, "gate", "--fast", "--json")

    assert result.code == as_json.code == 3
    assert result.out.splitlines()[-1] == (
        "STOP: the Coder worked 75.0 minutes, more than 60 (coderTimeboxMin)"
    )
    assert result.next_lines[0].startswith(STOP)
    assert json.loads(as_json.out)["ok"] is False
    assert json.loads(as_json.out)["stop"] == [
        "the Coder worked 75.0 minutes, more than 60 (coderTimeboxMin)"
    ]


def test_the_gate_takes_the_caps_from_the_base_commit(
    js_repo: Repo, run_cli: RunCli, fake_time: FakeTime
) -> None:
    failing_story(js_repo)
    run(run_cli, js_repo, "clock", "resume")
    fake_time.wait(75)
    settings = json.loads((js_repo.root / ".gauntlet.json").read_text(encoding="utf-8"))
    js_repo.write(".gauntlet.json", json.dumps({**settings, "coderTimeboxMin": 1000}))
    js_repo.commit("Lift the time cap")

    result = run(run_cli, js_repo, "gate", "--fast")

    assert result.code == 3
    assert "more than 60 (coderTimeboxMin)" in result.out


def test_a_failing_gate_within_the_caps_fails_as_usual(
    js_repo: Repo, run_cli: RunCli, fake_time: FakeTime
) -> None:
    failing_story(js_repo)
    run(run_cli, js_repo, "clock", "resume")
    fake_time.wait(30)

    result = run(run_cli, js_repo, "gate", "--fast", "--json")

    assert result.code == 1
    assert "stop" not in json.loads(result.out)


def test_a_failing_gate_beyond_the_token_cap_stops(
    js_repo: Repo, run_cli: RunCli, fake_time: FakeTime
) -> None:
    failing_story(js_repo)
    run(run_cli, js_repo, "clock", "resume")
    run(run_cli, js_repo, "clock", "pause", "--tokens", "1000001")

    result = run(run_cli, js_repo, "gate", "--fast")

    assert result.code == 3
    assert result.out.splitlines()[-1] == (
        "STOP: the Coder used 1000001 tokens, more than 1000000 (coderTokenCap)"
    )
    assert result.next_lines[0].startswith(STOP)


@pytest.mark.parametrize(
    ("tokens", "minutes", "reached"),
    [
        ("10", 90, "the Coder worked 90.0 minutes, more than 60 (coderTimeboxMin)"),
        ("1000001", 0, "the Coder used 1000001 tokens, more than 1000000 (coderTokenCap)"),
    ],
)
def test_a_passing_gate_beyond_a_cap_goes_on_and_notes_the_cap(
    js_repo: Repo,
    run_cli: RunCli,
    fake_time: FakeTime,
    tokens: str,
    minutes: int,
    reached: str,
) -> None:
    story(js_repo, plan=None)
    js_repo.write(js_repo.source, "export const total = 1;\n")
    js_repo.commit("Change the cart")
    run(run_cli, js_repo, "clock", "resume")
    fake_time.wait(minutes)
    run(run_cli, js_repo, "clock", "pause", "--tokens", tokens)

    result = run(run_cli, js_repo, "gate", "--fast")
    as_json = run(run_cli, js_repo, "gate", "--fast", "--json")

    assert result.code == as_json.code == 0
    assert result.out.splitlines()[-1] == f"note: {reached}, but every check passed"
    assert "STOP" not in result.out
    assert result.next_lines == [
        "next: no command is configured in .gauntlet.json; "
        "configure commands before continuing to review"
    ]
    assert json.loads(as_json.out)["notes"] == [f"{reached}, but every check passed"]
    assert "stop" not in json.loads(as_json.out)


def test_a_failing_gate_within_the_caps_after_an_extension_fails_as_usual(
    js_repo: Repo, run_cli: RunCli, fake_time: FakeTime
) -> None:
    failing_story(js_repo)
    run(run_cli, js_repo, "clock", "resume")
    fake_time.wait(90)
    run(run_cli, js_repo, "clock", "pause", "--tokens", "1500000")
    run(run_cli, js_repo, "approve", "extend-caps")

    result = run(run_cli, js_repo, "gate", "--fast")

    assert result.code == 1
    assert "STOP" not in result.out
    assert "note:" not in result.out


def test_the_token_notice_is_in_the_json_once(
    js_repo: Repo, run_cli: RunCli, fake_time: FakeTime
) -> None:
    story(js_repo, plan=None)
    js_repo.write(js_repo.source, "export const total = 1;\n")
    js_repo.commit("Change the cart")
    run(run_cli, js_repo, "clock", "resume")

    first = json.loads(run(run_cli, js_repo, "gate", "--fast", "--json").out)
    again = json.loads(run(run_cli, js_repo, "gate", "--fast", "--json").out)

    assert first["notes"] == [NOTICE]
    assert "notes" not in again


def test_no_token_notice_once_a_pause_passed_a_token_count_or_without_a_clock(
    js_repo: Repo, run_cli: RunCli
) -> None:
    story(js_repo, TWO_PARTS)
    js_repo.write(js_repo.source, "export const total = 1;\n")
    js_repo.commit("Change the cart")
    without = run(run_cli, js_repo, "gate", "--fast")
    run(run_cli, js_repo, "clock", "resume")
    run(run_cli, js_repo, "clock", "pause", "--tokens", "5", "--part", "2")

    counted = run(run_cli, js_repo, "gate", "--fast")

    assert "note:" not in without.out + counted.out


# Approvals


def test_approve_records_the_item_with_the_head_commit_and_the_gate_names_both(
    js_repo: Repo, run_cli: RunCli
) -> None:
    story(js_repo, plan=None)
    js_repo.write("tsconfig.json", '{"compilerOptions": {"strict": false}}\n')
    js_repo.commit("Loosen the types")
    head = js_repo.head()

    approved = run(run_cli, js_repo, "approve", "protected-path:tsconfig.json")
    result = run(run_cli, js_repo, "gate", "--only", "checks-unchanged")

    assert approved.code == 0
    assert approved.out == f"approved protected-path:tsconfig.json on '{BRANCH}' at {head[:12]}\n"
    assert saved(js_repo)[BRANCH]["items"] == [
        {"id": "protected-path:tsconfig.json", "commit": head}
    ]
    assert result.code == 0
    assert result.out.splitlines()[-2:] == [
        "Approvals used:",
        f"  protected-path:tsconfig.json (given at {head[:12]})",
    ]


def test_approving_again_moves_the_approval_to_the_new_head(js_repo: Repo, run_cli: RunCli) -> None:
    story(js_repo)
    run(run_cli, js_repo, "approve", "part-size")
    js_repo.write(js_repo.source, "export const total = 1;\n")
    later = js_repo.commit("Change the cart")

    run(run_cli, js_repo, "approve", "part-size")

    assert approvals.load(js_repo.root, BRANCH).given == (Given("part-size", later),)


def test_unlock_test_takes_its_scenario_as_a_second_word(js_repo: Repo, run_cli: RunCli) -> None:
    story(js_repo)

    result = run(run_cli, js_repo, "approve", "unlock-test", "S1")

    assert result.code == 0
    assert approvals.load(js_repo.root, BRANCH).items == {"unlock-test:S1"}


@pytest.mark.parametrize(
    ("args", "message"),
    [
        (("approve", "made-up:thing"), "'made-up:thing' is not an approval id the gate prints"),
        (("approve", "unlock-test", "s1"), "'unlock-test:s1' is not an approval id"),
        (("approve", "part-size", "S1"), "'part-size' takes no second word"),
        (("approve", "plan", "S1"), "'plan' takes no second word"),
        (("approve", "part-size", "--part", "1"), "--part goes with approve extend-caps only"),
    ],
)
def test_approve_refuses_what_no_check_prints(
    js_repo: Repo, run_cli: RunCli, args: tuple[str, ...], message: str
) -> None:
    story(js_repo)

    result = run(run_cli, js_repo, *args)

    assert result.code == 2
    assert message in result.err
    assert not (js_repo.root / APPROVALS_FILE).exists()


def test_a_mutant_id_quoted_as_one_word_is_approved(js_repo: Repo, run_cli: RunCli) -> None:
    story(js_repo)
    item = "mutant:src/discount.ts:24:total >= 100#1:>=->>"

    assert run(run_cli, js_repo, "approve", item).code == 0
    assert approvals.load(js_repo.root, BRANCH).items == {item}


@pytest.mark.parametrize("detach", [True, False])
def test_approvals_need_a_story_branch(js_repo: Repo, run_cli: RunCli, detach: bool) -> None:
    if detach:
        js_repo.git("switch", "--detach")

    result = run(run_cli, js_repo, "approve", "part-size")

    assert result.code == 2
    assert "approvals are kept for a story branch" in result.err


def test_approve_plan_records_the_plan_the_local_files_and_the_commit(
    js_repo: Repo, run_cli: RunCli
) -> None:
    proven_story(js_repo)
    js_repo.write(".env.example", "TOKEN=\n")
    js_repo.commit("Show the settings")
    js_repo.write(".env", "TOKEN=abc\n")
    js_repo.write(".env.local", "X=1\n")
    head = js_repo.head()

    result = run(run_cli, js_repo, "approve", "plan")
    unchanged = run(run_cli, js_repo, "gate", "--only", "plan-unchanged")
    write_plan(js_repo, PLAN.replace("the total is lower", "the total is higher"))
    changed = run(run_cli, js_repo, "gate", "--only", "plan-unchanged")

    digest = plan_file.parse(PLAN).content_hash
    assert result.code == 0
    assert result.out == (
        f"approved the plan of '{BRANCH}' at {head[:12]}, its scenarios and tasks hashed as "
        f"{digest[:12]}, 2 local files recorded: .env, .env.local\n"
        "Plan Loop Proof Summary\n"
        f"  planHash: {digest}\n"
        "  rounds: 1/10\n"
        "  spike: none\n"
        "  reviewer #1: r1 (agent)\n"
        "  reviewer #2: r2 (agent)\n"
        "  ledger: 0 addressed, 0 closed, 0 open\n"
    )
    assert saved(js_repo)[BRANCH] == {
        "planHash": digest,
        "localFiles": {
            ".env": sha256(js_repo, ".env"),
            ".env.local": sha256(js_repo, ".env.local"),
        },
        "commit": head,
    }
    assert "commit the scenario tests alone" in result.next_lines[0]
    assert unchanged.code == 0
    assert changed.code == 1


def test_approve_plan_needs_a_plan_of_the_branch(js_repo: Repo, run_cli: RunCli) -> None:
    story(js_repo, plan=None)

    result = run(run_cli, js_repo, "approve", "plan")

    assert result.code == 2
    assert "no .gauntlet/plan.md, so there is no plan to approve" in result.err


def test_approve_plan_refuses_a_plan_a_story_cannot_be_held_to(
    js_repo: Repo, run_cli: RunCli
) -> None:
    story(js_repo, PLAN.replace("## 3. Tasks", "## 3. Steps"))

    result = run(run_cli, js_repo, "approve", "plan")

    assert result.code == 2
    assert "is not a plan a story can be held to: the Tasks section is missing" in result.err
    assert not (js_repo.root / APPROVALS_FILE).exists()


def test_approve_plan_names_every_problem_of_an_unproven_loop_and_changes_no_approval(
    js_repo: Repo, run_cli: RunCli
) -> None:
    story(js_repo)
    approve(js_repo, planHash="a" * 64, items=["part-size"])
    before = (js_repo.root / APPROVALS_FILE).read_bytes()

    result = run(run_cli, js_repo, "approve", "plan")

    assert (result.code, result.out) == (2, "")
    assert (
        f"the plan loop of '{BRANCH}' is not proven: no planner 'done' receipt on this plan hash; "
        "0 plan review rounds recorded for this approval, not 1 to 10; "
        "0 of 2 plan-reviewer approvals on this plan hash\n"
    ) in result.err
    assert result.next_lines == [
        "next: run gauntlet-next receipt plan-status, finish the loop, then ask the user again"
    ]
    assert (js_repo.root / APPROVALS_FILE).read_bytes() == before


def test_approve_plan_takes_the_round_limit_from_the_base_commit(
    js_repo: Repo, run_cli: RunCli
) -> None:
    publish(js_repo, {".gauntlet.json": '{"memory": {"maxPlanRounds": 4}}'})
    proven_story(js_repo)
    js_repo.write(".gauntlet.json", '{"memory": {"maxPlanRounds": 9}}')

    result = run(run_cli, js_repo, "approve", "plan")

    assert result.code == 0
    assert "  rounds: 1/4\n" in result.out


@pytest.mark.parametrize("slug", ["p", "probe-hook", "0_probe", "a" * 48])
def test_a_missing_spike_is_waived_by_its_slug(js_repo: Repo, run_cli: RunCli, slug: str) -> None:
    story(js_repo)

    result = run(run_cli, js_repo, "approve", f"no-spike:{slug}")

    assert result.code == 0
    assert approvals.load(js_repo.root, BRANCH).items == {f"no-spike:{slug}"}


@pytest.mark.parametrize("slug", ["", "-probe", "Probe", "probe hook", "probe/hook", "a" * 49])
def test_no_spike_takes_only_a_spike_slug(js_repo: Repo, run_cli: RunCli, slug: str) -> None:
    story(js_repo)

    result = run(run_cli, js_repo, "approve", f"no-spike:{slug}")

    assert result.code == 2
    assert "is not an approval id the gate prints" in result.err
    assert not (js_repo.root / APPROVALS_FILE).exists()


def test_approve_plan_keeps_the_approved_items(js_repo: Repo, run_cli: RunCli) -> None:
    proven_story(js_repo)
    approve(js_repo, items=["part-size"])

    run(run_cli, js_repo, "approve", "plan")

    assert approvals.load(js_repo.root, BRANCH).items == {"part-size"}


def test_the_help_lists_the_commands(js_repo: Repo, run_cli: RunCli) -> None:
    result = run(run_cli, js_repo, "--help")

    for command in ("approve", "attempt", "clock"):
        assert f"    {command} " in result.out
    assert "not built yet" not in run(run_cli, js_repo, "approve", "--help").err


def test_a_plan_approved_where_the_branch_starts_still_guards_a_renamed_branch(
    js_repo: Repo, run_cli: RunCli
) -> None:
    proven_story(js_repo)
    run(run_cli, js_repo, "approve", "plan")
    js_repo.write(TEST, 'test("S1 — applies discount", () => {});\n')
    js_repo.commit("Add the scenario test")
    js_repo.git("branch", "--move", BRANCH, "feat/cart-v2")

    result = run(run_cli, js_repo, "gate", "--only", "plan-unchanged")

    assert result.code == 1
    assert f"'{BRANCH}'" in result.out


@pytest.mark.parametrize("main_moved", [True, False])
def test_a_plan_approved_where_an_earlier_story_started_does_not_hold_a_later_one(
    js_repo: Repo, run_cli: RunCli, main_moved: bool
) -> None:
    proven_story(js_repo)
    run(run_cli, js_repo, "approve", "plan")
    js_repo.git("switch", "main")
    js_repo.git("branch", "--delete", "--force", BRANCH)
    if main_moved:
        js_repo.write(js_repo.source, "export const total = 2;\n")
        js_repo.commit("Change main")
        js_repo.git("push", "origin", "main")
    js_repo.story_branch("feat/next")
    assert not (js_repo.root / ".gauntlet" / "plan.md").exists()

    result = run(run_cli, js_repo, "gate", "--only", "plan-unchanged")

    assert (result.code, result.out) == (0, "SKIP plan-unchanged: no .gauntlet/plan.md\n")


def test_editing_the_branch_the_plan_names_keeps_the_counts(js_repo: Repo, run_cli: RunCli) -> None:
    story(js_repo)
    for _ in range(3):
        run(run_cli, js_repo, "attempt", "gate")
    write_plan(js_repo, PLAN.replace(f"`{BRANCH}`", "`feat/fresh`"))
    renamed = run(run_cli, js_repo, "attempt", "gate")
    write_plan(js_repo, PLAN)
    back = run(run_cli, js_repo, "attempt", "gate")

    assert renamed.code == back.code == 3
    assert renamed.out.startswith(f"return 4 of 3 from gate on part 1 of '{BRANCH}'")
    assert back.out.startswith(f"return 5 of 3 from gate on part 1 of '{BRANCH}'")


def test_a_default_branch_set_in_the_working_tree_does_not_choose_the_caps(
    js_repo: Repo, run_cli: RunCli
) -> None:
    story(js_repo)
    for _ in range(3):
        run(run_cli, js_repo, "attempt", "gate")
    lifted = {"maxStepReturns": 100, "maxTotalReturns": 100}
    js_repo.write(".gauntlet.json", json.dumps(lifted))
    js_repo.commit("Lift the caps")
    js_repo.git("update-ref", "refs/remotes/origin/lifted", "HEAD")
    js_repo.write(".gauntlet.json", json.dumps({**lifted, "defaultBranch": "lifted"}))

    result = run(run_cli, js_repo, "attempt", "gate")

    assert result.code == 3
    assert result.out.splitlines()[:2] == [
        f"return 4 of 3 from gate on part 1 of '{BRANCH}', 4 of 6 returns in all",
        source(js_repo),
    ]


def test_without_origin_the_caps_come_from_the_local_default_branch(
    js_repo: Repo, run_cli: RunCli
) -> None:
    publish(js_repo, {".gauntlet.json": '{"maxStepReturns": 1}'})
    story(js_repo)
    base = js_repo.git("rev-parse", "main").strip()
    js_repo.git("remote", "remove", "origin")

    result = run(run_cli, js_repo, "attempt", "gate")
    gate = run(run_cli, js_repo, "gate", "--fast", "--base", "main")

    assert result.code == 3
    assert result.out.splitlines()[1] == f"caps from .gauntlet.json at {base[:12]} (main)"
    assert gate.code != 2


def test_without_a_default_branch_the_built_in_caps_hold(js_repo: Repo, run_cli: RunCli) -> None:
    publish(js_repo, {".gauntlet.json": '{"maxStepReturns": 1}'})
    story(js_repo)
    js_repo.git("update-ref", "-d", "refs/remotes/origin/main")
    js_repo.git("branch", "--quiet", "--delete", "--force", "main")

    result = run(run_cli, js_repo, "clock", "status")
    first = run(run_cli, js_repo, "attempt", "gate")

    assert result.code == first.code == 0
    assert result.out.splitlines()[1] == (
        "built-in caps: neither origin/main nor main shares a commit with HEAD"
    )
    assert first.out.startswith("return 1 of 3 from gate")


def test_the_gate_says_where_the_caps_came_from(js_repo: Repo, run_cli: RunCli) -> None:
    story(js_repo)

    result = run(run_cli, js_repo, "gate", "--fast")
    as_json = run(run_cli, js_repo, "gate", "--fast", "--json")

    assert result.out.splitlines()[2] == source(js_repo)
    assert json.loads(as_json.out)["caps"] == source(js_repo)


def test_a_default_branch_other_than_main_or_master_is_flagged(
    js_repo: Repo, run_cli: RunCli
) -> None:
    js_repo.git("update-ref", "refs/remotes/origin/trunk", "origin/main")
    js_repo.git("symbolic-ref", "refs/remotes/origin/HEAD", "refs/remotes/origin/trunk")
    story(js_repo)
    base = js_repo.git("merge-base", "HEAD", "origin/trunk").strip()

    result = run(run_cli, js_repo, "clock", "status")

    assert result.out.splitlines()[1] == (
        f"caps from .gauntlet.json at {base[:12]} (origin/trunk, the branch origin/HEAD names "
        "instead of main or master)"
    )


def test_s8_caps_flags_conflicting_origin_main_and_master(js_repo: Repo, run_cli: RunCli) -> None:
    story(js_repo)
    main_base = js_repo.git("merge-base", "HEAD", "origin/main").strip()
    js_repo.write(".gauntlet.json", json.dumps({"maxStepReturns": 100}))
    forged = js_repo.commit("Lift the caps")
    js_repo.git("update-ref", "refs/remotes/origin/master", forged)
    js_repo.git("symbolic-ref", "refs/remotes/origin/HEAD", "refs/remotes/origin/master")

    result = run(run_cli, js_repo, "clock", "status")

    assert result.out.splitlines()[1] == (
        f"caps from .gauntlet.json at {forged[:12]} (origin/master, but origin/main also "
        f"exists, at a different base {main_base[:12]})"
    )


def test_s9_gate_counts_copy_branch_under_head_and_caps_counted_refuses_it(
    js_repo: Repo, run_cli: RunCli, fake_time: FakeTime
) -> None:
    proven_story(js_repo)
    js_repo.write(TEST, 'test("S1 — applies discount", () => {});\n')
    js_repo.commit("Add the scenario test")
    run(run_cli, js_repo, "approve", "plan")
    run(run_cli, js_repo, "clock", "resume")
    fake_time.wait(75)
    run(run_cli, js_repo, "clock", "pause", "--tokens", "10")
    js_repo.git("switch", "--quiet", "--create", "copy")
    base = js_repo.git("merge-base", "HEAD", "origin/main").strip()

    gate = run(run_cli, js_repo, "gate", "--fast", "--json")

    with pytest.raises(UsageError, match="stays with|stay with"):
        caps.kept_for(js_repo.root, base, "copy", None)
    assert caps.kept_for(js_repo.root, base, "copy", None, refuse_copy=False) == ("copy", 1)
    assert caps.for_gate(js_repo.root, "copy", None).over == ()
    assert gate.code == 1
    assert "stop" not in json.loads(gate.out)
    assert checks(gate)["plan-unchanged"]["status"] == "fail"
    assert not state.has_counts(js_repo.root, "copy")
    with pytest.raises(UsageError, match="which still exists"):
        caps.counted(js_repo.root, "copy", None)


def test_a_sibling_default_branch_at_the_same_base_is_not_flagged(
    js_repo: Repo, run_cli: RunCli
) -> None:
    js_repo.git("update-ref", "refs/remotes/origin/master", "origin/main")
    story(js_repo)

    result = run(run_cli, js_repo, "clock", "status")

    assert result.out.splitlines()[1] == source(js_repo)


def test_a_sibling_default_branch_without_shared_history_is_flagged(
    js_repo: Repo, run_cli: RunCli
) -> None:
    js_repo.git("switch", "--quiet", "--orphan", "stray")
    js_repo.write("stray.txt", "stray\n")
    js_repo.commit("Start elsewhere")
    js_repo.git("update-ref", "refs/remotes/origin/master", "HEAD")
    js_repo.git("switch", "--quiet", "main")
    story(js_repo)

    result = run(run_cli, js_repo, "clock", "status")

    assert result.out.splitlines()[1] == (
        f"{source(js_repo)[:-1]}, but origin/master also exists, sharing no commit with HEAD)"
    )
