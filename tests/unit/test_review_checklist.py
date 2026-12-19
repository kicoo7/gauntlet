import re
from pathlib import Path

AGENTS = Path(__file__).parents[2] / "src" / "gauntlet" / "agents"
PROMPTS = ("planner", "plan_reviewer", "coder", "code_reviewer")
REVIEWERS = ("plan_reviewer", "code_reviewer")
CHECKLIST = "External Boundary & Polarity Checklist"
WORDS = (
    (CHECKLIST, "guard parser", "fail closed", "unknown", "unparseable"),
    (
        "symlinks",
        "quoting",
        "heredocs",
        "`$(...)`",
        "abbreviated",
        "combined",
        "flags",
        "structured parser",
    ),
    ("callers", "consumers", "shared primitive"),
)
REPOSITORY_NAMES = ("gauntlet", "src/", ".py", ".json", "tomllib")
SECOND_PROVIDER = ("cross-model", "second model", "provider")
_STEP = re.compile(r"^\d+\. ")


def _lines(folder: str) -> list[str]:
    return (AGENTS / folder / "prompt.md").read_text(encoding="utf-8").splitlines()


def _workflow(lines: list[str]) -> list[str]:
    """The lines under `## Workflow`, up to the next `## ` heading."""
    assert "## Workflow" in lines
    rest = lines[lines.index("## Workflow") + 1 :]
    ends = [i for i, line in enumerate(rest) if line.startswith("## ")]
    return rest[: ends[0]] if ends else rest


def _checklist(folder: str) -> list[str]:
    """The workflow step that names the checklist and the two steps after it, each checked
    for the words it must hold and for names of this repository it must not hold."""
    lines = _lines(folder)
    named = [i for i, line in enumerate(lines) if CHECKLIST in line]
    assert len(named) == 1, (folder, named)
    workflow = _workflow(lines)
    steps = lines[named[0] : named[0] + 3]
    assert len(steps) == 3, folder
    assert all(step in workflow and _STEP.match(step) for step in steps), (folder, steps)
    for step, words in zip(steps, WORDS, strict=True):
        assert [word for word in words if word not in step] == [], (folder, step)
        named_here = [name for name in REPOSITORY_NAMES if name in step.lower()]
        assert named_here == [], (folder, step)
    return steps


def test_s5_the_plan_reviewer_prompt_holds_the_external_boundary_and_polarity_checklist() -> None:
    first, _, _ = _checklist("plan_reviewer")
    assert "must fail closed" in first


def test_s6_the_code_reviewer_prompt_holds_the_external_boundary_and_polarity_checklist() -> None:
    steps = _checklist("code_reviewer")
    assert all("diff" in step for step in steps), steps
    workflow = _workflow(_lines("code_reviewer"))
    verify = next(i for i, line in enumerate(workflow) if line.startswith("**Verify**"))
    assert all(workflow.index(step) < verify for step in steps), steps


def test_s7_the_prompts_stay_within_their_caps_and_require_no_second_provider() -> None:
    sizes = {folder: len(_lines(folder)) for folder in PROMPTS}
    assert all(size <= 80 for size in sizes.values()), sizes
    assert sum(sizes.values()) <= 240, sizes
    for folder in REVIEWERS:
        text = "\n".join(_lines(folder)).lower()
        assert [word for word in SECOND_PROVIDER if word in text] == [], folder
