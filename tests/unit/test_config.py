from pathlib import Path

import pytest

from gauntlet import config
from gauntlet.errors import UsageError
from tests.conftest import Repo


def test_a_missing_file_gives_every_default(repo: Repo) -> None:
    assert config.load(repo.root) == config.Config(
        default_branch="main",
        crap_max=6,
        max_tasks_per_part=6,
        max_diff_lines=400,
        dep_dirs=("node_modules", ".venv"),
        link_paths=(),
        commands=config.Commands(lint=None, types=None, test=None, scenario_test=None),
        source_exts=(".ts", ".tsx", ".js", ".jsx", ".mjs", ".cjs", ".py"),
        test_globs=("**/*.spec.*", "**/*.test.*", "**/test_*.py", "**/*_test.py"),
        linters={},
        protected_local_globs=(".env*",),
        risk_globs=(),
        low_risk_globs=("**/*.md", "docs/**"),
        extra={},
    )


def test_the_default_branch_comes_from_origin_head(repo: Repo) -> None:
    repo.git("push", "origin", "main:trunk")
    repo.git("remote", "set-head", "origin", "trunk")

    assert config.load(repo.root).default_branch == "trunk"


def test_the_default_branch_is_main_when_origin_head_is_unset(repo: Repo) -> None:
    repo.git("remote", "set-head", "origin", "--delete")

    assert config.load(repo.root).default_branch == "main"


def test_the_file_overrides_defaults_and_wins_over_origin_head(repo: Repo) -> None:
    repo.write(
        ".gauntlet.json",
        '{"defaultBranch": "develop", "crapMax": 8, "maxTasksPerPart": 4,'
        ' "maxDiffLines": 250, "depDirs": ["node_modules", "packages/web/node_modules/"],'
        ' "linkPaths": ["next-env.d.ts", "apps/web/.generated/"]}',
    )

    assert config.load(repo.root) == config.Config(
        default_branch="develop",
        crap_max=8,
        max_tasks_per_part=4,
        max_diff_lines=250,
        dep_dirs=("node_modules", "packages/web/node_modules"),
        link_paths=("next-env.d.ts", "apps/web/.generated"),
    )


def test_the_file_sets_the_commands_and_the_file_lists(repo: Repo) -> None:
    repo.write(
        ".gauntlet.json",
        '{"commands": {"lint": "npx eslint {files}", "scenarioTest": "npx jest {tests}"},'
        ' "sourceExts": [".vue", ".ts"], "testGlobs": ["e2e/**"],'
        ' "protectedLocalGlobs": ["**/.env*", "config/*.local.json"]}',
    )

    loaded = config.load(repo.root)

    assert loaded.commands == config.Commands(
        lint="npx eslint {files}", scenario_test="npx jest {tests}"
    )
    assert (loaded.source_exts, loaded.test_globs) == ((".vue", ".ts"), ("e2e/**",))
    assert loaded.protected_local_globs == ("**/.env*", "config/*.local.json")
    assert loaded.extra == {}


def test_an_empty_commands_object_configures_no_command(repo: Repo) -> None:
    repo.write(".gauntlet.json", '{"commands": {}}')

    assert config.load(repo.root).commands == config.Commands()


def test_a_lint_tool_is_switched_on_with_true_or_with_its_own_command_line(repo: Repo) -> None:
    repo.write(
        ".gauntlet.json",
        '{"linters": {"ruff": true, "eslint": "pnpm exec eslint --format json", "ast-grep": true,'
        ' "oxlint": "npx oxlint --format json --quiet"}}',
    )

    loaded = config.load(repo.root)

    assert loaded.linters == {
        "ruff": None,
        "eslint": "pnpm exec eslint --format json",
        "ast-grep": None,
        "oxlint": "npx oxlint --format json --quiet",
    }
    assert loaded.extra == {}


def test_an_empty_linters_object_switches_no_tool_on(repo: Repo) -> None:
    repo.write(".gauntlet.json", '{"linters": {}}')

    assert config.load(repo.root).linters == {}


def test_a_lint_tool_the_gate_does_not_run_is_refused(repo: Repo) -> None:
    repo.write(".gauntlet.json", '{"linters": {"ruff": true, "pylint": true, "biome": true}}')

    with pytest.raises(UsageError, match="'linters.biome' is not a lint tool") as raised:
        config.load(repo.root)

    assert "eslint, oxlint, ruff, ast-grep" in str(raised.value)
    assert ".gauntlet.json" in raised.value.next_step


def test_a_command_the_gate_does_not_run_is_refused(repo: Repo) -> None:
    repo.write(".gauntlet.json", '{"commands": {"test": "npx jest", "scenarioTests": "npx jest"}}')

    with pytest.raises(UsageError, match="'commands.scenarioTests' is not a command") as raised:
        config.load(repo.root)

    assert "lint, types, test, scenarioTest" in str(raised.value)


def test_unknown_keys_are_kept(repo: Repo) -> None:
    repo.write(".gauntlet.json", '{"crapMax": 6, "owners": ["src/auth/**"], "bench": null}')

    assert config.load(repo.root).extra == {"owners": ["src/auth/**"], "bench": None}


@pytest.mark.parametrize(
    ("key", "value"),
    [
        ("crapMax", '"6"'),
        ("crapMax", "6.5"),
        ("crapMax", "true"),
        ("crapMax", "0"),
        ("maxTasksPerPart", "null"),
        ("maxDiffLines", "[400]"),
        ("defaultBranch", "7"),
        ("defaultBranch", '""'),
        ("defaultBranch", '"--upload-pack=x"'),
        ("depDirs", '"node_modules"'),
        ("depDirs", "[1]"),
        ("depDirs", '["../outside"]'),
        ("depDirs", '["/etc"]'),
        ("depDirs", '[".git/hooks"]'),
        ("depDirs", '[""]'),
        ("linkPaths", '"next-env.d.ts"'),
        ("linkPaths", "[1]"),
        ("linkPaths", '["../outside.d.ts"]'),
        ("linkPaths", '["apps/../../outside"]'),
        ("linkPaths", '["/etc/hosts"]'),
        ("linkPaths", '[".git/config"]'),
        ("linkPaths", '[""]'),
        ("commands", '"npx jest"'),
        ("commands", '["npx jest"]'),
        ("commands.lint", '{"commands": {"lint": 5}}'),
        ("commands.types", '{"commands": {"types": null}}'),
        ("commands.test", '{"commands": {"test": "  "}}'),
        ("commands.scenarioTest", '{"commands": {"scenarioTest": ["npx", "jest"]}}'),
        ("linters", '"ruff"'),
        ("linters", '["ruff"]'),
        ("linters", "true"),
        ("linters.ruff", '{"linters": {"ruff": false}}'),
        ("linters.eslint", '{"linters": {"eslint": ""}}'),
        ("linters.oxlint", '{"linters": {"oxlint": " "}}'),
        ("linters.ast-grep", '{"linters": {"ast-grep": 1}}'),
        ("linters.ruff", '{"linters": {"ruff": ["ruff", "check"]}}'),
        ("linters.ruff", '{"linters": {"ruff": null}}'),
        ("sourceExts", '".ts"'),
        ("sourceExts", '["ts"]'),
        ("sourceExts", '["."]'),
        ("sourceExts", '[".ts", 3]'),
        ("sourceExts", '["./src"]'),
        ("testGlobs", '"**/*.test.*"'),
        ("testGlobs", '[""]'),
        ("testGlobs", "[null]"),
        ("protectedLocalGlobs", '".env*"'),
        ("protectedLocalGlobs", '[""]'),
        ("protectedLocalGlobs", "[7]"),
        ("riskGlobs", '"db/**"'),
        ("riskGlobs", '[""]'),
        ("lowRiskGlobs", "[null]"),
        ("lowRiskGlobs", "{}"),
    ],
)
def test_a_wrong_value_fails_and_names_its_key(repo: Repo, key: str, value: str) -> None:
    repo.write(".gauntlet.json", value if "." in key else f'{{"{key}": {value}}}')

    with pytest.raises(UsageError, match=f"'{key}' must be"):
        config.load(repo.root)


def test_a_wrong_list_of_globs_is_refused_with_an_example_of_its_own(repo: Repo) -> None:
    repo.write(".gauntlet.json", '{"protectedLocalGlobs": ".env"}')
    with pytest.raises(UsageError) as local:
        config.load(repo.root)
    repo.write(".gauntlet.json", '{"testGlobs": "tests"}')
    with pytest.raises(UsageError) as tests:
        config.load(repo.root)

    assert str(local.value) == (
        ".gauntlet.json: 'protectedLocalGlobs' must be a list of glob patterns like \".env*\", "
        'not ".env"'
    )
    assert 'must be a list of glob patterns like "**/*.test.*"' in str(tests.value)


def test_the_file_sets_the_risk_globs_and_an_empty_list_leaves_no_low_risk_file(
    repo: Repo,
) -> None:
    repo.write(".gauntlet.json", '{"riskGlobs": ["db/**", "src/auth/**"], "lowRiskGlobs": []}')
    loaded = config.load(repo.root)
    repo.write(".gauntlet.json", '{"riskGlobs": "db", "lowRiskGlobs": ["notes/**"]}')
    with pytest.raises(UsageError) as risk:
        config.load(repo.root)
    repo.write(".gauntlet.json", '{"lowRiskGlobs": 7}')
    with pytest.raises(UsageError) as low:
        config.load(repo.root)

    assert (loaded.risk_globs, loaded.low_risk_globs) == (("db/**", "src/auth/**"), ())
    assert loaded.extra == {}
    assert 'must be a list of glob patterns like "db/migrations/**"' in str(risk.value)
    assert 'must be a list of glob patterns like "docs/**"' in str(low.value)


def test_an_empty_list_of_protected_local_globs_protects_no_file_by_name(repo: Repo) -> None:
    repo.write(".gauntlet.json", '{"protectedLocalGlobs": []}')

    assert config.load(repo.root).protected_local_globs == ()


@pytest.mark.parametrize(
    ("text", "named"),
    [
        ('{"model": "some-model"}', "'model'"),
        ('{"models": {"code": "some-model"}}', "'models'"),
        ('{"roles": {"review": {"model": "some-model"}}}', "'roles.review.model'"),
        ('{"roles": [{"models": []}]}', r"'roles\[0\].models'"),
    ],
)
def test_a_pinned_model_is_rejected(repo: Repo, text: str, named: str) -> None:
    repo.write(".gauntlet.json", text)

    with pytest.raises(UsageError, match=f"{named} is not allowed") as raised:
        config.load(repo.root)

    assert "never pins a model" in str(raised.value)


@pytest.mark.parametrize("text", ["{", "[]", '"crapMax"', ""])
def test_a_file_that_is_not_one_json_object_fails(repo: Repo, text: str) -> None:
    repo.write(".gauntlet.json", text)

    with pytest.raises(UsageError, match=r"\.gauntlet\.json"):
        config.load(repo.root)


def test_repo_root_is_found_from_a_subfolder(repo: Repo) -> None:
    assert config.repo_root(repo.root / "src") == repo.root


def test_repo_root_of_a_linked_worktree_is_the_worktree(repo: Repo) -> None:
    linked = repo.linked_worktree()
    (linked / "src" / "deep").mkdir(parents=True)

    assert config.repo_root(linked / "src" / "deep") == linked


def test_repo_root_outside_a_checkout_fails(tmp_path: Path) -> None:
    with pytest.raises(UsageError, match="is not inside a git checkout"):
        config.repo_root(tmp_path)


def test_a_linked_worktree_reads_its_own_config_file(repo: Repo) -> None:
    linked = repo.linked_worktree()
    (linked / ".gauntlet.json").write_text('{"crapMax": 9}', encoding="utf-8")

    assert config.load(linked).crap_max == 9
    assert config.load(repo.root).crap_max == 6
