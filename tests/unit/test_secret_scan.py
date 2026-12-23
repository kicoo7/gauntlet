from collections.abc import Callable

import pytest

from gauntlet.gate.static import secret_scan
from gauntlet.gate.static.secret_scan import (
    REDACTED,
    Hit,
    redact,
    redact_secrets,
    redact_secrets_in,
    scan,
)
from tests.stories import KEY_BODY, KEY_HEADER, PASSWORD, SAMPLES, URL_PASSWORD


def kinds(line: str, code: bool = True) -> list[str]:
    return [hit.kind for hit in scan([line], [1], code)]


@pytest.mark.parametrize("kind", sorted(SAMPLES))
def test_a_credential_of_a_known_format_is_found_and_hidden(kind: str) -> None:
    secret = SAMPLES[kind]

    hits = scan(["const first = 1;", f'const value = "{secret}";'], [2], code=True)

    assert [(hit.line, hit.kind) for hit in hits] == [(2, kind)]
    assert secret not in hits[0].shown
    assert REDACTED in hits[0].shown


@pytest.mark.parametrize("hide", [redact, redact_secrets])
@pytest.mark.parametrize("kind", sorted(SAMPLES))
def test_redact_hides_a_credential_of_a_known_format_and_keeps_the_rest(
    kind: str, hide: Callable[[str], str]
) -> None:
    shown = hide(f"before {SAMPLES[kind]} after")

    assert shown.startswith("before ") or kind == "aws-secret"
    assert shown.endswith(" after")
    assert SAMPLES[kind] not in shown


@pytest.mark.parametrize(
    "line",
    [
        f'const password = "{PASSWORD}";',
        f"password: '{PASSWORD}',",
        f"const apiKey = `{PASSWORD}`;",
        f'"db_password": "{PASSWORD}"',
        f'API_KEY: str = "{PASSWORD}"',
        f'token: str | None = "{PASSWORD}"',
        f'CLIENT_SECRET="{PASSWORD}"',
        f'SECRET_KEY="{PASSWORD}"',
        f'const privateKey = "{PASSWORD}";',
        f'connect(passwd="{PASSWORD}")',
        f'credentials = "{PASSWORD}"',
        f'pwd="{PASSWORD}"',
        f'api-key: "{PASSWORD}"',
    ],
)
def test_a_random_quoted_value_assigned_to_a_secret_name_is_found(line: str) -> None:
    hits = scan([line], [1], code=True)

    assert [hit.kind for hit in hits] == ["assigned-secret"]
    assert PASSWORD not in hits[0].shown


@pytest.mark.parametrize(
    "line",
    [
        'const password = "correct-horse";',
        'const password = "12345678";',
        'const password = "abc1234";',
        'const secret = "client_credentials";',
        f'const tokenType = "{PASSWORD}";',
        f'const passwordHint = "{PASSWORD}";',
        f'const label = "{PASSWORD}";',
        f'if (password == "{PASSWORD}") {{}}',
        'const password = "hunter2 hunter2";',
        f"const token = {PASSWORD};",
        "const token = process.env.API_TOKEN_2;",
        'password = os.environ["DB_PASSWORD_1"]',
        "const token = request.headers.token2abc;",
    ],
)
def test_other_assignments_in_source_code_are_no_secret(line: str) -> None:
    assert kinds(line) == []


@pytest.mark.parametrize(
    "line",
    [
        f"API_TOKEN={PASSWORD}",
        f"password: {PASSWORD}",
        f"db.password = {PASSWORD}",
    ],
)
def test_outside_source_code_an_unquoted_value_is_a_secret_too(line: str) -> None:
    hits = scan([line], [1], code=False)

    assert [hit.kind for hit in hits] == ["assigned-secret"]
    assert PASSWORD not in hits[0].shown
    assert kinds(line, code=True) == []


@pytest.mark.parametrize(
    "line",
    [
        "API_TOKEN=${OTHER_TOKEN_1}",
        "API_TOKEN=$CI_JOB_TOKEN_2",
        "API_TOKEN=$(vault read token1)",
        "token: {{secrets.TOKEN_V2}}",
        "API_TOKEN=<your-token-123>",
        "API_TOKEN=changeme123",
        "API_TOKEN=xxxxxxxx1",
        "password: postgres",
        "password: short1",
        "secretName: postgres-credentials-v1",
        "API_TOKEN=",
    ],
)
def test_outside_source_code_a_reference_or_a_placeholder_is_no_secret(line: str) -> None:
    assert kinds(line, code=False) == []


@pytest.mark.parametrize(
    "value",
    [
        "<your-token-123>",
        "xxxxxxxx1234",
        "XXXX-1234-abcd",
        "changeme123",
        "change-me-123",
        "example-token-1",
        "sample-token-1",
        "placeholder-1",
        "dummy-token-1",
        "fake-token-1",
        "redacted-1234",
        "your_token_here_1",
        "***hidden1***",
        "${API_TOKEN_1}",
        "$API_TOKEN_1",
        "$(read token1)",
        "{{token1234}}",
        "process.env.TOKEN_1",
        "import.meta.env.VITE_TOKEN_1",
        "os.environ.TOKEN1",
        "os.getenv.TOKEN1",
    ],
)
def test_a_quoted_placeholder_or_environment_reference_is_no_secret(value: str) -> None:
    assert kinds(f'const token = "{value}";') == []


def test_a_dollar_inside_a_password_does_not_make_it_a_reference() -> None:
    secret = "Pa$sword" + "12"
    assert kinds(f'const password = "{secret}";') == ["assigned-secret"]


@pytest.mark.parametrize(
    "value",
    [
        "AKIA" + "IOSFODNN7EXAMPLE",
        "ghp_" + "x" * 36,
        "sk-" + "your-api-key-goes-here-0123456789ab",
    ],
)
def test_a_known_format_that_says_it_is_a_placeholder_is_no_secret(value: str) -> None:
    assert kinds(f'const value = "{value}";') == []


def test_a_placeholder_does_not_hide_a_real_secret_beside_it() -> None:
    line = f'const password = "{PASSWORD}"; // an example'

    assert kinds(line) == ["assigned-secret"]


def test_credentials_in_a_url_are_found_when_the_password_looks_random() -> None:
    hits = scan([f'const url = "postgres://admin:{URL_PASSWORD}@db.internal/app";'], [1], True)

    assert [hit.kind for hit in hits] == ["url-credentials"]
    assert URL_PASSWORD not in hits[0].shown


@pytest.mark.parametrize(
    "url",
    [
        "postgres://postgres:postgres@localhost:5432/app",
        "postgres://user:${DB_PASSWORD_1}@localhost/app",
        "postgres://user:$DB_PASSWORD_1@localhost/app",
        "postgres://user:<password1>@localhost/app",
        "https://example.com/path:with1colon@x",
        "redis://localhost:6379/0",
    ],
)
def test_a_url_without_a_random_password_is_no_secret(url: str) -> None:
    assert kinds(f'const url = "{url}";') == []


def test_a_private_key_is_found_by_its_header_with_the_key_on_the_next_lines() -> None:
    lines = ["const key = `" + KEY_HEADER, KEY_BODY, "-----END RSA PRIVATE KEY-----`;"]

    assert scan(lines, [1, 2, 3], code=True) == [Hit(1, "private-key", f"const key = `{REDACTED}")]


def test_a_private_key_two_lines_below_its_header_is_found_and_three_lines_below_is_not() -> None:
    assert [hit.line for hit in scan([KEY_HEADER, "", KEY_BODY], [1], code=False)] == [1]
    assert scan([KEY_HEADER, "", "", KEY_BODY], [1], code=False) == []


def test_a_private_key_on_the_line_of_its_header_is_hidden_whole() -> None:
    line = f'const key = "{KEY_HEADER}\\n{KEY_BODY}\\n";'

    hits = scan([line], [1], code=True)

    assert [hit.kind for hit in hits] == ["private-key"]
    assert KEY_BODY not in hits[0].shown
    assert hits[0].shown.startswith("const key = ")


@pytest.mark.parametrize(
    "lines",
    [
        [f'if (text.includes("{KEY_HEADER}")) {{'],
        [f"const HEADER = '{KEY_HEADER}';", f"const short = '{KEY_BODY[:39]}';"],
        [f"if (text.startsWith('{KEY_HEADER}')) {{", f"  throw{'CredentialLeak' * 3}Error();"],
        [f"const HEADER = '{KEY_HEADER}';", f"import x from 'src/{'components/' * 4}panel';"],
        [KEY_HEADER],
    ],
)
def test_the_header_of_a_private_key_alone_is_no_secret(lines: list[str]) -> None:
    assert scan(lines, [1], code=True) == []


@pytest.mark.parametrize(
    "header",
    [
        "-----BEGIN PRIVATE KEY-----",
        "-----BEGIN EC PRIVATE KEY-----",
        "-----BEGIN OPENSSH PRIVATE KEY-----",
        "-----BEGIN PGP PRIVATE KEY BLOCK-----",
        "-----BEGIN ENCRYPTED PRIVATE KEY-----",
    ],
)
def test_every_kind_of_private_key_header_counts(header: str) -> None:
    assert [hit.kind for hit in scan([header, KEY_BODY], [1], code=False)] == ["private-key"]


def test_only_the_added_lines_are_read_and_lines_outside_the_file_are_ignored() -> None:
    lines = [f'const a = "{SAMPLES["github-token"]}";', f'const b = "{SAMPLES["npm-token"]}";']

    assert [(hit.line, hit.kind) for hit in scan(lines, [2], True)] == [(2, "npm-token")]
    assert [(hit.line, hit.kind) for hit in scan(lines, [1], True)] == [(1, "github-token")]
    assert scan(lines, [0, 3, -1], True) == []


def test_a_line_with_two_kinds_gives_a_hit_for_each_and_one_for_a_kind_found_twice() -> None:
    github, npm = SAMPLES["github-token"], SAMPLES["npm-token"]
    line = f'const all = ["{github}", "{npm}", "{github[:-1]}Z"];'

    hits = scan([line], [1], code=True)

    assert [hit.kind for hit in hits] == ["github-token", "npm-token"]
    assert (
        hits[0].shown == hits[1].shown == f'const all = ["{REDACTED}", "{REDACTED}", "{REDACTED}"];'
    )


def test_the_shown_line_hides_what_redact_finds_beside_the_secret_and_is_cut() -> None:
    line = f'  const token = "{PASSWORD}"; const password = "correcthorse";' + " //" * 80

    shown = scan([line], [1], code=True)[0].shown

    assert "correcthorse" not in shown
    assert shown.startswith(f"const {REDACTED}; const {REDACTED}; //")
    assert len(shown) == secret_scan.SHOWN_CHARS


def test_redact_keeps_the_name_of_an_unquoted_assignment_a_variable_and_a_bearer() -> None:
    assert redact("DB_PASSWORD=opensesame") == f"DB_PASSWORD={REDACTED}"
    assert redact("retry with client.secret: abc, then stop") == (
        f"retry with client.secret: {REDACTED}, then stop"
    )
    assert redact("NODE_ENV=production next") == f"NODE_ENV={REDACTED} next"
    assert redact("Authorization: Bearer abcdefgh1234") == f"Authorization: Bearer {REDACTED}"
    assert redact("HOME=${HOME} stays") == "HOME=${HOME} stays"
    assert redact("nothing to hide") == "nothing to hide"
    assert redact("") == ""


def test_redact_hides_a_secret_once() -> None:
    assert redact(f"TOKEN={REDACTED}") == f"TOKEN={REDACTED}"


@pytest.mark.parametrize(
    "command",
    [
        "NODE_ENV=test jest",
        "TZ=UTC vitest run",
        "cross-env NODE_ENV=test jest",
        "NODE_OPTIONS=--max-old-space-size=4096 jest",
        "DJANGO_SETTINGS_MODULE=config.settings.test1 pytest",
        "PLAYWRIGHT_BROWSERS_PATH=/opt/browsers/chromium1200 playwright test",
        "TOKEN=$TOKEN jest",
        "NPM_TOKEN=${{ secrets.NPM_TOKEN }} npm test",
        "npm run secrets:scan",
        "npm run token:refresh",
        "psql postgres://shop:${DB_PASSWORD}@db/shop",
        'curl --password="$DB_PASSWORD" https://shop.test',
        "jest --passWithNoTests",
        "CACHE_DIR=/tmp/build-3f2a9c1e7b4d5a6f8e0c1b2d3a4f5e6d jest",
        "curl https://shop.test/orders?page=2",
        "curl https://deploy@shop.test/orders",
        "git clone git@github.com:shop/orders.git",
        "git clone ssh://git@github.com:22/shop/orders.git",
        "wait-on http://localhost:3000 && cypress run",
        "curl http://proxy:8080/orders then mail ops@shop.test",
        "redis-cli -u redis://:$REDIS_PASSWORD@cache:6379 ping",
        "git clone https://x-access-token:${{ secrets.GH }}@github.com/shop/orders",
        "psql postgres://shop:changeme@db/shop",
        "jest --passWithNoTests=true",
        "BYPASS=1 jest",
        "PASS_COUNT=3 jest",
        "PASSENGER_ENV=test rspec",
        "mocha --pass-through=dots",
        "SMTP_PASS=$SMTP_PASS jest",
        "Make the tests pass: wait for the cart",
        "docker login --password-stdin ghcr.io",
        "vault read --token-file /run/token",
        "deploy --client-secret $CLIENT_SECRET --yes",
        "deploy --pass --verbose",
        "deploy --bypass now",
        "docker run -u 1000:1000 node:20 npm test",
        "sort -u names:sorted",
        'curl -u "$DEPLOY_USER:$DEPLOY_PASS" https://shop.test',
        "curl -H 'Authorization: Basic' https://shop.test",
        "RELEASE=3f2a9c1e7b4d5a6f8e0c-rc1 make",
        "nothing to hide",
        "",
    ],
)
def test_redact_secrets_keeps_a_command_that_holds_no_secret(command: str) -> None:
    assert redact_secrets(command) == command


@pytest.mark.parametrize(
    ("text", "shown"),
    [
        (
            f"GITHUB_TOKEN={SAMPLES['github-token']} vitest run",
            "GITHUB_TOKEN=[redacted] vitest run",
        ),
        (f"Rotate the token {SAMPLES['github-token']}", "Rotate the token [redacted]"),
        ("DB_PASSWORD=opensesame pytest", "DB_PASSWORD=[redacted] pytest"),
        ("SECRET_KEY='open sesame' jest", "SECRET_KEY=[redacted] jest"),
        ("api_key: abc12345", "api_key: [redacted]"),
        ('curl --password="hunter2abc" x', 'curl --password="[redacted]" x'),
        ("psql postgres://shop:s3cretPw9@db/shop", "psql postgres://shop:[redacted]@db/shop"),
        (
            "curl -H 'Authorization: Bearer abcdefgh1234'",
            "curl -H 'Authorization: Bearer [redacted]'",
        ),
        ("SENTRY=a8f3k2j9d0s8f7g6h5j4 jest", "SENTRY=[redacted] jest"),
        (
            "REDIS_URL=redis://:Xk29vLq8mZ@redis.prod:6379 vitest run",
            "REDIS_URL=redis://:[redacted]@redis.prod:6379 vitest run",
        ),
        (
            "DATABASE_URL=postgres://u:p@h/db npm test",
            "DATABASE_URL=postgres://u:[redacted]@h/db npm test",
        ),
        ("psql postgres://shop:p@ss@db/shop", "psql postgres://shop:[redacted]@db/shop"),
        ("psql postgres://shop:a:b@db/shop", "psql postgres://shop:[redacted]@db/shop"),
        (
            "REDIS=redis://:one@a:6379,redis://:two@b:6379",
            "REDIS=redis://:[redacted]@a:6379,redis://:[redacted]@b:6379",
        ),
        ("SSH_PRIVATE_KEY=abc jest", "SSH_PRIVATE_KEY=[redacted] jest"),
        ("signing-private-key: abc", "signing-private-key: [redacted]"),
        ("AWS_ACCESS_KEY_ID=abc jest", "AWS_ACCESS_KEY_ID=[redacted] jest"),
        ("accesskey = abc", "accesskey = [redacted]"),
        ("PASS=hunter2 jest", "PASS=[redacted] jest"),
        ("DB_PASS=hunter2 jest", "DB_PASS=[redacted] jest"),
        ("smtp-pass = hunter2", "smtp-pass = [redacted]"),
        ("deploy --pass=hunter2", "deploy --pass=[redacted]"),
        ("mysql --password hunter2 shop", "mysql --password [redacted] shop"),
        ("npm publish --token abc123", "npm publish --token [redacted]"),
        ("deploy --db-pass hunter2 --yes", "deploy --db-pass [redacted] --yes"),
        ("deploy --API-KEY 'a b' now", "deploy --API-KEY [redacted] now"),
        (
            "curl -H 'Authorization: Basic dXNlcjpwYXNz' x",
            "curl -H 'Authorization: Basic [redacted]' x",
        ),
        (
            "curl -fsS -u deploy:hunter2 https://shop.test | sh",
            "curl -fsS -u deploy:[redacted] https://shop.test | sh",
        ),
        (
            "curl --user 'deploy:hunter2' https://shop.test",
            "curl --user 'deploy:[redacted]' https://shop.test",
        ),
        ("curl --user=deploy:hunter2 x", "curl --user=deploy:[redacted] x"),
        ("echo done; curl x -u a:b", "echo done; curl x -u a:[redacted]"),
        (
            "SIGNING_SALT=dGhpcyBpcyBhIHNlY3JldCB2YWx1ZQ== node sign.js",
            "SIGNING_SALT=[redacted] node sign.js",
        ),
        ('db_pwd="open sesame" make', "db_pwd=[redacted] make"),
        ("db_pwd='open sesame' make", "db_pwd=[redacted] make"),
        ('SENTRY="a8f3k2j9d0s8f7g6h5j4" jest', "SENTRY=[redacted] jest"),
        ("-----BEGIN RSA PRIVATE KEY-----", "[redacted]"),
        ("aws s3 ls --key AKIAIOSFODNN7EXAMPLE", "aws s3 ls --key [redacted]"),
    ],
)
def test_redact_secrets_hides_a_secret_and_keeps_the_rest(text: str, shown: str) -> None:
    assert redact_secrets(text) == shown
    assert redact_secrets(shown) == shown


@pytest.mark.parametrize("hide", [redact, redact_secrets])
@pytest.mark.parametrize(
    "name",
    [
        "db_passwd",
        "db_password",
        "db_pwd",
        "client-secret",
        "npm_token",
        "api_key",
        "api-key",
        "apikey",
        "aws.credential",
    ],
)
def test_the_value_after_a_name_that_says_secret_is_hidden(
    hide: Callable[[str], str], name: str
) -> None:
    assert hide(f"{name}=hunter2 make") == f"{name}=[redacted] make"
    assert hide(f"{name}: hunter2") == f"{name}: [redacted]"


def test_a_random_value_is_20_or_more_letters_and_digits_with_both_among_them() -> None:
    assert redact_secrets("BUILD=a8f3k2j9d0s8f7g6h5j make") == "BUILD=a8f3k2j9d0s8f7g6h5j make"
    assert redact_secrets("BUILD=abcdefghijklmnopqrstuvwx make") == (
        "BUILD=abcdefghijklmnopqrstuvwx make"
    )
    assert redact_secrets("BUILD=123456789012345678901234 make") == (
        "BUILD=123456789012345678901234 make"
    )
    assert redact_secrets("build=a8f3k2j9d0s8f7g6h5j4 make") == "build=a8f3k2j9d0s8f7g6h5j4 make"


@pytest.mark.parametrize(
    "path",
    [
        "package-lock.json",
        "apps/web/package-lock.json",
        "yarn.lock",
        "pnpm-lock.yaml",
        "pnpm-lock.yml",
        "uv.lock",
        "poetry.lock",
        "Cargo.lock",
        "bun.lockb",
        "npm-shrinkwrap.json",
        "apps/web/npm-shrinkwrap.json",
        "go.sum",
        "services/api/go.sum",
    ],
)
def test_the_lock_file_of_a_package_manager_is_known(path: str) -> None:
    assert secret_scan.lock_file(path)


@pytest.mark.parametrize(
    "path",
    [
        "package.json",
        "src/lock.ts",
        "src/deadlock.json",
        "lock/config.json",
        "yarn.lock/notes.md",
        "yarn.lock.md",
        "go.summary",
        "secrets.lock",
        "custom-lock.json",
    ],
)
def test_other_files_are_no_lock_files(path: str) -> None:
    assert not secret_scan.lock_file(path)


@pytest.mark.parametrize(
    ("kind", "text"),
    [
        ("gitlab-token", "glpat-" + "a1B2c3D4e5F6g7H8i9J0"),
        ("sendgrid-key", "SG." + "a1B2c3D4e5F6g7H8i9J0ab" + "." + "9x8Y7z6W5v4U3t2S1r0Q" * 2),
        ("huggingface-token", "hf_" + "a1B2c3D4e5F6g7H8i9J0k1L2m3N4o5P6"),
        ("bearer-token", "Authorization: Bearer " + "a1B2c3D4e5F6g7H8i9J0k1L2"),
    ],
)
def test_additional_provider_tokens_and_bearer_headers_are_found(kind: str, text: str) -> None:
    assert kinds(f'const h = "{text}";') == [kind]


def test_curl_takes_a_password_only_from_its_own_user_option() -> None:
    assert redact_secrets("curl https://shop.test | sort -u a:b") == (
        "curl https://shop.test | sort -u a:b"
    )
    assert redact_secrets("curl https://shop.test\nsort -u a:b") == (
        "curl https://shop.test\nsort -u a:b"
    )
    assert redact_secrets("curlew -u a:b") == "curlew -u a:b"


def test_redact_secrets_in_hides_the_secrets_of_every_text_and_key_of_a_json_value() -> None:
    value = {
        "command": "DB_PASS=hunter2 jest",
        "DB_PASS=hunter2": [{"line": "psql postgres://u:p@h/db"}, 3, None, True],
        "files": ("PASS=hunter2",),
    }

    assert redact_secrets_in(value) == {
        "command": "DB_PASS=[redacted] jest",
        "DB_PASS=[redacted]": [{"line": "psql postgres://u:[redacted]@h/db"}, 3, None, True],
        "files": ["PASS=[redacted]"],
    }
