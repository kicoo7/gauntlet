"""The rule by which `plan_review` takes the `review` values of a developer's file that sets no
`plan_review`, checked in process through `models.resolve`."""

from pathlib import Path

import pytest

from gauntlet.core import models

INHERIT_PLAN_REVIEW = {"effort": "medium"}
INHERIT_REVIEW = {"effort": "high"}
OWN = {"model": "own-review", "effort": "high"}


@pytest.fixture(autouse=True)
def home(monkeypatch: pytest.MonkeyPatch, tmp_path_factory: pytest.TempPathFactory) -> Path:
    """An empty home folder, so that no test reads the developer's own models file."""
    folder = tmp_path_factory.mktemp("home").resolve()
    monkeypatch.setenv("HOME", str(folder))
    return folder


def reviewers(home: Path, text: str, family: str = "claude") -> tuple[object, object]:
    """(plan_review, review) of the family on Claude Code with this developer's file."""
    path = home / ".gauntlet" / "models.toml"
    path.parent.mkdir(exist_ok=True)
    host_allow = (
        "" if family == "claude" else f'\n[hosts.claude-code]\nfamilies = ["claude", "{family}"]\n'
    )
    path.write_text(text + host_allow, encoding="utf-8")
    forms = models.resolve(None, family, "claude-code")
    return forms["plan_review"], forms["review"]


@pytest.mark.parametrize(
    ("text", "plan_review", "review"),
    [
        ('[families.claude.review]\nmodel = "own-review"\n', OWN, OWN),
        (
            '[families.claude.review]\neffort = "low"\n',
            {"effort": "low"},
            {"effort": "low"},
        ),
        ('[families.claude.verifier]\nmodel = "own-review"\n', OWN, OWN),
        (
            '[families.claude.plan_review]\neffort = "low"\n',
            {"effort": "low"},
            INHERIT_REVIEW,
        ),
        (
            '[families.claude.plan_review]\nmodel = "own-plan"\n',
            {"model": "own-plan", "effort": "medium"},
            INHERIT_REVIEW,
        ),
        (
            '[families.claude.review]\nmodel = "own-review"\n'
            '[families.claude.plan_review]\neffort = "low"\n',
            {"effort": "low"},
            OWN,
        ),
        (
            '[families.claude.plan_review]\neffort = "medium"\n'
            '[families.claude.review]\neffort = "high"\n'
            '[inherit]\nreview = "low"\n',
            INHERIT_PLAN_REVIEW,
            INHERIT_REVIEW,
        ),
        ('[families.gpt.review]\nmodel = "own-review"\n', INHERIT_PLAN_REVIEW, INHERIT_REVIEW),
        ("", INHERIT_PLAN_REVIEW, INHERIT_REVIEW),
    ],
    ids=[
        "review-model",
        "review-effort",
        "verifier",
        "plan-review-effort",
        "plan-review-model",
        "both",
        "inherit-review-leaves-the-family-cell",
        "another-family",
        "no-file",
    ],
)
def test_plan_review_of_claude_follows_review_only_where_the_file_sets_review_alone(
    home: Path, text: str, plan_review: dict[str, str], review: dict[str, str]
) -> None:
    assert reviewers(home, text) == (plan_review, review)


@pytest.mark.parametrize(
    ("text", "plan_review", "review"),
    [
        ('[inherit]\nreview = "low"\n', "low", "low"),
        ('[inherit]\nverifier = "low"\n', "low", "low"),
        ('[inherit]\nplan_review = "low"\n', "low", "high"),
        ('[inherit]\nreview = "low"\nplan_review = "medium"\n', "medium", "low"),
        ('[inherit]\nplan = "low"\n', "medium", "high"),
    ],
)
def test_plan_review_of_a_family_without_defaults_follows_the_inherit_effort_of_review(
    home: Path, text: str, plan_review: str, review: str
) -> None:
    assert reviewers(home, text, "mistral") == ({"effort": plan_review}, {"effort": review})


def test_a_followed_review_model_keeps_the_inherit_effort_of_review(home: Path) -> None:
    text = (
        '[families.acme]\nprefix = "acme-"\n[families.acme.review]\nmodel = "acme-big"\n'
        '[inherit]\nreview = "low"\nplan_review = "medium"\n'
    )

    assert reviewers(home, text, "acme") == (
        {"model": "acme-big", "effort": "low"},
        {"model": "acme-big", "effort": "low"},
    )
