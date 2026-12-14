"""Helpers for the tests that run the gate on a story branch, and sample credentials for the
tests of the secret scan."""

import hashlib
import json
from collections.abc import Mapping

from gauntlet import git_ops
from gauntlet.approvals import APPROVALS_FILE
from tests.conftest import Repo, Result, RunCli

BRANCH = "feat/cart"

# Every sample is put together from parts, so that no file of this repository holds anything a
# secret scanner reads as a credential.
KEY_HEADER = "-----BEGIN " + "RSA PRIVATE KEY-----"
KEY_BODY = "MIIEvQIBADANBgkqhkiG9w0BAQEFAASCBKcwggSj"
SAMPLES = {
    "aws-access-key": "AKIA" + "Q3RSTUVWXY2Z4ABC",
    "aws-secret": "aws_secret_access_key = " + "wJalrXUtnFEMI/K7MDENG/bPxRfiCYzEKEYzzz12",
    "gcp-key": "AIza" + "SyD4k8Jx2mQ9vL7nR3tW6yB1cF5gH0aZeUi",
    "github-token": "ghp_" + "a1B2c3D4e5F6g7H8i9J0k1L2m3N4o5P6q7R8",
    "npm-token": "npm_" + "a1B2c3D4e5F6g7H8i9J0k1L2m3N4o5P6q7R8",
    "slack-token": "xoxb-" + "1234567890-abcdefghij",
    "stripe-key": "sk_" + "live_a1B2c3D4e5F6g7H8i9J0k1L2",
    "openai-key": "sk-" + "proj-a1B2c3D4e5F6g7H8i9J0k1L2m3N4o5P6",
    "jwt": "eyJ"
    + "hbGciOiJIUzI1NiJ9"
    + ".eyJ"
    + "zdWIiOiIxMjM0NTY3ODkwIn0"
    + ".dBjftJeZ4CVPmB92K27u",
}
PASSWORD = "hunter2" + "hunter2"
URL_PASSWORD = "S3cr3t" + "Pass"


def publish(repo: Repo, files: Mapping[str, str]) -> str:
    """Put the files on main and on origin/main and return that commit: a base commit."""
    for name, text in files.items():
        repo.write(name, text)
    commit = repo.commit("Grow the shop")
    repo.git("push", "origin", "main")
    return commit


def story(repo: Repo, files: Mapping[str, str]) -> None:
    """A committed story branch that writes the files."""
    repo.story_branch(BRANCH)
    for name, text in files.items():
        repo.write(name, text)
    repo.commit("Change the shop")


def approve(repo: Repo, branch: str = BRANCH, **record: object) -> None:
    """Write the local approvals file with this record for the branch."""
    git_ops.exclude_local_paths(repo.root)
    repo.write(APPROVALS_FILE, json.dumps({branch: record}))


def sha256(repo: Repo, name: str) -> str:
    return hashlib.sha256((repo.root / name).read_bytes()).hexdigest()


def only(run_cli: RunCli, repo: Repo, check: str, *options: str) -> Result:
    return run_cli("gate", "--only", check, *options, cwd=repo.root)


def checks(result: Result) -> dict[str, dict[str, str]]:
    """{name: what `--json` holds for that check}."""
    return {check["name"]: check for check in json.loads(result.out)["checks"]}


def failed(lines: list[str]) -> list[str]:
    return [line for line in lines if line.startswith("FAIL ")]
