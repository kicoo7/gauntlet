import importlib.resources
import json
import shlex
from pathlib import Path
from typing import Any, Protocol

import pytest

from tests.conftest import Repo, Result, RunCli, add_program
from tests.tools import tool

AGY_LIST = Path(__file__).parents[1] / "samples" / "hosts" / "agy-models.txt"
PACKAGED = (
    importlib.resources.files("gauntlet.core").joinpath("models.toml").read_text(encoding="utf-8")
)
USER_FILE = "~/.gauntlet/models.toml"
INHERIT_MEDIUM = {"model": "inherit", "effort": "medium", "source": "inherit"}
INHERIT_HIGH = {"model": "inherit", "effort": "high", "source": "inherit"}
ACME = '[families.acme]\nprefix = "acme-"\n[families.acme.review]\nmodel = "acme-big"\n'
AGY_OVERRIDES = (
    '[families.claude.plan]\nmodel = "claude-fable-5-2"\neffort = "medium"\n'
    '[families.claude.plan_review]\nmodel = "claude-fable-5-2"\neffort = "medium"\n'
    '[families.claude.code]\nmodel = "claude-opus-5-5"\neffort = "high"\n'
    '[families.claude.review]\nmodel = "claude-opus-5-5"\neffort = "high"\n'
    '[families.gemini.plan]\nmodel = "gemini-4-carbon"\neffort = "high"\n'
    '[families.gemini.plan_review]\nmodel = "gemini-4-carbon"\neffort = "high"\n'
    '[families.gemini.code]\nmodel = "gemini-4-neon"\neffort = "high"\n'
    '[families.gemini.review]\nmodel = "gemini-4-carbon"\neffort = "high"\n'
)


class Models(Protocol):
    def __call__(self, *args: str) -> Result: ...


@pytest.fixture(autouse=True)
def home(monkeypatch: pytest.MonkeyPatch, tmp_path_factory: pytest.TempPathFactory) -> Path:
    """An empty home folder, so that no test reads the developer's own models file."""
    folder = tmp_path_factory.mktemp("home").resolve()
    monkeypatch.setenv("HOME", str(folder))
    return folder


@pytest.fixture(autouse=True)
def no_real_host(bin_dir: Path) -> None:
    """Keep every host's own command off PATH, so that a test decides what a host prints."""


@pytest.fixture
def run(run_cli: RunCli, tmp_path: Path) -> Models:
    def run(*args: str) -> Result:
        return run_cli("models", *args, cwd=tmp_path)

    return run


def own(home: Path, text: str) -> None:
    """Write the developer's own models file."""
    path = home / ".gauntlet" / "models.toml"
    path.parent.mkdir(exist_ok=True)
    path.write_text(text, encoding="utf-8")


def roles(result: Result) -> dict[str, dict[str, Any]]:
    assert result.code == 0, result.err
    return json.loads(result.out)["roles"]


def agents(run_cli: RunCli, bin_dir: Path, repo: Repo) -> dict[str, tuple[str, str]]:
    """{agent name: (model, effort)} as `install-agents --family claude --dry-run` prints them,
    each read from the agent's own `# <path>` section."""
    add_program(bin_dir, "gauntlet-next", "true")
    result = run_cli("install-agents", "--family", "claude", "--dry-run", cwd=repo.root)
    assert result.code == 0, result.err
    found: dict[str, tuple[str, str]] = {}
    for name in (
        "gauntlet-planner",
        "gauntlet-plan-reviewer",
        "gauntlet-coder",
        "gauntlet-code-reviewer",
    ):
        path = repo.root / ".claude" / "agents" / f"{name}.md"
        section = result.out.split(f"# {path}\n")[1].split("\n# ")[0].splitlines()
        model = next(line for line in section if line.startswith("model: "))
        effort = next(line for line in section if line.startswith("effort: "))
        found[name] = (model.removeprefix("model: "), effort.removeprefix("effort: "))
    return found


def install_agy(bin_dir: Path, tmp_path: Path) -> None:
    """Put an `agy` on PATH that prints the recorded list of `agy models`."""
    file = tmp_path / "agy-list.txt"
    file.write_text(AGY_LIST.read_text(encoding="utf-8"), encoding="utf-8")
    add_program(bin_dir, "agy", f"{tool('fake_agy.py')} {shlex.quote(str(file))}")


def test_s1_a_claude_session_gets_the_four_required_tiers(run: Models) -> None:
    found = roles(run("--family", "claude", "--json"))

    assert list(found) == ["plan", "plan_review", "code", "review"]
    assert found == {
        "plan": INHERIT_MEDIUM,
        "plan_review": INHERIT_MEDIUM,
        "code": INHERIT_HIGH,
        "review": INHERIT_HIGH,
    }


def test_s2_no_built_in_role_of_any_family_runs_on_a_sonnet_model(run: Models) -> None:
    used = [
        role["model"]
        for family in ("claude", "gpt", "gemini")
        for role in roles(run("--family", family, "--json")).values()
    ]

    assert len(used) == 12
    assert [model for model in used if "sonnet" in model] == []
    assert "sonnet" not in PACKAGED


def test_s3_install_agents_gives_the_plan_reviewer_its_own_tier(
    run_cli: RunCli, bin_dir: Path, js_repo: Repo
) -> None:
    assert agents(run_cli, bin_dir, js_repo) == {
        "gauntlet-planner": ("inherit", "medium"),
        "gauntlet-plan-reviewer": ("inherit", "medium"),
        "gauntlet-coder": ("inherit", "high"),
        "gauntlet-code-reviewer": ("inherit", "high"),
    }


def test_s4_gpt_and_gemini_sessions_get_explicit_tiers_for_the_four_roles(run: Models) -> None:
    gpt = roles(run("--family", "gpt", "--json"))
    gemini = roles(run("--family", "gemini", "--json"))

    expected = {
        "plan": INHERIT_MEDIUM,
        "plan_review": INHERIT_MEDIUM,
        "code": INHERIT_HIGH,
        "review": INHERIT_HIGH,
    }
    assert gpt == expected
    assert gemini == expected


@pytest.mark.parametrize(
    ("text", "model", "effort"),
    [
        ('[families.claude.review]\nmodel = "own-review"\n', "own-review", "high"),
        ('[families.claude.review]\neffort = "low"\n', "inherit", "low"),
        ('[families.claude.verifier]\nmodel = "own-review"\n', "own-review", "high"),
    ],
)
def test_s5_a_review_override_without_plan_review_still_governs_both_reviewers(
    run: Models,
    run_cli: RunCli,
    bin_dir: Path,
    js_repo: Repo,
    home: Path,
    text: str,
    model: str,
    effort: str,
) -> None:
    own(home, text + ACME)

    found = roles(run("--family", "claude", "--json"))
    installed = agents(run_cli, bin_dir, js_repo)
    acme = roles(run("--family", "acme", "--json"))

    reviewed = {"model": model, "effort": effort, "source": "user"}
    assert found["review"] == reviewed
    assert found["plan_review"] == reviewed
    assert installed["gauntlet-plan-reviewer"] == (model, effort)
    assert installed["gauntlet-code-reviewer"] == (model, effort)
    assert acme["plan_review"] == {"model": "acme-big", "effort": "high", "source": "user"}


@pytest.mark.parametrize(
    ("text", "plan_review"),
    [
        (
            '[families.claude.plan_review]\nmodel = "own-plan-review"\n',
            {"model": "own-plan-review", "effort": "medium", "source": "user"},
        ),
        (
            '[families.claude.plan_review]\neffort = "low"\n',
            {"model": "inherit", "effort": "low", "source": "user"},
        ),
    ],
)
def test_s6_a_developer_sets_plan_review_on_its_own(
    run: Models, home: Path, text: str, plan_review: dict[str, str]
) -> None:
    own(home, text)
    alone = roles(run("--family", "claude", "--json"))
    own(
        home,
        '[families.claude.review]\nmodel = "own-review"\n'
        '[families.claude.plan_review]\neffort = "low"\n',
    )
    both = roles(run("--family", "claude", "--json"))

    assert alone["plan_review"] == plan_review
    assert alone["review"] == INHERIT_HIGH
    assert both["review"] == {"model": "own-review", "effort": "high", "source": "user"}
    assert both["plan_review"] == {"model": "inherit", "effort": "low", "source": "user"}


def test_s7_plan_review_of_a_session_without_defaults_keeps_the_session_model(
    run: Models, home: Path
) -> None:
    def kept(effort: str, source: str = "inherit") -> dict[str, str]:
        return {"model": "inherit", "effort": effort, "source": source}

    bare = json.loads(run("--model", "mistral-large-3", "--json").out)
    own(home, '[inherit]\nreview = "low"\n')
    review = roles(run("--model", "mistral-large-3", "--json"))
    own(home, '[inherit]\nplan_review = "low"\n')
    plan_review = roles(run("--model", "mistral-large-3", "--json"))

    assert bare["family"] is None
    assert bare["roles"] == {
        "plan": kept("medium"),
        "plan_review": kept("medium"),
        "code": kept("high"),
        "review": kept("high"),
    }
    assert review == {
        "plan": kept("medium"),
        "plan_review": kept("low", "user"),
        "code": kept("high"),
        "review": kept("low", "user"),
    }
    assert plan_review == {
        "plan": kept("medium"),
        "plan_review": kept("low", "user"),
        "code": kept("high"),
        "review": kept("high"),
    }


def test_s8_check_on_antigravity_reports_the_plan_model_the_host_does_not_list(
    run: Models, home: Path, bin_dir: Path, tmp_path: Path
) -> None:
    install_agy(bin_dir, tmp_path)
    own(home, AGY_OVERRIDES)

    failed = run("--check", "--host", "antigravity")
    own(
        home,
        AGY_OVERRIDES.replace("claude-fable-5-2", "claude-opus-5-5"),
    )
    passed = run("--check", "--host", "antigravity")

    assert failed.code == 1
    assert failed.out.splitlines() == [
        f"FAIL antigravity: claude {role}: 'claude-fable-5-2-medium' (claude-fable-5-2 at "
        "medium, source user) is not in the list 'agy models' printed; set another model for "
        f"the role in {USER_FILE}"
        for role in ("plan", "plan_review")
    ]
    assert passed.code == 0
    assert passed.out.splitlines() == [
        "PASS antigravity: 'agy models' lists the model of each of the 8 roles of claude, gemini"
    ]


def test_s9_a_key_that_names_no_role_lists_the_four_roles(run: Models, home: Path) -> None:
    own(home, '[families.claude.planreview]\nmodel = "own-model"\n')

    result = run("--family", "claude")

    assert result.code == 2
    assert (
        "the roles are plan, plan_review, code, review (and verifier for review, qa for code)"
        in result.err
    )


def test_s10_what_the_presets_do_not_move_stays_as_it_is(run: Models, home: Path) -> None:
    gpt = roles(run("--family", "gpt", "--json"))
    gemini = roles(run("--family", "gemini", "--json"))
    own(home, '[families.gemini.plan]\neffort = "low"\n')
    changed = roles(run("--family", "gemini", "--json"))

    assert (gpt["plan"]["model"], gpt["plan"]["effort"]) == ("inherit", "medium")
    assert (gemini["plan"]["model"], gemini["plan"]["effort"]) == ("inherit", "medium")
    assert (gemini["review"]["model"], gemini["review"]["effort"]) == ("inherit", "high")
    assert gemini["code"]["model"] == "inherit"
    assert changed["plan"]["effort"] == "low"
    assert changed["code"] == gemini["code"]
    assert changed["review"] == gemini["review"]
