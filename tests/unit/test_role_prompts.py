import importlib.resources
import re
from pathlib import Path

from gauntlet.core import models

SKILLS = Path(__file__).parents[2] / "skills"
AGENTS = importlib.resources.files("gauntlet.agents")
ROLE_FOLDERS = ("coder", "code_reviewer")


def _texts() -> dict[str, str]:
    prompts = {
        f"agents/{folder.name}/prompt.md": folder.joinpath("prompt.md").read_text(encoding="utf-8")
        for folder in AGENTS.iterdir()
        if folder.joinpath("prompt.md").is_file()
    }
    skills = {
        f"skills/{path.parent.name}/SKILL.md": path.read_text(encoding="utf-8")
        for path in SKILLS.glob("*/SKILL.md")
    }
    return {**prompts, **skills}


def _model_names() -> set[str]:
    values = models.load().values
    return {
        value.lower()
        for key, value in values.items()
        if key[0] == "families" and key[-1] in ("model", "prefix") and isinstance(value, str)
    }


def test_s10_the_coder_and_code_reviewer_prompts_ship_with_the_package() -> None:
    texts = _texts()
    assert {f"agents/{folder}/prompt.md" for folder in ROLE_FOLDERS} <= set(texts)
    assert all(len(texts[f"agents/{f}/prompt.md"].splitlines()) <= 80 for f in ROLE_FOLDERS)


def test_s10_no_prompt_or_skill_names_a_model() -> None:
    names = _model_names()
    assert "claude-" in names
    named = {
        file: sorted(name for name in names if name in text.lower())
        for file, text in _texts().items()
    }
    assert {file: found for file, found in named.items() if found} == {}


def test_s10_no_prompt_or_skill_tells_the_agent_to_approve_itself() -> None:
    lines = [
        (file, line)
        for file, text in _texts().items()
        for line in re.split(r"(?<=[.:])\s+|\n", text)
        if "gauntlet-next approve" in line
    ]
    assert lines
    assert [(file, line) for file, line in lines if "user" not in line] == []


def test_s10_every_skill_fits_in_60_lines() -> None:
    lengths = {file: len(text.splitlines()) for file, text in _texts().items()}
    assert {f: n for f, n in lengths.items() if f.startswith("skills/") and n > 60} == {}
