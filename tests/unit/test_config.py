from pathlib import Path

import pytest

from gauntlet.core import config
from gauntlet.core.errors import UsageError
from tests.conftest import Repo


def test_retro_thresholds_have_defaults_and_accept_overrides(repo: Repo) -> None:
    assert config.load(repo.root).retro == config.Retro(
        max_check_sec=300.0,
        max_attempts=1,
        max_plan_rounds=10,
        max_tokens_per_line=5000,
        max_repeats=2,
        max_guard_denials=2,
        size_ratio_max=1.5,
        max_tool_failures=5,
        max_subagent_sec=1800.0,
        max_role_respawns=3,
    )
    repo.write(
        ".gauntlet.json",
        '{"retro": {"maxCheckSec": 90, "sizeRatioMax": 0.5, "maxRoleRespawns": 5}}',
    )
    loaded = config.load(repo.root)
    assert loaded.retro == config.Retro(max_check_sec=90.0, size_ratio_max=0.5, max_role_respawns=5)
    assert loaded.extra == {}


@pytest.mark.parametrize(
    ("key", "text"),
    [
        ("retro", '{"retro": 5}'),
        ("retro.maxCheckSec", '{"retro": {"maxCheckSec": 0}}'),
        ("retro.maxCheckSec", '{"retro": {"maxCheckSec": -1.5}}'),
        ("retro.maxCheckSec", '{"retro": {"maxCheckSec": true}}'),
        ("retro.maxCheckSec", '{"retro": {"maxCheckSec": "300"}}'),
        ("retro.sizeRatioMax", '{"retro": {"sizeRatioMax": NaN}}'),
        ("retro.maxSubagentSec", '{"retro": {"maxSubagentSec": Infinity}}'),
        ("retro.maxAttempts", '{"retro": {"maxAttempts": 0}}'),
        ("retro.maxAttempts", '{"retro": {"maxAttempts": 1.5}}'),
        ("retro.maxToolFailures", '{"retro": {"maxToolFailures": false}}'),
        ("retro.maxRoleRespawns", '{"retro": {"maxRoleRespawns": "3"}}'),
    ],
)
def test_a_wrong_retro_setting_fails_and_names_its_key(repo: Repo, key: str, text: str) -> None:
    repo.write(".gauntlet.json", text)

    with pytest.raises(UsageError, match=f"'{key}' must be"):
        config.load(repo.root)


def test_an_unknown_retro_setting_is_refused(repo: Repo) -> None:
    repo.write(".gauntlet.json", '{"retro": {"bogus": 1}}')

    with pytest.raises(UsageError, match="'retro.bogus' is not a setting"):
        config.load(repo.root)


def test_a_missing_file_gives_every_default(repo: Repo) -> None:
    assert config.load(repo.root) == config.Config(
        default_branch="main",
        crap_max=6,
        max_tasks_per_part=6,
        max_diff_lines=400,
        dep_dirs=("node_modules", ".venv"),
        link_paths=(),
        commands=config.Commands(
            lint=None, types=None, test=None, scenario_test=None, coverage=None, audit=None
        ),
        source_exts=(".ts", ".tsx", ".mts", ".cts", ".js", ".jsx", ".mjs", ".cjs", ".py"),
        test_globs=("**/*.spec.*", "**/*.test.*", "**/test_*.py", "**/*_test.py"),
        linters={},
        protected_local_globs=(".env*",),
        risk_globs=(),
        low_risk_globs=("**/*.md", "docs/**"),
        coverage_report=None,
        env_keep=(),
        layers=(),
        setup_max_age_days=3,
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


def test_the_file_sets_the_age_after_which_setup_is_stale(repo: Repo) -> None:
    repo.write(".gauntlet.json", '{"setupMaxAgeDays": 14}')

    assert config.load(repo.root).setup_max_age_days == 14


def test_unknown_keys_are_kept(repo: Repo) -> None:
    repo.write(".gauntlet.json", '{"crapMax": 6, "owners": ["src/auth/**"], "notes": null}')

    assert config.load(repo.root).extra == {"owners": ["src/auth/**"], "notes": None}


@pytest.mark.parametrize(
    ("key", "value"),
    [
        ("crapMax", '"6"'),
        ("crapMax", "6.5"),
        ("crapMax", "true"),
        ("crapMax", "0"),
        ("maxTasksPerPart", "null"),
        ("setupMaxAgeDays", "0"),
        ("setupMaxAgeDays", "2.5"),
        ("setupMaxAgeDays", '"3"'),
        ("setupMaxAgeDays", "true"),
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
        ("commands.coverage", '{"commands": {"coverage": ""}}'),
        ("commands.audit", '{"commands": {"audit": true}}'),
        ("coverageReport", "5"),
        ("coverageReport", '""'),
        ("coverageReport", '["coverage.json"]'),
        ("coverageReport", '"../coverage.json"'),
        ("coverageReport", '"/tmp/coverage.json"'),
        ("coverageReport", '".git/coverage.json"'),
        ("envKeep", '"NPM_TOKEN"'),
        ("envKeep", '[""]'),
        ("envKeep", "[1]"),
        ("envKeep", "{}"),
        ("layers", "{}"),
        ("layers", '"src/ui/**"'),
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


def test_the_file_sets_the_coverage_and_audit_commands_and_what_goes_with_them(repo: Repo) -> None:
    repo.write(
        ".gauntlet.json",
        '{"commands": {"coverage": "npx jest --coverage", "audit": "npm audit --json"},'
        ' "coverageReport": "./coverage/coverage-final.json", "envKeep": ["NPM_TOKEN", "CI"]}',
    )

    loaded = config.load(repo.root)

    assert loaded.commands == config.Commands(
        coverage="npx jest --coverage", audit="npm audit --json"
    )
    assert loaded.coverage_report == "coverage/coverage-final.json"
    assert loaded.env_keep == ("NPM_TOKEN", "CI")
    assert loaded.extra == {}


def test_the_file_sets_the_layers_in_the_order_they_are_written(repo: Repo) -> None:
    repo.write(
        ".gauntlet.json",
        '{"layers": ['
        '{"from": ["src/ui/**", "src/pages/**"], "notTo": ["src/db/**"], "why": "Ask the API."},'
        '{"why": "No test in product code.", "notTo": ["**/*.test.ts"], "from": ["src/**"]}]}',
    )

    assert config.load(repo.root).layers == (
        config.Layer(("src/ui/**", "src/pages/**"), ("src/db/**",), "Ask the API."),
        config.Layer(("src/**",), ("**/*.test.ts",), "No test in product code."),
    )
    assert config.load(repo.root).extra == {}


@pytest.mark.parametrize(
    ("key", "rule"),
    [
        ("layers[0]", '"src/ui/**"'),
        ("layers[0]", '{"from": ["src/ui/**"], "notTo": ["src/db/**"]}'),
        ("layers[0]", '{"from": ["a/**"], "notTo": ["b/**"], "why": "x", "except": ["c"]}'),
        ("layers[0]", '{"from": ["a/**"], "notto": ["b/**"], "why": "x"}'),
        ("layers[0]", '{"from": [], "notTo": ["b/**"], "why": "x"}'),
        ("layers[0]", '{"from": ["a/**"], "notTo": [], "why": "x"}'),
        ("layers[0].why", '{"from": ["a/**"], "notTo": ["b/**"], "why": " "}'),
        ("layers[0].why", '{"from": ["a/**"], "notTo": ["b/**"], "why": ["x"]}'),
        ("layers[0].from", '{"from": "a/**", "notTo": ["b/**"], "why": "x"}'),
        ("layers[0].from", '{"from": [""], "notTo": ["b/**"], "why": "x"}'),
        ("layers[0].notTo", '{"from": ["a/**"], "notTo": [7], "why": "x"}'),
    ],
)
def test_a_wrong_layer_fails_and_names_its_place(repo: Repo, key: str, rule: str) -> None:
    repo.write(".gauntlet.json", f'{{"layers": [{rule}]}}')

    with pytest.raises(UsageError, match=f"'{key}' must be".replace("[", r"\[")):
        config.load(repo.root)


def test_a_wrong_layer_is_named_by_its_position(repo: Repo) -> None:
    good = '{"from": ["a/**"], "notTo": ["b/**"], "why": "x"}'
    repo.write(".gauntlet.json", f'{{"layers": [{good}, {good}, 5]}}')

    with pytest.raises(UsageError, match=r"'layers\[2\]' must be an object with from, notTo, why"):
        config.load(repo.root)


def test_an_unknown_command_is_refused_with_the_commands_the_gate_runs(repo: Repo) -> None:
    repo.write(".gauntlet.json", '{"commands": {"mutation": "npx stryker run"}}')

    with pytest.raises(UsageError) as raised:
        config.load(repo.root)

    assert str(raised.value).endswith(
        "it runs lint, types, test, scenarioTest, coverage, audit, deadCode"
    )


def test_a_wrong_env_keep_or_report_path_is_refused_with_what_it_must_be(repo: Repo) -> None:
    repo.write(".gauntlet.json", '{"envKeep": "NPM_TOKEN"}')
    with pytest.raises(UsageError) as names:
        config.load(repo.root)
    repo.write(".gauntlet.json", '{"coverageReport": "../coverage.json"}')
    with pytest.raises(UsageError) as path:
        config.load(repo.root)

    assert str(names.value) == (
        ".gauntlet.json: 'envKeep' must be a list of environment variable names like "
        '"NPM_TOKEN", not "NPM_TOKEN"'
    )
    assert str(path.value) == (
        ".gauntlet.json: 'coverageReport' must be the path of a file inside the checkout, not "
        '"../coverage.json"'
    )


def test_the_slow_checks_have_defaults(repo: Repo) -> None:
    found = config.load(repo.root)

    assert (found.mutation, found.repeat_count, found.bench) == (config.Mutation(4, 1800), 3, None)


def test_the_file_sets_the_slow_checks(repo: Repo) -> None:
    repo.write(
        ".gauntlet.json",
        '{"mutation": {"workers": 2, "timeoutSec": 600}, "repeatCount": 5, "bench": '
        '{"command": "node bench.js", "metrics": {"bundle": {"max": 200, "unit": "kB"}, '
        '"startup": {"max": 1.5}}}}',
    )

    found = config.load(repo.root)

    assert found.mutation == config.Mutation(workers=2, timeout_sec=600)
    assert found.repeat_count == 5
    assert found.bench == config.Bench(
        "node bench.js",
        {"bundle": config.Metric(200.0, "kB"), "startup": config.Metric(1.5, "")},
    )
    assert found.extra == {}


@pytest.mark.parametrize(
    ("text", "workers", "timeout"),
    [('{"mutation": {}}', 4, 1800), ('{"mutation": {"workers": 1}}', 1, 1800)],
)
def test_a_mutation_setting_left_out_keeps_its_default(
    repo: Repo, text: str, workers: int, timeout: int
) -> None:
    repo.write(".gauntlet.json", text)

    assert config.load(repo.root).mutation == config.Mutation(workers, timeout)


@pytest.mark.parametrize(
    ("key", "text"),
    [
        ("mutation", '{"mutation": 4}'),
        ("mutation", '{"mutation": [4]}'),
        ("mutation.workers", '{"mutation": {"workers": 0}}'),
        ("mutation.workers", '{"mutation": {"workers": "4"}}'),
        ("mutation.workers", '{"mutation": {"workers": true}}'),
        ("mutation.timeoutSec", '{"mutation": {"timeoutSec": 0}}'),
        ("mutation.timeoutSec", '{"mutation": {"timeoutSec": 1.5}}'),
        ("repeatCount", '{"repeatCount": 1}'),
        ("repeatCount", '{"repeatCount": true}'),
        ("repeatCount", '{"repeatCount": "3"}'),
        ("bench", '{"bench": "node bench.js"}'),
        ("bench.command", '{"bench": {"metrics": {"a": {"max": 1}}}}'),
        ("bench.command", '{"bench": {"command": " ", "metrics": {"a": {"max": 1}}}}'),
        ("bench.metrics", '{"bench": {"command": "x"}}'),
        ("bench.metrics", '{"bench": {"command": "x", "metrics": {}}}'),
        ("bench.metrics", '{"bench": {"command": "x", "metrics": [1]}}'),
        ("bench.metrics.a", '{"bench": {"command": "x", "metrics": {"a": 1}}}'),
        ("bench.metrics.a.max", '{"bench": {"command": "x", "metrics": {"a": {}}}}'),
        ("bench.metrics.a.max", '{"bench": {"command": "x", "metrics": {"a": {"max": "1"}}}}'),
        ("bench.metrics.a.max", '{"bench": {"command": "x", "metrics": {"a": {"max": false}}}}'),
        (
            "bench.metrics.a.unit",
            '{"bench": {"command": "x", "metrics": {"a": {"max": 1, "unit": 2}}}}',
        ),
    ],
)
def test_a_wrong_slow_check_setting_fails_and_names_its_key(
    repo: Repo, key: str, text: str
) -> None:
    repo.write(".gauntlet.json", text)

    with pytest.raises(UsageError, match=f"'{key}' must be"):
        config.load(repo.root)


@pytest.mark.parametrize(
    ("text", "message"),
    [
        (
            '{"mutation": {"workers": 2, "threads": 4}}',
            "'mutation.threads' is not a setting, it takes workers, timeoutSec",
        ),
        (
            '{"bench": {"command": "x", "metrics": {"a": {"max": 1}}, "baseline": true}}',
            "'bench.baseline' is not a setting, it takes command, metrics",
        ),
        (
            '{"bench": {"command": "x", "metrics": {"a": {"max": 1, "min": 0}}}}',
            "'bench.metrics.a.min' is not a setting, it takes max, unit",
        ),
    ],
)
def test_an_unknown_slow_check_setting_is_refused(repo: Repo, text: str, message: str) -> None:
    repo.write(".gauntlet.json", text)

    with pytest.raises(UsageError) as raised:
        config.load(repo.root)

    assert str(raised.value) == f".gauntlet.json: {message}"


def test_the_coder_caps_have_defaults(repo: Repo) -> None:
    found = config.load(repo.root)

    caps = (found.max_step_returns, found.max_total_returns, found.coder_timebox_min)
    assert (*caps, found.coder_token_cap) == (3, 6, 60, 1_000_000)


def test_the_file_sets_the_coder_caps(repo: Repo) -> None:
    repo.write(
        ".gauntlet.json",
        '{"maxStepReturns": 2, "maxTotalReturns": 4, "coderTimeboxMin": 30, '
        '"coderTokenCap": 500000}',
    )

    found = config.load(repo.root)

    caps = (found.max_step_returns, found.max_total_returns, found.coder_timebox_min)
    assert (*caps, found.coder_token_cap) == (2, 4, 30, 500_000)
    assert found.extra == {}


@pytest.mark.parametrize("key", ["maxStepReturns", "maxTotalReturns", "coderTimeboxMin"])
@pytest.mark.parametrize("value", ["0", '"3"', "2.5", "true", "null"])
def test_a_wrong_coder_cap_fails_and_names_its_key(repo: Repo, key: str, value: str) -> None:
    repo.write(".gauntlet.json", f'{{"{key}": {value}}}')

    with pytest.raises(UsageError, match=f"'{key}' must be a whole number of 1 or more"):
        config.load(repo.root)


def test_a_token_cap_below_one_fails(repo: Repo) -> None:
    repo.write(".gauntlet.json", '{"coderTokenCap": -5}')

    with pytest.raises(UsageError, match="'coderTokenCap' must be a whole number of 1 or more"):
        config.load(repo.root)
