import os
from pathlib import Path

import pytest

from gauntlet import git_ops
from gauntlet.errors import UsageError
from tests.conftest import Repo, RunCli, run_git

DEP_DIRS = ("node_modules", ".venv")


def test_state_dir_is_created_inside_the_git_common_dir(repo: Repo) -> None:
    assert not (repo.root / ".git" / "gauntlet").exists()

    state = git_ops.state_dir(repo.root)

    assert state == repo.root / ".git" / "gauntlet"
    assert state.is_dir()
    assert git_ops.state_dir(repo.root) == state


def test_state_dir_is_shared_by_a_linked_worktree(repo: Repo) -> None:
    assert git_ops.state_dir(repo.linked_worktree()) == git_ops.state_dir(repo.root)


def test_exclude_local_paths_appends_once_and_keeps_what_was_there(repo: Repo) -> None:
    exclude = repo.root / ".git" / "info" / "exclude"
    exclude.write_text("*.log\n/.gauntlet/qa/\nscratch", encoding="utf-8")
    ignore_file = (repo.root / ".gitignore").read_text(encoding="utf-8")

    git_ops.exclude_local_paths(repo.root)
    once = exclude.read_text(encoding="utf-8")
    git_ops.exclude_local_paths(repo.root)

    assert once == (
        "*.log\n/.gauntlet/qa/\nscratch\n"
        "/.gauntlet/plan.md\n/.gauntlet/approvals.json\n/.gauntlet/review.json\n/.gauntlet/cache/\n"
    )
    assert exclude.read_text(encoding="utf-8") == once
    assert (repo.root / ".gitignore").read_text(encoding="utf-8") == ignore_file


def test_exclude_local_paths_creates_a_missing_exclude_file(repo: Repo) -> None:
    exclude = repo.root / ".git" / "info" / "exclude"
    exclude.unlink(missing_ok=True)
    if exclude.parent.exists():
        exclude.parent.rmdir()

    git_ops.exclude_local_paths(repo.root)

    assert exclude.read_text(encoding="utf-8").splitlines() == list(git_ops.LOCAL_PATHS)


def test_exclude_local_paths_leaves_committed_gauntlet_files_visible(repo: Repo) -> None:
    git_ops.exclude_local_paths(repo.root)
    repo.write(".gauntlet/setup.md", "setup\n")
    repo.write(".gauntlet/plan.md", "plan\n")

    assert repo.git("status", "--porcelain", "--untracked-files=all") == "?? .gauntlet/setup.md"


def test_base_commit_takes_the_given_ref(repo: Repo) -> None:
    first = repo.head()
    repo.story_branch()
    repo.write("notes.txt", "one\n")
    second = repo.commit("Add notes")
    repo.git("tag", "checkpoint")

    assert git_ops.base_commit(repo.root, "main") == first
    assert git_ops.base_commit(repo.root, "main", "checkpoint") == second
    assert git_ops.base_commit(repo.root, "main", second[:10]) == second


@pytest.mark.parametrize("ref", ["no-such-branch", "--output=/tmp/x", "HEAD:README.md"])
def test_base_commit_refuses_a_ref_that_is_not_a_commit(repo: Repo, ref: str) -> None:
    with pytest.raises(UsageError, match="does not name a commit"):
        git_ops.base_commit(repo.root, "main", ref)


def test_base_commit_says_what_to_fetch_when_the_default_branch_has_no_remote_copy(
    repo: Repo,
) -> None:
    with pytest.raises(UsageError, match="origin/develop") as raised:
        git_ops.base_commit(repo.root, "develop")

    assert "git fetch origin develop" in raised.value.next_step


def test_base_commit_ignores_a_local_branch_named_like_the_remote_one(repo: Repo) -> None:
    fork = repo.head()
    repo.story_branch()
    repo.write("notes.txt", "one\n")
    repo.commit("Add notes")
    repo.git("branch", "origin/main", "HEAD")

    assert git_ops.base_commit(repo.root, "main") == fork


def test_changed_files_counts_committed_uncommitted_and_untracked_work(repo: Repo) -> None:
    base = repo.head()
    repo.story_branch()
    repo.write("committed.txt", "one\n")
    repo.git("rm", "--quiet", ".gitignore")
    repo.commit("Add a file and drop the ignore file")
    repo.write("README.md", "# Shop\n\nA bigger shop.\n")
    repo.write("docs/new guide.md", "guide\n")
    (repo.root / repo.source).unlink()

    present, deleted = git_ops.changed_files(repo.root, base)

    assert "committed.txt" in present
    assert "README.md" in present
    assert "docs/new guide.md" in present
    assert deleted == sorted([".gitignore", repo.source])
    assert repo.source not in present


def test_changed_files_is_empty_when_nothing_changed(repo: Repo) -> None:
    repo.story_branch()

    assert git_ops.changed_files(repo.root, repo.head()) == ([], [])
    assert git_ops.changed_lines(repo.root, repo.head()) == {}
    assert git_ops.renamed(repo.root, repo.head()) == {}


def test_changed_lines_gives_ranges_in_present_line_numbers(repo: Repo) -> None:
    base = repo.head()
    repo.story_branch()
    repo.write("README.md", "# The Shop\n\nA small shop.\nOpen daily.\nClosed never.\n")
    repo.write("committed.txt", "one\ntwo\nthree\n")
    repo.commit("Reword the README and add a file")
    repo.write("committed.txt", "one\ntwo\nthree\nfour\n")
    repo.write("docs/new guide.md", "first\nsecond\n")
    repo.write("empty.txt", "")

    assert git_ops.changed_lines(repo.root, base) == {
        "README.md": [(1, 1), (4, 5)],
        "committed.txt": [(1, 4)],
        "docs/new guide.md": [(1, 2)],
    }


def test_changed_lines_skips_lines_that_were_only_removed(repo: Repo) -> None:
    base = repo.head()
    repo.story_branch()
    repo.write("README.md", "# Shop\n")

    assert git_ops.changed_lines(repo.root, base) == {}
    assert git_ops.changed_files(repo.root, base) == (["README.md"], [])


def test_changed_lines_can_be_limited_to_some_files(repo: Repo) -> None:
    base = repo.head()
    repo.story_branch()
    repo.write("README.md", "# Shop\n\nA small shop.\nOpen daily.\n")
    repo.write("n*.txt", "one\n")
    repo.write("notes.txt", "one\n")

    assert git_ops.changed_lines(repo.root, base, ["README.md", "n*.txt"]) == {
        "README.md": [(4, 4)],
        "n*.txt": [(1, 1)],
    }


def test_changed_lines_reads_file_names_git_quotes(repo: Repo) -> None:
    base = repo.head()
    repo.story_branch()
    repo.write('say "hi".txt', "one\n")
    repo.write("tab\there.txt", "one\n")
    repo.write("back\\slash.txt", "one\n")
    repo.write("café.txt", "one\n")
    repo.commit("Add files with unusual names")

    assert git_ops.changed_lines(repo.root, base) == {
        'say "hi".txt': [(1, 1)],
        "tab\there.txt": [(1, 1)],
        "back\\slash.txt": [(1, 1)],
        "café.txt": [(1, 1)],
    }


def test_changed_lines_never_reads_file_content_as_a_diff_header(repo: Repo) -> None:
    base = repo.head()
    repo.story_branch()
    repo.write(
        "README.md",
        "# Shop\nx\r+++ b/hidden.txt\n\nA small shop.\n++ b/hidden.txt\n@@ -1 +1,90 @@\n",
    )

    assert git_ops.changed_lines(repo.root, base) == {"README.md": [(2, 2), (5, 6)]}


def test_changed_lines_holds_under_the_developers_diff_settings(repo: Repo) -> None:
    base = repo.head()
    repo.story_branch()
    repo.write("README.md", "# Shop\n\nA small shop.\nOpen daily.\n")
    repo.git("config", "diff.mnemonicPrefix", "true")
    repo.git("config", "diff.noprefix", "true")
    repo.git("config", "diff.renames", "false")
    repo.git("mv", repo.source, "moved.txt")

    assert git_ops.changed_lines(repo.root, base) == {"README.md": [(4, 4)]}
    assert git_ops.renamed(repo.root, base) == {repo.source: "moved.txt"}


def test_renamed_maps_old_names_to_new_names(repo: Repo) -> None:
    base = repo.head()
    repo.story_branch()
    (repo.root / "docs").mkdir()
    repo.git("mv", "README.md", "docs/README.md")
    repo.commit("Move the README")

    assert git_ops.renamed(repo.root, base) == {"README.md": "docs/README.md"}
    assert git_ops.changed_files(repo.root, base) == (["docs/README.md"], [])


def test_renamed_pairs_a_removed_file_with_its_untracked_new_name(repo: Repo) -> None:
    base = repo.head()
    repo.story_branch()
    text = (repo.root / repo.source).read_text(encoding="utf-8")
    repo.git("rm", "--quiet", repo.source)
    repo.write("lib/basket.txt", text)
    status = repo.git("status", "--porcelain")

    assert git_ops.renamed(repo.root, base) == {repo.source: "lib/basket.txt"}
    assert repo.git("status", "--porcelain") == status
    assert "lib/basket.txt" not in repo.git("ls-files")


def test_link_deps_links_only_folders_the_checkout_has(repo: Repo, tmp_path: Path) -> None:
    tree = tmp_path / "tree"
    tree.mkdir()
    repo.write("packages/web/node_modules/pkg/index.js", "")

    linked = git_ops.link_deps(
        repo.root, tree, [repo.dep_dir, "packages/web/node_modules", "vendor"]
    )

    assert linked == [repo.dep_dir, "packages/web/node_modules"]
    assert (tree / "packages/web/node_modules").resolve() == (
        repo.root / "packages/web/node_modules"
    )
    assert not (tree / "vendor").exists()


def test_link_deps_keeps_a_folder_the_tree_already_has(repo: Repo, tmp_path: Path) -> None:
    tree = tmp_path / "tree"
    (tree / repo.dep_dir).mkdir(parents=True)

    assert git_ops.link_deps(repo.root, tree, [repo.dep_dir]) == []
    assert not (tree / repo.dep_dir).is_symlink()


def test_tree_remove_deletes_an_installed_folder_but_never_what_a_link_leads_to(
    repo: Repo, run_cli: RunCli
) -> None:
    repo.write("packages/web/node_modules/pkg/index.js", "")
    repo.write(".gauntlet.json", '{"depDirs": ["node_modules", ".venv", "packages/web/.venv"]}')
    tree = Path(run_cli("tree", "create", "--ref", "HEAD", "--name", "t", cwd=repo.root).out[:-1])
    installed = tree / "packages" / "api" / "node_modules" / "pkg"
    installed.mkdir(parents=True)
    (tree / "packages" / "web").mkdir(parents=True)
    (tree / "packages" / "web" / "node_modules").symlink_to(
        repo.root / "packages" / "web" / "node_modules"
    )

    result = run_cli("tree", "remove", "t", cwd=repo.root)

    assert result.code == 0
    assert not tree.exists()
    assert (repo.root / repo.dep_file).is_file()
    assert (repo.root / "packages/web/node_modules/pkg/index.js").is_file()


def test_clear_deps_unlinks_links_and_keeps_tracked_folders(
    python_repo: Repo, run_cli: RunCli
) -> None:
    repo = python_repo
    repo.write("vendor/node_modules/kept/index.js", "")
    repo.commit("Vendor a package")
    tree = Path(run_cli("tree", "create", "--ref", "HEAD", "--name", "t", cwd=repo.root).out[:-1])
    (tree / "vendor" / "node_modules" / "node_modules").mkdir()

    left = git_ops.clear_deps(repo.root, tree, DEP_DIRS)

    assert left == []
    assert not os.path.lexists(tree / ".venv")
    assert (tree / "vendor/node_modules/kept/index.js").is_file()
    assert (repo.root / ".venv" / "pyvenv.cfg").is_file()


def test_clear_deps_refuses_a_folder_that_is_not_a_throwaway_tree(repo: Repo) -> None:
    with pytest.raises(UsageError, match="is not a throwaway tree"):
        git_ops.clear_deps(repo.root, repo.root, DEP_DIRS)

    assert (repo.root / repo.dep_file).is_file()


def test_tree_create_without_a_name_makes_a_new_tree_each_time(repo: Repo, run_cli: RunCli) -> None:
    repo.story_branch()

    first = run_cli("tree", "create", cwd=repo.root)
    second = run_cli("tree", "create", cwd=repo.root)

    assert (first.code, second.code) == (0, 0)
    assert first.out != second.out
    assert Path(first.out.strip()).parent == git_ops.trees_dir(repo.root)
    assert run_git(Path(second.out.strip()), "rev-parse", "HEAD") == repo.head()


def test_tree_create_works_from_a_linked_worktree(repo: Repo, run_cli: RunCli) -> None:
    linked = repo.linked_worktree()
    (linked / repo.dep_dir).mkdir()

    result = run_cli("tree", "create", "--name", "from-linked", cwd=linked)
    tree = Path(result.out.strip())

    assert result.code == 0
    assert tree == repo.root / ".git" / "gauntlet" / "trees" / "from-linked"
    assert (tree / repo.dep_dir).resolve() == linked / repo.dep_dir
    assert run_cli("tree", "remove", "from-linked", cwd=repo.root).code == 0
    assert (linked / repo.dep_dir).is_dir()


def test_tree_create_refuses_a_name_that_is_taken(repo: Repo, run_cli: RunCli) -> None:
    run_cli("tree", "create", "--ref", "HEAD", "--name", "base", cwd=repo.root)

    result = run_cli("tree", "create", "--ref", "HEAD", "--name", "base", cwd=repo.root)

    assert result.code == 2
    assert "already exists" in result.err
    assert result.out == ""


@pytest.mark.parametrize("name", ["../escape", "a/b", ".hidden", "-x", "", "white space"])
def test_a_tree_name_outside_the_allowed_characters_is_refused(repo: Repo, name: str) -> None:
    with pytest.raises(UsageError, match="is not a usable tree name"):
        git_ops.create_tree(repo.root, repo.head(), name, DEP_DIRS)

    with pytest.raises(UsageError, match="is not a usable tree name"):
        git_ops.remove_tree(repo.root, name, DEP_DIRS)


def test_tree_create_refuses_an_unknown_ref(repo: Repo, run_cli: RunCli) -> None:
    result = run_cli("tree", "create", "--ref", "no-such-ref", cwd=repo.root)

    assert result.code == 2
    assert "'no-such-ref' does not name a commit" in result.err
    assert not any(git_ops.trees_dir(repo.root).glob("*"))


def test_tree_remove_of_an_unknown_name_exits_2(repo: Repo, run_cli: RunCli) -> None:
    result = run_cli("tree", "remove", "missing", cwd=repo.root)

    assert result.code == 2
    assert "there is no tree named 'missing'" in result.err


def test_tree_remove_drops_the_record_of_a_tree_deleted_by_hand(
    repo: Repo, run_cli: RunCli
) -> None:
    tree = Path(run_cli("tree", "create", "--ref", "HEAD", "--name", "t", cwd=repo.root).out[:-1])
    (tree / repo.dep_dir).unlink()
    for path in sorted(tree.rglob("*"), reverse=True):
        path.rmdir() if path.is_dir() else path.unlink()
    tree.rmdir()

    result = run_cli("tree", "remove", "t", cwd=repo.root)

    assert result.code == 0
    assert str(tree) not in repo.git("worktree", "list", "--porcelain")


def test_tree_remove_deletes_a_leftover_folder_git_has_no_record_of(
    repo: Repo, run_cli: RunCli
) -> None:
    leftover = git_ops.trees_dir(repo.root) / "half"
    (leftover / "src").mkdir(parents=True)
    (leftover / repo.dep_dir).symlink_to(repo.root / repo.dep_dir)

    result = run_cli("tree", "remove", "half", cwd=repo.root)

    assert result.code == 0
    assert not leftover.exists()
    assert (repo.root / repo.dep_file).is_file()


def test_tree_create_does_not_run_the_repositorys_checkout_hook(
    repo: Repo, run_cli: RunCli
) -> None:
    marker = repo.root.parent / "hook-ran"
    hook = repo.root / ".git" / "hooks" / "post-checkout"
    hook.parent.mkdir(exist_ok=True)
    hook.write_text(f'#!/bin/sh\ntouch "{marker}"\n', encoding="utf-8")
    hook.chmod(0o755)

    result = run_cli("tree", "create", "--ref", "HEAD", cwd=repo.root)

    assert result.code == 0
    assert not marker.exists()


def test_a_failed_git_command_is_reported_with_its_reason(repo: Repo) -> None:
    with pytest.raises(UsageError, match="git rev-parse --verify no-such-ref failed: fatal"):
        git_ops.git("rev-parse", "--verify", "no-such-ref", cwd=repo.root)


def test_a_missing_git_program_is_reported(repo: Repo, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("PATH", str(repo.root / "no-programs-here"))

    with pytest.raises(UsageError, match="git could not start"):
        git_ops.common_dir(repo.root)


def test_untracked_files_are_read_when_the_checkout_has_no_index_file(repo: Repo) -> None:
    index = repo.root / ".git" / "index"
    index.unlink()

    assert git_ops.changed_files(repo.root, repo.head()) == ([], [])
    assert not index.exists()


def test_tree_remove_keeps_the_tree_when_a_dependency_link_cannot_be_unlinked(
    repo: Repo, run_cli: RunCli, monkeypatch: pytest.MonkeyPatch
) -> None:
    tree = Path(run_cli("tree", "create", "--ref", "HEAD", "--name", "t", cwd=repo.root).out[:-1])
    locked = tree / "packages"
    locked.mkdir()
    stuck = locked / repo.dep_dir
    stuck.symlink_to(repo.root / repo.dep_dir)
    real_unlink = Path.unlink

    def unlink(self: Path, missing_ok: bool = False) -> None:
        if self == stuck:
            raise PermissionError("read-only folder")
        real_unlink(self, missing_ok=missing_ok)

    monkeypatch.setattr(Path, "unlink", unlink)

    result = run_cli("tree", "remove", "t", cwd=repo.root)

    assert result.code == 2
    assert f"{stuck} could not be removed" in result.err
    assert tree.is_dir()
    assert (repo.root / repo.dep_file).is_file()


def test_inherited_git_hook_variables_do_not_corrupt_a_linked_worktree_index(
    repo: Repo, run_cli: RunCli, monkeypatch: pytest.MonkeyPatch
) -> None:
    linked = repo.linked_worktree()
    (linked / "added.txt").write_text("story work\n", encoding="utf-8")
    run_git(linked, "add", "added.txt")
    git_dir = Path(run_git(linked, "rev-parse", "--git-dir")).resolve()
    index_file = git_dir / "index"
    before = index_file.read_bytes()
    monkeypatch.setenv("GIT_DIR", str(git_dir))
    monkeypatch.setenv("GIT_INDEX_FILE", str(index_file))

    created = run_cli("tree", "create", "--name", "hooked", cwd=linked)
    removed = run_cli("tree", "remove", "hooked", cwd=linked)

    assert (created.code, removed.code) == (0, 0)
    assert index_file.read_bytes() == before
    assert "added.txt" in run_git(linked, "diff", "--cached", "--name-only").splitlines()


def test_link_deps_never_creates_links_outside_the_tree_through_a_parent_symlink(
    repo: Repo, tmp_path: Path
) -> None:
    outside = tmp_path / "outside"
    outside.mkdir()
    (repo.root / "shared").symlink_to(outside)
    base = repo.commit("Track a symlinked folder")
    repo.git("rm", "--quiet", "shared")
    (repo.root / "shared" / "node_modules").mkdir(parents=True)
    tree = git_ops.create_tree(repo.root, base, "t", ["shared/node_modules"])

    assert not (outside / "node_modules").exists()
    assert not (tree / "shared" / "node_modules").exists()
