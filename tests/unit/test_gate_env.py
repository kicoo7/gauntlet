import json
import os
import shlex
from pathlib import Path
from typing import cast

import pytest

from gauntlet.core.config import Config
from gauntlet.gate import baseline, gate_checks
from gauntlet.gate.static import linters
from tests.conftest import Repo, RunCli, add_script
from tests.stories import approve, only, plan_text, publish, story, write_plan
from tests.tools import ENV, RUNNER, lines, settings

SECRETS = {
    "GITHUB_TOKEN": "ghp-example",
    "AWS_SECRET_ACCESS_KEY": "aws-example",
    "X_API_KEY": "key-example",
}
DENIED = [
    "AWS_SECRET_ACCESS_KEY",
    "AWS_PROFILE",
    "AZURE_CLIENT_ID",
    "GOOGLE_APPLICATION_CREDENTIALS",
    "GCP_PROJECT",
    "NPM_TOKEN",
    "NODE_AUTH_TOKEN",
    "GITHUB_TOKEN",
    "GH_TOKEN",
    "GITLAB_TOKEN",
    "VERCEL_TOKEN",
    "NETLIFY_AUTH_TOKEN",
    "SSH_AUTH_SOCK",
    "X_API_KEY",
    "STRIPE_SECRET",
    "JWT_SECRET_KEY",
    "SLACK_BOT_TOKEN",
    "DB_PASSWORD",
    "DATABASE_URL",
]
PASSED_ON = [
    "PATH",
    "HOME",
    "AWS",
    "AWSOME",
    "AZURE",
    "GCP",
    "TOKEN",
    "API_KEY",
    "SECRET",
    "PASSWORD",
    "TOKEN_COUNT",
    "MY_TOKENS",
    "SECRET_SAUCE",
    "PASSWORD_FILE",
    "aws_profile",
    "github_token",
    "GOOGLE_APPLICATION",
    "SSH_AUTH",
    "DATABASE_URLS",
    "MY_DATABASE_URL",
    "XDG_CACHE_HOME",
]


@pytest.fixture
def secrets(monkeypatch: pytest.MonkeyPatch) -> None:
    """An environment that holds three credentials and a token the settings may keep."""
    for name, value in {**SECRETS, "KEPT_TOKEN": "kept-example"}.items():
        monkeypatch.setenv(name, value)


def test_the_deny_patterns_are_the_documented_ones() -> None:
    assert gate_checks.ENV_DENY == (
        "AWS_*",
        "AZURE_*",
        "GOOGLE_APPLICATION_CREDENTIALS",
        "GCP_*",
        "NPM_TOKEN",
        "NODE_AUTH_TOKEN",
        "GITHUB_TOKEN",
        "GH_TOKEN",
        "GITLAB_TOKEN",
        "VERCEL_TOKEN",
        "NETLIFY_AUTH_TOKEN",
        "SSH_AUTH_SOCK",
        "*_API_KEY",
        "*_SECRET",
        "*_SECRET_KEY",
        "*_TOKEN",
        "*_PASSWORD",
        "DATABASE_URL",
    )


@pytest.mark.parametrize("name", DENIED)
def test_a_variable_that_matches_a_deny_pattern_is_scrubbed(name: str) -> None:
    assert gate_checks.scrubbed({name: "value", "PATH": "/bin"}, ()) == [name]


@pytest.mark.parametrize("pattern", gate_checks.ENV_DENY)
def test_every_deny_pattern_scrubs_a_variable_of_its_own(pattern: str) -> None:
    name = pattern.replace("*", "EXAMPLE")

    assert gate_checks.scrubbed({name: "value"}, ()) == [name]


@pytest.mark.parametrize("name", PASSED_ON)
def test_a_variable_that_matches_no_deny_pattern_is_passed_on(name: str) -> None:
    assert gate_checks.scrubbed({name: "value"}, ()) == []


def test_scrubbed_names_are_sorted_and_keep_names_are_exact() -> None:
    environ = {"NPM_TOKEN": "a", "AWS_REGION": "b", "GH_TOKEN": "c", "HOME": "/home"}

    assert gate_checks.scrubbed(environ, ()) == ["AWS_REGION", "GH_TOKEN", "NPM_TOKEN"]
    assert gate_checks.scrubbed(environ, ("NPM_TOKEN", "HOME")) == ["AWS_REGION", "GH_TOKEN"]
    assert gate_checks.scrubbed(environ, ("*_TOKEN", "AWS_*", "npm_token")) == [
        "AWS_REGION",
        "GH_TOKEN",
        "NPM_TOKEN",
    ]


def test_the_child_environment_is_this_one_without_the_scrubbed_names(
    monkeypatch: pytest.MonkeyPatch, secrets: None
) -> None:
    monkeypatch.setenv("PLAIN_SETTING", "plain")

    found = gate_checks.child_env(("KEPT_TOKEN",))

    assert not set(SECRETS) & set(found)
    assert found["KEPT_TOKEN"] == "kept-example"
    assert found["PLAIN_SETTING"] == "plain"
    assert found["PATH"] == os.environ["PATH"]
    assert set(found) == set(os.environ) - set(SECRETS)
    assert "KEPT_TOKEN" not in gate_checks.child_env(())


def test_both_shell_helpers_run_the_command_in_the_child_environment(
    tmp_path: Path, secrets: None
) -> None:
    show = 'echo "${GITHUB_TOKEN:-gone} ${X_API_KEY:-gone} ${KEPT_TOKEN:-gone} ${HOME:+home}"'

    kept = gate_checks.run_shell(show, tmp_path, ("KEPT_TOKEN",)).output
    apart = gate_checks.run_shell_apart(show, tmp_path, ("KEPT_TOKEN",)).stdout
    dropped = gate_checks.run_shell(show, tmp_path, ()).output

    assert kept == apart == "gone gone kept-example home\n"
    assert dropped == "gone gone gone home\n"


def log_line(log: Path, tag: str) -> str:
    return f"{ENV} {shlex.quote(str(log))} {tag}"


def records(log: Path) -> list[dict[str, object]]:
    return [json.loads(line) for line in lines(log)]


SCENARIO = "  Scenario: S1 — adds the prices\n    Then the total is the sum\n"
SPEC = "src/cart.spec.ts"


def test_no_command_of_the_gate_gets_a_credential_and_env_keep_passes_one_on(
    js_repo: Repo, run_cli: RunCli, tmp_path_factory: pytest.TempPathFactory, secrets: None
) -> None:
    log = tmp_path_factory.mktemp("log") / "env.jsonl"
    alone = f"{log_line(log, 'scenario')}; {RUNNER} {{out}} {{tests}}"
    commands = {
        "lint": log_line(log, "lint"),
        "types": log_line(log, "types"),
        "coverage": f"{log_line(log, 'test')}; {RUNNER} {{out}} {SPEC} src/flaky.spec.ts",
        "audit": f"{log_line(log, 'audit')}; echo '{{\"vulnerabilities\": {{}}}}'",
        "scenarioTest": alone,
    }
    linter = f"{log_line(log, 'rules')}; echo '[]' #"
    publish(
        js_repo,
        {
            **settings(commands=commands, linters={"eslint": linter}, envKeep=["KEPT_TOKEN"]),
            "src/flaky.spec.ts": "// alone S9 stands on its own\n",
        },
    )
    story(
        js_repo,
        {
            SPEC: "// test S1 adds the prices | src/cart.ts | reduce\n",
            "src/cart.ts": "export const total = (prices) => prices.reduce((a, b) => a + b, 0);\n",
            "package.json": '{"name": "shop", "dependencies": {"left-pad": "1.3.0"}}\n',
        },
    )
    approve(js_repo, items=["new-dep:left-pad"])
    write_plan(js_repo, plan_text(SCENARIO, [SPEC], ["src/cart.ts"]))

    for check in ("lint", "rules", "types", "test", "deps-audit", "scenarios"):
        only(run_cli, js_repo, check)

    found = records(log)
    assert {str(record["tag"]) for record in found} == {
        "lint",
        "rules",
        "types",
        "test",
        "audit",
        "scenario",
    }
    places = {(str(record["tag"]), record["cwd"] == str(js_repo.root)) for record in found}
    assert {("types", False), ("types", True), ("scenario", False), ("scenario", True)} <= places
    assert len([record for record in found if record["tag"] == "scenario"]) == 3
    for record in found:
        env = cast(dict[str, str], record["env"])
        assert not set(SECRETS) & set(env), record["tag"]
        assert env["KEPT_TOKEN"] == "kept-example"
        assert env["PATH"] == os.environ["PATH"]
        assert env["HOME"] == os.environ["HOME"]


def test_only_json_says_how_many_variables_were_scrubbed(
    js_repo: Repo, run_cli: RunCli, secrets: None
) -> None:
    publish(js_repo, settings(commands={"lint": "true"}))
    story(js_repo, {"src/cart.ts": "export const total = 1;\n"})

    plain = only(run_cli, js_repo, "lint")
    as_json = only(run_cli, js_repo, "lint", "--json")
    js_repo.write(".gauntlet.json", json.dumps({"envKeep": ["KEPT_TOKEN", "GITHUB_TOKEN"]}))
    kept = only(run_cli, js_repo, "lint", "--json")

    assert plain.out == "PASS lint: true\n"
    assert "scrub" not in (plain.out + plain.err).lower()
    assert json.loads(as_json.out)["envScrubbed"] == 4
    assert json.loads(kept.out)["envScrubbed"] == 2


def test_the_question_whether_sg_is_ast_grep_is_asked_without_credentials(
    bin_dir: Path, tmp_path: Path, secrets: None
) -> None:
    seen = tmp_path / "seen.txt"
    add_script(
        bin_dir,
        "sg",
        f'echo "${{GITHUB_TOKEN:-gone}} ${{HOME:+home}}" > {shlex.quote(str(seen))}\n'
        'echo "ast-grep 0.39.0"',
    )

    assert linters.ast_grep_binary() == "sg"
    assert seen.read_text(encoding="utf-8") == "gone home\n"


def test_the_cached_baseline_is_measured_again_when_env_keep_changes() -> None:
    kept = Config(env_keep=("NPM_TOKEN",))

    assert baseline.config_hash(kept) != baseline.config_hash(Config())
    assert baseline.config_hash(kept) == baseline.config_hash(Config(env_keep=("NPM_TOKEN",)))
