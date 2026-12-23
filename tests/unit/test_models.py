import gc
import importlib.resources
import json
import os
import re
import shlex
import shutil
import signal
import subprocess
import sys
import time
import tomllib
import warnings
import zipfile
from collections.abc import Iterator
from pathlib import Path
from typing import Any, Protocol

import pytest

from gauntlet.core import models
from gauntlet.gate.static import secret_scan
from tests.conftest import Repo, Result, RunCli, add_program, add_script
from tests.tools import PYTHON, tool

ROOT = Path(__file__).parents[2]
AGY_LIST = (Path(__file__).parents[1] / "samples" / "hosts" / "agy-models.txt").read_text(
    encoding="utf-8"
)
PACKAGED = (
    importlib.resources.files("gauntlet.core").joinpath("models.toml").read_text(encoding="utf-8")
)
BUILT_IN: dict[str, Any] = tomllib.loads(PACKAGED)
FAMILIES: dict[str, Any] = BUILT_IN["families"]
ROLES = ("plan", "plan_review", "code", "review")
USER_FILE = "~/.gauntlet/models.toml"
OUTER_ENV = dict(os.environ)
UV = shutil.which("uv")
GIVE = (
    "next: give each subagent the model and the effort of its role; where the host cannot set "
    "them, keep the session model and say so"
)
NO_LIST = "it has no command that prints its models, so nothing was compared"
SKIPPED = [f"SKIP {host}: {NO_LIST}" for host in ("claude-code", "codex", "gemini-cli")]
NO_DEFAULTS_HINT = f"set per-role models in {USER_FILE} to override"
FABLE = "claude-fable-5-2"
SAMPLE_CELLS: dict[str, dict[str, dict[str, str]]] = {
    "claude": {
        "plan": {"model": "claude-fable-5-2", "effort": "medium"},
        "plan_review": {"model": "claude-fable-5-2", "effort": "medium"},
        "code": {"model": "claude-opus-5-5", "effort": "high"},
        "review": {"model": "claude-opus-5-5", "effort": "high"},
    },
    "gpt": {
        "plan": {"model": "gpt-6.3-astra", "effort": "medium"},
        "plan_review": {"model": "gpt-6.3-astra", "effort": "medium"},
        "code": {"model": "gpt-6.3-astra", "effort": "high"},
        "review": {"model": "gpt-6.3-astra", "effort": "high"},
    },
    "gemini": {
        "plan": {"model": "gemini-4-carbon", "effort": "high"},
        "plan_review": {"model": "gemini-4-carbon", "effort": "high"},
        "code": {"model": "gemini-4-neon", "effort": "high"},
        "review": {"model": "gemini-4-carbon", "effort": "high"},
    },
}
SAMPLE_OVERRIDES = "".join(
    f'[families.{family}.{role}]\nmodel = "{cell["model"]}"\neffort = "{cell["effort"]}"\n'
    for family, family_roles in SAMPLE_CELLS.items()
    for role, cell in family_roles.items()
)
NOT_LISTED = [
    f"FAIL antigravity: claude {role}: '{FABLE}-medium' ({FABLE} at medium, source user) is "
    f"not in the list 'agy models' printed; set another model for the role in {USER_FILE}"
    for role in ("plan", "plan_review")
]
LISTED_PLAN = SAMPLE_OVERRIDES.replace("claude-fable-5-2", "claude-opus-5-5")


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
    return json.loads(result.out)["roles"]


def default(family: str, role: str) -> dict[str, str]:
    _ = family
    return {"model": "inherit", "effort": BUILT_IN["inherit"][role], "source": "inherit"}


def sample_role(family: str, role: str) -> dict[str, str]:
    cell = SAMPLE_CELLS[family][role]
    return {"model": cell["model"], "effort": cell["effort"], "source": "user"}


def agy_id(family: str, role: str) -> str:
    """The ID Antigravity lists the role's sample model under: the effort is its suffix."""
    return f"{SAMPLE_CELLS[family][role]['model']}-{SAMPLE_CELLS[family][role]['effort']}"


def install_agy(bin_dir: Path, tmp_path: Path, listed: str | None) -> None:
    """Put an `agy` on PATH that lists these models, or that fails when `listed` is None."""
    file = tmp_path / "agy-list.txt"
    if listed is not None:
        file.write_text(listed, encoding="utf-8")
    add_program(bin_dir, "agy", f"{tool('fake_agy.py')} {shlex.quote(str(file))}")


def without(listed: str, model_id: str) -> str:
    kept = [line for line in listed.splitlines() if line.split("\t")[0] != model_id]
    assert len(kept) == len(listed.splitlines()) - 1
    return "".join(f"{line}\n" for line in kept)


def test_a_gemini_session_gets_the_gemini_defaults(run: Models, home: Path) -> None:
    result = run("--family", "gemini", "--json")

    assert not (home / ".gauntlet").exists()
    assert result.code == 0
    assert json.loads(result.out) == {
        "family": "gemini",
        "roles": {
            "plan": {"model": "inherit", "effort": "medium", "source": "inherit"},
            "plan_review": {"model": "inherit", "effort": "medium", "source": "inherit"},
            "code": {"model": "inherit", "effort": "high", "source": "inherit"},
            "review": {"model": "inherit", "effort": "high", "source": "inherit"},
        },
        "notes": [],
    }
    assert result.out.count("\n") == 1
    assert result.err.splitlines() == [
        'next: keep the session model for every subagent and say so: the family "gemini" has '
        f"no default model ({NO_DEFAULTS_HINT})"
    ]


def test_an_override_of_one_model_changes_that_role_only(run: Models, home: Path) -> None:
    own(home, '[families.claude.review]\nmodel = "own-model"\n')

    result = run("--family", "claude", "--json")

    reviewed = {"model": "own-model", "effort": "high", "source": "user"}
    assert result.code == 0
    assert roles(result) == {
        "plan": default("claude", "plan"),
        "plan_review": reviewed,
        "code": default("claude", "code"),
        "review": reviewed,
    }


def test_a_model_of_no_known_family_keeps_the_session_model_for_every_role(run: Models) -> None:
    result = run("--model", "mistral-large-3", "--json")

    assert result.code == 0
    assert json.loads(result.out) == {
        "family": None,
        "roles": {
            "plan": {"model": "inherit", "effort": "medium", "source": "inherit"},
            "plan_review": {"model": "inherit", "effort": "medium", "source": "inherit"},
            "code": {"model": "inherit", "effort": "high", "source": "inherit"},
            "review": {"model": "inherit", "effort": "high", "source": "inherit"},
        },
        "notes": [],
    }
    assert result.err.splitlines() == [
        "next: keep the session model for every subagent and say so: the prefix of the model "
        f'"mistral-large-3" names no family with defaults ({NO_DEFAULTS_HINT})'
    ]


def test_check_exits_1_and_names_the_role_the_missing_id_and_the_override_file(
    run: Models, home: Path, bin_dir: Path, tmp_path: Path
) -> None:
    missing = agy_id("gemini", "code")
    cell = SAMPLE_CELLS["gemini"]["code"]
    own(home, SAMPLE_OVERRIDES)
    install_agy(bin_dir, tmp_path, without(AGY_LIST, missing))

    result = run("--check")

    assert result.code == 1
    assert result.out.splitlines() == [
        *SKIPPED,
        *NOT_LISTED,
        f"FAIL antigravity: gemini code: '{missing}' ({cell['model']} at {cell['effort']}, "
        "source user) is not in the list 'agy models' printed; set another model for the "
        f"role in {USER_FILE}",
    ]
    assert result.err.splitlines() == [
        "next: tell the user which models antigravity no longer offers, and put a model it does "
        f"offer into {USER_FILE} for each role named above; then run gauntlet-next models "
        "--check again (hosts checked: 1 of 4, skipped: 3)"
    ]


@pytest.mark.parametrize("family", list(FAMILIES))
def test_each_family_gets_the_defaults_of_the_packaged_file(run: Models, family: str) -> None:
    result = run("--family", family, "--json")

    assert json.loads(result.out)["family"] == family
    assert roles(result) == {role: default(family, role) for role in ROLES}


def test_the_packaged_file_holds_the_three_families_and_their_prefixes() -> None:
    assert {family: cell["prefix"] for family, cell in FAMILIES.items()} == {
        "claude": "claude-",
        "gpt": "gpt-",
        "gemini": "gemini-",
    }


def test_each_family_has_the_four_tiers_and_no_sonnet_model() -> None:
    assert {family: list(cell) for family, cell in FAMILIES.items()} == {
        "claude": ["prefix"],
        "gpt": ["prefix"],
        "gemini": ["prefix"],
    }
    assert BUILT_IN["inherit"] == {
        "plan": "medium",
        "plan_review": "medium",
        "code": "high",
        "review": "high",
    }
    assert BUILT_IN["hosts"]["claude-code"]["families"] == ["claude"]
    assert "sonnet" not in PACKAGED


def test_the_text_output_is_one_line_per_role(run: Models) -> None:
    result = run("--family", "claude")

    assert result.code == 0
    assert result.out.splitlines() == [
        f"{role}: model=inherit effort={BUILT_IN['inherit'][role]} source=inherit" for role in ROLES
    ]
    assert result.err.splitlines() == [
        'next: keep the session model for every subagent and say so: the family "claude" has '
        f"no default model ({NO_DEFAULTS_HINT})"
    ]


@pytest.mark.parametrize("family", list(FAMILIES))
def test_the_family_is_taken_from_the_prefix_of_the_model_id(run: Models, family: str) -> None:
    result = run("--model", f"{FAMILIES[family]['prefix']}anything-9", "--json")

    assert json.loads(result.out)["family"] == family
    assert roles(result) == {role: default(family, role) for role in ROLES}


def test_a_prefix_inside_the_model_id_names_no_family(run: Models) -> None:
    result = run("--model", "vendor/claude-opus", "--json")

    assert json.loads(result.out)["family"] is None


def test_the_longest_matching_prefix_names_the_family(run: Models, home: Path) -> None:
    own(
        home,
        '[families.ab]\nprefix = "gemini-4-"\n[families.zz]\nprefix = "gem"\n'
        '[families.ab.code]\nmodel = "own-model"\n',
    )

    result = run("--model", "gemini-4-neon-high", "--json")

    assert json.loads(result.out)["family"] == "ab"
    assert roles(result)["code"]["model"] == "own-model"


@pytest.mark.parametrize(
    ("arguments", "family"),
    [
        (["--family", "Claude"], "claude"),
        (["--model", "GPT-5"], "gpt"),
        (["--family", "GEMINI", "--model", "Gemini-Anything"], "gemini"),
    ],
)
def test_the_case_of_the_family_and_of_the_model_id_does_not_count(
    run: Models, arguments: list[str], family: str
) -> None:
    result = run(*arguments, "--json")

    assert result.code == 0
    assert json.loads(result.out)["family"] == family
    assert roles(result) == {role: default(family, role) for role in ROLES}


@pytest.mark.parametrize("arguments", [["--model", "mistral-large-3"], ["--family", "MISTRAL"]])
def test_the_case_of_a_family_in_the_override_file_does_not_count(
    run: Models, home: Path, arguments: list[str]
) -> None:
    own(home, '[families.Mistral]\nprefix = "Mistral-"\n[families.Mistral.code]\nmodel = "m-9"\n')

    result = run(*arguments, "--json")

    assert json.loads(result.out)["family"] == "mistral"
    assert roles(result)["code"] == {"model": "m-9", "effort": "high", "source": "user"}


def test_an_override_reaches_a_family_named_in_another_case(run: Models, home: Path) -> None:
    own(home, '[families.Claude.review]\nmodel = "own-model"\n')

    result = run("--family", "claude", "--json")

    assert roles(result)["review"]["model"] == "own-model"
    assert roles(result)["review"]["source"] == "user"
    assert roles(result)["code"] == default("claude", "code")


def test_a_family_set_twice_in_two_cases_exits_2(run: Models, home: Path) -> None:
    own(
        home,
        '[families.claude.review]\nmodel = "one-model"\n'
        '[families.Claude.review]\nmodel = "other-model"\n',
    )

    result = run("--family", "claude", "--json")

    assert result.code == 2
    assert result.out == ""
    assert result.err.splitlines() == [
        f'gauntlet-next: {USER_FILE}: "families.claude.review.model" and '
        f'"families.Claude.review.model" {SAME_VALUE}',
        'next: keep one of "families.claude.review.model" and "families.Claude.review.model" '
        f"in {USER_FILE}, then run the same command again",
    ]


def test_without_a_family_and_a_model_it_exits_2_and_asks_for_the_session_model(
    run: Models,
) -> None:
    result = run("--json")

    assert result.code == 2
    assert result.out == ""
    assert result.err.splitlines() == [
        "gauntlet-next: the model family of the session is not known: neither --model nor "
        "--family is given",
        "next: run gauntlet-next models --model <the model ID of your session>, with the options "
        "you gave",
    ]


@pytest.mark.parametrize(
    ("family", "shown"),
    [("", '""'), ("two words", '"two words"'), ("ghp_" + "a1B2" * 9, '"[redacted]"')],
)
def test_a_family_that_is_no_name_exits_2_and_lists_the_families(
    run: Models, family: str, shown: str
) -> None:
    result = run("--family", family, "--json")

    assert result.code == 2
    assert result.out == ""
    assert result.err.splitlines() == [
        f"gauntlet-next: --family {shown} is not the name of a model family",
        f"next: run gauntlet-next models with --family and one of {', '.join(FAMILIES)}, or with "
        "--model <the model ID of your session>",
    ]


@pytest.mark.parametrize("arguments", [["--model", ""], ["--model", " ", "--family", "gemini"]])
def test_an_empty_model_id_exits_2_and_asks_for_the_session_model(
    run: Models, arguments: list[str]
) -> None:
    result = run(*arguments, "--json")

    assert result.code == 2
    assert result.out == ""
    assert result.err.splitlines() == [
        "gauntlet-next: --model is empty: it takes the model ID of the session",
        "next: run gauntlet-next models --model <the model ID of your session>, with the options "
        "you gave",
    ]


def test_a_family_and_a_model_of_another_family_exit_2(run: Models) -> None:
    result = run("--family", "gpt", "--model", "claude-anything", "--json")

    assert result.code == 2
    assert result.out == ""
    assert result.err.splitlines() == [
        'gauntlet-next: --family "gpt" and --model "claude-anything" disagree: the prefix of '
        "the model ID names the family claude",
        "next: pass --model alone, or --family alone to take another family's models, and run "
        "gauntlet-next models again",
    ]


@pytest.mark.parametrize("model", ["gemini-anything", "mistral-large-3"])
def test_a_family_is_taken_with_a_model_that_does_not_name_another(run: Models, model: str) -> None:
    result = run("--family", "gemini", "--model", model, "--json")

    assert result.code == 0
    assert json.loads(result.out)["family"] == "gemini"
    assert roles(result)["code"] == default("gemini", "code")


def test_a_family_without_defaults_keeps_the_session_model(run: Models) -> None:
    result = run("--family", "mistral")

    assert result.code == 0
    assert result.out.splitlines() == [
        "plan: model=inherit effort=medium source=inherit",
        "plan_review: model=inherit effort=medium source=inherit",
        "code: model=inherit effort=high source=inherit",
        "review: model=inherit effort=high source=inherit",
    ]
    assert result.err.splitlines() == [
        'next: keep the session model for every subagent and say so: the family "mistral" has '
        f"no default model ({NO_DEFAULTS_HINT})"
    ]


def test_the_command_line_has_no_option_that_names_a_role(run: Models) -> None:
    result = run("--family", "gpt", "--role", "plan")

    assert result.code == 2
    assert result.out == ""
    assert "unrecognized arguments: --role plan" in result.err


def test_an_override_of_one_effort_keeps_the_default_model(run: Models, home: Path) -> None:
    own(home, '[families.gpt.code]\neffort = "low"\n')

    result = run("--family", "gpt", "--json")

    assert roles(result) == {
        "plan": default("gpt", "plan"),
        "plan_review": default("gpt", "plan_review"),
        "code": {"model": "inherit", "effort": "low", "source": "user"},
        "review": default("gpt", "review"),
    }


def test_an_override_of_one_family_leaves_the_other_families_alone(run: Models, home: Path) -> None:
    own(home, '[families.gpt.code]\nmodel = "own-model"\n')

    assert roles(run("--family", "claude", "--json"))["code"] == default("claude", "code")


@pytest.mark.parametrize(("alias", "role"), [("verifier", "review"), ("qa", "code")])
def test_the_override_file_takes_the_other_names_of_the_roles(
    run: Models, home: Path, alias: str, role: str
) -> None:
    own(home, f'[families.claude.{alias}]\nmodel = "own-model"\n')

    result = run("--family", "claude", "--json")

    assert roles(result)[role]["model"] == "own-model"
    assert roles(result)[role]["source"] == "user"


SAME_VALUE = (
    "set the same value: the case of a family's name does not count, and verifier, qa are other "
    "names of review, code"
)


def test_a_role_set_under_both_of_its_names_exits_2(run: Models, home: Path) -> None:
    own(
        home,
        '[families.claude.review]\nmodel = "one-model"\n'
        '[families.claude.verifier]\nmodel = "other-model"\n',
    )

    result = run("--family", "claude", "--json")

    assert result.code == 2
    assert result.out == ""
    assert result.err.splitlines() == [
        f'gauntlet-next: {USER_FILE}: "families.claude.review.model" and '
        f'"families.claude.verifier.model" {SAME_VALUE}',
        'next: keep one of "families.claude.review.model" and "families.claude.verifier.model" '
        f"in {USER_FILE}, then run the same command again",
    ]


def test_a_family_of_the_developer_gets_models_only_where_the_file_sets_them(
    run: Models, home: Path
) -> None:
    own(home, '[families.mistral]\nprefix = "mistral-"\n[families.mistral.code]\nmodel = "m-9"\n')

    result = run("--model", "mistral-large-3", "--json")

    assert json.loads(result.out)["family"] == "mistral"
    assert roles(result) == {
        "plan": {"model": "inherit", "effort": "medium", "source": "inherit"},
        "plan_review": {"model": "inherit", "effort": "medium", "source": "inherit"},
        "code": {"model": "m-9", "effort": "high", "source": "user"},
        "review": {"model": "inherit", "effort": "high", "source": "inherit"},
    }
    assert result.err.splitlines() == [
        "next: give the subagents of code their model and effort, and keep the session model "
        "for plan, plan_review, review"
    ]


def test_the_effort_of_a_role_without_a_model_can_be_overridden(run: Models, home: Path) -> None:
    own(home, '[inherit]\nqa = "low"\n[families.claude.code]\neffort = "high"\n')

    result = run("--model", "mistral-large-3", "--json")

    assert roles(result)["code"] == {"model": "inherit", "effort": "low", "source": "user"}
    assert roles(result)["plan"] == {"model": "inherit", "effort": "medium", "source": "inherit"}
    assert roles(run("--family", "claude", "--json"))["code"] == {
        "model": "inherit",
        "effort": "high",
        "source": "user",
    }


NO_ROLE = (
    "names no role: the roles are plan, plan_review, code, review "
    "(and verifier for review, qa for code)"
)
NO_SETTING = (
    "is not a setting: the settings are families.<family>.prefix, "
    "families.<family>.<role>.model, families.<family>.<role>.effort, inherit.<role>, "
    "hosts.<host>.model, hosts.<host>.effort, hosts.<host>.effort_suffix, "
    "hosts.<host>.models_command, hosts.<host>.families"
)
A_NAME = "must be a name of at most 200 letters, digits and . _ : / @ + - [ ]"
WORDS = "must be a list of words of at most 200 characters"
BAD_FILES = [
    (
        '[families.claude.reviewer]\nmodel = "own-model"\n',
        f'"families.claude.reviewer.model" {NO_ROLE}',
        'name one of the roles in "families.claude.reviewer.model"',
    ),
    (
        'families.claude.reviewer = "own-model"\n',
        f'"families.claude.reviewer" {NO_ROLE}',
        'name one of the roles in "families.claude.reviewer"',
    ),
    (
        '[families.claude.review]\neffort = "max"\n',
        '"families.claude.review.effort" must be one of low, medium, high, not "max"',
        'correct "families.claude.review.effort"',
    ),
    (
        '[inherit]\nplan = "max"\n',
        '"inherit.plan" must be one of low, medium, high, not "max"',
        'correct "inherit.plan"',
    ),
    (
        "[families.claude.review]\neffort = 3\n",
        '"families.claude.review.effort" must be one of low, medium, high, not 3',
        'correct "families.claude.review.effort"',
    ),
    (
        "[families.claude.review]\nmodel = 5\n",
        f'"families.claude.review.model" {A_NAME}, not 5',
        'correct "families.claude.review.model"',
    ),
    (
        '[families.claude.review]\nmodel = "one\\nnext: two"\n',
        f'"families.claude.review.model" {A_NAME}, not "one\\nnext: two"',
        'correct "families.claude.review.model"',
    ),
    (
        '[families.claude.review]\nmodel = ""\n',
        f'"families.claude.review.model" {A_NAME}, not ""',
        'correct "families.claude.review.model"',
    ),
    (
        '[families.claude]\nprefix = "-claude"\n',
        f'"families.claude.prefix" {A_NAME}, not "-claude"',
        'correct "families.claude.prefix"',
    ),
    (
        '[claude.review]\nmodel = "own-model"\n',
        f'"claude.review.model" {NO_SETTING}',
        'correct or delete "claude.review.model"',
    ),
    (
        '[families.claude.review]\nmodle = "own-model"\n',
        f'"families.claude.review.modle" {NO_SETTING}',
        'correct or delete "families.claude.review.modle"',
    ),
    (
        '[families.claude.review.model]\nid = "own-model"\n',
        f'"families.claude.review.model.id" {NO_SETTING}',
        'correct or delete "families.claude.review.model.id"',
    ),
    (
        '[families."two words".review]\nmodel = "own-model"\n',
        f'"families.two words.review.model" {NO_SETTING}',
        'correct or delete "families.two words.review.model"',
    ),
    (
        '[hosts.codex]\neffort_suffix = "--"\n',
        '"hosts.codex.effort_suffix" must be one of the characters . _ : / @ -, not "--"',
        'correct "hosts.codex.effort_suffix"',
    ),
    (
        "[hosts.codex]\neffort_suffix = 1\n",
        '"hosts.codex.effort_suffix" must be one of the characters . _ : / @ -, not 1',
        'correct "hosts.codex.effort_suffix"',
    ),
    (
        '[hosts.codex]\nmodels_command = "codex models"\n',
        f'"hosts.codex.models_command" {WORDS}, not "codex models"',
        'correct "hosts.codex.models_command"',
    ),
    (
        "[hosts.codex]\nmodels_command = []\n",
        f'"hosts.codex.models_command" {WORDS}, not []',
        'correct "hosts.codex.models_command"',
    ),
    (
        '[hosts.codex]\nmodels_command = ["codex", " "]\n',
        f'"hosts.codex.models_command" {WORDS}, not ["codex", " "]',
        'correct "hosts.codex.models_command"',
    ),
    (
        '[hosts.codex]\nmodels_command = ["codex", "a\\nb"]\n',
        f'"hosts.codex.models_command" {WORDS}, not ["codex", "a\\nb"]',
        'correct "hosts.codex.models_command"',
    ),
    (
        '[hosts.codex]\nfamilies = ["gpt", 3]\n',
        f'"hosts.codex.families" {WORDS}, not ["gpt", 3]',
        'correct "hosts.codex.families"',
    ),
]


@pytest.mark.parametrize(("text", "problem", "fix"), BAD_FILES)
@pytest.mark.parametrize("arguments", [["--family", "claude", "--json"], ["--check"]])
def test_a_wrong_override_file_exits_2_and_names_the_file_the_key_and_the_fix(
    run: Models, home: Path, arguments: list[str], text: str, problem: str, fix: str
) -> None:
    own(home, text)

    result = run(*arguments)

    assert result.code == 2
    assert result.out == ""
    assert result.err.splitlines() == [
        f"gauntlet-next: {USER_FILE}: {problem}",
        f"next: {fix} in {USER_FILE}, then run the same command again",
    ]


LONG = "a" * 100_000
NOT_SHOWN = re.compile(r"\[\d{6} characters, not shown\]")


@pytest.fixture
def searched(monkeypatch: pytest.MonkeyPatch) -> list[int]:
    """The length of every text the command gave to the search for credentials. A text of more
    than 5000 characters is only counted: the search itself would take minutes."""
    lengths: list[int] = []
    search = secret_scan.redact

    def redact(text: str) -> str:
        lengths.append(len(text))
        return search(text) if len(text) <= 5000 else text

    monkeypatch.setattr(secret_scan, "redact", redact)
    return lengths


@pytest.mark.parametrize(
    ("text", "problem", "fix"),
    [
        (
            f'[families.claude.review]\nmodel = "{LONG}"\n',
            f'"families.claude.review.model" {A_NAME}, not [100002 characters, not shown]',
            'correct "families.claude.review.model"',
        ),
        (
            f'[families.claude]\nprefix = "{LONG}"\n',
            f'"families.claude.prefix" {A_NAME}, not [100002 characters, not shown]',
            'correct "families.claude.prefix"',
        ),
        (
            f'[families.{LONG}.review]\nmodel = "own-model"\n',
            f"[100024 characters, not shown] {NO_SETTING}",
            "correct or delete [100024 characters, not shown]",
        ),
        (
            f'[hosts.other]\nmodels_command = ["other-host", "{LONG}"]\n',
            f'"hosts.other.models_command" {WORDS}, not [100018 characters, not shown]',
            'correct "hosts.other.models_command"',
        ),
    ],
)
def test_a_very_long_text_in_the_override_file_exits_2_and_is_not_searched_or_shown(
    run: Models, home: Path, searched: list[int], text: str, problem: str, fix: str
) -> None:
    own(home, text)

    result = run("--family", "claude", "--json")

    assert result.code == 2
    assert result.err.splitlines() == [
        f"gauntlet-next: {USER_FILE}: {problem}",
        f"next: {fix} in {USER_FILE}, then run the same command again",
    ]
    assert max(searched) <= 500


def test_a_very_long_toml_error_is_not_searched_or_shown(
    run: Models, home: Path, searched: list[int]
) -> None:
    own(home, f"[{LONG}]\n[{LONG}]\n")

    result = run("--family", "claude", "--json")

    assert result.code == 2
    assert LONG in tomllib_error(f"[{LONG}]\n[{LONG}]\n")
    problem = result.err.splitlines()[0].removeprefix(f"gauntlet-next: {USER_FILE}: ")
    assert NOT_SHOWN.fullmatch(problem.removeprefix("it cannot be read as TOML: "))
    assert max(searched, default=0) <= 500


def tomllib_error(text: str) -> str:
    with pytest.raises(tomllib.TOMLDecodeError) as raised:
        tomllib.loads(text)
    return str(raised.value)


@pytest.mark.parametrize("option", ["--family", "--model", "--host"])
def test_a_very_long_option_value_is_not_searched_or_shown(
    run: Models, searched: list[int], option: str
) -> None:
    others = {"--family": [], "--model": [], "--host": ["--family", "gemini"]}[option]

    result = run(option, LONG, *others, "--json")

    assert LONG not in result.err
    assert "[100002 characters, not shown]" in result.err
    assert max(searched) <= 500


@pytest.mark.parametrize(
    ("length", "shown"), [(498, '"' + "m" * 498 + '"'), (499, "[501 characters, not shown]")]
)
def test_a_text_of_up_to_500_characters_is_shown(run: Models, length: int, shown: str) -> None:
    result = run("--model", "m" * length, "--json")

    assert result.code == 0
    assert result.next_lines == [
        f"next: keep the session model for every subagent and say so: the prefix of the model "
        f"{shown} names no family with defaults ({NO_DEFAULTS_HINT})"
    ]


@pytest.mark.parametrize(("length", "code"), [(200, 0), (201, 2)])
def test_a_name_is_at_most_200_characters_long(
    run: Models, home: Path, length: int, code: int
) -> None:
    own(home, f'[families.claude.code]\nmodel = "{"m" * length}"\n')

    result = run("--family", "claude", "--json")

    assert result.code == code
    assert result.out.count("m" * length) == (1 if code == 0 else 0)


@pytest.mark.parametrize(("length", "code"), [(200, 0), (201, 2)])
def test_a_word_of_a_command_is_at_most_200_characters_long(
    run: Models, home: Path, length: int, code: int
) -> None:
    own(home, f'[hosts.other]\nmodels_command = ["{"w" * length}"]\n')

    assert run("--family", "claude", "--json").code == code


def test_an_override_file_that_is_not_toml_exits_2(run: Models, home: Path) -> None:
    own(home, '[families.claude.review\nmodel = "own-model"\n')

    result = run("--family", "claude", "--json")

    assert result.code == 2
    assert result.out == ""
    assert f"gauntlet-next: {USER_FILE}: it cannot be read as TOML: " in result.err
    assert "line 1" in result.err
    assert result.next_lines == [
        f"next: correct the TOML in {USER_FILE}, then run the same command again"
    ]


def test_a_model_that_looks_like_a_credential_is_refused_and_not_shown(
    run: Models, home: Path
) -> None:
    token = "ghp_" + "a1B2" * 9
    own(home, f'[families.claude.review]\nmodel = "{token}"\n')

    result = run("--family", "claude", "--json")

    assert result.code == 2
    assert token not in result.out + result.err
    assert '"families.claude.review.model" must be a name' in result.err
    assert 'not "[redacted]"' in result.err


def test_an_override_file_that_cannot_be_read_exits_2(run: Models, home: Path) -> None:
    (home / ".gauntlet" / "models.toml").mkdir(parents=True)

    result = run("--family", "claude", "--json")

    assert result.code == 2
    assert result.out == ""
    assert f"gauntlet-next: {USER_FILE}: it cannot be read: " in result.err
    assert result.next_lines == [
        f"next: make it a readable file in {USER_FILE}, then run the same command again"
    ]


def test_an_override_file_that_is_not_utf8_exits_2(run: Models, home: Path) -> None:
    (home / ".gauntlet").mkdir()
    (home / ".gauntlet" / "models.toml").write_bytes(b'[inherit]\nplan = "\xff"\n')

    result = run("--family", "claude", "--json")

    assert result.code == 2
    assert f"gauntlet-next: {USER_FILE}: it cannot be read: " in result.err


def test_an_empty_override_file_changes_nothing(run: Models, home: Path) -> None:
    own(home, "# nothing yet\n[families.claude]\n")

    assert roles(run("--family", "claude", "--json")) == {
        role: default("claude", role) for role in ROLES
    }


HOST_FORMS = [
    ("claude-code", {"model": "{model}", "effort": "{effort}"}),
    ("codex", {"model": "{model}", "model_reasoning_effort": "{effort}"}),
    ("gemini-cli", {"model": "{model}"}),
    ("antigravity", {"model": "{model}-{effort}"}),
]


def runs(host: str, family: str) -> bool:
    """Whether the packaged file says the host runs the family: a host that names no family
    runs every one."""
    return family in BUILT_IN["hosts"][host].get("families", [family])


@pytest.mark.parametrize(
    ("family", "host", "form"),
    [
        (family, host, form)
        for family in FAMILIES
        for host, form in HOST_FORMS
        if runs(host, family)
    ],
)
def test_a_host_gets_each_role_of_a_family_it_runs_in_its_own_form(
    run: Models, home: Path, family: str, host: str, form: dict[str, str]
) -> None:
    own(home, SAMPLE_OVERRIDES)
    result = run("--family", family, "--host", host, "--json")

    assert result.code == 0
    assert roles(result) == {
        role: {
            **sample_role(family, role),
            "host": {
                key: value.format(**SAMPLE_CELLS[family][role]) for key, value in form.items()
            },
        }
        for role in ROLES
    }
    assert result.err.splitlines() == [GIVE]


NOT_RUN = (
    "antigravity does not run the models of the family gpt (it runs claude, gemini): its "
    "subagents keep the session model"
)
KEEP_ON_ANTIGRAVITY = (
    "next: keep the session model for every subagent and say so: antigravity does not run the "
    "models of the family gpt"
)


def test_the_only_host_that_names_its_families_does_not_run_gpt() -> None:
    not_run = [
        (host, family) for host, _ in HOST_FORMS for family in FAMILIES if not runs(host, family)
    ]

    assert not_run == [
        ("claude-code", "gpt"),
        ("claude-code", "gemini"),
        ("antigravity", "gpt"),
    ]


def test_a_host_gives_no_form_for_a_family_it_does_not_run_and_says_so(
    run: Models, home: Path
) -> None:
    own(home, SAMPLE_OVERRIDES)
    result = run("--family", "gpt", "--host", "antigravity", "--json")

    assert result.code == 0
    assert json.loads(result.out) == {
        "family": "gpt",
        "roles": {role: {**sample_role("gpt", role), "host": None} for role in ROLES},
        "notes": [NOT_RUN],
    }
    assert result.err.splitlines() == [KEEP_ON_ANTIGRAVITY]


def test_the_text_output_gives_no_form_for_a_family_the_host_does_not_run(
    run: Models, home: Path
) -> None:
    own(home, SAMPLE_OVERRIDES)
    result = run("--model", f"{FAMILIES['gpt']['prefix']}anything", "--host", "antigravity")

    assert result.out.splitlines() == [
        *(
            f"{role}: model={SAMPLE_CELLS['gpt'][role]['model']} "
            f"effort={SAMPLE_CELLS['gpt'][role]['effort']} source=user"
            for role in ROLES
        ),
        f"note: {NOT_RUN}",
    ]
    assert result.err.splitlines() == [KEEP_ON_ANTIGRAVITY]


def test_a_family_without_defaults_on_a_host_that_does_not_run_it_keeps_the_session_model(
    run: Models,
) -> None:
    result = run("--family", "mistral", "--host", "antigravity", "--json")

    assert roles(result) == {
        "plan": {"model": "inherit", "effort": "medium", "source": "inherit", "host": None},
        "plan_review": {"model": "inherit", "effort": "medium", "source": "inherit", "host": None},
        "code": {"model": "inherit", "effort": "high", "source": "inherit", "host": None},
        "review": {"model": "inherit", "effort": "high", "source": "inherit", "host": None},
    }
    assert json.loads(result.out)["notes"] == [
        "antigravity does not run the models of the family mistral (it runs claude, gemini): its "
        "subagents keep the session model"
    ]
    assert result.err.splitlines() == [
        'next: keep the session model for every subagent and say so: the family "mistral" has '
        f"no default model ({NO_DEFAULTS_HINT})"
    ]


def test_a_developer_names_the_families_a_host_runs(run: Models, home: Path) -> None:
    own(home, SAMPLE_OVERRIDES + '[hosts.codex]\nfamilies = ["GPT"]\n')

    runs_it = run("--family", "gpt", "--host", "codex", "--json")
    does_not = run("--family", "claude", "--host", "codex", "--json")

    assert roles(runs_it)["code"]["host"] == {
        "model": SAMPLE_CELLS["gpt"]["code"]["model"],
        "model_reasoning_effort": SAMPLE_CELLS["gpt"]["code"]["effort"],
    }
    assert json.loads(runs_it.out)["notes"] == []
    assert roles(does_not) == {
        role: {**sample_role("claude", role), "host": None} for role in ROLES
    }
    assert json.loads(does_not.out)["notes"] == [
        "codex does not run the models of the family claude (it runs gpt): its subagents keep "
        "the session model"
    ]


def test_the_hosts_of_the_packaged_file_are_the_four_with_a_known_form() -> None:
    assert list(BUILT_IN["hosts"]) == [host for host, _ in HOST_FORMS]


def test_a_host_without_an_effort_setting_says_so(run: Models, home: Path) -> None:
    own(home, SAMPLE_OVERRIDES)
    note = "gemini-cli has no effort setting: give a subagent its model only"

    as_json = run("--family", "gemini", "--host", "gemini-cli", "--json")
    as_text = run("--family", "gemini", "--host", "gemini-cli")

    assert json.loads(as_json.out)["notes"] == [note]
    assert as_text.out.splitlines() == [
        *(
            f"{role}: model={SAMPLE_CELLS['gemini'][role]['model']} "
            f"effort={SAMPLE_CELLS['gemini'][role]['effort']} source=user | gemini-cli: "
            f"model={SAMPLE_CELLS['gemini'][role]['model']}"
            for role in ROLES
        ),
        f"note: {note}",
    ]


@pytest.mark.parametrize("host", ["claude-code", "codex", "antigravity"])
def test_a_host_that_takes_the_effort_has_no_note(run: Models, host: str) -> None:
    assert json.loads(run("--family", "claude", "--host", host, "--json").out)["notes"] == []


def test_the_text_output_names_the_settings_of_the_host(run: Models, home: Path) -> None:
    own(home, SAMPLE_OVERRIDES)
    result = run("--family", "gpt", "--host", "codex")

    assert result.out.splitlines() == [
        f"{role}: model={SAMPLE_CELLS['gpt'][role]['model']} "
        f"effort={SAMPLE_CELLS['gpt'][role]['effort']} "
        f"source=user | codex: model={SAMPLE_CELLS['gpt'][role]['model']} "
        f"model_reasoning_effort={SAMPLE_CELLS['gpt'][role]['effort']}"
        for role in ROLES
    ]


def test_a_role_that_keeps_the_session_model_sets_no_model_on_the_host(run: Models) -> None:
    separate = run("--family", "mistral", "--host", "codex", "--json")
    joined = run("--model", "mistral-large-3", "--host", "antigravity")
    as_json = run("--model", "mistral-large-3", "--host", "antigravity", "--json")

    assert roles(separate)["plan"]["host"] == {"model_reasoning_effort": "medium"}
    assert roles(separate)["code"]["host"] == {"model_reasoning_effort": "high"}
    assert joined.out.splitlines() == [
        "plan: model=inherit effort=medium source=inherit | antigravity: nothing to set",
        "plan_review: model=inherit effort=medium source=inherit | antigravity: nothing to set",
        "code: model=inherit effort=high source=inherit | antigravity: nothing to set",
        "review: model=inherit effort=high source=inherit | antigravity: nothing to set",
    ]
    assert [entry["host"] for entry in roles(as_json).values()] == [{}, {}, {}, {}]
    assert json.loads(as_json.out)["notes"] == []


def test_an_override_reaches_the_form_of_the_host(run: Models, home: Path) -> None:
    own(home, '[families.gemini.code]\nmodel = "own-model"\neffort = "low"\n')

    result = run("--family", "gemini", "--host", "antigravity", "--json")

    assert roles(result)["code"]["host"] == {"model": "own-model-low"}


@pytest.mark.parametrize("arguments", [["--family", "gemini", "--json"], ["--check"]])
def test_an_unknown_host_exits_2_and_lists_the_known_ones(
    run: Models, arguments: list[str]
) -> None:
    result = run(*arguments, "--host", "cursor")

    assert result.code == 2
    assert result.out == ""
    assert result.err.splitlines() == [
        'gauntlet-next: "cursor" is not a host this version knows: the hosts are claude-code, '
        "codex, gemini-cli, antigravity",
        "next: pass one of those hosts with --host, or leave --host out, and run the command again",
    ]


def test_a_developer_adds_a_host_in_the_override_file(run: Models, home: Path) -> None:
    own(home, SAMPLE_OVERRIDES + '[hosts.cursor]\nmodel = "agent_model"\neffort_suffix = "@"\n')

    result = run("--family", "claude", "--host", "cursor", "--json")

    cell = SAMPLE_CELLS["claude"]["code"]
    assert roles(result)["code"]["host"] == {"agent_model": f"{cell['model']}@{cell['effort']}"}
    assert json.loads(result.out)["notes"] == []


def test_the_case_of_a_host_name_counts(run: Models, home: Path) -> None:
    own(home, SAMPLE_OVERRIDES + '[hosts.Cursor]\nmodel = "agent_model"\n')

    known = run("--family", "claude", "--host", "Cursor", "--json")
    unknown = run("--family", "claude", "--host", "cursor", "--json")

    assert roles(known)["code"]["host"] == {"agent_model": SAMPLE_CELLS["claude"]["code"]["model"]}
    assert unknown.code == 2
    assert "the hosts are claude-code, codex, gemini-cli, antigravity, Cursor" in unknown.err


def test_check_passes_when_the_host_lists_every_model_of_the_families_it_runs(
    run: Models, home: Path, bin_dir: Path, tmp_path: Path
) -> None:
    install_agy(bin_dir, tmp_path, AGY_LIST)
    own(home, LISTED_PLAN)

    result = run("--check")

    assert result.code == 0
    assert result.out.splitlines() == [
        *SKIPPED,
        "PASS antigravity: 'agy models' lists the model of each of the 8 roles of claude, gemini",
    ]
    assert result.err.splitlines() == [
        "next: continue: every model of a checked host is on offer, and a skipped host is not "
        "confirmed (hosts checked: 1 of 4, skipped: 3)"
    ]


def test_check_names_every_role_whose_model_is_missing(
    run: Models, home: Path, bin_dir: Path, tmp_path: Path
) -> None:
    own(home, SAMPLE_OVERRIDES)
    missing = agy_id("claude", "code")
    install_agy(bin_dir, tmp_path, without(AGY_LIST, missing))

    result = run("--check", "--host", "antigravity")

    assert result.code == 1
    assert [line.split(": ")[1] for line in result.out.splitlines()] == [
        "claude plan",
        "claude plan_review",
        "claude code",
        "claude review",
    ]
    assert result.out.splitlines()[:2] == NOT_LISTED
    assert all(f"'{missing}'" in line for line in result.out.splitlines()[2:])
    assert "(hosts checked: 1 of 1, skipped: 0)" in result.next_lines[0]


def test_check_looks_up_the_whole_id_and_not_a_part_of_one(
    run: Models, home: Path, bin_dir: Path, tmp_path: Path
) -> None:
    own(home, SAMPLE_OVERRIDES)
    wanted = agy_id("gemini", "code")
    listed = AGY_LIST.replace(f"{wanted}\t", f"{wanted}-preview\tPreview\nlabel\t{wanted} ")
    install_agy(bin_dir, tmp_path, listed)

    result = run("--check", "--host", "antigravity")

    assert result.code == 1
    assert result.out.splitlines()[:2] == NOT_LISTED
    assert result.out.splitlines()[2].startswith(f"FAIL antigravity: gemini code: '{wanted}' ")


def test_check_of_a_host_without_a_list_command_skips_and_confirms_nothing(run: Models) -> None:
    result = run("--check", "--host", "claude-code")

    assert result.code == 0
    assert result.out.splitlines() == [f"SKIP claude-code: {NO_LIST}"]
    assert result.err.splitlines() == [
        "next: treat no model as confirmed: no host printed a model list here (hosts checked: 0 "
        "of 1, skipped: 1)"
    ]


def test_check_skips_a_host_whose_command_is_not_installed(run: Models) -> None:
    result = run("--check")

    assert result.code == 0
    assert result.out.splitlines() == [
        *SKIPPED,
        "SKIP antigravity: 'agy' is not installed here, so its model list was not read",
    ]
    assert result.err.splitlines() == [
        "next: treat no model as confirmed: no host printed a model list here (hosts checked: 0 "
        "of 4, skipped: 4)"
    ]


def test_check_fails_when_the_list_command_fails(
    run: Models, bin_dir: Path, tmp_path: Path
) -> None:
    install_agy(bin_dir, tmp_path, None)

    result = run("--check")

    assert result.code == 1
    assert result.out.splitlines() == [
        *SKIPPED,
        "FAIL antigravity: 'agy models' exited with 1: Error: timed out waiting for available "
        "models",
    ]
    assert result.err.splitlines() == [
        "next: make the command that prints the models of antigravity work (sign in to the host "
        "if it asks); then run gauntlet-next models --check again (hosts checked: 0 of 4, "
        "skipped: 3)"
    ]


def test_check_fails_when_the_host_is_not_signed_in(run: Models, bin_dir: Path) -> None:
    add_program(bin_dir, "agy", f"{tool('fake_agy.py')} signed-out")

    result = run("--check", "--host", "antigravity")

    assert result.code == 1
    assert result.out.splitlines() == [
        "FAIL antigravity: 'agy models' exited with 1: Error: Please sign in to view available "
        "models. Launch the CLI without arguments to sign in."
    ]
    assert result.err.splitlines() == [
        "next: make the command that prints the models of antigravity work (sign in to the host "
        "if it asks); then run gauntlet-next models --check again (hosts checked: 0 of 1, "
        "skipped: 0)"
    ]


def test_check_fails_when_the_list_is_empty(run: Models, bin_dir: Path, tmp_path: Path) -> None:
    install_agy(bin_dir, tmp_path, "")

    result = run("--check", "--host", "antigravity")

    assert result.code == 1
    assert result.out.splitlines() == [
        "FAIL antigravity: 'agy models' printed no model: Fetching available models..."
    ]


def test_check_fails_when_the_list_holds_no_model_id(
    run: Models, bin_dir: Path, tmp_path: Path
) -> None:
    install_agy(bin_dir, tmp_path, "\n  \n(no models)\n")

    result = run("--check", "--host", "antigravity")

    assert result.code == 1
    assert result.out.splitlines() == [
        "FAIL antigravity: 'agy models' printed no model: (no models)"
    ]


def test_check_hides_a_credential_in_what_the_list_command_printed(
    run: Models, bin_dir: Path
) -> None:
    add_script(bin_dir, "agy", "echo 'Error: refused, token=abcdef0123456789' >&2\nexit 3")

    result = run("--check", "--host", "antigravity")

    assert result.code == 1
    assert result.out.splitlines() == [
        "FAIL antigravity: 'agy models' exited with 3: Error: refused, token=[redacted]"
    ]


def test_check_hides_a_credential_in_the_path_of_a_list_command_that_cannot_start(
    run: Models, home: Path, tmp_path: Path
) -> None:
    program = tmp_path / "token=abcdef0123456789" / "other-host"
    program.parent.mkdir()
    program.write_bytes(b"\x00\x01\x02")
    program.chmod(0o755)
    own(home, '[hosts.other]\nmodels_command = ["token=abcdef0123456789/other-host"]\n')

    result = run("--check", "--host", "other")

    assert result.code == 1
    assert result.out.startswith("FAIL other: 'token=[redacted]' could not start: ")
    assert result.out.count("token=[redacted]") == 2
    assert "abcdef0123456789" not in result.out


def test_check_shows_the_error_of_a_list_command_that_fails_after_it_printed_models(
    run: Models, home: Path, bin_dir: Path
) -> None:
    add_script(bin_dir, "other-host", "echo 'quota used up' >&2\necho 'own-model Own'\nexit 5")
    own(home, '[hosts.other]\nmodels_command = ["other-host", "--list"]\n')

    result = run("--check", "--host", "other")

    assert result.code == 1
    assert result.out.splitlines() == [
        "FAIL other: 'other-host --list' exited with 5: quota used up"
    ]


def test_check_fails_when_the_list_command_cannot_start(run: Models, bin_dir: Path) -> None:
    (bin_dir / "agy").write_bytes(b"\x00\x01\x02")
    (bin_dir / "agy").chmod(0o755)

    result = run("--check", "--host", "antigravity")

    assert result.code == 1
    assert result.out.startswith("FAIL antigravity: 'agy models' could not start: ")
    assert "make the command that prints the models of antigravity work" in result.next_lines[0]


def test_check_stops_a_list_command_that_does_not_answer_and_what_it_started(
    run: Models, bin_dir: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    started = tmp_path / "started.pid"
    add_script(bin_dir, "agy", f"/bin/sleep 60 &\necho $! > {shlex.quote(str(started))}\nwait")
    monkeypatch.setattr(models, "LIST_TIMEOUT", 3)
    begun = time.monotonic()

    result = run("--check", "--host", "antigravity")

    assert result.code == 1
    assert result.out.splitlines() == [
        "FAIL antigravity: 'agy models' did not answer within 3 seconds"
    ]
    assert time.monotonic() - begun < 30
    assert _gone(int(started.read_text(encoding="utf-8")))


LEFT_BEHIND = (
    "import os, sys, time; os.setsid(); "
    "open(sys.argv[1], 'w').write(str(os.getpid())); time.sleep(60)"
)


@pytest.fixture
def leave_behind(tmp_path: Path) -> Iterator[str]:
    """The shell line that starts a process in a session of its own, which keeps the pipes of
    the script that started it open for a minute. The process is stopped after the test."""
    pid_file = tmp_path / "left-behind.pid"
    yield f"{PYTHON} -c {shlex.quote(LEFT_BEHIND)} {shlex.quote(str(pid_file))} &"
    for _ in range(100):
        if pid_file.exists() and pid_file.read_text(encoding="utf-8").isdecimal():
            os.kill(int(pid_file.read_text(encoding="utf-8")), signal.SIGKILL)
            return
        time.sleep(0.05)
    raise AssertionError("the process that was left behind never started")


def test_check_does_not_wait_for_a_process_that_left_the_group_and_holds_the_pipes(
    run: Models, bin_dir: Path, monkeypatch: pytest.MonkeyPatch, leave_behind: str
) -> None:
    add_script(bin_dir, "agy", f"{leave_behind}\nwait")
    monkeypatch.setattr(models, "LIST_TIMEOUT", 3)
    begun = time.monotonic()

    result = run("--check", "--host", "antigravity")

    assert result.code == 1
    assert result.out.splitlines() == [
        "FAIL antigravity: 'agy models' did not answer within 3 seconds"
    ]
    assert time.monotonic() - begun < 10


def test_check_reads_the_list_of_a_command_that_exited_and_left_a_process_on_its_pipes(
    run: Models, home: Path, bin_dir: Path, tmp_path: Path, leave_behind: str
) -> None:
    own(home, LISTED_PLAN)
    listed = tmp_path / "agy-list.txt"
    listed.write_text(AGY_LIST, encoding="utf-8")
    add_script(bin_dir, "agy", f"{leave_behind}\n/bin/cat {shlex.quote(str(listed))}")
    begun = time.monotonic()

    result = run("--check", "--host", "antigravity")

    assert result.code == 0
    assert result.out.startswith("PASS antigravity: ")
    assert time.monotonic() - begun < 20


def test_check_stops_a_list_command_that_prints_without_end(
    run: Models, bin_dir: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    started = tmp_path / "started.pid"
    add_script(
        bin_dir,
        "agy",
        f"echo $$ > {shlex.quote(str(started))}\nwhile :; do echo own-model; done",
    )
    monkeypatch.setattr(models, "LIST_LIMIT", 5000)
    begun = time.monotonic()

    result = run("--check", "--host", "antigravity")

    assert result.code == 1
    assert result.out.splitlines() == [
        "FAIL antigravity: 'agy models' printed more than 5000 bytes, too much for a model list"
    ]
    assert time.monotonic() - begun < 20
    assert _gone(int(started.read_text(encoding="utf-8")))


def test_check_reads_a_list_that_is_as_long_as_the_limit(
    run: Models, home: Path, bin_dir: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    own(home, LISTED_PLAN)
    install_agy(bin_dir, tmp_path, AGY_LIST)
    monkeypatch.setattr(models, "LIST_LIMIT", len(AGY_LIST.encode()))

    assert run("--check", "--host", "antigravity").code == 0


def test_check_reads_at_most_one_mebibyte_from_a_list_command() -> None:
    assert models.LIST_LIMIT == 1024 * 1024


def padded(size: int) -> str:
    """The list Antigravity prints, made `size` bytes long with spaces after its last line."""
    return AGY_LIST + " " * (size - len(AGY_LIST.encode()))


def test_check_refuses_a_list_that_is_one_byte_longer_than_the_built_in_limit(
    run: Models, bin_dir: Path, tmp_path: Path
) -> None:
    install_agy(bin_dir, tmp_path, padded(models.LIST_LIMIT + 1))

    result = run("--check", "--host", "antigravity")

    assert result.code == 1
    assert result.out.splitlines() == [
        f"FAIL antigravity: 'agy models' printed more than {models.LIST_LIMIT} bytes, too much "
        "for a model list"
    ]


def test_check_reads_a_list_that_is_as_long_as_the_built_in_limit(
    run: Models, home: Path, bin_dir: Path, tmp_path: Path
) -> None:
    own(home, LISTED_PLAN)
    install_agy(bin_dir, tmp_path, padded(models.LIST_LIMIT))

    result = run("--check", "--host", "antigravity")

    assert result.code == 0
    assert result.out.startswith("PASS antigravity: ")


def test_check_stops_a_list_command_that_closed_its_output_and_stays(
    run: Models, bin_dir: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    started = tmp_path / "started.pid"
    add_script(
        bin_dir, "agy", f"echo $$ > {shlex.quote(str(started))}\nexec >&- 2>&-\n/bin/sleep 60"
    )
    monkeypatch.setattr(models, "LIST_TIMEOUT", 3)
    begun = time.monotonic()

    result = run("--check", "--host", "antigravity")

    assert result.code == 1
    assert result.out.splitlines() == [
        "FAIL antigravity: 'agy models' did not answer within 3 seconds"
    ]
    assert time.monotonic() - begun < 20
    assert _gone(int(started.read_text(encoding="utf-8")))


def test_check_reports_the_time_limit_when_the_group_of_the_command_refuses_the_signal(
    run: Models, bin_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def refuse(group: int, sent: int) -> None:
        raise PermissionError(1, "Operation not permitted")

    add_script(bin_dir, "agy", "/bin/sleep 2")
    monkeypatch.setattr(models, "LIST_TIMEOUT", 1)
    monkeypatch.setattr(os, "killpg", refuse)

    result = run("--check", "--host", "antigravity")

    assert result.code == 1
    assert result.out.splitlines() == [
        "FAIL antigravity: 'agy models' did not answer within 1 seconds"
    ]


def unclosed(run: Models) -> list[str]:
    """What Python warns of after a check of Antigravity: an open pipe, or a command that was
    not waited for."""
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        run("--check", "--host", "antigravity")
        gc.collect()
    return [str(one.message) for one in caught if one.category is ResourceWarning]


def test_check_leaves_no_pipe_open_after_it_read_a_list(
    run: Models, bin_dir: Path, tmp_path: Path
) -> None:
    install_agy(bin_dir, tmp_path, AGY_LIST)

    assert unclosed(run) == []


def test_check_leaves_no_pipe_open_when_a_process_of_the_command_still_holds_it(
    run: Models, bin_dir: Path, tmp_path: Path, leave_behind: str
) -> None:
    listed = tmp_path / "agy-list.txt"
    listed.write_text(AGY_LIST, encoding="utf-8")
    add_script(bin_dir, "agy", f"{leave_behind}\n/bin/cat {shlex.quote(str(listed))}")

    assert unclosed(run) == []


def test_check_leaves_no_pipe_open_and_no_command_running_after_the_time_limit(
    run: Models, bin_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    add_script(bin_dir, "agy", "/bin/sleep 60")
    monkeypatch.setattr(models, "LIST_TIMEOUT", 1)

    assert unclosed(run) == []


def test_check_does_not_search_or_show_a_very_long_line_of_a_list_command(
    run: Models, home: Path, bin_dir: Path, searched: list[int]
) -> None:
    add_script(
        bin_dir,
        "other-host",
        f"{PYTHON} -c \"import sys; sys.stderr.write('a' * 100000)\"\nexit 3",
    )
    own(home, '[hosts.other]\nmodels_command = ["other-host", "--list"]\n')

    result = run("--check", "--host", "other")

    assert result.code == 1
    assert result.out.splitlines() == [
        "FAIL other: 'other-host --list' exited with 3: [100000 characters, not shown]"
    ]
    assert max(searched) <= 500


def test_check_does_not_search_or_show_a_very_long_command(
    run: Models, home: Path, bin_dir: Path, searched: list[int]
) -> None:
    add_script(bin_dir, "other-host", "exit 4")
    words = ", ".join(['"other-host"', *['"' + "w" * 199 + '"'] * 20])
    own(home, f"[hosts.other]\nmodels_command = [{words}]\n")

    result = run("--check", "--host", "other")

    assert result.code == 1
    assert result.out.splitlines() == [
        "FAIL other: '[4010 characters, not shown]' exited with 4: it printed nothing"
    ]
    assert max(searched) <= 500


def _gone(pid: int) -> bool:
    for _ in range(100):
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return True
        time.sleep(0.05)
    return False


def test_check_gives_the_list_command_a_minute() -> None:
    assert models.LIST_TIMEOUT == 60


def test_check_compares_the_models_of_the_override_file(
    run: Models, home: Path, bin_dir: Path, tmp_path: Path
) -> None:
    install_agy(bin_dir, tmp_path, AGY_LIST)
    own(
        home,
        SAMPLE_OVERRIDES.replace('model = "gemini-4-neon"', 'model = "own-model"'),
    )

    result = run("--check", "--host", "antigravity")

    assert result.code == 1
    assert result.out.splitlines() == [
        *NOT_LISTED,
        "FAIL antigravity: gemini code: 'own-model-high' (own-model at high, source user) is "
        f"not in the list 'agy models' printed; set another model for the role in {USER_FILE}",
    ]


def test_check_passes_once_an_override_replaces_the_missing_model(
    run: Models, home: Path, bin_dir: Path, tmp_path: Path
) -> None:
    install_agy(bin_dir, tmp_path, without(AGY_LIST, agy_id("gemini", "code")))
    own(
        home,
        LISTED_PLAN.replace(
            '[families.gemini.code]\nmodel = "gemini-4-neon"\neffort = "high"\n',
            '[families.gemini.code]\nmodel = "gemini-4-neon"\neffort = "medium"\n',
        ),
    )

    result = run("--check", "--host", "antigravity")

    assert result.code == 0
    assert result.out.startswith("PASS antigravity: ")


def test_check_compares_every_family_on_a_host_that_names_none(
    run: Models, home: Path, bin_dir: Path, tmp_path: Path
) -> None:
    install_agy(bin_dir, tmp_path, AGY_LIST)
    own(
        home,
        SAMPLE_OVERRIDES + '[hosts.other]\nmodel = "model"\nmodels_command = ["agy", "models"]\n',
    )

    result = run("--check", "--host", "other")

    listed = {line.split("\t")[0] for line in AGY_LIST.splitlines()}
    assert result.code == 1
    assert [line.split(": ")[1] for line in result.out.splitlines()] == [
        f"{family} {role}"
        for family in FAMILIES
        for role in ROLES
        if SAMPLE_CELLS[family][role]["model"] not in listed
    ]
    assert "gpt plan" in result.out


def test_check_takes_the_families_of_a_host_in_any_case(
    run: Models, home: Path, bin_dir: Path, tmp_path: Path
) -> None:
    install_agy(bin_dir, tmp_path, AGY_LIST)
    own(home, SAMPLE_OVERRIDES + '[hosts.antigravity]\nfamilies = ["Gemini"]\n')

    result = run("--check", "--host", "antigravity")

    assert result.code == 0
    assert result.out.splitlines() == [
        "PASS antigravity: 'agy models' lists the model of each of the 4 roles of gemini"
    ]


def test_check_skips_a_host_whose_families_have_no_model(
    run: Models, home: Path, bin_dir: Path, tmp_path: Path
) -> None:
    install_agy(bin_dir, tmp_path, AGY_LIST)
    own(home, '[hosts.antigravity]\nfamilies = ["mistral"]\n')

    result = run("--check", "--host", "antigravity")

    assert result.code == 0
    assert result.out.splitlines() == [
        "SKIP antigravity: no role has a model in the families it runs, so nothing was compared"
    ]
    assert "hosts checked: 0 of 1, skipped: 1" in result.next_lines[0]


def test_check_names_both_what_is_missing_and_what_could_not_be_read(
    run: Models, home: Path, bin_dir: Path, tmp_path: Path
) -> None:
    install_agy(bin_dir, tmp_path, without(AGY_LIST, agy_id("gemini", "code")))
    add_script(bin_dir, "other-host", "exit 4")
    own(home, SAMPLE_OVERRIDES + '[hosts.other]\nmodels_command = ["other-host", "--list"]\n')

    result = run("--check")

    assert result.code == 1
    assert result.out.splitlines()[-1] == (
        "FAIL other: 'other-host --list' exited with 4: it printed nothing"
    )
    assert result.err.splitlines() == [
        "next: tell the user which models antigravity no longer offers, and put a model it does "
        f"offer into {USER_FILE} for each role named above; make the command that prints the "
        "models of other work (sign in to the host if it asks); then run gauntlet-next models "
        "--check again (hosts checked: 1 of 5, skipped: 3)"
    ]


@pytest.mark.parametrize("extra", [["--json"], ["--family", "gemini"], ["--model", "gemini-x"]])
def test_check_takes_no_other_option_than_the_host(run: Models, extra: list[str]) -> None:
    result = run("--check", *extra)

    assert result.code == 2
    assert result.out == ""
    assert result.err.splitlines() == [
        "gauntlet-next: --check takes no other option than --host",
        "next: run gauntlet-next models --check, or gauntlet-next models --check --host <name> "
        "for one host",
    ]


@pytest.mark.parametrize(
    "arguments",
    [
        [],
        ["--family", "gemini"],
        ["--model", "mistral-large-3", "--json"],
        ["--family", "gemini", "--host", "cursor"],
        ["--check"],
        ["--check", "--json"],
        ["--host"],
        ["--help"],
    ],
)
def test_every_outcome_ends_with_one_next_line_on_stderr(run: Models, arguments: list[str]) -> None:
    result = run(*arguments)

    assert len(result.next_lines) == 1
    assert result.err.splitlines()[-1] == result.next_lines[0]
    assert "next: " not in result.out


def test_a_repository_cannot_pin_a_model(js_repo: Repo, run_cli: RunCli) -> None:
    js_repo.story_branch()
    js_repo.write(".gauntlet.json", '{"models": {"code": "own-model"}}')

    gate = run_cli("gate", cwd=js_repo.root)
    listed = run_cli("models", "--family", "gemini", "--json", cwd=js_repo.root)

    assert gate.code == 2
    assert "'models' is not allowed, a repository never pins a model" in gate.err
    assert roles(listed)["code"] == default("gemini", "code")


def test_no_other_file_of_the_tool_or_its_skills_names_a_default_model() -> None:
    named = {
        value
        for key, value in models.load().values.items()
        if key[0] == "families" and key[-1] == "model" and isinstance(value, str)
    }
    files = [
        *(ROOT / "src").rglob("*.py"),
        *(path for path in (ROOT / "skills").rglob("*") if path.is_file()),
        ROOT / "README.md",
        ROOT / "CHANGELOG.md",
    ]

    naming = [
        str(path.relative_to(ROOT))
        for path in files
        if any(model in path.read_text(encoding="utf-8") for model in named)
    ]

    assert len(files) > 30
    assert named == set()
    assert naming == []


def uv(*command: str) -> None:
    subprocess.run(command, env=OUTER_ENV, check=True, capture_output=True)


def test_the_wheel_holds_the_models_file_and_the_installed_command_reads_it(
    tmp_path: Path, home: Path
) -> None:
    if UV is None:
        pytest.skip("uv is not installed, so no wheel was built")
    site = tmp_path / "site"
    uv(UV, "build", "--wheel", "--out-dir", str(tmp_path), str(ROOT))
    (wheel,) = tmp_path.glob("gauntlet_loop-*.whl")
    target = ["--python", sys.executable, "--target", str(site)]
    uv(UV, "pip", "install", "--no-deps", *target, str(wheel))
    command = (
        "import sys; sys.path.insert(0, sys.argv[1]); "
        "from gauntlet import cli; from gauntlet.core import models; "
        "print(models.__file__, flush=True); sys.exit(cli.main(sys.argv[2:]))"
    )

    done = subprocess.run(
        [sys.executable, "-I", "-c", command, str(site), "models", "--family", "gemini", "--json"],
        env={**OUTER_ENV, "HOME": str(home)},
        capture_output=True,
        text=True,
        cwd=tmp_path,
    )

    with zipfile.ZipFile(wheel) as packed:
        assert packed.read("gauntlet/core/models.toml").decode("utf-8") == PACKAGED
    assert (site / "gauntlet" / "core" / "models.toml").read_text(encoding="utf-8") == PACKAGED
    assert done.returncode == 0, done.stderr
    used, printed = done.stdout.splitlines()
    assert used == str(site / "gauntlet" / "core" / "models.py")
    assert json.loads(printed)["roles"] == {role: default("gemini", role) for role in ROLES}
