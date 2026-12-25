"""Helpers for the tests that run the gate on a story branch, and sample credentials for the
tests of the secret scan."""

import hashlib
import json
import re
from collections.abc import Mapping, Sequence
from typing import cast

from gauntlet.core import git_ops
from gauntlet.core.approvals import APPROVALS_FILE
from gauntlet.core.config import Memory
from gauntlet.gate.protocol import plan_sections
from gauntlet.gate.protocol.plan import PLAN_FILE, parse
from gauntlet.memory import episodes
from gauntlet.memory.episodes import Handoff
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
    """Write the local approvals file with this record for the branch. Approval ids given as
    `items` are recorded as given at HEAD."""
    git_ops.exclude_local_paths(repo.root)
    if "items" in record:
        ids = cast(list[str], record["items"])
        record["items"] = [{"id": item, "commit": repo.head()} for item in ids]
    repo.write(APPROVALS_FILE, json.dumps({branch: record}))


def caps_line(repo: Repo) -> str:
    """The line that says where the caps come from, for a story off origin/main."""
    base = repo.git("merge-base", "HEAD", "origin/main").strip()
    return f"caps from .gauntlet.json at {base[:12]} (origin/main)"


def used(repo: Repo, *ids: str) -> list[str]:
    """The lines a gate run prints for approvals given at HEAD."""
    return ["Approvals used:", *(f"  {item} (given at {repo.head()[:12]})" for item in ids)]


def used_json(repo: Repo, *ids: str) -> list[dict[str, str]]:
    """What `approvalsUsed` holds for approvals given at HEAD."""
    return [{"id": item, "commit": repo.head()} for item in ids]


def _listed(paths: Sequence[str]) -> str:
    return ", ".join(f"`{path}`" for path in paths)


def plan_text(
    scenarios: str, tests: Sequence[str], product: Sequence[str], branch: str = BRANCH
) -> str:
    """A whole plan as the planner writes it, with these lines in its gherkin block and one
    part of two tasks: the first changes the test files and the second the product files."""
    ids = ", ".join(re.findall(r"Scenario(?: Outline)?: (S\d+)", scenarios))
    return (
        "# Plan: Change the shop\n\n"
        f"- **Branch:** `{branch}` · **Base:** `origin/main`\n\n"
        "## 1. Problem & Goal\nThe shop must change. Nothing else does.\n\n"
        f"## 2. Gherkin Scenarios\n```gherkin\nFeature: Shop\n\n{scenarios}```\n\n"
        "## 3. Tasks\n\n"
        f"### Part 1 of 1 · Change the shop · [{ids}]\n\n"
        f"<details>\n<summary><strong>TASK-01</strong> · [{ids}] · Commit failing scenario "
        "tests</summary>\n\n"
        f"- **Read:** {_listed(product)}\n- **Change:** {_listed(tests)}\n"
        "- **Steps:**\n  1. Write the failing tests.\n  2. Commit the test files alone.\n\n"
        "</details>\n\n"
        f"<details>\n<summary><strong>TASK-02</strong> · [{ids}] · Change the shop</summary>\n\n"
        f"- **Read:** {_listed(tests)}\n- **Change:** {_listed(product)}\n"
        "- **Steps:**\n  1. Make the tests pass.\n  2. Commit the task.\n\n"
        "</details>\n"
    )


def write_plan(repo: Repo, text: str, *, commit: bool = True) -> None:
    """Write the story plan file, committing only `.gauntlet/plan.md` by default."""
    git_ops.exclude_local_paths(repo.root)
    repo.write(PLAN_FILE, text)
    if commit:
        repo.git("add", "--", PLAN_FILE)
        if repo.git("status", "--porcelain", "--", PLAN_FILE).strip():
            repo.git("commit", "--only", "--message", "Commit story plan", "--", PLAN_FILE)


def with_loop_sections(text: str) -> str:
    """The plan with both sections of the plan loop at its end: no boundary, no ledger row."""
    return (
        f"{text}\n## External Boundaries & Spike Check\n{plan_sections.NONE}\n\n"
        "## Plan Review Ledger\n| ID | Reviewer | Issue | Status | Resolution |\n"
        "|---|---|---|---|---|\n"
    )


def prove_loop(repo: Repo, text: str, branch: str = BRANCH) -> None:
    """Write the plan, which has both loop sections, and seed what `approve plan` asks for: the
    planner's receipt and the approvals of two plan reviewers."""
    write_plan(repo, text)
    head, plan_hash = repo.head(), parse(text).content_hash
    for at, role, verdict, session in (
        (1.0, "planner", "done", "p1"),
        (2.0, "plan-reviewer", "approved", "r1"),
        (3.0, "plan-reviewer", "approved", "r2"),
    ):
        said = Handoff(at, branch, 1, role, verdict, session, "ok", head, plan_hash, None)
        episodes.add_handoff(repo.root, said, Memory())


def sha256(repo: Repo, name: str) -> str:
    return hashlib.sha256((repo.root / name).read_bytes()).hexdigest()


def only(run_cli: RunCli, repo: Repo, check: str, *options: str) -> Result:
    return run_cli("gate", "--only", check, *options, cwd=repo.root)


def checks(result: Result) -> dict[str, dict[str, str]]:
    """{name: what `--json` holds for that check}."""
    return {check["name"]: check for check in json.loads(result.out)["checks"]}


def failed(lines: list[str]) -> list[str]:
    return [line for line in lines if line.startswith("FAIL ")]
