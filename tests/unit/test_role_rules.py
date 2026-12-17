from pathlib import Path

import pytest

from gauntlet.agents.shared import role_rules
from gauntlet.agents.shared.guard import Call
from tests.conftest import Repo, RunCli
from tests.hook_calls import guard, own_home, pre_tool
from tests.stories import BRANCH, approve

REVIEWER, PLANNER, CODER = "gauntlet-code-reviewer", "gauntlet-planner", "gauntlet-coder"
ONE_COMMAND = "run one command the role allows per call, with no shell operator"


@pytest.fixture(autouse=True)
def home(monkeypatch: pytest.MonkeyPatch, tmp_path_factory: pytest.TempPathFactory) -> Path:
    return own_home(monkeypatch, tmp_path_factory)


def _rule(repo: Repo, tool: str, agent: str | None, **tool_input: object) -> str | None:
    call = Call(repo.root, "PreToolUse", tool, tool_input, agent, "agent-1", "s", repo.root)
    return role_rules.role_rule(call)


def _bash(repo: Repo, agent: str | None, command: str) -> str | None:
    return _rule(repo, "Bash", agent, command=command)


@pytest.mark.parametrize(
    "command",
    [
        "git diff origin/main...HEAD",
        "git --no-pager log -n 3",
        "gauntlet-next gate --only review-quotes",
        "gauntlet-next episode list --part 1",
        "gauntlet-next receipt record --verdict approved --role code-reviewer --session r1",
    ],
)
def test_s1_the_code_reviewer_runs_its_listed_read_only_commands(
    js_repo: Repo, command: str
) -> None:
    assert _bash(js_repo, REVIEWER, command) is None


@pytest.mark.parametrize(
    "command",
    [
        "git diff --output=src/x.ts",
        "git -c diff.external=sh diff",
        "git diff; rm -rf src",
        "git log | head",
        'python -c "print(1)"',
        "gauntlet-next gate --only plan",
        "gauntlet-next gate --only review-quotes --only test",
        "gauntlet-next gate --only=review-quotes --only=test",
        "gauntlet-next gate --only review-quotes --hook",
        "git commit -m x",
        "",
    ],
)
def test_s1_the_code_reviewer_runs_nothing_else(js_repo: Repo, command: str) -> None:
    assert (
        _bash(js_repo, REVIEWER, command) == f"{REVIEWER} may not run this command: {ONE_COMMAND}"
    )


def test_s1_the_code_reviewer_writes_only_the_review_file(js_repo: Repo) -> None:
    assert _rule(js_repo, "Write", REVIEWER, file_path="src/cart.ts") == (
        f"{REVIEWER} may not edit src/cart.ts: edit .gauntlet/review.json only, and report the"
        " rest to the orchestrator"
    )
    assert _rule(js_repo, "Write", REVIEWER, file_path=".gauntlet/review.json") is None
    assert _rule(js_repo, "Write", REVIEWER, file_path="src/../.gauntlet/review.json") is None


def test_s2_the_planner_edits_only_the_plan(
    js_repo: Repo, run_cli: RunCli, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert _rule(js_repo, "Edit", PLANNER, file_path=".gauntlet/plan.md") is None
    assert _rule(js_repo, "Edit", PLANNER, file_path="src/cart.ts") == (
        f"{PLANNER} may not edit src/cart.ts: edit .gauntlet/plan.md only, and report the rest"
        " to the orchestrator"
    )
    outside = _rule(js_repo, "Edit", PLANNER, file_path="/elsewhere/notes.md")
    assert outside == (
        f"{PLANNER} may not edit /elsewhere/notes.md: edit .gauntlet/plan.md only, and report"
        " the rest to the orchestrator"
    )
    for bad_path in ("~nonexistentuser999/evil.ts", "bad\x00evil.ts"):
        sent = pre_tool(js_repo.root, "Write", PLANNER, file_path=bad_path, content="x")
        assert guard(run_cli, monkeypatch, sent, js_repo.root).code == 2, bad_path
    assert _bash(js_repo, PLANNER, "gauntlet-next gate --only plan --only test") is not None
    assert _bash(js_repo, PLANNER, "gauntlet-next gate --only plan --hook") is not None
    assert _bash(js_repo, PLANNER, "gauntlet-next gate --only=plan") is None


def test_s2_the_plan_reviewer_edits_no_file(js_repo: Repo) -> None:
    reviewer = "gauntlet-plan-reviewer"
    assert _rule(js_repo, "NotebookEdit", reviewer, notebook_path="a.ipynb") == (
        f"{reviewer} may not edit a.ipynb: edit no file, and report the rest to the orchestrator"
    )


@pytest.mark.parametrize(
    "command",
    [
        "gauntlet-next receipt record --role=coder --verdict done --session p1 --summary x",
        "gauntlet-next receipt record --verdict done --session p1 --summary x",
    ],
)
def test_s2_the_planner_records_no_receipt_for_another_role(js_repo: Repo, command: str) -> None:
    assert _bash(js_repo, PLANNER, command) == (
        f"{PLANNER} may not record a receipt for another role: pass --role planner"
    )


def test_s2_the_planner_records_its_own_receipt(js_repo: Repo) -> None:
    command = "gauntlet-next receipt record --role planner --verdict done --session p1"
    assert _bash(js_repo, PLANNER, command) is None


@pytest.mark.parametrize(
    "command", ["pytest -q", "npm test && git commit -m 'Add the cart'", "git status"]
)
def test_s3_the_coder_runs_any_other_command(js_repo: Repo, command: str) -> None:
    assert _bash(js_repo, CODER, command) is None


@pytest.mark.parametrize(
    "command",
    [
        "git push",
        "env A=1 git push",
        "gh pr create --draft",
        "pytest -q && git push origin HEAD",
        "git -c alias.up='push' up",
    ],
)
def test_s3_the_coder_neither_pushes_nor_runs_gh(js_repo: Repo, command: str) -> None:
    assert _bash(js_repo, CODER, command) == (
        f"{CODER} may not push or run gh: report to the orchestrator, which pushes after the review"
    )


def test_s3_a_push_alias_of_the_clone_is_a_push(js_repo: Repo) -> None:
    js_repo.git("config", "alias.ship", "push origin HEAD")
    assert _bash(js_repo, CODER, "git ship") is not None


def test_s3_the_coder_records_only_its_own_receipt(
    js_repo: Repo, run_cli: RunCli, monkeypatch: pytest.MonkeyPatch
) -> None:
    other = "gauntlet-next receipt record --role code-reviewer --verdict approved --session c"
    dup = (
        "gauntlet-next receipt record --role coder --role code-reviewer"
        " --verdict approved --session c1 --summary ok"
    )
    own = "gauntlet-next receipt record --role coder --verdict done --session c --summary x"
    assert _bash(js_repo, CODER, other) == (
        f"{CODER} may not record a receipt for another role: pass --role coder"
    )
    sent = pre_tool(js_repo.root, "Bash", CODER, command=dup)
    assert guard(run_cli, monkeypatch, sent, js_repo.root).code == 2
    assert _bash(js_repo, CODER, own) is None


@pytest.mark.parametrize(
    "target",
    [".gauntlet/plan.md", ".gauntlet/review.json", ".gauntlet/pr.md", ".GAUNTLET/Review.json"],
)
def test_s3_the_coder_leaves_the_files_of_other_roles(js_repo: Repo, target: str) -> None:
    denial = _rule(js_repo, "Edit", CODER, file_path=target)
    assert denial is not None
    assert denial.endswith(": leave it to its role, or record a plan-blocker receipt")


def test_s3_the_coder_edits_product_files(js_repo: Repo) -> None:
    assert _rule(js_repo, "Write", CODER, file_path="src/cart.ts") is None
    assert _rule(js_repo, "Write", CODER) is None


def _active(repo: Repo) -> None:
    repo.story_branch(BRANCH)
    approve(repo, planHash="0" * 64)


def test_s4_the_main_agent_sends_code_changes_to_a_coder_on_an_active_story(
    js_repo: Repo, run_cli: RunCli, monkeypatch: pytest.MonkeyPatch
) -> None:
    _active(js_repo)
    sent = pre_tool(js_repo.root, "Write", file_path="src/cart.ts", content="x")
    result = guard(run_cli, monkeypatch, sent, js_repo.root)
    assert result.code == 2
    assert result.err.splitlines() == [
        "gauntlet-next guard: the main agent may not edit src/cart.ts while a story is active:"
        " send the change to a gauntlet-coder subagent",
        "next: send the change to a gauntlet-coder subagent",
    ]
    assert _bash(js_repo, None, "npm test") is None
    for allowed in (".gauntlet/pr.md", ".gauntlet/review.json"):
        assert _rule(js_repo, "Write", None, file_path=allowed) is None


def test_s4_the_main_agent_records_no_receipt_on_an_active_story(js_repo: Repo) -> None:
    _active(js_repo)
    command = "npm test; gauntlet-next receipt record --role coder --verdict done --session m"
    assert _bash(js_repo, "Explore", command) == (
        "Explore may not record a receipt while a story is active: the role subagent records its"
        " own"
    )


def test_s4_without_an_approved_plan_the_main_agent_is_free(js_repo: Repo) -> None:
    js_repo.story_branch(BRANCH)
    record = "gauntlet-next receipt record --role coder --verdict done --session m"
    assert _rule(js_repo, "Write", None, file_path="src/cart.ts") is None
    assert _bash(js_repo, None, "npm test") is None
    assert _bash(js_repo, None, record) is None


def test_tools_without_a_rule_pass(js_repo: Repo) -> None:
    assert _rule(js_repo, "Read", REVIEWER, file_path="src/cart.ts") is None


def test_s4_on_the_default_branch_no_story_is_active(js_repo: Repo) -> None:
    approve(js_repo, "main", planHash="0" * 64)
    assert _rule(js_repo, "Write", None, file_path="src/cart.ts") is None


def test_s4_an_unreadable_approvals_file_counts_as_an_active_story(js_repo: Repo) -> None:
    js_repo.story_branch(BRANCH)
    approve(js_repo)
    js_repo.write(".gauntlet/approvals.json", "not json")
    assert _rule(js_repo, "Write", None, file_path="src/cart.ts") is not None


@pytest.mark.parametrize(
    "agent",
    ["gauntlet-planner", "gauntlet-plan-reviewer", "gauntlet-coder", "gauntlet-code-reviewer"],
)
def test_roles_cannot_use_tools_outside_their_allowlist(js_repo: Repo, agent: str) -> None:
    for tool in ("Agent", "WebFetch", "WebSearch", "SendMessage", "mcp__tool"):
        denial = _rule(js_repo, tool, agent)
        assert denial is not None
        assert denial.startswith(f"{agent} may not use {tool}: this role may use ")
    empty = Call(js_repo.root, "PreToolUse", None, {}, agent, "a1", "s", js_repo.root)
    denial = role_rules.role_rule(empty)
    assert denial is not None and "use an unnamed tool:" in denial


def test_main_agent_and_other_subagents_are_not_restricted_by_role_allowlists(
    js_repo: Repo,
) -> None:
    for agent in (None, "Explore"):
        for tool in ("Agent", "WebFetch", "SendMessage"):
            assert _rule(js_repo, tool, agent) is None
