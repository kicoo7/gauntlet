import json

import pytest

from gauntlet.gate import tiers
from gauntlet.gate.tiers import Tier
from tests.conftest import JS_FILES, Repo, RunCli
from tests.stories import approve, caps_line, publish, story

TIER_0 = "tier 0: docs only, no review needed beyond a glance"
TIER_1 = "tier 1: one owner reviews scenarios and proof"
TIER_2 = "two reviewers, and the user confirms before the push"
PACKAGE = json.loads(JS_FILES["package.json"])


def tier_line(run_cli: RunCli, repo: Repo) -> str:
    return run_cli("gate", cwd=repo.root).out.splitlines()[1]


def tier_json(run_cli: RunCli, repo: Repo) -> dict[str, object]:
    return json.loads(run_cli("gate", "--json", cwd=repo.root).out)["tier"]


def configure(repo: Repo, **settings: object) -> None:
    publish(repo, {".gauntlet.json": json.dumps(settings)})


def test_scenario_a_diff_that_touches_docs_and_migrations_is_tier_2(
    js_repo: Repo, run_cli: RunCli
) -> None:
    configure(js_repo, lowRiskGlobs=["docs/**"], riskGlobs=["db/migrations/**"])
    publish(js_repo, {"docs/api.md": "# API\n", "db/migrations/004_init.sql": "select 1;\n"})
    story(js_repo, {"docs/api.md": "# The API\n", "db/migrations/004_init.sql": "select 2;\n"})

    result = run_cli("gate", cwd=js_repo.root)

    assert result.code == 0
    assert result.out.splitlines()[1] == (
        f"tier 2: risky files changed (db/migrations/004_init.sql): {TIER_2}"
    )
    assert tier_json(run_cli, js_repo) == {"level": 2, "files": ["db/migrations/004_init.sql"]}


@pytest.mark.parametrize(
    ("files", "line"),
    [
        (
            {"README.md": "# Shop\n", "docs/guide/setup.txt": "setup\n", "src/NOTES.md": "x\n"},
            TIER_0,
        ),
        ({"docs/guide.md": "guide\n"}, TIER_0),
        ({"README.md": "# Shop\n", "src/cart.ts": "export {};\n"}, TIER_1),
        ({"src/cart.ts": "export {};\n"}, TIER_1),
        ({"documents/guide.txt": "guide\n"}, TIER_1),
    ],
    ids=["docs", "one doc", "docs and code", "code", "no low-risk file"],
)
def test_tier_0_needs_changed_files_that_all_match_the_low_risk_globs(
    js_repo: Repo, run_cli: RunCli, files: dict[str, str], line: str
) -> None:
    story(js_repo, files)

    assert tier_line(run_cli, js_repo) == line
    assert tier_json(run_cli, js_repo) == {"level": int(line[5]), "files": []}


def test_a_branch_that_changes_nothing_is_tier_1(js_repo: Repo, run_cli: RunCli) -> None:
    js_repo.story_branch()

    assert tier_line(run_cli, js_repo) == TIER_1
    assert tier_json(run_cli, js_repo) == {"level": 1, "files": []}


def test_the_tier_line_follows_the_baseline_line_and_never_fails_the_gate(
    js_repo: Repo, run_cli: RunCli
) -> None:
    configure(js_repo, riskGlobs=["src/**"])
    story(js_repo, {"src/cart.ts": "export {};\n"})

    result = run_cli("gate", cwd=js_repo.root)

    assert result.code == 0
    assert result.out.splitlines()[0].startswith("baseline ")
    assert result.out.splitlines()[1] == f"tier 2: risky files changed (src/cart.ts): {TIER_2}"
    assert result.out.splitlines()[2] == caps_line(js_repo)
    assert result.out.splitlines()[3].startswith("sabotage: ")
    assert result.out.splitlines()[4].startswith("PASS clean-tree: ")
    assert result.out.count("tier ") == 1


def test_a_run_of_one_check_says_nothing_about_the_tier(js_repo: Repo, run_cli: RunCli) -> None:
    story(js_repo, {"src/cart.ts": "export {};\n"})

    lines = run_cli("gate", "--only", "test-count", cwd=js_repo.root)
    as_json = run_cli("gate", "--only", "test-count", "--json", cwd=js_repo.root)

    assert "tier" not in lines.out
    assert "tier" not in json.loads(as_json.out)
    assert "tier 1" not in run_cli("gate", "--json", cwd=js_repo.root).out


def test_a_file_that_decides_how_the_checks_run_makes_tier_2_also_when_its_change_is_approved(
    js_repo: Repo, run_cli: RunCli
) -> None:
    scripts = json.dumps({**PACKAGE, "scripts": {"test": "true"}})
    story(js_repo, {"package.json": scripts, "docs/guide.md": "guide\n"})
    refused = run_cli("gate", cwd=js_repo.root)
    approve(js_repo, items=["protected-path:package.json"])

    approved = run_cli("gate", cwd=js_repo.root)

    line = f"tier 2: risky files changed (package.json): {TIER_2}"
    assert (refused.code, approved.code) == (1, 0)
    assert refused.out.splitlines()[1] == approved.out.splitlines()[1] == line


def test_a_dependency_bump_alone_is_not_tier_2(js_repo: Repo, run_cli: RunCli) -> None:
    story(js_repo, {"package.json": json.dumps({**PACKAGE, "dependencies": {"left-pad": "1"}})})

    assert tier_line(run_cli, js_repo) == TIER_1


def test_tier_2_counts_deleted_renamed_and_untracked_files_and_names_the_first_3(
    js_repo: Repo, run_cli: RunCli
) -> None:
    configure(js_repo, riskGlobs=["db/**", "src/auth/*.ts"], lowRiskGlobs=["**"])
    publish(js_repo, {"db/old.sql": "select 1;\n", "db/moved.sql": "select 2;\nselect 3;\n"})
    story(js_repo, {"src/auth/deep/token.ts": "export {};\n", "tsconfig.json": "{}\n"})
    js_repo.git("rm", "--quiet", "db/old.sql")
    js_repo.git("mv", "db/moved.sql", "legacy.sql")
    js_repo.commit("Remove and rename")
    js_repo.write("src/auth/login.ts", "export {};\n")

    risky = ["db/moved.sql", "db/old.sql", "src/auth/login.ts", "tsconfig.json"]
    assert tier_line(run_cli, js_repo) == (
        f"tier 2: risky files changed (db/moved.sql, db/old.sql, src/auth/login.ts, and 1 more): "
        f"{TIER_2}"
    )
    assert tier_json(run_cli, js_repo) == {"level": 2, "files": risky}


def test_a_risk_glob_wins_over_a_low_risk_glob(js_repo: Repo, run_cli: RunCli) -> None:
    configure(js_repo, riskGlobs=["docs/security/**"])
    story(js_repo, {"docs/security/keys.md": "keys\n", "docs/guide.md": "guide\n"})

    assert tier_json(run_cli, js_repo) == {"level": 2, "files": ["docs/security/keys.md"]}


def test_the_tier_is_still_found_when_the_rules_configuration_cannot_be_read(
    js_repo: Repo, run_cli: RunCli
) -> None:
    story(js_repo, {"sgconfig.yml": "ruleDirs: [\n", "rules/no-fetch.yml": "id: no-fetch\n"})

    result = run_cli("gate", cwd=js_repo.root)

    assert result.code == 1
    assert result.out.splitlines()[1] == (
        f"tier 2: risky files changed (rules/no-fetch.yml, sgconfig.yml): {TIER_2}"
    )


@pytest.mark.parametrize(
    ("tier", "line"),
    [
        (Tier(0), TIER_0),
        (Tier(1), TIER_1),
        (Tier(2, ("a",)), f"tier 2: risky files changed (a): {TIER_2}"),
        (Tier(2, ("a", "b", "c")), f"tier 2: risky files changed (a, b, c): {TIER_2}"),
        (
            Tier(2, ("a", "b", "c", "d", "e")),
            f"tier 2: risky files changed (a, b, c, and 2 more): {TIER_2}",
        ),
    ],
)
def test_the_line_names_the_review_each_tier_asks_for(tier: Tier, line: str) -> None:
    assert tiers.line(tier) == line
