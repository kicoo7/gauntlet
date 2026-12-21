import json
from collections.abc import Sequence

import pytest

from gauntlet.gate import gate
from gauntlet.gate.static import conventions
from tests.conftest import Repo, RunCli
from tests.stories import BRANCH, approve, only, used

CONVENTIONAL = [f"feat(shop): add item {n}" for n in range(8)] + [
    "fix: round the total",
    "chore: bump deps",
    "docs: explain the cart",
    "refactor!: split the cart",
]
PLAIN = [f"Add item {n}" for n in range(12)]


def history(repo: Repo, subjects: Sequence[str]) -> None:
    """Commit one empty commit per subject on main and push main."""
    for subject in subjects:
        repo.git("commit", "--allow-empty", "--message", subject)
    repo.git("push", "origin", "main")


def branch_commits(repo: Repo, *subjects: str, branch: str = BRANCH) -> None:
    repo.story_branch(branch)
    for subject in subjects:
        repo.git("commit", "--allow-empty", "--message", subject)


def remote_branches(repo: Repo, *names: str) -> None:
    for name in names:
        repo.git("update-ref", f"refs/remotes/origin/{name}", "HEAD")


PREFIXED = [f"feat/item-{n}" for n in range(6)] + ["fix/round", "fix/tax", "chore/deps"]


def test_the_convention_checks_run_after_the_plan_checks_and_before_lint() -> None:
    at = gate.CHECKS.index("role-receipts")

    assert gate.CHECKS[at + 1 : at + 4] == conventions.NAMES
    assert gate.CHECKS[at + 4] == "lint"


def test_a_branch_with_a_prefix_the_repository_uses_passes(js_repo: Repo, run_cli: RunCli) -> None:
    remote_branches(js_repo, *PREFIXED, "experiment")
    branch_commits(js_repo, "Change the cart")

    result = only(run_cli, js_repo, "branch-name")

    assert (result.code, result.out) == (
        0,
        "PASS branch-name: 'feat/cart' has a prefix the repository uses (chore/, feat/, fix/)\n",
    )


def test_a_branch_without_such_a_prefix_fails_and_names_the_expected_form(
    js_repo: Repo, run_cli: RunCli
) -> None:
    remote_branches(js_repo, *PREFIXED, "experiment")
    branch_commits(js_repo, "Change the cart", branch="cart")

    result = only(run_cli, js_repo, "branch-name")

    assert result.code == 1
    assert result.out == (
        "FAIL branch-name: 'cart' has no prefix the repository uses: expected <prefix>/<name> "
        "with one of chore/, feat/, fix/ (9 of 10 branch names have one) [branch-name]\n"
    )
    assert "approve the branch name" in result.next_lines[0]


def test_a_branch_whose_prefix_the_repository_never_used_fails(
    js_repo: Repo, run_cli: RunCli
) -> None:
    remote_branches(js_repo, *PREFIXED, "experiment")
    branch_commits(js_repo, "Change the cart", branch="story/cart")

    assert only(run_cli, js_repo, "branch-name").code == 1


def test_the_user_may_approve_a_branch_name(js_repo: Repo, run_cli: RunCli) -> None:
    remote_branches(js_repo, *PREFIXED, "experiment")
    branch_commits(js_repo, "Change the cart", branch="cart")
    approve(js_repo, "cart", items=["branch-name"])

    result = only(run_cli, js_repo, "branch-name")

    assert result.code == 0
    assert result.out.splitlines() == [
        "PASS branch-name: 'cart' has no prefix the repository uses, 1 approved",
        *used(js_repo, "branch-name"),
    ]


def test_branch_names_come_from_merge_commits_too_without_the_owner_of_a_fork(
    js_repo: Repo, run_cli: RunCli
) -> None:
    merges = [f"Merge pull request #{n} from someone/feat/item-{n}" for n in range(6)]
    merges += ["Merge branch 'fix/round'", "Merge remote-tracking branch 'origin/fix/tax'"]
    for subject in merges:
        js_repo.git("switch", "--create", "work")
        js_repo.git("commit", "--allow-empty", "--message", "work")
        js_repo.git("switch", "main")
        js_repo.git("merge", "--no-ff", "--message", subject, "work")
        js_repo.git("branch", "--delete", "--force", "work")
    remote_branches(js_repo, "chore/deps", "spike")
    js_repo.git("push", "origin", "main")
    branch_commits(js_repo, "Change the cart", branch="someone/cart")

    result = only(run_cli, js_repo, "branch-name")

    assert result.code == 1
    assert "with one of chore/, feat/, fix/ (9 of 10 branch names have one)" in result.out


def test_too_few_branch_names_tell_no_convention(js_repo: Repo, run_cli: RunCli) -> None:
    remote_branches(js_repo, *PREFIXED[:8])
    branch_commits(js_repo, "Change the cart", branch="cart")

    result = only(run_cli, js_repo, "branch-name")

    assert (result.code, result.out) == (
        0,
        "SKIP branch-name: 8 other branch names known, 10 needed\n",
    )


def test_the_default_branch_and_the_branch_itself_are_not_counted(
    js_repo: Repo, run_cli: RunCli
) -> None:
    remote_branches(js_repo, *PREFIXED[:8], "cart")
    branch_commits(js_repo, "Change the cart", branch="cart")

    result = only(run_cli, js_repo, "branch-name")

    assert result.out == "SKIP branch-name: 8 other branch names known, 10 needed\n"


def test_a_repository_where_few_branches_have_a_prefix_has_no_convention(
    js_repo: Repo, run_cli: RunCli
) -> None:
    remote_branches(js_repo, *PREFIXED[:7], "a", "b", "c")
    branch_commits(js_repo, "Change the cart", branch="cart")

    result = only(run_cli, js_repo, "branch-name")

    assert result.out == (
        "SKIP branch-name: no branch prefix convention: 7 of 10 branch names have one\n"
    )


def test_a_commit_subject_off_the_conventional_form_fails_and_is_named(
    js_repo: Repo, run_cli: RunCli
) -> None:
    history(js_repo, CONVENTIONAL)
    branch_commits(js_repo, "feat(cart): add the discount", "Fix the total")
    sha = js_repo.head()

    result = only(run_cli, js_repo, "commit-format")

    assert result.code == 1
    assert result.out == (
        "FAIL commit-format: 1 commit subject of 2 not in the Conventional Commits form, which "
        "12 of 13 commits on the base branch follow: expected "
        f"{conventions.CONVENTIONAL}: {sha[:12]} Fix the total\n"
    )
    assert result.next_lines[0].startswith("next: reword the commit subjects")


def test_conventional_branch_subjects_pass(js_repo: Repo, run_cli: RunCli) -> None:
    history(js_repo, CONVENTIONAL)
    branch_commits(js_repo, "feat(cart): add the discount", "fixup! feat(cart): add the discount")

    result = only(run_cli, js_repo, "commit-format")

    assert (result.code, result.out) == (
        0,
        "PASS commit-format: no subject of the 2 commits on the branch breaks the Conventional "
        "Commits form, which 12 of 13 commits on the base branch follow\n",
    )


def test_eighty_percent_of_the_base_branch_is_enough_and_less_is_no_convention(
    js_repo: Repo, run_cli: RunCli
) -> None:
    history(js_repo, CONVENTIONAL[:8] + PLAIN[:1])
    branch_commits(js_repo, "Fix the total")

    enforced = only(run_cli, js_repo, "commit-format")
    js_repo.git("switch", "main")
    history(js_repo, PLAIN[:1])
    js_repo.git("switch", BRANCH)
    js_repo.git("rebase", "main")
    loose = only(run_cli, js_repo, "commit-format")

    assert enforced.code == 1
    assert "8 of 10 commits on the base branch follow" in enforced.out
    assert loose.out == (
        "SKIP commit-format: no commit subject format: 8 of 11 commits on the base branch "
        "follow Conventional Commits\n"
    )


def test_too_short_a_history_tells_no_format(js_repo: Repo, run_cli: RunCli) -> None:
    history(js_repo, CONVENTIONAL[:8])
    branch_commits(js_repo, "Fix the total")

    result = only(run_cli, js_repo, "commit-format")

    assert result.out == "SKIP commit-format: 9 commits on the base branch, 10 needed\n"


def test_reverts_do_not_count_on_the_base_branch(js_repo: Repo, run_cli: RunCli) -> None:
    history(js_repo, [*CONVENTIONAL[:8], 'Revert "feat(shop): add item 1"'])
    branch_commits(js_repo, "Fix the total")

    result = only(run_cli, js_repo, "commit-format")

    assert result.out == "SKIP commit-format: 9 commits on the base branch, 10 needed\n"


def test_a_base_branch_of_squashed_pull_requests_does_not_hold_branch_subjects(
    js_repo: Repo, run_cli: RunCli
) -> None:
    history(js_repo, [f"{subject} (#{n})" for n, subject in enumerate(CONVENTIONAL)])
    branch_commits(js_repo, "Fix the total")

    result = only(run_cli, js_repo, "commit-format")

    assert result.out == (
        "SKIP commit-format: 12 of 13 commits on the base branch are squashed pull requests, "
        "which do not keep the subjects of a branch\n"
    )


@pytest.mark.parametrize(
    ("name", "text"),
    [
        ("commitlint.config.js", "module.exports = {extends: ['@commitlint/config-conventional']}"),
        (".commitlintrc.yml", "extends:\n  - '@commitlint/config-angular'\n"),
    ],
)
def test_a_commitlint_config_with_a_conventional_preset_needs_no_history(
    js_repo: Repo, run_cli: RunCli, name: str, text: str
) -> None:
    js_repo.write(name, text)
    js_repo.commit("Add commitlint")
    js_repo.git("push", "origin", "main")
    branch_commits(js_repo, "Fix the total")

    result = only(run_cli, js_repo, "commit-format")

    assert result.code == 1
    assert f"which the commitlint config {name} requires: expected" in result.out


def test_a_commitlint_config_in_package_json_counts(js_repo: Repo, run_cli: RunCli) -> None:
    manifest = {"name": "shop", "commitlint": {"extends": ["@commitlint/config-conventional"]}}
    js_repo.write("package.json", json.dumps(manifest))
    js_repo.commit("Add commitlint")
    js_repo.git("push", "origin", "main")
    branch_commits(js_repo, "fix: round the total")

    result = only(run_cli, js_repo, "commit-format")

    assert result.out == (
        "PASS commit-format: no subject of the 1 commit on the branch breaks the Conventional "
        "Commits form, which the commitlint config package.json requires\n"
    )


def test_a_commitlint_config_with_another_preset_leaves_it_to_the_history(
    js_repo: Repo, run_cli: RunCli
) -> None:
    js_repo.write(".commitlintrc.json", '{"extends": ["@company/commitlint-jira"]}')
    js_repo.commit("Add commitlint")
    js_repo.git("push", "origin", "main")
    branch_commits(js_repo, "Fix the total")

    result = only(run_cli, js_repo, "commit-format")

    assert result.out == "SKIP commit-format: 2 commits on the base branch, 10 needed\n"


def test_a_branch_without_a_commit_has_no_subject_to_check(js_repo: Repo, run_cli: RunCli) -> None:
    history(js_repo, CONVENTIONAL)
    js_repo.story_branch()

    result = only(run_cli, js_repo, "commit-format")

    assert result.out == "SKIP commit-format: no commit on the branch\n"


def test_more_than_ten_wrong_subjects_are_counted_and_ten_named(
    js_repo: Repo, run_cli: RunCli
) -> None:
    history(js_repo, CONVENTIONAL)
    branch_commits(js_repo, *PLAIN)

    result = only(run_cli, js_repo, "commit-format")

    assert "12 commit subjects of 12 not in the Conventional Commits form" in result.out
    assert result.out.count("Add item") == 10
    assert result.out.endswith("; and 2 more\n")


TEMPLATE = (
    "## Summary\n\n<!-- What changed?\n## Not a heading\n-->\n\n"
    "```md\n## Example only\n```\n\n### How to test\n\n- [ ] steps\n\n## Screenshots ##\n"
)


def template_story(repo: Repo, path: str = ".github/pull_request_template.md") -> None:
    repo.write(path, TEMPLATE)
    repo.commit("Add a pull request template")
    repo.git("push", "origin", "main")
    branch_commits(repo, "Change the cart")


def test_no_template_means_no_heading_to_check(js_repo: Repo, run_cli: RunCli) -> None:
    branch_commits(js_repo, "Change the cart")

    result = only(run_cli, js_repo, "pr-template")

    assert result.out == "SKIP pr-template: no pull request template\n"


def test_without_a_body_file_there_is_nothing_to_check(js_repo: Repo, run_cli: RunCli) -> None:
    template_story(js_repo)

    result = only(run_cli, js_repo, "pr-template")

    assert result.out == (
        "SKIP pr-template: no .gauntlet/pr.md, the pull request body is checked there\n"
    )


def test_a_body_without_a_heading_of_the_template_fails_and_names_it(
    js_repo: Repo, run_cli: RunCli
) -> None:
    template_story(js_repo)
    js_repo.write(".gauntlet/pr.md", "# Discount codes\n\n## summary:\n\nText.\n")

    result = only(run_cli, js_repo, "pr-template")

    assert result.code == 1
    assert result.out == (
        "FAIL pr-template: .gauntlet/pr.md lacks headings of .github/pull_request_template.md: "
        "expected '### How to test', '## Screenshots'\n"
    )
    assert "add the headings" in result.next_lines[0]


def test_a_body_with_every_heading_of_the_template_passes(js_repo: Repo, run_cli: RunCli) -> None:
    template_story(js_repo, "docs/PULL_REQUEST_TEMPLATE.md")
    js_repo.write(
        ".gauntlet/pr.md",
        "## Summary\nText.\n\n## How   to test\n\n## SCREENSHOTS\n\n## Approvals Used\n",
    )

    result = only(run_cli, js_repo, "pr-template")
    tree = only(run_cli, js_repo, "clean-tree")

    assert result.out == (
        "PASS pr-template: .gauntlet/pr.md has the 3 headings of docs/PULL_REQUEST_TEMPLATE.md\n"
    )
    assert tree.code == 0


def test_several_templates_without_a_default_leave_the_body_unchecked(
    js_repo: Repo, run_cli: RunCli
) -> None:
    js_repo.write(".github/PULL_REQUEST_TEMPLATE/feature.md", "## Feature\n")
    js_repo.write(".github/PULL_REQUEST_TEMPLATE/bug.md", "## Bug\n")
    js_repo.commit("Add templates")
    js_repo.git("push", "origin", "main")
    branch_commits(js_repo, "Change the cart")
    js_repo.write(".gauntlet/pr.md", "# Body\n")

    result = only(run_cli, js_repo, "pr-template")

    assert result.out == (
        "SKIP pr-template: 2 pull request templates in .github/PULL_REQUEST_TEMPLATE/ and no "
        "default one\n"
    )


def test_a_template_without_a_heading_has_nothing_to_check(js_repo: Repo, run_cli: RunCli) -> None:
    js_repo.write("pull_request_template.md", "Describe the change.\n")
    js_repo.commit("Add a template")
    js_repo.git("push", "origin", "main")
    branch_commits(js_repo, "Change the cart")

    result = only(run_cli, js_repo, "pr-template")

    assert result.out == "SKIP pr-template: pull_request_template.md has no heading\n"


def test_a_broken_convention_skips_no_later_check(js_repo: Repo, run_cli: RunCli) -> None:
    history(js_repo, CONVENTIONAL)
    branch_commits(js_repo, "Fix the total")
    js_repo.write(js_repo.source, "export const total = 1;\n")
    js_repo.commit("Change the cart")

    result = run_cli("gate", cwd=js_repo.root)

    assert result.code == 1
    assert "FAIL commit-format:" in result.out
    assert "earlier checks failed" not in result.out


def test_headings_skip_code_blocks_and_comments() -> None:
    assert conventions.headings(TEMPLATE) == ["## Summary", "### How to test", "## Screenshots"]


@pytest.mark.parametrize(
    "text",
    [
        "```\n## In code\n~~~\n## Still in code\n```\n## Shown\n",
        "````\n## In code\n```\n## Still in code\n````\n## Shown\n",
        "```\n## In code\n``` not a close\n## Still in code\n```\n## Shown\n",
    ],
)
def test_a_fence_closes_only_with_its_own_marker_at_least_as_long(text: str) -> None:
    assert conventions.headings(text) == ["## Shown"]


def test_bot_branches_are_no_part_of_the_convention(js_repo: Repo, run_cli: RunCli) -> None:
    bots = [f"dependabot/npm_and_yarn/lib-{n}" for n in range(5)] + [
        "renovate/react",
        "release-please--branches--main",
        "snyk-fix-1234",
        "imgbot/optimise",
    ]
    remote_branches(js_repo, *bots, "cart-total", "tax-rounding")
    branch_commits(js_repo, "Change the cart", branch="discount-codes")

    result = only(run_cli, js_repo, "branch-name")

    assert (result.code, result.out) == (
        0,
        "SKIP branch-name: 2 other branch names known, 10 needed\n",
    )


def test_a_branch_named_like_a_bot_branch_is_still_checked(js_repo: Repo, run_cli: RunCli) -> None:
    remote_branches(js_repo, *PREFIXED, "experiment")
    branch_commits(js_repo, "Change the cart", branch="dependabot/cart")

    result = only(run_cli, js_repo, "branch-name")

    assert result.code == 1
    assert result.out.startswith("FAIL branch-name: 'dependabot/cart' has no prefix")


@pytest.mark.parametrize(
    "text",
    [
        "// see @commitlint/config-conventional\nmodule.exports = {extends: ['@company/jira']}",
        "module.exports = {rules: {'subject-case': [2, 'never', 'config-conventional']}}",
    ],
)
def test_a_preset_named_outside_extends_does_not_count(
    js_repo: Repo, run_cli: RunCli, text: str
) -> None:
    js_repo.write("commitlint.config.js", text)
    js_repo.commit("Add commitlint")
    js_repo.git("push", "origin", "main")
    branch_commits(js_repo, "Fix the total")

    result = only(run_cli, js_repo, "commit-format")

    assert result.out == "SKIP commit-format: 2 commits on the base branch, 10 needed\n"


@pytest.mark.parametrize("key", ["parserPreset", "type-case", "headerPattern"])
def test_a_commitlint_config_that_changes_the_format_is_left_to_commitlint(
    js_repo: Repo, run_cli: RunCli, key: str
) -> None:
    text = f"module.exports = {{extends: ['@commitlint/config-conventional'], {key}: 'x'}}"
    js_repo.write("commitlint.config.js", text)
    js_repo.commit("Add commitlint")
    js_repo.git("push", "origin", "main")
    branch_commits(js_repo, "Fix the total")

    result = only(run_cli, js_repo, "commit-format")

    assert result.out == (
        f"SKIP commit-format: the commitlint config commitlint.config.js sets {key}, so "
        "commitlint checks the commit subjects\n"
    )


@pytest.mark.parametrize(
    "comment",
    [
        "// parserPreset: 'custom'\n",
        "/* type-case: [2, 'always', 'upper-case'] */\n",
        "# headerPattern: x\n",
    ],
)
def test_a_setting_in_a_comment_does_not_change_the_format(
    js_repo: Repo, run_cli: RunCli, comment: str
) -> None:
    text = comment + "module.exports = {extends: ['@commitlint/config-conventional']}"
    js_repo.write("commitlint.config.js", text)
    js_repo.commit("Add commitlint")
    js_repo.git("push", "origin", "main")
    branch_commits(js_repo, "Fix the total")

    result = only(run_cli, js_repo, "commit-format")

    assert "which the commitlint config commitlint.config.js requires: expected" in result.out
