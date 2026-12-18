import importlib.resources
import re
from collections import Counter

from gauntlet.agents.shared.roles import ROLES
from gauntlet.memory import episodes

AGENTS = importlib.resources.files("gauntlet.agents")
FOLDERS = ("planner", "plan_reviewer", "coder", "code_reviewer")
KEYS = {
    "planner": "planner",
    "plan_reviewer": "plan-reviewer",
    "coder": "coder",
    "code_reviewer": "code-reviewer",
}
ALLOWLIST_ROLES = ("planner", "plan_reviewer", "code_reviewer")
PART_ROLES = ("coder", "code_reviewer")
HEADINGS = [
    "The Gauntlet loop",
    "Inputs",
    "Workflow",
    "Why the guardrails exist",
    "Handoff",
    "Boundaries",
]
MAP = (
    "`Planner → Plan Reviewer → User approves plan → Coder (TDD lock + --fast) → Full Gate"
    " → Independent Code Reviewer → Verifier → Pull request → User merges`"
)
FENCE = "```"
BANNERS = {
    "planner": "[GAUNTLET | Planner | <branch> · Plan]",
    "plan_reviewer": "[GAUNTLET | Plan Reviewer | <branch> · Plan Review]",
    "coder": "[GAUNTLET | Coder | <branch> · Part <n>/<total> · Build]",
    "code_reviewer": "[GAUNTLET | Code Reviewer | <branch> · Part <n>/<total> · Code Review]",
}
RECEIVE = {
    "planner": "story",
    "plan_reviewer": "`.gauntlet/plan.md`",
    "coder": "`.gauntlet/plan.md`",
    "code_reviewer": "commits",
}
NEXT = {
    "planner": "`.gauntlet/plan.md`",
    "plan_reviewer": "receipt",
    "coder": "commits",
    "code_reviewer": "`.gauntlet/review.json`",
}
INPUTS = {
    "planner": ("`.gauntlet/setup.md`", "`gauntlet-next episode list`", "`changes`"),
    "plan_reviewer": ("`.gauntlet/plan.md`", "`gauntlet-next episode list`"),
    "coder": (
        "`.gauntlet/plan.md`",
        "`.gauntlet/setup.md`",
        "`gauntlet-next episode list --part <n> --task <task>`",
    ),
    "code_reviewer": ("`.gauntlet/plan.md`", "`git diff <base>...HEAD`", "`.gauntlet/review.json`"),
}
WHY = {
    "planner": ("`TASK-01`", "user"),
    "plan_reviewer": ("Planner", "user"),
    "coder": ("`gauntlet-next lock tests`", "`--fast`"),
    "code_reviewer": ("Coder", "fresh"),
}
NEVER = {
    "planner": ("product code",),
    "plan_reviewer": ("any file",),
    "coder": ("push", "`gh`", "`.gauntlet/plan.md`"),
    "code_reviewer": ("any other file",),
}
KEPT = {
    "planner": (
        "Follow the `gauntlet-plan` skill",
        "`gauntlet-next exclude-local`",
        "`gauntlet-next gate --only plan`",
        "`gauntlet-next episode list`",
        "`.gauntlet/setup.md`",
        "- **Change:**",
        "at most 4 files",
    ),
    "plan_reviewer": (
        "`gauntlet-next gate --only plan`",
        "`gauntlet-next episode list`",
        "`TASK-01`",
    ),
    "coder": (
        "Follow the gauntlet-code skill",
        "gauntlet-next gate --fast --part <n>",
        "gauntlet-next episode add --role coder",
        "exits with 3",
        "push",
        "pull request",
        "`gh`",
    ),
    "code_reviewer": (
        "gauntlet-next gate --only review-quotes",
        "`git diff <base>...HEAD`",
        "common, rare or contrived",
        "No style remarks",
    ),
}
_STEP = re.compile(r"^\d+\. ")
_SPAN = re.compile(r"`([^`\n]+)`")
_VERDICT = re.compile(r"^- `([a-z-]+)`: ")


def _text(folder: str) -> str:
    return AGENTS.joinpath(folder, "prompt.md").read_text(encoding="utf-8")


def _lines(folder: str) -> list[str]:
    return _text(folder).splitlines()


def _section(lines: list[str], heading: str) -> list[str]:
    """The lines under one `## ` heading, up to the next one; empty when the heading is missing."""
    if f"## {heading}" not in lines:
        return []
    rest = lines[lines.index(f"## {heading}") + 1 :]
    ends = [i for i, line in enumerate(rest) if line.startswith("## ")]
    return rest[: ends[0]] if ends else rest


def _starting(lines: list[str], prefix: str) -> list[str]:
    return [line for line in lines if line.startswith(prefix)]


def _allowed(folder: str, span: str) -> bool:
    role = next(role for role in ROLES if role.key == KEYS[folder])
    tokens = tuple(span.split())
    return any(tokens[: len(prefix)] == prefix for prefix in role.allowed)


def _commands(lines: list[str]) -> list[str]:
    spans = _SPAN.findall("\n".join(lines))
    return [span for span in spans if span.startswith(("gauntlet-next ", "git "))]


def test_s21_every_prompt_opens_with_its_identity_and_the_full_loop_map() -> None:
    for folder in FOLDERS:
        lines = _lines(folder)
        assert [line[3:] for line in _starting(lines, "## ")] == HEADINGS, folder
        first = next((i for i, line in enumerate(lines) if line.startswith("## ")), len(lines))
        assert first <= 5, folder
        assert BANNERS[folder] in "\n".join(lines[:first]), folder
        loop = _section(lines, "The Gauntlet loop")
        assert loop.count(MAP) == 1, folder
        receive = _starting(loop, "- **You receive:**")
        depends = _starting(loop, "- **Next depends on:**")
        assert len(receive) == 1 and RECEIVE[folder] in receive[0], folder
        assert len(depends) == 1 and NEXT[folder] in depends[0], folder


def test_s22_every_input_says_why_it_is_in_context_and_what_to_extract() -> None:
    for folder in FOLDERS:
        bullets = _starting(_section(_lines(folder), "Inputs"), "- ")
        assert 2 <= len(bullets) <= 6, folder
        assert all("**Extract:**" in b.partition("**Why:**")[2] for b in bullets), folder
        assert all(name in "\n".join(bullets) for name in INPUTS[folder]), folder


def test_s23_the_workflow_is_short_uses_only_the_role_commands_and_guardrails_give_reasons() -> (
    None
):
    for folder in FOLDERS:
        lines = _lines(folder)
        workflow = _section(lines, "Workflow")
        assert 3 <= len([line for line in workflow if _STEP.match(line)]) <= 9, folder
        why = _starting(_section(lines, "Why the guardrails exist"), "- ")
        assert 2 <= len(why) <= 4, folder
        assert all("because" in bullet for bullet in why), folder
        assert all(name in "\n".join(why) for name in WHY[folder]), folder
    for folder in ALLOWLIST_ROLES:
        workflow = _section(_lines(folder), "Workflow")
        denied = [span for span in _commands(workflow) if not _allowed(folder, span)]
        assert denied == [], folder


def test_s24_the_handoff_states_the_fresh_context_contract_and_the_role_verdicts() -> None:
    for folder in FOLDERS:
        handoff = _section(_lines(folder), "Handoff")
        text = "\n".join(handoff)
        assert all(word in text for word in ("fresh context", "compact", "final message")), folder
        verdicts = [m.group(1) for line in handoff if (m := _VERDICT.match(line))]
        assert sorted(verdicts) == sorted(episodes.VERDICTS[KEYS[folder]]), folder


def test_s25_the_prompt_ends_with_in_scope_never_and_the_exact_receipt_command() -> None:
    for folder in FOLDERS:
        lines = _lines(folder)
        bounds = _section(lines, "Boundaries")
        scope = [i for i, line in enumerate(bounds) if line.startswith("**IN SCOPE:**")]
        never = [i for i, line in enumerate(bounds) if line == "**NEVER:**"]
        assert len(scope) == 1 and len(never) == 1 and scope[0] < never[0], folder
        bullets = _starting(bounds[never[0] + 1 :], "- Never ")
        assert 2 <= len(bullets) <= 5, folder
        assert all(name in "\n".join(bullets) for name in NEVER[folder]), folder
        assert len(lines) >= 3 and lines[-3] == FENCE and lines[-1] == FENCE, folder
        receipt = lines[-2]
        assert receipt.startswith(f"gauntlet-next receipt record --role {KEYS[folder]} "), folder
        for part in ("--session <label>", "--verdict <verdict>", '--summary "'):
            assert part in receipt, (folder, part)
        assert "<slug>" not in receipt and "<role" not in receipt, folder
        assert ("--part <n>" in receipt) == (folder in PART_ROLES), folder


def test_s26_nothing_is_duplicated_bloated_or_ephemeral() -> None:
    sizes = {folder: len(_lines(folder)) for folder in FOLDERS}
    assert all(40 <= size <= 80 for size in sizes.values()), sizes
    assert sum(sizes.values()) <= 240, sizes
    for folder in FOLDERS:
        text, lines = _text(folder), _lines(folder)
        for once in ("IN SCOPE", "**NEVER:**", "gauntlet-next receipt record", BANNERS[folder]):
            assert text.count(once) == 1, (folder, once)
        nevers = _starting(lines, "- Never ")
        assert nevers == _starting(_section(lines, "Boundaries"), "- Never "), folder
        counts = Counter(line.strip() for line in lines if line.strip() not in ("", FENCE))
        assert [line for line, n in counts.items() if n > 1] == [], folder
        assert "at the end of this prompt" not in text, folder
        assert "Append the current" not in text, folder


def test_s27_the_commands_and_rules_the_roles_rely_on_today_stay_in_the_prompts() -> None:
    for folder in FOLDERS:
        text = _text(folder)
        assert [anchor for anchor in KEPT[folder] if anchor not in text] == [], folder
        assert len(text.splitlines()) <= 80, folder
