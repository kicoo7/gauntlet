from pathlib import Path

SKILLS = Path(__file__).parents[2] / "skills"
MAX_LINES = 60


def test_no_skill_file_is_longer_than_60_lines() -> None:
    lengths = {
        str(path.relative_to(SKILLS)): len(path.read_text(encoding="utf-8").splitlines())
        for path in sorted(SKILLS.glob("*/SKILL.md"))
    }

    assert {name: count for name, count in lengths.items() if count > MAX_LINES} == {}
