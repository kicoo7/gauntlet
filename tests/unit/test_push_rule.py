import hashlib
import importlib.resources
import json
import subprocess
from pathlib import Path

import pytest

from gauntlet.agents.shared import contracts, records
from gauntlet.agents.shared.records import Event, Install
from gauntlet.core.config import Memory
from gauntlet.memory import episodes, gate_runs
from gauntlet.memory.episodes import Handoff
from gauntlet.memory.gate_runs import GateRun
from tests.conftest import Repo, RunCli
from tests.hook_calls import guard, own_home, payload, pre_tool
from tests.stories import BRANCH, approve, plan_text, write_plan

COMMAND = "/opt/bin/gauntlet-next guard"
HOOKS = {"PreToolUse": [{"matcher": "Bash", "hooks": [{"type": "command", "command": COMMAND}]}]}


@pytest.fixture(autouse=True)
def home(monkeypatch: pytest.MonkeyPatch, tmp_path_factory: pytest.TempPathFactory) -> Path:
    return own_home(monkeypatch, tmp_path_factory)


def _patch_id(repo: Repo, sha: str) -> str:
    shown = repo.git("show", sha)
    done = subprocess.run(
        ["git", "patch-id", "--stable"], input=shown + "\n", capture_output=True, text=True
    )
    return done.stdout.split()[0]


def _setup_ready_hooks_story(repo: Repo, part: int = 1) -> tuple[str, str]:
    repo.story_branch(BRANCH)
    base = repo.git("merge-base", "HEAD", "origin/main").strip()
    settings = repo.root / ".claude" / "settings.local.json"
    settings.parent.mkdir(parents=True, exist_ok=True)
    settings.write_text(json.dumps({"hooks": HOOKS}), encoding="utf-8")
    agent = repo.root / ".claude" / "agents" / "gauntlet-coder.md"
    agent.parent.mkdir(parents=True, exist_ok=True)
    agent.write_text("# coder\n", encoding="utf-8")
    digest = records.hooks_digest(settings, COMMAND)
    assert digest
    records.write_install(
        repo.root,
        Install(
            1.0,
            COMMAND,
            str(settings),
            {str(agent): hashlib.sha256(agent.read_bytes()).hexdigest()},
            digest,
        ),
    )
    plan_hash = "a" * 64
    approve(repo, BRANCH, planHash=plan_hash)
    repo.write("src/tax.ts", "export const tax = 1;\n")
    sha = repo.commit("Add tax")
    records.append(
        repo.root, Event(10.0, "stop", "s", "p1", "gauntlet-planner", BRANCH, base, plan_hash)
    )
    records.append(
        repo.root,
        Event(
            20.0,
            "receipt",
            "s",
            "r1",
            "gauntlet-plan-reviewer",
            BRANCH,
            base,
            role="plan-reviewer",
            verdict="approved",
        ),
    )
    records.append(
        repo.root, Event(21.0, "stop", "s", "r1", "gauntlet-plan-reviewer", BRANCH, base, plan_hash)
    )
    records.append(
        repo.root,
        Event(
            30.0,
            "commits",
            "s",
            "c1",
            "gauntlet-coder",
            BRANCH,
            sha,
            commits=((sha, _patch_id(repo, sha)),),
        ),
    )
    gate_runs.record_pass(repo.root, GateRun(BRANCH, part, sha, 100.0, fast=False, base=base))
    return sha, plan_hash


def test_s11_push_rule_blocks_push_and_pr_until_review_receipt_passes(
    js_repo: Repo, run_cli: RunCli, monkeypatch: pytest.MonkeyPatch
) -> None:
    sha, _ = _setup_ready_hooks_story(js_repo)
    js_repo.git("config", "alias.p", "push")

    for cmd in (
        "git push -u origin feat/cart",
        "/usr/bin/git -C . push",
        "git p origin feat/cart",
        "gh pr create --fill",
        "gh pr ready 1",
    ):
        res = guard(run_cli, monkeypatch, pre_tool(js_repo.root, "Bash", command=cmd), js_repo.root)
        assert res.code == 2, cmd
        assert "may not push or open a pull request" in res.err

    # Fresh code reviewer alone still blocks push/PR until retro runs on HEAD.
    records.append(
        js_repo.root, Event(120.0, "start", "s", "cr1", "gauntlet-code-reviewer", BRANCH, sha)
    )
    records.append(
        js_repo.root,
        Event(
            121.0,
            "receipt",
            "s",
            "cr1",
            "gauntlet-code-reviewer",
            BRANCH,
            sha,
            role="code-reviewer",
            verdict="approved",
        ),
    )
    records.append(
        js_repo.root, Event(122.0, "stop", "s", "cr1", "gauntlet-code-reviewer", BRANCH, sha)
    )
    res_no_retro = guard(
        run_cli,
        monkeypatch,
        pre_tool(js_repo.root, "Bash", command="git push -u origin feat/cart"),
        js_repo.root,
    )
    assert res_no_retro.code == 2 and "gauntlet-next retro --part 1" in res_no_retro.err

    # Once retro runs after code review, push/PR pass.
    assert run_cli("retro", "--part", "1", cwd=js_repo.root).code == 0
    for cmd in ("git push -u origin feat/cart", "gh pr create --fill", "git status"):
        res = guard(run_cli, monkeypatch, pre_tool(js_repo.root, "Bash", command=cmd), js_repo.root)
        assert res.code == 0, cmd


def test_s12_resume_rule_blocks_send_message_to_reviewers_but_allows_coder(
    js_repo: Repo, run_cli: RunCli, monkeypatch: pytest.MonkeyPatch
) -> None:
    js_repo.story_branch(BRANCH)
    head = js_repo.head()
    records.append(
        js_repo.root, Event(10.0, "start", "s", "a1", "gauntlet-code-reviewer", BRANCH, head)
    )
    records.append(js_repo.root, Event(11.0, "start", "s", "c1", "gauntlet-coder", BRANCH, head))

    for target in ("a1", "gauntlet-code-reviewer", "gauntlet-plan-reviewer"):
        res = guard(
            run_cli, monkeypatch, pre_tool(js_repo.root, "SendMessage", to=target), js_repo.root
        )
        assert res.code == 2, target
        assert "may not resume reviewer" in res.err

    ok = guard(run_cli, monkeypatch, pre_tool(js_repo.root, "SendMessage", to="c1"), js_repo.root)
    assert ok.code == 0


def test_s13_receipt_binding_records_on_post_tool_use_only(
    js_repo: Repo, run_cli: RunCli, monkeypatch: pytest.MonkeyPatch
) -> None:
    js_repo.story_branch(BRANCH)
    cmd = (
        "gauntlet-next receipt record --role plan-reviewer --verdict approved"
        " --session s1 --summary ok"
    )

    # PostToolUseFailure must NOT write a receipt event.
    failed = payload(
        "post-tool-use-failure",
        js_repo.root,
        agent_type="gauntlet-plan-reviewer",
        agent_id="rev-1",
        tool_input={"command": cmd},
    )
    assert guard(run_cli, monkeypatch, failed, js_repo.root).code == 0
    assert [e for e in records.events(js_repo.root) if e.kind == "receipt"] == []

    # Mismatched caller role must NOT write a receipt event.
    wrong_role = payload(
        "post-tool-use",
        js_repo.root,
        agent_type="gauntlet-coder",
        agent_id="cod-1",
        tool_input={"command": cmd},
    )
    assert guard(run_cli, monkeypatch, wrong_role, js_repo.root).code == 0
    assert [e for e in records.events(js_repo.root) if e.kind == "receipt"] == []

    # Chained command (`|| true`) must NOT write a receipt event.
    chained = payload(
        "post-tool-use",
        js_repo.root,
        agent_type="gauntlet-plan-reviewer",
        agent_id="rev-1",
        tool_input={"command": f"{cmd} || true"},
    )
    assert guard(run_cli, monkeypatch, chained, js_repo.root).code == 0
    assert [e for e in records.events(js_repo.root) if e.kind == "receipt"] == []

    # Matching PostToolUse writes the receipt event bound to the caller's agent_id.
    good = payload(
        "post-tool-use",
        js_repo.root,
        agent_type="gauntlet-plan-reviewer",
        agent_id="rev-1",
        tool_input={"command": cmd},
    )
    assert guard(run_cli, monkeypatch, good, js_repo.root).code == 0
    receipts = [e for e in records.events(js_repo.root) if e.kind == "receipt"]
    assert len(receipts) == 1
    assert (receipts[0].agent_id, receipts[0].role, receipts[0].verdict) == (
        "rev-1",
        "plan-reviewer",
        "approved",
    )


def test_gate_cli_role_receipts_and_review_receipt_next_steps_and_part_detection(
    js_repo: Repo, run_cli: RunCli
) -> None:
    scenario = "  Scenario: S1 — adds discount\n    Given a cart\n    When total runs\n    Then 2\n"
    two_part = plan_text(scenario, ["src/cart.test.ts"], ["src/cart.ts"], branch=BRANCH).replace(
        "Part 1 of 1", "Part 1 of 2"
    ) + (
        "\n### Part 2 of 2 · Follow up · [S1]\n\n"
        "<details>\n<summary><strong>TASK-03</strong> · [S1] · Follow up</summary>\n\n"
        "- **Read:** `src/cart.ts`\n- **Change:** `src/cart.ts`\n"
        "- **Steps:**\n  1. Finish.\n\n</details>\n"
    )
    sha, plan_hash = _setup_ready_hooks_story(js_repo, part=2)
    write_plan(js_repo, two_part)

    # S5 via gate CLI: unattributed commit approved appears under Approvals used.
    js_repo.write("src/manual.ts", "export const m = 1;\n")
    manual = js_repo.commit("Manual commit")
    aid = f"unattributed-commit:{manual[:12]}"
    r_fail = run_cli("gate", "--only", "role-receipts", cwd=js_repo.root)
    assert r_fail.code == 1 and aid in r_fail.out
    assert "gauntlet-next gate" in r_fail.err

    approve(js_repo, BRANCH, planHash=plan_hash, items=[aid])
    r_pass = run_cli("gate", "--only", "role-receipts", cwd=js_repo.root)
    assert r_pass.code == 0
    assert f"Approvals used:\n  {aid}" in r_pass.out

    # S9 via gate CLI: --only review-receipt auto-detects part 2 from pushed_part and passes.
    base = js_repo.git("merge-base", "HEAD", "origin/main").strip()
    gate_runs.record_pass(js_repo.root, GateRun(BRANCH, 2, manual, 200.0, fast=False, base=base))
    r_need_rev = run_cli("gate", "--only", "review-receipt", cwd=js_repo.root)
    assert r_need_rev.code == 1
    assert "--only review-receipt" in r_need_rev.err

    records.append(
        js_repo.root, Event(210.0, "start", "s", "cr2", "gauntlet-code-reviewer", BRANCH, manual)
    )
    records.append(
        js_repo.root,
        Event(
            211.0,
            "receipt",
            "s",
            "cr2",
            "gauntlet-code-reviewer",
            BRANCH,
            manual,
            role="code-reviewer",
            verdict="approved",
        ),
    )
    records.append(
        js_repo.root, Event(212.0, "stop", "s", "cr2", "gauntlet-code-reviewer", BRANCH, manual)
    )
    r_rev_ok = run_cli("gate", "--only", "review-receipt", cwd=js_repo.root)
    assert r_rev_ok.code == 0
    assert "part 2:" in r_rev_ok.out
    assert "gauntlet-next retro --part <n>" in r_rev_ok.err
    assert "push the branch and open the draft pull request" in r_rev_ok.err

    # S10 plan-blocker next step tells agent to stop and ask the user.
    episodes.add_handoff(
        js_repo.root,
        Handoff(
            220.0,
            BRANCH,
            2,
            "code-reviewer",
            "plan-blocker",
            "cr2",
            "blocked",
            manual,
            plan_hash,
            plan_hash,
        ),
        Memory(),
    )
    r_blk = run_cli("gate", "--only", "review-receipt", cwd=js_repo.root)
    assert r_blk.code == 1
    assert "stop and ask the user" in r_blk.err
    assert sha != manual


def test_gate_cli_agent_mode_failure_mentions_install_agents(
    js_repo: Repo, run_cli: RunCli
) -> None:
    js_repo.story_branch(BRANCH)
    approve(js_repo, BRANCH, planHash="f" * 64)
    res = run_cli("gate", "--only", "role-receipts", cwd=js_repo.root)
    assert res.code == 1
    assert contracts.AGENT_NOTE in res.out
    assert "install-agents" in res.err


def test_planner_and_plan_reviewer_prompts_stay_within_line_limits() -> None:
    base = importlib.resources.files("gauntlet.agents")
    for role in ("planner", "plan_reviewer"):
        text = base.joinpath(role, "prompt.md").read_text(encoding="utf-8")
        lines = text.splitlines()
        assert 5 <= len(lines) <= 80, role
        assert "gauntlet-next receipt record" in text
        assert "gauntlet-next episode list" in text
