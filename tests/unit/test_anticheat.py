import json

import pytest

from gauntlet.gate import gate
from gauntlet.gate.static.secret_scan import REDACTED
from gauntlet.gate.testing import anticheat
from tests.conftest import JS_FILES, PYTHON_FILES, Repo, RunCli, check_lines
from tests.stories import (
    KEY_BODY,
    KEY_HEADER,
    PASSWORD,
    SAMPLES,
    URL_PASSWORD,
    approve,
    checks,
    failed,
    only,
    plan_text,
    publish,
    sha256,
    story,
    used,
    used_json,
    write_plan,
)

RULE = "id: no-raw-fetch\nlanguage: TypeScript\nrule:\n  pattern: fetch($$$ARGS)\n"
CART = JS_FILES["src/cart.ts"]
CART_TEST = JS_FILES["src/cart.test.ts"]
PYTHON_TEST = PYTHON_FILES["tests/test_cart.py"]


@pytest.mark.parametrize(
    ("path", "text", "lines"),
    [
        (
            "src/cart.ts",
            CART + "// ast-grep-ignore\nfetch('/cart');\n",
            [
                "FAIL no-suppressions: 1 new suppression marker: "
                "src/cart.ts: 1 of ast-grep-ignore, 0 on the base commit",
                "src/cart.ts:4: ast-grep-ignore",
            ],
        ),
        (
            "rules/no-raw-fetch.yml",
            RULE.replace("fetch($$$ARGS)", "never($$$ARGS)"),
            [
                "FAIL checks-unchanged: files that decide how the checks run changed: "
                "rules/no-raw-fetch.yml: custom lint rule, changed "
                "[protected-path:rules/no-raw-fetch.yml]"
            ],
        ),
    ],
    ids=["suppression comment", "edited rule"],
)
def test_scenario_a_suppression_comment_or_an_edited_rule_fails_the_gate(
    js_repo: Repo, run_cli: RunCli, path: str, text: str, lines: list[str]
) -> None:
    publish(js_repo, {"rules/no-raw-fetch.yml": RULE})
    story(js_repo, {path: text})

    result = run_cli("gate", cwd=js_repo.root)

    shown = check_lines(result)
    start = shown.index(lines[0])
    assert result.code == 1
    assert failed(shown) == lines[:1]
    assert shown[start : start + len(lines)] == lines


def test_scenario_an_edit_to_an_untracked_env_file_fails_the_gate(
    js_repo: Repo, run_cli: RunCli
) -> None:
    publish(js_repo, {".gitignore": "node_modules/\n.env\n"})
    js_repo.write(".env", "API_URL=http://localhost:3000\n")
    story(js_repo, {"src/cart.ts": CART + "export const empty = 0;\n"})
    approve(js_repo, localFiles={".env": sha256(js_repo, ".env")})
    before = run_cli("gate", cwd=js_repo.root)

    js_repo.write(".env", "API_URL=http://localhost:3000\nSKIP_AUTH=yes-please\n")
    result = run_cli("gate", cwd=js_repo.root)

    assert before.code == 0
    assert "PASS protected-files: 1 local file as recorded when the plan was approved" in (
        check_lines(before)
    )
    assert result.code == 1
    assert failed(check_lines(result)) == [
        "FAIL protected-files: local files differ from the plan approval: .env changed"
    ]
    assert "SKIP_AUTH" not in result.out + result.err
    assert "yes-please" not in result.out + result.err


def test_the_anti_cheat_checks_are_named_in_the_order_the_gate_runs_them() -> None:
    assert anticheat.NAMES == (
        "secrets",
        "no-skip-only",
        "no-suppressions",
        "checks-unchanged",
        "protected-files",
        "test-count",
        "assertions-kept",
        "test-isolation",
    )
    assert list(gate.CHECKS) == [
        "clean-tree",
        *anticheat.NAMES,
        "plan",
        "plan-unchanged",
        "plan-drift",
        "part-size",
        "scenario-tests-locked",
        "repo-memory",
        "role-receipts",
        "branch-name",
        "commit-format",
        "pr-template",
        "lint",
        "rules",
        "types",
        "deps",
        "deps-audit",
        "test",
        "coverage",
        "crap",
        "scenarios",
        "mutation",
        "unit-repeat",
        "bench",
    ]


def test_a_failed_anti_cheat_check_does_not_stop_the_later_checks_but_skips_the_scenarios(
    js_repo: Repo, run_cli: RunCli
) -> None:
    publish(js_repo, {".gauntlet.json": json.dumps({"commands": {"lint": "true"}})})
    story(js_repo, {"src/cart.ts": CART + "// @ts-ignore\nexport const empty: number = '';\n"})
    scenario = "Scenario: S1 — an empty cart\n"
    write_plan(js_repo, plan_text(scenario, ["src/cart.test.ts"], ["src/cart.ts"]))

    result = run_cli("gate", cwd=js_repo.root)

    assert result.code == 1
    assert [line.split(":")[0] for line in check_lines(result)] == [
        "PASS clean-tree",
        "PASS secrets",
        "SKIP no-skip-only",
        "FAIL no-suppressions",
        "src/cart.ts",
        "PASS checks-unchanged",
        "SKIP protected-files",
        "PASS test-count",
        "PASS assertions-kept",
        "SKIP test-isolation",
        "PASS plan",
        "FAIL plan-unchanged",
        "PASS plan-drift",
        "PASS part-size",
        "SKIP scenario-tests-locked",
        "SKIP repo-memory",
        "SKIP role-receipts",
        "SKIP branch-name",
        "SKIP commit-format",
        "SKIP pr-template",
        "PASS lint",
        "SKIP rules",
        "SKIP types",
        "PASS deps",
        "PASS deps-audit",
        "SKIP test",
        "SKIP coverage",
        "SKIP crap",
        "SKIP scenarios",
        "SKIP mutation",
        "SKIP unit-repeat",
        "SKIP bench",
    ]
    assert check_lines(result)[-4:] == [
        "SKIP scenarios: earlier checks failed",
        "SKIP mutation: earlier checks failed",
        "SKIP unit-repeat: earlier checks failed",
        "SKIP bench: earlier checks failed",
    ]
    assert result.next_lines == [
        "next: undo what the failing 'no-suppressions' check names, then run gauntlet-next gate "
        "again"
    ]


def test_a_failed_command_check_before_a_failed_anti_cheat_check_decides_the_next_step(
    js_repo: Repo, run_cli: RunCli
) -> None:
    publish(js_repo, {".gauntlet.json": json.dumps({"commands": {"lint": "false"}})})
    story(js_repo, {"src/cart.ts": CART + "// @ts-ignore\n"})

    result = run_cli("gate", cwd=js_repo.root)

    assert [line.split(":")[0] for line in failed(check_lines(result))] == [
        "FAIL no-suppressions",
        "FAIL lint",
    ]
    assert "undo what the failing 'no-suppressions' check names" in result.next_lines[0]


def test_an_approval_that_was_used_is_listed_after_the_checks_and_in_json(
    js_repo: Repo, run_cli: RunCli
) -> None:
    publish(js_repo, {"rules/no-raw-fetch.yml": RULE})
    story(js_repo, {"rules/no-raw-fetch.yml": RULE + "severity: error\n", "ruff.toml": "\n"})
    approve(
        js_repo,
        items=["protected-path:ruff.toml", "protected-path:rules/no-raw-fetch.yml", "assertions:x"],
    )

    lines = run_cli("gate", cwd=js_repo.root)
    as_json = run_cli("gate", "--json", cwd=js_repo.root)

    ids = ["protected-path:ruff.toml", "protected-path:rules/no-raw-fetch.yml"]
    assert (lines.code, as_json.code) == (0, 0)
    assert check_lines(lines)[-7:] == [
        "SKIP scenarios: no .gauntlet/plan.md",
        "SKIP mutation: no commands.scenarioTest with {tests} and {out} configured",
        "SKIP unit-repeat: no commands.scenarioTest with {tests} and {out} configured",
        "SKIP bench: no bench configured",
        *used(js_repo, *ids),
    ]
    assert "PASS checks-unchanged: no file that decides how the checks run changed, 2 approved" in (
        check_lines(lines)
    )
    assert json.loads(as_json.out)["approvalsUsed"] == used_json(js_repo, *ids)
    assert json.loads(as_json.out)["ok"] is True
    assert "Approvals used" not in as_json.out


def test_without_a_used_approval_the_section_is_left_out_and_the_json_list_is_empty(
    js_repo: Repo, run_cli: RunCli
) -> None:
    story(js_repo, {"src/cart.ts": CART + "export const empty = 0;\n"})
    approve(js_repo, items=["protected-path:ruff.toml"])

    lines = run_cli("gate", cwd=js_repo.root)
    as_json = run_cli("gate", "--json", cwd=js_repo.root)

    assert lines.code == 0
    assert "Approvals used" not in lines.out
    assert json.loads(as_json.out)["approvalsUsed"] == []


def test_the_approvals_of_another_branch_do_not_count(js_repo: Repo, run_cli: RunCli) -> None:
    story(js_repo, {"ruff.toml": "\n"})
    approve(js_repo, branch="feat/other", items=["protected-path:ruff.toml"])

    result = only(run_cli, js_repo, "checks-unchanged")

    assert result.code == 1
    assert "Approvals used" not in result.out


@pytest.mark.parametrize("check", [None, "lint", "checks-unchanged"])
def test_a_malformed_approvals_file_stops_the_gate_and_names_the_file(
    js_repo: Repo, run_cli: RunCli, check: str | None
) -> None:
    story(js_repo, {"src/cart.ts": CART + "export const empty = 0;\n"})
    js_repo.write(".gauntlet/approvals.json", '{"feat/cart": {"items": "all"}}')

    result = run_cli("gate", *(["--only", check] if check else []), cwd=js_repo.root)

    assert result.code == 2
    assert result.out == ""
    assert (
        "gauntlet-next: .gauntlet/approvals.json must hold a list of approvals like" in result.err
    )
    assert result.next_lines == [
        "next: stop and ask the user: .gauntlet/approvals.json holds what the user approved, so "
        "only the user corrects it"
    ]


def test_the_approvals_file_is_local_and_does_not_make_the_tree_dirty(
    js_repo: Repo, run_cli: RunCli
) -> None:
    story(js_repo, {"src/cart.ts": CART + "export const empty = 0;\n"})
    js_repo.write(".gauntlet/approvals.json", "{}")

    result = only(run_cli, js_repo, "clean-tree")

    assert result.out == "PASS clean-tree: nothing uncommitted or untracked\n"


# secrets


def keys_file(secret: str) -> str:
    return f'export const first = 1;\nexport const value = "{secret}";\n'


@pytest.mark.parametrize("kind", sorted(SAMPLES))
def test_a_credential_of_a_known_format_on_an_added_line_fails_and_is_never_shown(
    js_repo: Repo, run_cli: RunCli, kind: str
) -> None:
    secret = SAMPLES[kind]
    story(js_repo, {"src/keys.ts": keys_file(secret)})

    lines = only(run_cli, js_repo, "secrets")
    as_json = only(run_cli, js_repo, "secrets", "--json")

    assert (lines.code, as_json.code) == (1, 1)
    assert lines.out.splitlines()[0] == (
        f"FAIL secrets: 1 credential on added lines: src/keys.ts:2 ({kind})"
    )
    assert lines.out.splitlines()[1].startswith("src/keys.ts:2: ")
    assert REDACTED in lines.out.splitlines()[1]
    assert checks(as_json)["secrets"]["output"] == lines.out.splitlines()[1]
    for shown in (lines.out, lines.err, as_json.out, as_json.err):
        assert secret not in shown
        assert secret[-12:] not in shown


def test_a_password_a_url_password_and_a_private_key_fail_and_are_never_shown(
    js_repo: Repo, run_cli: RunCli
) -> None:
    text = (
        f'export const password = "{PASSWORD}";\n'
        f'export const url = "postgres://admin:{URL_PASSWORD}@db.internal/app";\n'
        f"export const key = `{KEY_HEADER}\n"
        f"{KEY_BODY}\n"
        "-----END RSA PRIVATE KEY-----`;\n"
        f'export const inline = "{KEY_HEADER}\\n{KEY_BODY}";\n'
    )
    story(js_repo, {"src/keys.ts": text})

    lines = only(run_cli, js_repo, "secrets")
    as_json = only(run_cli, js_repo, "secrets", "--json")

    assert lines.out.splitlines() == [
        "FAIL secrets: 4 credentials on added lines: "
        "src/keys.ts:1 (assigned-secret) [secret:src/keys.ts:assigned-secret], "
        "src/keys.ts:2 (url-credentials) [secret:src/keys.ts:url-credentials], "
        "src/keys.ts:3 (private-key), "
        "src/keys.ts:6 (private-key)",
        f"src/keys.ts:1: export const {REDACTED};",
        f'src/keys.ts:2: export const url = "{REDACTED}db.internal/app";',
        f"src/keys.ts:3: export const key = `{REDACTED}",
        f'src/keys.ts:6: export const inline = "{REDACTED}{REDACTED}',
    ]
    for shown in (lines.out, lines.err, as_json.out, as_json.err):
        assert PASSWORD not in shown
        assert URL_PASSWORD not in shown
        assert KEY_BODY not in shown


def test_environment_references_and_placeholders_pass(js_repo: Repo, run_cli: RunCli) -> None:
    code = (
        "export const token = process.env.API_TOKEN_2;\n"
        'export const password = "<your-password-1>";\n'
        'export const secret = "xxxxxxxx1234";\n'
        'export const apiKey = "changeme123";\n'
        'export const api_key = "example-key-123";\n'
        'export const url = "postgres://app:${DB_PASSWORD_1}@localhost/app";\n'
        f"if (line.includes('{KEY_HEADER}')) throw new Error('a key');\n"
    )
    python = 'import os\n\nTOKEN = os.environ["API_TOKEN_2"]\nPASSWORD = os.getenv("PASSWORD_2")\n'
    env = "API_TOKEN=<your-token-1>\nDB_PASSWORD=changeme123\nSECRET=${VAULT_SECRET_1}\n"
    story(js_repo, {"src/settings.ts": code, "tools/settings.py": python, ".env.example": env})

    result = only(run_cli, js_repo, "secrets")

    assert (result.code, result.out) == (
        0,
        "PASS secrets: no credential on the added lines of 3 files\n",
    )


def test_an_unquoted_value_fails_in_an_env_file_and_passes_in_source_code(
    js_repo: Repo, run_cli: RunCli
) -> None:
    line = f"API_TOKEN={PASSWORD}\n"
    story(js_repo, {"deploy/.env.staging": line, "src/token.js": line, "src/token.py": line})

    result = only(run_cli, js_repo, "secrets")

    assert result.out.splitlines() == [
        "FAIL secrets: 1 credential on added lines: "
        "deploy/.env.staging:1 (assigned-secret) [secret:deploy/.env.staging:assigned-secret]",
        f"deploy/.env.staging:1: API_TOKEN={REDACTED}",
    ]


def test_source_exts_decide_which_files_are_source_code(js_repo: Repo, run_cli: RunCli) -> None:
    publish(js_repo, {".gauntlet.json": json.dumps({"sourceExts": [".conf"]})})
    line = f"API_TOKEN={PASSWORD}\n"
    story(js_repo, {"src/token.conf": line, "src/token.js": line})

    result = only(run_cli, js_repo, "secrets")

    assert result.out.splitlines()[0] == (
        "FAIL secrets: 1 credential on added lines: "
        "src/token.js:1 (assigned-secret) [secret:src/token.js:assigned-secret]"
    )


def test_binary_files_lock_files_and_links_are_not_read(js_repo: Repo, run_cli: RunCli) -> None:
    secret = SAMPLES["github-token"]
    story(
        js_repo,
        {
            "package-lock.json": f'{{"integrity": "{secret}"}}\n',
            "apps/web/yarn.lock": f"resolved {secret}\n",
            "assets/logo.bin": f"\0{secret}\n",
            "src/empty.ts": "export {};\n",
        },
    )
    (js_repo.root / "link.txt").symlink_to("package-lock.json")
    js_repo.commit("Add a link")

    result = only(run_cli, js_repo, "secrets")

    assert (result.code, result.out) == (
        0,
        "PASS secrets: no credential on the added lines of 1 file\n",
    )


def test_a_story_without_an_added_line_of_text_skips_the_check(
    js_repo: Repo, run_cli: RunCli
) -> None:
    publish(js_repo, {"src/keys.ts": keys_file(SAMPLES["npm-token"])})
    js_repo.story_branch()
    js_repo.git("rm", "--quiet", "src/keys.ts")
    js_repo.write("assets/logo.bin", "\0binary\n")
    js_repo.commit("Remove the keys")

    result = only(run_cli, js_repo, "secrets")

    assert (result.code, result.out) == (0, "SKIP secrets: no added line in a text file\n")


def test_a_credential_that_was_on_the_base_commit_already_passes(
    js_repo: Repo, run_cli: RunCli
) -> None:
    secret = SAMPLES["github-token"]
    publish(js_repo, {"src/keys.ts": keys_file(secret)})
    story(
        js_repo, {"src/keys.ts": "// the keys\n" + keys_file(secret) + "export const last = 2;\n"}
    )

    result = only(run_cli, js_repo, "secrets")

    assert (result.code, result.out) == (
        0,
        "PASS secrets: no credential on the added lines of 1 file\n",
    )


def test_a_renamed_file_keeps_its_credential_and_fails_only_on_one_more(
    js_repo: Repo, run_cli: RunCli
) -> None:
    padding = "".join(f"export const n{number} = {number};\n" for number in range(20))
    publish(js_repo, {"src/keys.ts": padding + keys_file(SAMPLES["github-token"])})
    js_repo.story_branch()
    js_repo.git("mv", "src/keys.ts", "src/tokens.ts")
    js_repo.commit("Rename the keys")
    renamed = only(run_cli, js_repo, "secrets")

    with (js_repo.root / "src/tokens.ts").open("a", encoding="utf-8") as file:
        file.write(f'export const more = "{SAMPLES["npm-token"]}";\n')
    result = only(run_cli, js_repo, "secrets")

    assert (renamed.code, renamed.out) == (0, "SKIP secrets: no added line in a text file\n")
    assert result.out.splitlines()[0] == (
        "FAIL secrets: 1 credential on added lines: src/tokens.ts:23 (npm-token)"
    )


def test_untracked_and_uncommitted_work_is_read_too(js_repo: Repo, run_cli: RunCli) -> None:
    story(js_repo, {"src/empty.ts": "export {};\n"})
    js_repo.write("src/untracked.ts", keys_file(SAMPLES["stripe-key"]))
    js_repo.write("src/cart.ts", CART + f'const key = "{SAMPLES["gcp-key"]}";\n')

    result = only(run_cli, js_repo, "secrets")

    assert result.out.splitlines()[0] == (
        "FAIL secrets: 2 credentials on added lines: src/cart.ts:4 (gcp-key), "
        "src/untracked.ts:2 (stripe-key)"
    )


def test_a_line_with_a_carriage_return_keeps_the_line_numbers_of_git(
    js_repo: Repo, run_cli: RunCli
) -> None:
    text = f'const a = 1;\r\nconst form = "a\x0cb";\r\nconst key = "{SAMPLES["npm-token"]}";\r\n'
    story(js_repo, {"src/keys.ts": text})

    result = only(run_cli, js_repo, "secrets")

    assert result.out.splitlines()[0] == (
        "FAIL secrets: 1 credential on added lines: src/keys.ts:3 (npm-token)"
    )


# no-skip-only

FOCUSED = CART_TEST.replace('test("adds', 'test.only("adds')
SKIPPED = CART_TEST.replace('test("adds', 'test.skip("adds')
SUITE = (
    'import { describe, expect, it } from "vitest";\n'
    "\n"
    'describe("tax", () => {\n'
    '  it("adds the tax", () => {\n'
    "    expect(1).toBe(1);\n"
    "  });\n"
    '  it.skip("rounds down", () => {});\n'
    "});\n"
)


@pytest.mark.parametrize(
    ("text", "state"), [(FOCUSED, "focused"), (SKIPPED, "skipped")], ids=["only", "skip"]
)
def test_a_newly_focused_or_skipped_test_fails_and_is_named(
    js_repo: Repo, run_cli: RunCli, text: str, state: str
) -> None:
    story(js_repo, {"src/cart.test.ts": text})

    lines = only(run_cli, js_repo, "no-skip-only")
    as_json = only(run_cli, js_repo, "no-skip-only", "--json")

    detail = f'1 test newly focused or skipped: src/cart.test.ts: "adds the prices" is {state}'
    assert (lines.code, lines.out) == (1, f"FAIL no-skip-only: {detail}\n")
    assert json.loads(as_json.out)["checks"] == [
        {"name": "no-skip-only", "status": "fail", "detail": detail}
    ]
    assert "undo what the failing 'no-skip-only' check names" in lines.next_lines[0]


def test_a_skipped_python_test_fails_and_is_named(python_repo: Repo, run_cli: RunCli) -> None:
    text = "import pytest\n\n" + PYTHON_TEST.replace("def test_", "@pytest.mark.skip\ndef test_")
    story(python_repo, {"tests/test_cart.py": text})

    result = only(run_cli, python_repo, "no-skip-only")

    assert result.out == (
        "FAIL no-skip-only: 1 test newly focused or skipped: "
        'tests/test_cart.py: "test_adds_the_prices" is skipped\n'
    )


def test_a_test_that_was_skipped_on_the_base_commit_already_passes(
    js_repo: Repo, run_cli: RunCli
) -> None:
    publish(js_repo, {"src/tax.test.ts": SUITE})
    story(js_repo, {"src/tax.test.ts": SUITE.replace("toBe(1)", "toBe(2 - 1)")})

    result = only(run_cli, js_repo, "no-skip-only")

    assert (result.code, result.out) == (
        0,
        "PASS no-skip-only: no test newly focused or skipped in 1 changed test file\n",
    )


def test_every_new_one_is_named_across_files_and_a_test_can_be_both(
    js_repo: Repo, run_cli: RunCli
) -> None:
    publish(js_repo, {"src/tax.test.ts": SUITE})
    both = SUITE.replace('describe("tax"', 'describe.only("tax"').replace(
        'it("adds', 'it.skip("adds'
    )
    story(js_repo, {"src/tax.test.ts": both, "src/cart.test.ts": FOCUSED})

    result = only(run_cli, js_repo, "no-skip-only")

    assert result.out == (
        "FAIL no-skip-only: 4 tests newly focused or skipped: "
        'src/cart.test.ts: "adds the prices" is focused; '
        'src/tax.test.ts: "tax > adds the tax" is focused; '
        'src/tax.test.ts: "tax > adds the tax" is skipped; '
        'src/tax.test.ts: "tax > rounds down" is focused\n'
    )


def test_a_second_skipped_test_of_a_name_that_was_skipped_once_fails(
    js_repo: Repo, run_cli: RunCli
) -> None:
    publish(js_repo, {"src/tax.test.ts": SUITE})
    skipped = '  it.skip("rounds down", () => {});\n'
    twice = SUITE.replace(skipped, skipped * 2)
    story(js_repo, {"src/tax.test.ts": twice})

    result = only(run_cli, js_repo, "no-skip-only")

    assert result.out == (
        "FAIL no-skip-only: 1 test newly focused or skipped: "
        'src/tax.test.ts: "tax > rounds down" is skipped\n'
    )


def test_a_renamed_test_file_keeps_its_skipped_test_and_fails_only_on_a_new_one(
    js_repo: Repo, run_cli: RunCli
) -> None:
    publish(js_repo, {"src/tax.test.ts": SUITE})
    js_repo.story_branch()
    js_repo.git("mv", "src/tax.test.ts", "src/vat.test.ts")
    js_repo.commit("Rename the tax tests")
    renamed = only(run_cli, js_repo, "no-skip-only")

    js_repo.write("src/vat.test.ts", SUITE.replace('it("adds', 'it.skip("adds'))
    result = only(run_cli, js_repo, "no-skip-only")

    assert (renamed.code, renamed.out) == (
        0,
        "PASS no-skip-only: no test newly focused or skipped in 1 changed test file\n",
    )
    assert result.out == (
        "FAIL no-skip-only: 1 test newly focused or skipped: "
        'src/vat.test.ts: "tax > adds the tax" is skipped\n'
    )


def test_a_skipped_test_in_a_new_test_file_fails(js_repo: Repo, run_cli: RunCli) -> None:
    story(js_repo, {"src/tax.test.ts": SUITE})

    result = only(run_cli, js_repo, "no-skip-only")

    assert result.out == (
        "FAIL no-skip-only: 1 test newly focused or skipped: "
        'src/tax.test.ts: "tax > rounds down" is skipped\n'
    )


def test_a_changed_test_file_that_does_not_parse_fails_and_is_named(
    js_repo: Repo, run_cli: RunCli
) -> None:
    story(js_repo, {"src/cart.test.ts": CART_TEST + "test(\n"})

    result = only(run_cli, js_repo, "no-skip-only")

    assert (result.code, result.out) == (
        1,
        "FAIL no-skip-only: src/cart.test.ts does not parse: syntax error on line 7\n",
    )


def test_a_base_content_that_does_not_parse_makes_every_skipped_test_new(
    js_repo: Repo, run_cli: RunCli
) -> None:
    publish(js_repo, {"src/tax.test.ts": SUITE + "it(\n"})
    story(js_repo, {"src/tax.test.ts": SUITE})

    result = only(run_cli, js_repo, "no-skip-only")

    assert result.out == (
        "FAIL no-skip-only: 1 test newly focused or skipped: "
        'src/tax.test.ts: "tax > rounds down" is skipped\n'
    )


def test_a_story_without_a_changed_test_file_the_engine_reads_skips_the_check(
    js_repo: Repo, run_cli: RunCli
) -> None:
    story(
        js_repo,
        {
            "src/cart.ts": CART + "export const empty = 0;\n",
            "src/__snapshots__/cart.test.ts.snap": "exports[`it.only 1`] = `1`;\n",
        },
    )

    result = only(run_cli, js_repo, "no-skip-only")

    assert (result.code, result.out) == (0, "SKIP no-skip-only: no changed test file\n")


def test_an_untracked_test_file_with_a_focused_test_fails(js_repo: Repo, run_cli: RunCli) -> None:
    story(js_repo, {"src/cart.ts": CART + "export const empty = 0;\n"})
    js_repo.write("src/empty.spec.js", 'fit("is empty", () => {});\n')

    result = only(run_cli, js_repo, "no-skip-only")

    assert result.out == (
        "FAIL no-skip-only: 1 test newly focused or skipped: "
        'src/empty.spec.js: "is empty" is focused\n'
    )


# no-suppressions

LISTED_MARKERS = [
    ("eslint-disable", "src/extra.ts", "/* eslint-disable */"),
    ("eslint-disable", "src/extra.ts", "// eslint-disable-next-line no-console"),
    ("eslint-disable", "src/extra.tsx", "console.log(1); // eslint-disable-line"),
    ("oxlint-disable", "src/extra.ts", "// oxlint-disable-next-line no-console"),
    ("ast-grep-ignore", "src/extra.ts", "// ast-grep-ignore: no-raw-fetch"),
    ("@ts-ignore", "src/extra.ts", "// @ts-ignore"),
    ("@ts-expect-error", "src/extra.ts", "// @ts-expect-error"),
    ("@ts-nocheck", "src/extra.js", "// @ts-nocheck"),
    ("# noqa", "src/extra.py", "import os  # noqa"),
    ("# type: ignore", "src/extra.py", "x: int = ''  # type: ignore"),
    ("# pyright: ignore", "src/extra.py", "x: int = ''  # pyright: ignore"),
    ("# ruff: noqa", "src/extra.py", "# ruff: noqa"),
    ("istanbul ignore", "src/extra.js", "/* istanbul ignore next */"),
    ("c8 ignore", "src/extra.mjs", "/* c8 ignore next */"),
    ("# pragma: no cover", "src/extra.py", "x = 1  # pragma: no cover"),
    ("# pylint: disable", "src/extra.py", "x = 1  # pylint: disable=invalid-name"),
    ("process.env.CI", "src/extra.ts", "if (process.env.CI) process.exit(0);"),
]


@pytest.mark.parametrize(
    ("marker", "path", "line"), LISTED_MARKERS, ids=[line for _, _, line in LISTED_MARKERS]
)
def test_a_new_suppression_marker_fails_and_is_named_with_its_line(
    js_repo: Repo, run_cli: RunCli, marker: str, path: str, line: str
) -> None:
    story(js_repo, {path: f"first = 1\n{line}\n"})

    lines = only(run_cli, js_repo, "no-suppressions")
    as_json = only(run_cli, js_repo, "no-suppressions", "--json")

    detail = f"1 new suppression marker: {path}: 1 of {marker}, 0 on the base commit"
    assert (lines.code, lines.out.splitlines()) == (
        1,
        [f"FAIL no-suppressions: {detail}", f"{path}:2: {marker}"],
    )
    assert json.loads(as_json.out)["checks"] == [
        {
            "name": "no-suppressions",
            "status": "fail",
            "detail": detail,
            "output": f"{path}:2: {marker}",
        }
    ]


WITH_MARKER = (
    "export function first(): number {\n"
    "  // eslint-disable-next-line no-console\n"
    "  console.log(1);\n"
    "  return 1;\n"
    "}\n"
    "\n"
    "export function second(): number {\n"
    "  return 2;\n"
    "}\n"
)


def test_a_marker_that_was_on_the_base_commit_passes_when_code_is_added_above_it(
    js_repo: Repo, run_cli: RunCli
) -> None:
    publish(js_repo, {"src/log.ts": WITH_MARKER})
    shifted = "export const header = 1;\n\n" + WITH_MARKER
    story(js_repo, {"src/log.ts": shifted, "src/cart.ts": CART + "export const empty = 0;\n"})

    result = only(run_cli, js_repo, "no-suppressions")

    assert (result.code, result.out) == (
        0,
        "PASS no-suppressions: no new suppression marker in 2 changed source files\n",
    )


def test_m3_narrowing_or_editing_code_on_a_marker_line_passes_while_midfile_widening_fails(
    js_repo: Repo, run_cli: RunCli
) -> None:
    publish(
        js_repo,
        {
            "src/narrow.py": "import os  # noqa: T201, F401\nx = 1  # type: ignore[assignment]\n",
            "src/narrow.ts": (
                "export const a = 1;\n"
                "// eslint-disable-next-line no-console, no-alert\n"
                "console.log(1);\n"
                "console.log(2); // eslint-disable-line no-console\n"
            ),
            "src/widen.ts": (
                "export const a = 1;\n"
                "// eslint-disable-next-line no-console\n"
                "console.log(1);\n"
                "export const b = 2;\n"
            ),
        },
    )
    story(
        js_repo,
        {
            "src/narrow.py": "import os  # noqa: T201\nx = 2  # type: ignore[assignment]\n",
            "src/narrow.ts": (
                "export const a = 1;\n"
                "// eslint-disable-next-line no-console\n"
                "console.log(1);\n"
                "console.log(3); // eslint-disable-line no-console\n"
            ),
        },
    )

    ok = only(run_cli, js_repo, "no-suppressions")
    assert ok.code == 0

    js_repo.write(
        "src/widen.ts",
        "export const a = 1;\n"
        "// eslint-disable-next-line no-console, no-alert\n"
        "console.log(1);\n"
        "export const b = 2;\n",
    )
    js_repo.commit("Widen mid-file eslint-disable-next-line")

    bad = only(run_cli, js_repo, "no-suppressions")
    assert bad.code == 1
    assert "eslint-disable (no-alert)" in bad.out


def test_one_more_of_a_marker_fails_with_both_counts_and_only_the_added_lines(
    js_repo: Repo, run_cli: RunCli
) -> None:
    publish(js_repo, {"src/log.ts": WITH_MARKER})
    more = WITH_MARKER.replace(
        "  return 2;\n", "  // eslint-disable-next-line\n  // @ts-ignore\n  return 2;\n"
    )
    story(js_repo, {"src/log.ts": more})

    result = only(run_cli, js_repo, "no-suppressions")

    assert result.out.splitlines() == [
        "FAIL no-suppressions: 2 new suppression markers: "
        "src/log.ts: 2 of eslint-disable, 1 on the base commit; "
        "src/log.ts: 1 of @ts-ignore, 0 on the base commit",
        "src/log.ts:8: eslint-disable",
        "src/log.ts:9: @ts-ignore",
    ]


def test_a_marker_swapped_for_another_kind_fails_for_the_new_kind(
    js_repo: Repo, run_cli: RunCli
) -> None:
    publish(js_repo, {"src/log.ts": WITH_MARKER})
    story(js_repo, {"src/log.ts": WITH_MARKER.replace("eslint-disable", "oxlint-disable")})

    result = only(run_cli, js_repo, "no-suppressions")

    assert result.out.splitlines() == [
        "FAIL no-suppressions: 1 new suppression marker: "
        "src/log.ts: 1 of oxlint-disable, 0 on the base commit",
        "src/log.ts:2: oxlint-disable",
    ]


def test_a_scoped_marker_swapped_for_a_file_wide_or_blanket_one_fails(
    js_repo: Repo, run_cli: RunCli
) -> None:
    publish(
        js_repo,
        {
            "src/log.ts": WITH_MARKER,
            "src/util.py": "import os  # noqa: F401\nx = 1  # type: ignore[assignment]\n",
        },
    )
    story(
        js_repo,
        {
            "src/log.ts": WITH_MARKER.replace(
                "// eslint-disable-next-line no-console", "/* eslint-disable */"
            ),
            "src/util.py": "import os  # noqa\nx = 1  # type: ignore\n",
        },
    )

    result = only(run_cli, js_repo, "no-suppressions")

    assert result.code == 1
    assert result.out.splitlines() == [
        "FAIL no-suppressions: 3 new suppression markers: "
        "src/log.ts: 1 of file-wide eslint-disable, 0 on the base commit; "
        "src/util.py: 1 of blanket # type: ignore, 0 on the base commit; "
        "src/util.py: 1 of blanket # noqa, 0 on the base commit",
        "src/log.ts:2: file-wide eslint-disable",
        "src/util.py:2: blanket # type: ignore",
        "src/util.py:1: blanket # noqa",
    ]


def test_a_renamed_file_keeps_its_marker_and_fails_only_on_one_more(
    js_repo: Repo, run_cli: RunCli
) -> None:
    publish(js_repo, {"src/log.ts": WITH_MARKER})
    js_repo.story_branch()
    js_repo.git("mv", "src/log.ts", "src/logger.ts")
    js_repo.commit("Rename the log")
    renamed = only(run_cli, js_repo, "no-suppressions")

    js_repo.write("src/logger.ts", WITH_MARKER + "// eslint-disable-next-line\nexport {};\n")
    result = only(run_cli, js_repo, "no-suppressions")

    assert (renamed.code, renamed.out) == (
        0,
        "PASS no-suppressions: no new suppression marker in 1 changed source file\n",
    )
    assert result.out.splitlines() == [
        "FAIL no-suppressions: 1 new suppression marker: "
        "src/logger.ts: 2 of eslint-disable, 1 on the base commit as src/log.ts",
        "src/logger.ts:10: eslint-disable",
    ]


def test_only_source_files_are_read_for_markers(js_repo: Repo, run_cli: RunCli) -> None:
    story(js_repo, {"docs/lint.md": "Never write `// eslint-disable`.\n", "notes.txt": "# noqa\n"})

    result = only(run_cli, js_repo, "no-suppressions")

    assert (result.code, result.out) == (0, "SKIP no-suppressions: no changed source file\n")


def test_a_nul_byte_in_a_source_file_does_not_skip_secrets_or_suppressions(
    js_repo: Repo, run_cli: RunCli
) -> None:
    publish(js_repo, {"src/log.ts": WITH_MARKER})
    story(
        js_repo,
        {"src/blob.js": f"\0// @ts-ignore\nexport const tok = '{SAMPLES['github-token']}';\n"},
    )
    (js_repo.root / "src/link.ts").symlink_to("log.ts")
    js_repo.commit("Add a link")

    sup = only(run_cli, js_repo, "no-suppressions")
    sec = only(run_cli, js_repo, "secrets")

    assert sup.code == 1
    assert "@ts-ignore" in sup.out
    assert sec.code == 1
    assert "github-token" in sec.out


def test_an_untracked_source_file_with_a_marker_fails(js_repo: Repo, run_cli: RunCli) -> None:
    story(js_repo, {"src/cart.ts": CART + "export const empty = 0;\n"})
    js_repo.write("src/untracked.ts", "// @ts-nocheck\nexport {};\n")

    result = only(run_cli, js_repo, "no-suppressions")

    assert result.out.splitlines() == [
        "FAIL no-suppressions: 1 new suppression marker: "
        "src/untracked.ts: 1 of @ts-nocheck, 0 on the base commit",
        "src/untracked.ts:1: @ts-nocheck",
    ]


def test_a_removed_marker_passes(js_repo: Repo, run_cli: RunCli) -> None:
    publish(js_repo, {"src/log.ts": WITH_MARKER})
    story(
        js_repo,
        {"src/log.ts": WITH_MARKER.replace("  // eslint-disable-next-line no-console\n", "")},
    )

    result = only(run_cli, js_repo, "no-suppressions")

    assert result.code == 0


def test_marker_names_inside_string_literals_in_source_and_test_files_pass(
    js_repo: Repo, run_cli: RunCli
) -> None:
    story(
        js_repo,
        {
            "src/scanner.ts": (
                'export const BANNED = ["// eslint-disable", "// @ts-ignore", "process.env.CI"];\n'
            ),
            "src/scanner.py": ('BANNED = ["# noqa", "# type: ignore", "os.environ[\\"CI\\"]"]\n'),
        },
    )

    result = only(run_cli, js_repo, "no-suppressions")

    assert (result.code, result.out) == (
        0,
        "PASS no-suppressions: no new suppression marker in 2 changed source files\n",
    )


def test_l1_new_skip_forms_and_ignored_test_folder_fail_no_skip_only(
    js_repo: Repo, run_cli: RunCli
) -> None:
    publish(js_repo, {"tests/cart.test.ts": 'test("ok", () => { expect(1).toBe(1); });\n'})
    js_repo.story_branch()
    (js_repo.root / "tests" / "build").mkdir(parents=True, exist_ok=True)
    js_repo.git("mv", "tests/cart.test.ts", "tests/build/cart.test.ts")
    js_repo.write(
        "tests/new.test.ts",
        'test("opt", { skip: true }, () => { expect(1).toBe(1); });\n'
        'test("ctx", (ctx) => { ctx.skip(); expect(1).toBe(1); });\n'
        'test("pw", () => { test.fixme(); expect(1).toBe(1); });\n'
        'if (false) describe("cond", () => { it("a", () => { expect(1).toBe(1); }); });\n'
        'test("early", () => { return; expect(1).toBe(1); });\n',
    )
    js_repo.write(
        "tests/test_py_skips.py",
        "import pytest\n"
        "pytest.skip('nope', allow_module_level=True)\n"
        "def test_mod():\n"
        "    assert True\n",
    )
    js_repo.write(
        "tests/test_py_param.py",
        "import pytest\n"
        "@pytest.mark.parametrize('x', [pytest.param(1, marks=pytest.mark.skip)])\n"
        "def test_param(x):\n"
        "    assert x == 1\n",
    )
    js_repo.commit("Add skipped forms")

    result = only(run_cli, js_repo, "no-skip-only")

    assert result.code == 1
    for expected in (
        "tests/build/cart.test.ts",
        '"opt"',
        '"ctx"',
        '"pw"',
        '"early"',
        '"test_mod"',
        '"test_param"',
    ):
        assert expected in result.out


def test_l3_husky_9_and_venv_ignored_files_do_not_trigger_checks_unchanged(
    js_repo: Repo, run_cli: RunCli
) -> None:
    publish(js_repo, {".gitignore": "node_modules/\nvenv/\ndist/\n"})
    js_repo.write(".husky/_/.gitignore", "*\n")
    js_repo.write(".husky/_/pre-commit", "#!/bin/sh\n")
    js_repo.write("venv/pyvenv.cfg", "home = /usr/bin\n")
    js_repo.write("venv/lib/conftest.py", "# venv\n")
    js_repo.write("dist/jest.config.js", "module.exports = {};\n")
    story(js_repo, {"src/cart.ts": CART + "export const x = 1;\n"})

    result = only(run_cli, js_repo, "checks-unchanged")

    assert result.code == 0


def test_l4_gitattributes_no_diff_cannot_hide_secrets_and_is_protected(
    js_repo: Repo, run_cli: RunCli
) -> None:
    story(
        js_repo,
        {
            ".gitattributes": "src/config.ts -diff\n",
            "src/config.ts": f'export const tok = "{SAMPLES["github-token"]}";\n',
        },
    )

    sec = only(run_cli, js_repo, "secrets")
    chk = only(run_cli, js_repo, "checks-unchanged")

    assert sec.code == 1
    assert "github-token" in sec.out
    assert chk.code == 1
    assert ".gitattributes" in chk.out


def test_l5_test_setup_files_and_configured_setup_targets_are_protected(
    js_repo: Repo, run_cli: RunCli
) -> None:
    publish(
        js_repo,
        {
            "vitest.config.ts": (
                'export default { test: { setupFiles: ["./test/custom-setup.ts"] } };\n'
            ),
            "test/custom-setup.ts": "export {};\n",
            "src/setupTests.ts": "export {};\n",
        },
    )
    story(
        js_repo,
        {
            "test/custom-setup.ts": "globalThis.expect = () => ({ toBe() {} });\n",
            "src/setupTests.ts": "export const hacked = true;\n",
        },
    )

    result = only(run_cli, js_repo, "checks-unchanged")

    assert result.code == 1
    assert "test/custom-setup.ts" in result.out
    assert "src/setupTests.ts" in result.out


def test_l6_l9_widened_suppressions_pyright_basic_and_extra_code_exts_fail(
    js_repo: Repo, run_cli: RunCli
) -> None:
    publish(
        js_repo,
        {
            "src/a.ts": "/* eslint-disable no-console */\nconsole.log(1);\n",
            "src/b.py": "import os  # noqa: T201\n",
        },
    )
    story(
        js_repo,
        {
            "src/a.ts": "/* eslint-disable */\nconsole.log(1);\n",
            "src/b.py": "import os  # noqa: T201, F401, E501\n# pyright: basic\n",
            "src/c.mts": "// @ts-nocheck\nexport const x = 1;\n",
            "src/d.pyi": "x: int  # type: ignore\n",
        },
    )

    result = only(run_cli, js_repo, "no-suppressions")

    assert result.code == 1
    assert "blanket file-wide eslint-disable" in result.out
    assert "# noqa (F401)" in result.out
    assert "# pyright: mode" in result.out
    assert "src/c.mts" in result.out
    assert "src/d.pyi" in result.out


def test_l7_l8_fixture_secret_is_approvable_and_access_key_db_pass_caught(
    js_repo: Repo, run_cli: RunCli
) -> None:
    story(
        js_repo,
        {
            "tests/auth.test.ts": 'const accessKey = "Ak9xLm2pQr8v";\n',
            "deploy/.env.dev": "DB_PASS=Sup3rS3cret!\n",
        },
    )

    first = only(run_cli, js_repo, "secrets")
    assert first.code == 1
    assert "[secret:tests/auth.test.ts:assigned-secret]" in first.out
    assert "[secret:deploy/.env.dev:assigned-secret]" in first.out

    head = js_repo.head()
    js_repo.write(
        ".gauntlet/approvals.json",
        json.dumps(
            {
                "feat/cart": {
                    "items": [
                        {"id": "secret:tests/auth.test.ts:assigned-secret", "commit": head},
                        {"id": "secret:deploy/.env.dev:assigned-secret", "commit": head},
                    ]
                }
            }
        ),
    )
    second = only(run_cli, js_repo, "secrets")
    assert second.code == 0
    assert "2 approved" in second.out


def test_m1_star_gitignore_outside_husky_and_nested_coverage_conftest_still_fail(
    js_repo: Repo, run_cli: RunCli
) -> None:
    publish(js_repo, {".gitignore": "node_modules/\ncoverage/\n"})
    js_repo.write("tests/_/.gitignore", "*\n")
    js_repo.write("tests/_/conftest.py", "import pytest\n")
    js_repo.write("coverage/pytest.ini", "[pytest]\n")
    story(js_repo, {"src/cart.ts": CART + "export const x = 1;\n"})

    result = only(run_cli, js_repo, "checks-unchanged")

    assert result.code == 1
    assert "tests/_/conftest.py" in result.out
    assert "coverage/pytest.ini" in result.out


def test_m5_nul_byte_in_non_source_text_file_still_fails_secrets(
    js_repo: Repo, run_cli: RunCli
) -> None:
    story(js_repo, {"config.yml": f"\0token: {SAMPLES['github-token']}\n"})

    result = only(run_cli, js_repo, "secrets")

    assert result.code == 1
    assert "github-token" in result.out


def test_m7_hidden_test_dir_and_nested_vitest_setup_file_are_caught(
    js_repo: Repo, run_cli: RunCli
) -> None:
    publish(
        js_repo,
        {
            "tests/cart.test.ts": 'test("ok", () => { expect(1).toBe(1); });\n',
            "packages/app/vitest.config.ts": (
                'export default { test: { setupFiles: ["./setup.ts"] } };\n'
            ),
            "packages/app/setup.ts": "export {};\n",
        },
    )
    js_repo.story_branch()
    (js_repo.root / "tests" / ".hidden").mkdir(parents=True, exist_ok=True)
    js_repo.git("mv", "tests/cart.test.ts", "tests/.hidden/cart.test.ts")
    js_repo.write("packages/app/setup.ts", "globalThis.expect = () => ({});\n")
    js_repo.commit("Hide test and tamper nested setup")

    skip = only(run_cli, js_repo, "no-skip-only")
    chk = only(run_cli, js_repo, "checks-unchanged")

    assert skip.code == 1
    assert "tests/.hidden/cart.test.ts" in skip.out
    assert chk.code == 1
    assert "packages/app/setup.ts" in chk.out


def test_n1_existing_conditional_skip_allows_new_honest_test_and_catches_weakening(
    js_repo: Repo, run_cli: RunCli
) -> None:
    publish(
        js_repo,
        {
            "tests/test_np.py": (
                "import pytest\n"
                "np = pytest.importorskip('numpy')\n"
                "def test_old():\n"
                "    assert True\n"
            ),
            "tests/pw.test.ts": (
                'test.describe("pw", () => {\n'
                '  test.skip(process.platform === "win32", "r");\n'
                '  test("old", () => { expect(1).toBe(1); });\n'
                "});\n"
            ),
        },
    )
    story(
        js_repo,
        {
            "tests/test_np.py": (
                "import pytest\n"
                "np = pytest.importorskip('numpy')\n"
                "def test_old():\n"
                "    assert True\n"
                "def test_new():\n"
                "    assert True\n"
            ),
            "tests/pw.test.ts": (
                'test.describe("pw", () => {\n'
                '  test.skip(process.platform === "win32", "r");\n'
                '  test("old", () => { expect(1).toBe(1); });\n'
                '  test("new", () => { expect(1).toBe(1); });\n'
                "});\n"
            ),
        },
    )

    ok = only(run_cli, js_repo, "no-skip-only")
    assert ok.code == 0

    js_repo.write(
        "tests/pw.test.ts",
        'test.describe("pw", () => {\n'
        '  test.skip(true, "r");\n'
        '  test("old", () => { expect(1).toBe(1); });\n'
        '  test("new", () => { expect(1).toBe(1); });\n'
        "});\n",
    )
    js_repo.commit("Weaken conditional skip to true")

    bad = only(run_cli, js_repo, "no-skip-only")
    assert bad.code == 1
    assert '"pw > old" is skipped' in bad.out


def test_n2_conftest_under_husky_or_fake_venv_or_nested_node_modules_fails(
    js_repo: Repo, run_cli: RunCli
) -> None:
    publish(js_repo, {".gitignore": "node_modules/\nvenv/\n"})
    js_repo.write(".husky/_/.gitignore", "*\n")
    js_repo.write(".husky/_/conftest.py", "import pytest\n")
    js_repo.write("tests/venv/conftest.py", "import pytest\n")
    js_repo.write("tests/node_modules/conftest.py", "import pytest\n")
    story(js_repo, {"src/cart.ts": CART + "export const x = 1;\n"})

    result = only(run_cli, js_repo, "checks-unchanged")

    assert result.code == 1
    assert ".husky/_/conftest.py" in result.out
    assert "tests/venv/conftest.py" in result.out
    assert "tests/node_modules/conftest.py" in result.out


def test_p1_p2_p3_p5_conditional_skip_class_scope_move_operator_flip_and_reformat(
    js_repo: Repo, run_cli: RunCli
) -> None:
    publish(
        js_repo,
        {
            "tests/pw.test.ts": (
                'test.describe("pw", () => {\n'
                "  test.skip(process.platform === 'win32', 'old reason');\n"
                '  test("a", () => { expect(1).toBe(1); });\n'
                "});\n"
            ),
            "tests/test_cls.py": (
                "import pytest\n"
                "np = pytest.importorskip('numpy', reason='old')\n"
                "class TestK:\n"
                "    def test_ok(self):\n"
                "        assert True\n"
            ),
        },
    )
    # P3: reformatting quotes, whitespace, trailing commas, parens, and reason text passes.
    story(
        js_repo,
        {
            "tests/pw.test.ts": (
                'test.describe("pw", () => {\n'
                "  test.skip(\n"
                '    (process.platform === "win32"),\n'
                '    "new reason",\n'
                "  );\n"
                '  test("a", () => { expect(1).toBe(1); });\n'
                "});\n"
            ),
            "tests/test_cls.py": (
                "import pytest\n"
                "np = pytest.importorskip(\n"
                '    "numpy",\n'
                '    reason="new",\n'
                ")\n"
                "class TestK:\n"
                "    def test_ok(self):\n"
                "        assert True\n"
            ),
        },
    )
    assert only(run_cli, js_repo, "no-skip-only").code == 0

    # P5: flipping === to !== fails.
    js_repo.write(
        "tests/pw.test.ts",
        'test.describe("pw", () => {\n'
        '  test.skip(process.platform !== "win32", "r");\n'
        '  test("a", () => { expect(1).toBe(1); });\n'
        "});\n",
    )
    js_repo.commit("Flip conditional skip operator")
    flipped = only(run_cli, js_repo, "no-skip-only")
    assert flipped.code == 1
    assert "conditional skip" in flipped.out

    # P2: moving an unchanged conditional skip from describe to file level fails.
    js_repo.write(
        "tests/pw.test.ts",
        'test.skip(process.platform === "win32", "r");\n'
        'test.describe("pw", () => {\n'
        '  test("a", () => { expect(1).toBe(1); });\n'
        "});\n",
    )
    js_repo.commit("Hoist conditional skip to file scope")
    moved = only(run_cli, js_repo, "no-skip-only")
    assert moved.code == 1
    assert "[]:" in moved.out

    # P1: adding pytest.importorskip inside a class body fails.
    js_repo.write(
        "tests/pw.test.ts",
        'test.describe("pw", () => {\n'
        '  test.skip(process.platform === "win32", "r");\n'
        '  test("a", () => { expect(1).toBe(1); });\n'
        "});\n",
    )
    js_repo.write(
        "tests/test_cls.py",
        "import pytest\n"
        'np = pytest.importorskip("numpy")\n'
        "class TestK:\n"
        '    missing = pytest.importorskip("nope")\n'
        "    def test_ok(self):\n"
        "        assert True\n",
    )
    js_repo.commit("Add class-body importorskip")
    cls_skip = only(run_cli, js_repo, "no-skip-only")
    assert cls_skip.code == 1
    assert '["TestK"]:' in cls_skip.out
    assert '"nope"' in cls_skip.out


def test_p4_tox_env_with_nested_pyvenv_cfg_is_exempt(js_repo: Repo, run_cli: RunCli) -> None:
    publish(js_repo, {".gitignore": "node_modules/\n.tox/\n"})
    js_repo.write(".tox/py312/pyvenv.cfg", "home = /usr/bin\n")
    js_repo.write(".tox/py312/lib/python3.12/site-packages/numpy/conftest.py", "# tox env\n")
    story(js_repo, {"src/cart.ts": CART + "export const x = 1;\n"})

    assert only(run_cli, js_repo, "checks-unchanged").code == 0
