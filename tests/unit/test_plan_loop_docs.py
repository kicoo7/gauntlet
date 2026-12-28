import importlib.resources
import re
from pathlib import Path

from gauntlet.gate.protocol import plan_sections
from gauntlet.gate.protocol.plan import parse

ROOT = Path(__file__).parents[2]
AGENTS = importlib.resources.files("gauntlet.agents")
FOLDERS = ("planner", "plan_reviewer", "coder", "code_reviewer")
BOUNDARIES = "External Boundaries & Spike Check"
LEDGER = "Plan Review Ledger"
CHECKLIST_STEPS = (
    "6. Apply the External Boundary & Polarity Checklist. Polarity: a security or guard parser"
    " must fail closed, so unknown or unparseable input is refused, never allowed.",
    "7. Boundaries: where the plan meets the OS or another tool, check symlinks, shell quoting,"
    " heredocs and `$(...)` substitutions, abbreviated and combined CLI flags, and that config is"
    " read by a structured parser, not a regex over raw text.",
    "8. Consumers: when a task changes a shared primitive, check that the plan reads its existing"
    " callers and consumers and keeps what they rely on.",
)
_STEP = re.compile(r"^\d+\. ")


def _prompt(folder: str) -> str:
    return AGENTS.joinpath(folder, "prompt.md").read_text(encoding="utf-8")


def _skill(name: str) -> str:
    return (ROOT / "skills" / name / "SKILL.md").read_text(encoding="utf-8")


def _section(text: str, heading: str) -> str:
    """The text under one heading, up to the next heading of its level or above."""
    lines = text.splitlines()
    assert heading in lines, heading
    level = len(heading) - len(heading.lstrip("#"))
    rest = lines[lines.index(heading) + 1 :]
    above = re.compile(rf"^#{{1,{level}}} ")
    ends = [i for i, line in enumerate(rest) if above.match(line)]
    return "\n".join(rest[: ends[0]] if ends else rest)


def _steps(text: str, heading: str) -> list[str]:
    return [line for line in _section(text, heading).splitlines() if _STEP.match(line)]


def _missing(text: str, needles: tuple[str, ...]) -> list[str]:
    return [needle for needle in needles if needle not in text]


def _unnamed_triggers(text: str) -> list[str]:
    return _missing(text, tuple(plan_sections.TRIGGERS.values()))


def test_s531_the_plan_skill_format_carries_both_loop_sections_and_parses_clean() -> None:
    skill = _skill("gauntlet-plan")
    written = skill.split("````markdown\n")[1].split("````")[0]

    found = parse(written)

    assert found.sections == {"problem", "boundaries", "scenarios", "tasks", "ledger"}
    assert plan_sections.problems(found) == []
    assert plan_sections.missing(found) == []
    assert found.boundaries == (plan_sections.NONE,)
    assert plan_sections.ledger(found) == ()
    assert len(skill.splitlines()) <= 60
    assert _unnamed_triggers(skill) == []


def test_s532_the_planner_prompt_demands_the_pre_flight_and_the_five_trigger_spike_rule() -> None:
    prompt = _prompt("planner")
    workflow = "\n".join(_steps(prompt, "## Workflow"))

    assert _missing(workflow, ("blast-radius", "CRAP", "5-Trigger Spike Rule")) == []
    assert _unnamed_triggers(workflow) == []
    assert _missing(workflow, (BOUNDARIES, LEDGER, plan_sections.NONE)) == []
    recall = [
        line
        for line in _section(prompt, "## Inputs").splitlines()
        if "gauntlet-next memory recall --role planner <files>" in line
    ]
    assert len(recall) == 1
    assert "`SubagentStart`" in recall[0] and "inject" in recall[0]
    assert sum(len(_prompt(folder).splitlines()) for folder in FOLDERS) <= 240


def test_s533_the_plan_reviewer_prompt_carries_the_skeptical_checklist() -> None:
    prompt = _prompt("plan_reviewer")
    steps = _steps(prompt, "## Workflow")
    workflow = "\n".join(steps)

    assert re.search(r"\bdistrust the plan\b", workflow, re.IGNORECASE)
    assert "blast radius" in workflow
    assert "five triggers" in workflow
    assert _unnamed_triggers(workflow) == []
    assert _missing(workflow, (BOUNDARIES, LEDGER)) == []
    assert "`gauntlet-next receipt plan-status`" in _section(prompt, "## Inputs")
    assert "`planHash`" in _section(prompt, "## Inputs")
    receipt = [line for line in prompt.splitlines() if line.startswith("gauntlet-next receipt")]
    assert len(receipt) == 1
    assert receipt[0].startswith("gauntlet-next receipt record --role plan-reviewer ")
    assert "--plan-hash <sha256>" in receipt[0]
    assert tuple(steps[5:8]) == CHECKLIST_STEPS


def test_s534_the_run_skill_runs_two_fresh_reviewers_and_proves_the_loop_first() -> None:
    steps = _steps(_skill("gauntlet-run"), "## Plan")
    plan = "\n".join(steps)

    review = [step for step in steps if "`gauntlet-plan-reviewer`" in step]
    assert len(review) == 1
    assert "two fresh `gauntlet-plan-reviewer` subagents" in review[0]
    assert _missing(review[0], ("round", "its own session", LEDGER, "`memory.maxPlanRounds`")) == []
    status = "`gauntlet-next receipt plan-status`"
    approve = "`gauntlet-next approve plan`"
    assert _missing(plan, (status, approve)) == []
    proof = plan[plan.index(status) : plan.index(approve)]
    assert re.search(r"\bpass(es)?\b", proof), proof
    assert plan.count(approve) == 1


def test_s535_the_readme_documents_the_mechanical_plan_loop() -> None:
    readme = (ROOT / "README.md").read_text(encoding="utf-8")

    gate = _section(readme, "## The gate").splitlines()
    row = [line for line in gate if line.startswith("| `role-receipts` |")]
    assert len(row) == 1
    for text in (row[0], _section(readme, "### The role checks")):
        assert re.search(r"\btwo\b[^.|]*\bplan reviewers\b", text), text
        assert "approved plan hash" in text

    checks = _section(readme, "### The plan checks")
    assert _missing(checks, (BOUNDARIES, LEDGER, plan_sections.NONE)) == []
    assert "must be approved again" in checks
    receipts = _section(readme, "### Episodes and receipts")
    assert _missing(receipts, ("`gauntlet-next receipt plan-status`", "`--plan-hash")) == []
    assert re.search(r"`gauntlet-next memory recall [^`]*--context`", receipts)
    approvals = _section(readme, "### Approvals")
    assert "approve no-spike:<slug>" in approvals


def test_s617_skills_document_with_context_and_memory_commit_within_line_caps() -> None:
    run_skill = _skill("gauntlet-run")
    plan_skill = _skill("gauntlet-plan")

    assert len(run_skill.splitlines()) <= 60
    assert len(plan_skill.splitlines()) <= 60

    other_host = next(
        line for line in run_skill.splitlines() if line.startswith("- On any other host")
    )
    assert "gauntlet prompt <role> --with-context" in other_host
    assert "gauntlet-next prompt <role> --with-context" in other_host

    each_part_steps = _steps(run_skill, "## Each part")
    assert "gauntlet-next gate --only review-receipt" in each_part_steps[-2]
    retro_step = each_part_steps[-1]
    assert "gauntlet-next retro --part <n>" in retro_step
    assert ".gauntlet/memory/episodes.jsonl" in retro_step
    assert "commit" in retro_step.lower()

    assert "gauntlet prompt <role> --with-context" in plan_skill
    assert "commit `.gauntlet/plan.md`" not in plan_skill.lower()
    assert "commit .gauntlet/plan.md" not in plan_skill.lower()
