import hashlib
import os
import shutil
from pathlib import Path

import pytest

from gauntlet.core import git_ops
from gauntlet.core.errors import UsageError
from tests.conftest import README, Repo, RunCli, run_git, trees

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
        "/.gauntlet/approvals.json\n/.gauntlet/review.json\n"
        "/.gauntlet/pr.md\n"
    )
    assert exclude.read_text(encoding="utf-8") == once
    assert (repo.root / ".gitignore").read_text(encoding="utf-8") == ignore_file


def test_exclude_local_paths_creates_a_missing_exclude_file(repo: Repo) -> None:
    exclude = repo.root / ".git" / "info" / "exclude"
    exclude.unlink(missing_ok=True)
    if exclude.parent.exists():
        exclude.parent.rmdir()

    git_ops.exclude_local_paths(repo.root)

    import stat

    assert "/.gauntlet/plan.md" not in git_ops.LOCAL_PATHS
    assert exclude.read_text(encoding="utf-8").splitlines() == list(git_ops.LOCAL_PATHS)
    assert stat.S_IMODE(exclude.stat().st_mode) == 0o644


def test_exclude_local_paths_leaves_committed_gauntlet_files_visible(repo: Repo) -> None:
    git_ops.exclude_local_paths(repo.root)
    repo.write(".gauntlet/setup.md", "setup\n")
    repo.write(".gauntlet/plan.md", "plan\n")
    repo.write(".gauntlet/approvals.json", "{}\n")

    assert repo.git("status", "--porcelain", "--untracked-files=all") == (
        "?? .gauntlet/plan.md\n?? .gauntlet/setup.md"
    )


def test_s602_local_paths_omits_plan_and_exclude_local_paths_prunes_legacy_plan(
    repo: Repo,
) -> None:
    assert "/.gauntlet/plan.md" not in git_ops.LOCAL_PATHS
    assert "/.gauntlet/plan.md" in git_ops.RETIRED_LOCAL_PATHS
    assert not git_ops.is_local_path(".gauntlet/plan.md")
    assert git_ops.is_gauntlet_artifact(".gauntlet/plan.md")
    assert not git_ops.is_gauntlet_artifact("src/app.py")

    exclude = repo.root / ".git" / "info" / "exclude"
    exclude.write_text(
        "*.log\n  /.gauntlet/plan.md  \n/.gauntlet/approvals.json\n",
        encoding="utf-8",
    )

    git_ops.exclude_local_paths(repo.root)
    lines = exclude.read_text(encoding="utf-8").splitlines()
    assert "/.gauntlet/plan.md" not in [ln.strip() for ln in lines]
    assert "*.log" in lines
    for entry in git_ops.LOCAL_PATHS:
        assert entry in lines

    # Pruning the only line with empty paths leaves an empty file cleanly.
    exclude.write_text("/.gauntlet/plan.md\n", encoding="utf-8")
    git_ops.exclude_local_paths(repo.root, ())
    assert exclude.read_text(encoding="utf-8") == ""

    # Restoring normal excludes allows git add -- .gauntlet/plan.md without --force.
    git_ops.exclude_local_paths(repo.root)
    repo.write(".gauntlet/plan.md", "# Plan\n")
    repo.git("add", "--", ".gauntlet/plan.md")
    repo.git("commit", "--only", "-m", "Commit plan", "--", ".gauntlet/plan.md")
    assert repo.git("status", "--porcelain", "--untracked-files=all") == ""


def test_base_commit_is_where_head_left_the_given_ref(repo: Repo) -> None:
    first = repo.head()
    repo.git("switch", "--create", "release")
    repo.write("notes.txt", "release\n")
    release = repo.commit("Add release notes")
    repo.git("switch", "--create", "feat/cart", first)
    repo.write("cart.txt", "one\n")
    second = repo.commit("Add the cart")
    repo.git("tag", "checkpoint")
    repo.write("cart.txt", "two\n")
    repo.commit("Change the cart")

    assert git_ops.base_commit(repo.root, "main") == first
    assert git_ops.base_commit(repo.root, "main", "release") == first != release
    assert git_ops.base_commit(repo.root, "main", "checkpoint") == second
    assert git_ops.base_commit(repo.root, "main", second[:10]) == second


def test_base_commit_refuses_a_ref_with_no_history_in_common(repo: Repo) -> None:
    repo.git("switch", "--orphan", "elsewhere")
    repo.write("other.txt", "other\n")
    repo.commit("Start something else")
    repo.git("switch", "main")

    with pytest.raises(UsageError, match="no commit in common with 'elsewhere'") as raised:
        git_ops.base_commit(repo.root, "main", "elsewhere")

    assert "--base" in raised.value.next_step


def test_uncommitted_lists_changed_staged_renamed_and_untracked_files(repo: Repo) -> None:
    repo.write("old name.txt", "kept\n")
    repo.commit("Add a file")
    repo.git("mv", "old name.txt", "new name.txt")
    repo.write(repo.source, "changed\n")
    repo.write("staged.txt", "staged\n")
    repo.git("add", "staged.txt")
    repo.write("notes/untracked.txt", "untracked\n")
    repo.write(f"{repo.dep_dir}/ignored.txt", "ignored\n")

    assert sorted(git_ops.uncommitted(repo.root)) == sorted(
        ["new name.txt", repo.source, "staged.txt", "notes/untracked.txt"]
    )


def test_uncommitted_is_empty_in_a_clean_checkout(repo: Repo) -> None:
    assert git_ops.uncommitted(repo.root) == []


def test_status_records_keep_status_letters_names_and_old_names_but_no_ignored_file(
    repo: Repo,
) -> None:
    repo.write("old name.txt", "kept\n")
    repo.commit("Add a file")
    repo.git("mv", "old name.txt", "new name.txt")
    repo.write(repo.source, "changed\n")
    repo.write("notes/untracked.txt", "untracked\n")
    repo.write(f"{repo.dep_dir}/ignored.txt", "ignored\n")

    assert sorted(git_ops.status_records(repo.root)) == sorted(
        [
            "R  new name.txt\0old name.txt",
            f" M {repo.source}",
            "?? notes/untracked.txt",
        ]
    )


def test_status_records_are_empty_in_a_clean_checkout(repo: Repo) -> None:
    assert git_ops.status_records(repo.root) == ()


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


def test_tracked_names_the_files_git_tracks_among_the_given_ones(repo: Repo) -> None:
    repo.write("notes.txt", "untracked\n")
    repo.write(f"{repo.dep_dir}/extra.txt", "ignored\n")
    repo.write("docs/*.md", "a file with a pattern as its name\n")
    repo.write("docs/guide.md", "tracked\n")
    repo.git("add", "docs/guide.md")
    paths = ["README.md", "notes.txt", f"{repo.dep_dir}/extra.txt", "gone.txt", "docs/*.md"]

    assert git_ops.tracked(repo.root, paths) == {"README.md"}
    assert git_ops.tracked(repo.root, [repo.source, "docs/guide.md"]) == {
        repo.source,
        "docs/guide.md",
    }
    assert git_ops.tracked(repo.root, []) == set()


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


def test_line_counts_adds_the_added_and_the_removed_lines_of_each_changed_file(repo: Repo) -> None:
    repo.write("old.txt", "one\ntwo\nthree\n")
    repo.write("long name.txt", "a\nb\nc\nd\ne\nf\ng\nh\n")
    repo.write("logo.png", "\0one\n")
    base = repo.commit("Add files")
    repo.story_branch()
    repo.write("README.md", README.replace("A small shop.", "A shop.\nIt is small.\n"))
    repo.write("logo.png", "\0two\n\0three\n")
    repo.git("rm", "--quiet", "old.txt")
    (repo.root / "docs").mkdir()
    repo.git("mv", "long name.txt", "docs/new name.txt")
    repo.write("docs/new name.txt", "a\nb\nc\nd\ne\nf\ng\nh\ni\n")
    repo.commit("Change files")
    repo.write("staged.txt", "1\n2\n")
    repo.git("add", "staged.txt")
    repo.write("untracked.txt", "1\n2\n3\n4\n")
    status = repo.git("status", "--porcelain")

    assert git_ops.line_counts(repo.root, base) == {
        "README.md": 4,
        "docs/new name.txt": 1,
        "logo.png": 0,
        "old.txt": 3,
        "staged.txt": 2,
        "untracked.txt": 4,
    }
    assert repo.git("status", "--porcelain") == status


def test_line_counts_of_an_unchanged_branch_are_empty(repo: Repo) -> None:
    assert git_ops.line_counts(repo.root, repo.head()) == {}


def test_commits_since_lists_the_commits_oldest_first_with_the_blob_of_each_changed_file(
    repo: Repo,
) -> None:
    repo.write("old.txt", "old\n")
    repo.write("moved.txt", "moved\n")
    base = repo.commit("Add files")
    repo.story_branch()
    repo.write("a b.txt", "one\n")
    repo.write(repo.source, "changed\n")
    first = repo.commit("First")
    repo.git("rm", "--quiet", "old.txt")
    (repo.root / "docs").mkdir()
    repo.git("mv", "moved.txt", "docs/moved.txt")
    (repo.root / "link").symlink_to("a b.txt")
    second = repo.commit("Second")
    repo.git("commit", "--allow-empty", "--message", "Empty")
    third = repo.head()
    repo.write("uncommitted.txt", "later\n")

    found = git_ops.commits_since(repo.root, base)

    blob = git_ops.files_at(repo.root, third)
    assert [commit.sha for commit in found] == [first, second, third]
    assert found[0].files == {"a b.txt": blob["a b.txt"], repo.source: blob[repo.source]}
    assert found[1].files == {
        "docs/moved.txt": blob["docs/moved.txt"],
        "link": None,
        "moved.txt": None,
        "old.txt": None,
    }
    assert found[2].files == {}
    assert git_ops.commits_since(repo.root, third) == []


def test_commits_since_follows_first_parents_and_shows_what_a_merge_brought_in(
    repo: Repo,
) -> None:
    fork = repo.head()
    repo.story_branch()
    repo.write("story.txt", "story\n")
    story = repo.commit("Story work")
    repo.git("switch", "main")
    repo.write("main.txt", "main\n")
    moved = repo.commit("Main moves on")
    repo.git("switch", "feat/cart")
    repo.git("merge", "--no-edit", "main")
    merge = repo.head()

    found = git_ops.commits_since(repo.root, fork)

    assert [commit.sha for commit in found] == [story, merge]
    assert list(found[1].files) == ["main.txt"]
    assert [commit.sha for commit in git_ops.commits_since(repo.root, moved)] == [story, merge]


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


def test_trees_live_in_the_cache_folder_under_a_key_of_the_clone(
    repo: Repo, isolated_cache: Path
) -> None:
    key = hashlib.sha256(os.fsencode(repo.root / ".git")).hexdigest()[:12]

    trees = git_ops.trees_dir(repo.root)

    assert trees == isolated_cache / "gauntlet" / "trees" / key
    assert ".git" not in trees.parts
    assert git_ops.trees_dir(repo.linked_worktree()) == trees
    assert git_ops.tree_path(repo.root, "base") == trees / "base"


def test_two_clones_keep_their_trees_apart(repo: Repo, tmp_path: Path) -> None:
    other = tmp_path / "second"
    run_git(tmp_path, "clone", "--quiet", str(repo.origin), str(other))

    assert git_ops.trees_dir(other.resolve()) != git_ops.trees_dir(repo.root)
    assert git_ops.trees_dir(other.resolve()).parent == git_ops.trees_dir(repo.root).parent


@pytest.mark.parametrize("cache_home", [None, "", "relative/cache"])
def test_trees_go_to_the_home_cache_without_a_usable_xdg_cache_home(
    repo: Repo, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, cache_home: str | None
) -> None:
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    if cache_home is None:
        monkeypatch.delenv("XDG_CACHE_HOME")
    else:
        monkeypatch.setenv("XDG_CACHE_HOME", cache_home)

    assert git_ops.trees_dir(repo.root).parent == home / ".cache" / "gauntlet" / "trees"


def test_a_tree_is_created_outside_every_git_folder_and_removed_again(
    repo: Repo, run_cli: RunCli
) -> None:
    created = run_cli("tree", "create", "--ref", "HEAD", "--name", "base", cwd=repo.root)
    tree = Path(created.out.strip())

    assert ".git" not in tree.parts
    assert repo.root not in tree.parents
    assert (tree / "README.md").is_file()
    assert (tree / ".git").is_file()
    assert run_cli("tree", "remove", "base", cwd=repo.root).code == 0
    assert not tree.exists()
    assert not (git_ops.common_dir(repo.root) / "gauntlet" / "trees").exists()


def test_tree_create_says_what_to_set_when_the_cache_folder_cannot_be_made(
    repo: Repo, run_cli: RunCli, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    blocker = tmp_path / "not-a-folder"
    blocker.write_text("a file\n", encoding="utf-8")
    monkeypatch.setenv("XDG_CACHE_HOME", str(blocker))

    result = run_cli("tree", "create", "--ref", "HEAD", cwd=repo.root)

    assert result.code == 2
    assert "the folder for throwaway trees could not be created" in result.err
    assert "XDG_CACHE_HOME" in result.next_lines[0]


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
    assert tree == git_ops.trees_dir(repo.root) / "from-linked"
    assert ".git" not in tree.parts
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
        git_ops.create_tree(repo.root, repo.head(), name, DEP_DIRS, ())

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


def test_tree_remove_of_a_leftover_folder_never_asks_a_repository_around_the_cache(
    repo: Repo, run_cli: RunCli, isolated_cache: Path
) -> None:
    run_git(isolated_cache, "init", "--quiet")
    leftover = git_ops.trees_dir(repo.root) / "half"
    (leftover / repo.dep_dir).mkdir(parents=True)
    (leftover / repo.dep_dir / "kept.txt").write_text("tracked around\n", encoding="utf-8")
    run_git(isolated_cache, "add", "--all")

    result = run_cli("tree", "remove", "half", cwd=repo.root)

    assert result.code == 0
    assert not leftover.exists()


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
    tree = git_ops.create_tree(repo.root, base, "t", ["shared/node_modules"], ())

    assert not (outside / "node_modules").exists()
    assert not (tree / "shared" / "node_modules").exists()


def base_and_tree(repo: Repo) -> tuple[str, Path]:
    """A base commit, a story on top of it that renames, edits, adds and deletes files, and a
    throwaway tree of the story's last commit."""
    files = (
        "src/old.ts",
        "src/edited.ts",
        "src/[id].ts",
        "src/i.ts",
        "src/a/b.ts",
        "src/deleted.ts",
        "src/swap",
    )
    for name in files:
        repo.write(name, f"base of {name}\n")
    base = repo.commit("Add the base files")
    repo.git("mv", "src/old.ts", "src/new.ts")
    repo.git("rm", "--quiet", "src/deleted.ts", "src/a/b.ts", "src/swap")
    edited = ("src/edited.ts", "src/[id].ts", "src/i.ts")
    for name in (*edited, "src/added.ts", "src/a", "src/x.ts", "src/swap/in.ts"):
        repo.write(name, f"story of {name}\n")
    head = repo.commit("Tell the story")
    return base, git_ops.create_tree(repo.root, head, "story", DEP_DIRS, ())


def test_rewind_files_gives_files_of_a_tree_the_content_of_another_commit(repo: Repo) -> None:
    base, tree = base_and_tree(repo)
    both = ["src/edited.ts", "src/added.ts", "src/[id].ts", "src/untracked.ts", "src/[a-z].ts"]
    gone, wanted = ["src/new.ts", *both], ["src/old.ts", *both]

    found = git_ops.rewind_files(tree, base, gone, wanted)

    assert found == ["src/old.ts", "src/edited.ts", "src/[id].ts"]
    kept = ("old.ts", "edited.ts", "[id].ts", "i.ts", "a", "x.ts")
    assert {name: (tree / "src" / name).read_text(encoding="utf-8") for name in kept} == {
        "old.ts": "base of src/old.ts\n",
        "edited.ts": "base of src/edited.ts\n",
        "[id].ts": "base of src/[id].ts\n",
        "i.ts": "story of src/i.ts\n",
        "a": "story of src/a\n",
        "x.ts": "story of src/x.ts\n",
    }
    assert not any((tree / "src" / name).exists() for name in ("new.ts", "added.ts", "deleted.ts"))
    assert repo.git("status", "--porcelain") == ""
    assert (repo.root / "src" / "new.ts").is_file()


def test_rewind_files_takes_a_folder_of_the_tree_out_of_the_way_and_skips_a_folder_of_the_commit(
    repo: Repo,
) -> None:
    base, tree = base_and_tree(repo)

    gone = ["src/a", "src/x.ts", "src/swap"]
    found = git_ops.rewind_files(tree, base, gone, ["src/a/b.ts", "src/a", "src", "src/swap"])

    assert found == ["src/a/b.ts", "src/swap"]
    assert (tree / "src" / "a" / "b.ts").read_text(encoding="utf-8") == "base of src/a/b.ts\n"
    assert (tree / "src" / "swap").read_text(encoding="utf-8") == "base of src/swap\n"
    assert not (tree / "src" / "x.ts").exists()
    assert not (tree / "src" / "deleted.ts").exists()


def test_rewind_files_leaves_the_tree_on_its_commit_when_the_other_commit_has_none_of_the_files(
    repo: Repo,
) -> None:
    base, tree = base_and_tree(repo)
    head = run_git(tree, "rev-parse", "HEAD")

    assert git_ops.rewind_files(tree, base, ["src/added.ts"], ["src/added.ts"]) == []
    assert run_git(tree, "rev-parse", "HEAD") == head != base
    assert (tree / "src" / "edited.ts").read_text(encoding="utf-8") == "story of src/edited.ts\n"
    assert not (tree / "src" / "added.ts").exists()


def test_rewind_files_does_not_run_the_repositorys_checkout_hook(repo: Repo) -> None:
    base, tree = base_and_tree(repo)
    marker = repo.root.parent / "hook-ran"
    hook = repo.root / ".git" / "hooks" / "post-checkout"
    hook.parent.mkdir(exist_ok=True)
    hook.write_text(f'#!/bin/sh\ntouch "{marker}"\n', encoding="utf-8")
    hook.chmod(0o755)

    assert git_ops.rewind_files(tree, base, ["src/edited.ts"], ["src/edited.ts"]) == [
        "src/edited.ts"
    ]
    assert not marker.exists()


def test_a_tree_gets_a_copy_of_each_local_file_and_folder_of_link_paths(repo: Repo) -> None:
    repo.write("next-env.d.ts", "/// types\n")
    repo.write("apps/web/.generated/routes/index.d.ts", "export {};\n")
    repo.write("apps/docs/next-env.d.ts", "/// docs\n")
    (repo.root / "apps/web/.generated/latest").symlink_to("no-such-build")
    link_paths = [
        "next-env.d.ts",
        "apps/web/.generated",
        "not-here.d.ts",
        "apps/docs/next-env.d.ts",
    ]

    tree = git_ops.create_tree(repo.root, repo.head(), "linked", DEP_DIRS, link_paths)
    file, folder = tree / "next-env.d.ts", tree / "apps/web/.generated"
    file.write_text("changed in the tree\n", encoding="utf-8")

    assert not file.is_symlink()
    assert not folder.is_symlink()
    assert (folder / "routes/index.d.ts").read_text(encoding="utf-8") == "export {};\n"
    assert (tree / "apps/docs/next-env.d.ts").read_text(encoding="utf-8") == "/// docs\n"
    assert os.readlink(folder / "latest") == "no-such-build"
    assert not os.path.lexists(tree / "not-here.d.ts")
    assert (repo.root / "next-env.d.ts").read_text(encoding="utf-8") == "/// types\n"
    git_ops.remove_tree(repo.root, "linked", DEP_DIRS)
    assert not tree.exists()
    assert (repo.root / "apps/web/.generated/routes/index.d.ts").is_file()


def test_copy_local_names_what_it_copied_and_keeps_what_the_tree_has(
    repo: Repo, tmp_path: Path
) -> None:
    tree = tmp_path / "tree"
    tree.mkdir()
    (tree / "kept.txt").write_text("of the commit\n", encoding="utf-8")
    repo.write("kept.txt", "local\n")
    repo.write("local/deep/a.txt", "a\n")
    repo.write("b.txt", "b\n")

    copied = git_ops.copy_local(
        repo.root, tree, ["kept.txt", "local", "missing", "local/deep/a.txt", "b.txt"]
    )

    assert copied == ["local", "b.txt"]
    assert (tree / "kept.txt").read_text(encoding="utf-8") == "of the commit\n"
    assert (tree / "local/deep/a.txt").read_text(encoding="utf-8") == "a\n"


def test_a_path_the_commit_tracks_keeps_the_content_of_the_commit(repo: Repo) -> None:
    repo.write("README.md", "# Shop\n\nNot committed.\n")

    tree = git_ops.create_tree(repo.root, repo.head(), "linked", DEP_DIRS, ["README.md"])

    assert (tree / "README.md").read_text(encoding="utf-8") == README


def test_a_local_path_is_never_copied_through_a_link_that_leads_out_of_the_tree(
    repo: Repo, tmp_path: Path
) -> None:
    outside = tmp_path / "outside"
    outside.mkdir()
    (repo.root / "shared").symlink_to(outside)
    base = repo.commit("Share a folder through a link")
    repo.git("rm", "--quiet", "shared")
    repo.write("shared/local.txt", "local\n")
    in_deps = f"{repo.dep_dir}/local.txt"
    repo.write(in_deps, "local\n")

    tree = git_ops.create_tree(
        repo.root, base, "linked", DEP_DIRS, ["shared/local.txt", in_deps, "shared"]
    )

    assert (tree / "shared").is_symlink()
    assert list(outside.iterdir()) == []
    assert (tree / in_deps).resolve() == repo.root / in_deps


def test_a_tree_whose_local_path_cannot_be_copied_is_removed_again(
    repo: Repo, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo.write("local.txt", "local\n")

    def fail(*_args: object) -> None:
        raise PermissionError("unreadable")

    monkeypatch.setattr(shutil, "copy2", fail)

    with pytest.raises(UsageError, match="'linkPaths' could not be copied into the tree 'linked'"):
        git_ops.create_tree(repo.root, repo.head(), "linked", DEP_DIRS, ["local.txt"])

    assert trees(repo) == []
    assert (repo.root / repo.dep_file).is_file()


def test_tree_create_copies_the_configured_link_paths(repo: Repo, run_cli: RunCli) -> None:
    repo.write(".gauntlet.json", '{"linkPaths": ["next-env.d.ts"]}')
    repo.write("next-env.d.ts", "/// types\n")

    tree = Path(run_cli("tree", "create", "--ref", "HEAD", "--name", "t", cwd=repo.root).out[:-1])

    assert (tree / "next-env.d.ts").read_text(encoding="utf-8") == "/// types\n"
    assert (tree / repo.dep_dir).is_symlink()


def test_files_at_lists_the_regular_files_of_a_commit_with_their_blob_ids(repo: Repo) -> None:
    before = set(repo.git("ls-files").splitlines())
    repo.write("docs/a guide of the café.md", "guide\n")
    repo.write("bin/run", "#!/bin/sh\n").chmod(0o755)
    (repo.root / "link.md").symlink_to("README.md")
    commit = repo.commit("Add files")
    repo.write("later.md", "later\n")
    repo.commit("Add a later file")

    files = git_ops.files_at(repo.root, commit)

    assert set(files) == before | {"docs/a guide of the café.md", "bin/run"}
    assert files["README.md"] == repo.git("rev-parse", f"{commit}:README.md")
    assert files["bin/run"] == repo.git("rev-parse", f"{commit}:bin/run")


def test_files_at_refuses_what_is_no_commit(repo: Repo) -> None:
    with pytest.raises(UsageError, match="git ls-tree -r -z no-such-commit failed"):
        git_ops.files_at(repo.root, "no-such-commit")


def test_read_blobs_gives_each_content_in_the_order_asked(repo: Repo) -> None:
    repo.write("lines.txt", "one\ntwo\n")
    repo.write("empty.txt", "")
    (repo.root / "bytes.bin").write_bytes(b"\x00\xff\n\n9 blob 3\n")
    files = git_ops.files_at(repo.root, repo.commit("Add files"))
    names = ["bytes.bin", "lines.txt", "empty.txt", "lines.txt"]

    contents = git_ops.read_blobs(repo.root, [files[name] for name in names])

    assert contents == [b"\x00\xff\n\n9 blob 3\n", b"one\ntwo\n", b"", b"one\ntwo\n"]
    assert git_ops.read_blobs(repo.root, []) == []


def test_read_blobs_refuses_an_id_that_holds_no_file_content(repo: Repo) -> None:
    folder = repo.git("rev-parse", "HEAD^{tree}")

    for unknown in ("0" * 40, folder):
        with pytest.raises(UsageError, match=f"found no file content under {unknown}"):
            git_ops.read_blobs(repo.root, [unknown])


def test_read_blobs_reports_a_git_that_fails(tmp_path: Path) -> None:
    with pytest.raises(UsageError, match="git cat-file --batch failed: fatal: not a git repo"):
        git_ops.read_blobs(tmp_path, ["0" * 40])


def test_copy_local_merges_into_an_existing_folder_without_overwriting_tracked_files(
    repo: Repo, tmp_path: Path
) -> None:
    repo.write("generated/.gitignore", "*\n!.gitignore\n")
    base = repo.commit("Track generated folder")
    repo.write("generated/types.d.ts", "export type T = 1;\n")
    outside = tmp_path / "secret.txt"
    outside.write_text("outside\n", encoding="utf-8")
    (repo.root / "escape.txt").symlink_to(outside)

    tree = git_ops.create_tree(repo.root, base, "merge-t", (), ["generated", "escape.txt"])
    try:
        assert (tree / "generated" / ".gitignore").read_text(encoding="utf-8") == "*\n!.gitignore\n"
        assert (tree / "generated" / "types.d.ts").read_text(encoding="utf-8") == (
            "export type T = 1;\n"
        )
        assert not (tree / "escape.txt").exists()
    finally:
        git_ops.remove_tree(repo.root, "merge-t", ())


def test_create_tree_removes_tree_and_record_when_link_deps_fails(python_repo: Repo) -> None:
    repo = python_repo
    repo.write("packages/web", "a regular file on the base commit\n")
    base = repo.commit("Track file at nested dep parent")
    repo.story_branch()
    (repo.root / "packages/web").unlink()
    repo.write("packages/web/node_modules/pkg/index.js", "")

    with pytest.raises(UsageError, match="depDirs"):
        git_ops.create_tree(repo.root, base, "bad-dep", ["packages/web/node_modules"], ())

    assert trees(repo) == []
    assert "bad-dep" not in repo.git("worktree", "list", "--porcelain")
    assert not git_ops.trees_dir(repo.root).exists()


def test_remove_tree_deletes_the_empty_repo_key_folder(python_repo: Repo) -> None:
    repo = python_repo
    git_ops.create_tree(repo.root, repo.head(), "only", DEP_DIRS, ())
    assert git_ops.trees_dir(repo.root).is_dir()

    git_ops.remove_tree(repo.root, "only", DEP_DIRS)

    assert not git_ops.trees_dir(repo.root).exists()


def test_sweep_stale_trees_removes_dead_gate_trees_and_keeps_manual_and_live_trees(
    python_repo: Repo,
) -> None:
    import subprocess
    import sys

    repo = python_repo
    base = repo.head()
    stale1 = git_ops.create_tree(repo.root, base, "gate-deadbeef1234-111111", DEP_DIRS, ())
    dead = git_ops.create_tree(repo.root, base, "baseline-deadbeef1234-222222", DEP_DIRS, ())
    # Release the flock on stale1 and dead to simulate earlier processes that exited/crashed.
    for path in (stale1, dead):
        fd = git_ops._HELD_LOCKS.pop(path.parent / f".{path.name}.lock", None)  # pyright: ignore[reportPrivateUsage]
        if fd is not None:
            os.close(fd)
    live = git_ops.create_tree(repo.root, base, "gate-deadbeef1234-333333", DEP_DIRS, ())
    manual = git_ops.create_tree(repo.root, base, "manual-tree", DEP_DIRS, ())
    try:
        removed = git_ops.sweep_stale_trees(repo.root, DEP_DIRS)

        assert removed == ["baseline-deadbeef1234-222222", "gate-deadbeef1234-111111"]
        assert live.is_dir()
        assert manual.is_dir()
        listed = repo.git("worktree", "list", "--porcelain")
        assert "gate-deadbeef1234-111111" not in listed
        assert "baseline-deadbeef1234-222222" not in listed
    finally:
        git_ops.remove_tree(repo.root, "gate-deadbeef1234-333333", DEP_DIRS)
        git_ops.remove_tree(repo.root, "manual-tree", DEP_DIRS)
    assert subprocess is not None and sys is not None


def test_concurrent_create_and_sweep_never_guts_live_tree(
    python_repo: Repo, tmp_path: Path
) -> None:
    import subprocess
    import sys
    import time

    repo = python_repo
    base = repo.head()
    ready = tmp_path / "ready"
    release = tmp_path / "release"
    helper = (
        "import pathlib, time\n"
        "from gauntlet.core import git_ops\n"
        f"root = pathlib.Path({str(repo.root)!r})\n"
        f"path = git_ops.create_tree(root, {base!r}, 'gate-concurrent-000001', ('.venv',), ())\n"
        f"pathlib.Path({str(ready)!r}).write_text(str(path), encoding='utf-8')\n"
        f"while not pathlib.Path({str(release)!r}).exists():\n"
        "    time.sleep(0.05)\n"
    )
    proc = subprocess.Popen([sys.executable, "-c", helper], env=os.environ.copy())
    try:
        deadline = time.monotonic() + 10
        while not ready.is_file() and time.monotonic() < deadline:
            assert proc.poll() is None
            time.sleep(0.05)
        assert ready.is_file()
        tree = Path(ready.read_text(encoding="utf-8"))

        # Sweep while the child process still holds the flock -> must NOT touch the live tree.
        assert git_ops.sweep_stale_trees(repo.root, DEP_DIRS) == []
        assert tree.is_dir()
    finally:
        release.write_text("go", encoding="utf-8")
        proc.wait(timeout=10)

    # Once the child exits without remove_tree (simulating SIGKILL), sweep removes it cleanly.
    assert git_ops.sweep_stale_trees(repo.root, DEP_DIRS) == ["gate-concurrent-000001"]
    assert not tree.exists()


def test_tree_create_rejects_reserved_gate_and_baseline_prefixes(
    js_repo: Repo, run_cli: RunCli
) -> None:
    for bad in ("gate-mine", "baseline-notes"):
        res = run_cli("tree", "create", "--ref", "HEAD", "--name", bad, cwd=js_repo.root)
        assert res.code == 2
        assert "reserved prefix" in res.err


def test_tree_env_returns_empty_when_venv_is_not_linked(tmp_path: Path) -> None:
    root = tmp_path / "root"
    tree = tmp_path / "tree"
    root.mkdir()
    tree.mkdir()
    (root / ".venv").mkdir()
    (root / ".venv" / "pyvenv.cfg").write_text("version = 3.12.0\n", encoding="utf-8")

    # Absent .venv in tree
    assert git_ops.tree_env(root, tree) == {}

    # Unlinked (real directory) .venv in tree is also ignored
    (tree / ".venv").mkdir()
    (tree / ".venv" / "pyvenv.cfg").write_text("version = 3.12.0\n", encoding="utf-8")
    assert git_ops.tree_env(root, tree) == {}


def test_tree_env_sets_uv_no_sync_and_maps_editable_pth_paths_into_tree(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = tmp_path / "root"
    tree = tmp_path / "tree"
    outside = tmp_path / "outside"
    for folder in (root / "src", root / "extra", tree / "src", tree / "extra", outside):
        folder.mkdir(parents=True)
    (root / ".venv").mkdir()
    (root / ".venv" / "pyvenv.cfg").write_text("version = 3.12.0\n", encoding="utf-8")
    site_dir = root / ".venv" / "lib" / "python3.12" / "site-packages"
    site_dir.mkdir(parents=True)
    # Includes duplicate entry and a venv-internal path (which must be skipped).
    (site_dir / "editable.pth").write_text(
        f"# editable install\n"
        f"{(root / 'src').resolve()}\n"
        f"{(root / 'src').resolve()}\n"
        f"../../../../extra\n"
        f"{site_dir.resolve()}\n"
        f"{outside.resolve()}\n",
        encoding="utf-8",
    )
    (tree / ".venv").symlink_to((root / ".venv").resolve())
    monkeypatch.setenv("PYTHONPATH", "/existing/lib")

    env = git_ops.tree_env(root, tree)

    assert env["UV_NO_SYNC"] == "1"
    entries = env["PYTHONPATH"].split(os.pathsep)
    assert entries == [
        str((tree.parent / f".{tree.name}.py").resolve()),
        str((tree / "src").resolve()),
        str((tree / "extra").resolve()),
        "/existing/lib",
    ]
    assert (Path(entries[0]) / "sitecustomize.py").is_file()


def test_tree_env_detects_nested_linked_venv(tmp_path: Path) -> None:
    root = tmp_path / "root"
    tree = tmp_path / "tree"
    (root / "backend" / ".venv").mkdir(parents=True)
    (root / "backend" / ".venv" / "pyvenv.cfg").write_text("version = 3.12.0\n", encoding="utf-8")
    (tree / "backend").mkdir(parents=True)
    (tree / "backend" / ".venv").symlink_to((root / "backend" / ".venv").resolve())

    env = git_ops.tree_env(root, tree, dep_dirs=("backend/.venv",))

    assert env["UV_NO_SYNC"] == "1"
    assert "PYTHONPATH" in env
    assert git_ops.tree_env(root, tree) == {}


def test_tree_env_maps_setuptools_and_editables_finders_and_fails_on_strict_or_unknown(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("PYTHONPATH", raising=False)
    real_root = tmp_path / "real_root"
    link_root = tmp_path / "link_root"
    tree = tmp_path / "tree"
    for folder in (real_root / "src" / "pkg", real_root / "ns" / "sub", tree / "src" / "pkg"):
        folder.mkdir(parents=True)
    (real_root / "lib" / "newpkg").mkdir(parents=True)
    link_root.symlink_to(real_root)
    (real_root / ".venv").mkdir()
    (real_root / ".venv" / "pyvenv.cfg").write_text("version = 3.12.0\n", encoding="utf-8")
    site_dir = real_root / ".venv" / "lib" / "python3.12" / "site-packages"
    site_dir.mkdir(parents=True)
    (tree / ".venv").symlink_to((real_root / ".venv").resolve())

    # 1. Setuptools MAPPING + NAMESPACES finder + new HEAD-only folder (must NOT raise)
    (site_dir / "__editable__.pkg.pth").write_text(
        "import __editable___pkg_finder; __editable___pkg_finder.install()\n", encoding="utf-8"
    )
    (site_dir / "__editable___pkg_finder.py").write_text(
        f"MAPPING: dict[str, str] = {{\n"
        f"    'pkg': {str((real_root / 'src' / 'pkg' / '__init__.py').resolve())!r},\n"
        f"    'newpkg': {str((real_root / 'lib' / 'newpkg' / '__init__.py').resolve())!r},\n"
        f"}}\n"
        f"NAMESPACES: dict[str, list[str]] = {{\n"
        f"    'ns': [{str((real_root / 'ns').resolve())!r}],\n"
        f"}}\n",
        encoding="utf-8",
    )
    env = git_ops.tree_env(link_root, tree)
    # Finder installs stay isolated via the shim without exposing unlisted sibling modules.
    assert env["PYTHONPATH"].split(os.pathsep) == [
        str((tree.parent / f".{tree.name}.py").resolve())
    ]

    # 2. Hatchling editables RedirectingFinder
    (site_dir / "__editable__.pkg.pth").unlink()
    (site_dir / "__editable___pkg_finder.py").unlink()
    (site_dir / "_editable_impl_pkg.pth").write_text(
        "import _editable_impl_pkg\n", encoding="utf-8"
    )
    (site_dir / "_editable_impl_pkg.py").write_text(
        f"F.map_package('pkg', {str((real_root / 'src' / 'pkg').resolve())!r})\n",
        encoding="utf-8",
    )
    env2 = git_ops.tree_env(link_root, tree)
    assert env2["PYTHONPATH"].split(os.pathsep) == [
        str((tree.parent / f".{tree.name}.py").resolve())
    ]

    # 3. Unknown custom finder mentioning checkout path -> UsageError
    (site_dir / "_editable_impl_pkg.py").write_text(
        f"CUSTOM = {str(real_root.resolve())!r}\n", encoding="utf-8"
    )
    with pytest.raises(UsageError, match="cannot be redirected"):
        git_ops.tree_env(link_root, tree)

    # 4. Real setuptools strict mode writes a plain-path .pth line under build/__editable__.*
    (site_dir / "_editable_impl_pkg.pth").unlink()
    (site_dir / "_editable_impl_pkg.py").unlink()
    strict_dir = real_root / "build" / "__editable__.pkg-0.1.0-py3-none-any"
    strict_dir.mkdir(parents=True)
    (site_dir / "__editable__.pkg-0.1.0.pth").write_text(
        f"{strict_dir.resolve()}\n", encoding="utf-8"
    )
    with pytest.raises(UsageError, match="setuptools strict mode"):
        git_ops.tree_env(link_root, tree)


def test_tree_create_removes_tree_when_tree_env_fails(python_repo: Repo, run_cli: RunCli) -> None:
    site_dir = python_repo.root / ".venv" / "lib" / "python3.12" / "site-packages"
    site_dir.mkdir(parents=True, exist_ok=True)
    strict_dir = python_repo.root / "build" / "__editable__.shop-0.1.0-py3-none-any"
    strict_dir.mkdir(parents=True, exist_ok=True)
    (site_dir / "__editable__.shop-0.1.0.pth").write_text(
        f"{strict_dir.resolve()}\n", encoding="utf-8"
    )

    failed = run_cli("tree", "create", "--ref", "HEAD", "--name", "badtree", cwd=python_repo.root)

    assert failed.code == 2
    assert "setuptools strict mode" in failed.err
    assert "uv sync --reinstall-package" in failed.err
    assert trees(python_repo) == []


def test_sweep_stale_trees_prunes_orphan_python_shim_directory(python_repo: Repo) -> None:
    folder = git_ops.trees_dir(python_repo.root)
    orphan_shim = folder / ".gate-dead123456-000001.py"
    orphan_shim.mkdir(parents=True)
    (orphan_shim / "sitecustomize.py").write_text("# orphan\n", encoding="utf-8")

    git_ops.sweep_stale_trees(python_repo.root, (".venv",))

    assert not orphan_shim.exists()
    assert not folder.exists()


def test_tree_create_prints_export_env_on_stderr_when_venv_is_linked(
    python_repo: Repo, run_cli: RunCli
) -> None:
    created = run_cli("tree", "create", "--ref", "HEAD", "--name", "pyt", cwd=python_repo.root)

    assert created.code == 0
    tree = Path(created.out.strip())
    assert tree.is_dir()
    assert "export UV_NO_SYNC=1 PYTHONPATH=" in created.err
    assert "export the variables above" in created.next_lines[0]
    assert run_cli("tree", "remove", "pyt", cwd=python_repo.root).code == 0
    assert not (tree.parent / ".pyt.py").exists()


def test_s13_external_dep_symlink_fingerprint_and_clone_link_paths(
    repo: Repo, tmp_path: Path
) -> None:
    repo.write(".env.local", "KEY=main\n")
    repo.write("secret.txt", "main secret\n")
    outside = tmp_path / "outside.txt"
    outside.write_text("outside\n", encoding="utf-8")
    linked = repo.linked_worktree()
    (linked / ".env.local").symlink_to(repo.root / ".env.local")
    (linked / "external.txt").symlink_to(outside)
    tree = tmp_path / "trees" / "tree"
    tree.mkdir(parents=True)
    traversals = [f"../{repo.root.name}/secret.txt", f"sub/../../{repo.root.name}/secret.txt"]

    copied = git_ops.copy_local(linked, tree, [".env.local", "external.txt", *traversals])

    assert copied == [".env.local"]
    assert (tree / ".env.local").read_text(encoding="utf-8") == "KEY=main\n"
    assert not (tree / ".env.local").is_symlink()
    assert not os.path.lexists(tree / "external.txt")
    assert not (tmp_path / "trees" / repo.root.name).exists()
    assert sorted(path.name for path in tree.iterdir()) == [".env.local"]


def test_main_worktree_is_the_first_worktree_or_the_checkout_itself(
    repo: Repo, tmp_path: Path
) -> None:
    linked = repo.linked_worktree()
    outside = tmp_path / "not-a-repo"
    outside.mkdir()

    assert git_ops.main_worktree(linked) == repo.root.resolve()
    assert git_ops.main_worktree(repo.root) == repo.root.resolve()
    assert git_ops.main_worktree(repo.origin) == repo.origin.resolve()
    assert git_ops.main_worktree(outside) == outside.resolve()


def test_main_worktree_of_a_worktree_of_a_bare_clone_is_that_worktree(
    repo: Repo, tmp_path: Path
) -> None:
    linked = tmp_path / "from-bare"
    run_git(repo.origin, "worktree", "add", str(linked), "main")

    assert git_ops.main_worktree(linked) == linked.resolve()


def test_copy_local_names_a_folder_it_merged_into_and_never_mixes_a_file_with_a_folder(
    repo: Repo, tmp_path: Path
) -> None:
    tree = tmp_path / "tree"
    for name in ("merged/tracked.txt", "full/a.txt", "file-here"):
        (tree / name).parent.mkdir(parents=True, exist_ok=True)
        (tree / name).write_text("of the commit\n", encoding="utf-8")
    (tree / "folder-here").mkdir()
    repo.write("merged/tracked.txt", "local\n")
    repo.write("merged/new.txt", "new\n")
    repo.write("full/a.txt", "local\n")
    repo.write("folder-here", "a local file\n")
    repo.write("file-here/inner.txt", "a local folder\n")

    copied = git_ops.copy_local(repo.root, tree, ["merged", "full", "folder-here", "file-here"])

    assert copied == ["merged"]
    assert (tree / "merged/tracked.txt").read_text(encoding="utf-8") == "of the commit\n"
    assert (tree / "merged/new.txt").read_text(encoding="utf-8") == "new\n"
    assert (tree / "full/a.txt").read_text(encoding="utf-8") == "of the commit\n"
    assert list((tree / "folder-here").iterdir()) == []
    assert (tree / "file-here").read_text(encoding="utf-8") == "of the commit\n"


def test_exclude_local_paths_prunes_unanchored_plan_and_writes_atomically_with_lock(
    repo: Repo,
) -> None:
    exclude = repo.root / ".git" / "info" / "exclude"
    exclude.write_text(".gauntlet/plan.md\n/.gauntlet/plan.md\n*.tmp\n", encoding="utf-8")

    git_ops.exclude_local_paths(repo.root)

    lines = exclude.read_text(encoding="utf-8").splitlines()
    assert ".gauntlet/plan.md" not in lines
    assert "/.gauntlet/plan.md" not in lines
    assert "*.tmp" in lines
    assert (repo.root / ".git" / "info" / "exclude.lock").is_file()
    assert not (repo.root / ".git" / "gauntlet").exists()


def test_exclude_local_paths_preserves_mode_symlinks_and_skips_lock_when_clean(
    repo: Repo, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import stat
    from collections.abc import Generator
    from contextlib import contextmanager

    from gauntlet.core import atomic

    exclude = repo.root / ".git" / "info" / "exclude"
    exclude.write_text("/.gauntlet/plan.md\n*.log\n", encoding="utf-8")
    exclude.chmod(0o640)

    # 1. Existing file mode (0o640 != default 0o644) is preserved after pruning.
    git_ops.exclude_local_paths(repo.root)
    assert stat.S_IMODE(exclude.stat().st_mode) == 0o640

    # 2. Unwritable .git/info succeeds when exclude is already clean (no lock file created).
    lock_path = exclude.with_name("exclude.lock")
    lock_path.unlink(missing_ok=True)
    exclude.parent.chmod(0o555)
    try:
        git_ops.exclude_local_paths(repo.root)
        assert not lock_path.exists()
    finally:
        exclude.parent.chmod(0o755)

    # 3. Symlinked info/exclude stays a symlink pointing to the updated target.
    target = tmp_path / "dotfiles-exclude"
    target.write_text(".gauntlet/plan.md\n*.bak\n", encoding="utf-8")
    target.chmod(0o640)
    exclude.unlink()
    exclude.symlink_to(target)
    git_ops.exclude_local_paths(repo.root)
    assert exclude.is_symlink()
    assert exclude.resolve() == target.resolve()
    assert stat.S_IMODE(target.stat().st_mode) == 0o640
    lines = target.read_text(encoding="utf-8").splitlines()
    assert ".gauntlet/plan.md" not in lines
    assert "*.bak" in lines
    for entry in git_ops.LOCAL_PATHS:
        assert entry in lines

    # 4. Concurrent writer race: if another process updates exclude before the lock is acquired,
    # atomic.write is not called again.
    target.write_text("/.gauntlet/plan.md\n", encoding="utf-8")
    writes: list[Path] = []
    real_exclusive = atomic.exclusive
    real_write = atomic.write

    @contextmanager
    def racing_exclusive(lock: Path) -> Generator[None]:
        with real_exclusive(lock):
            target.write_text("\n".join(git_ops.LOCAL_PATHS) + "\n", encoding="utf-8")
            yield

    def spy_write(path: Path, text: str) -> None:
        writes.append(path)
        real_write(path, text)

    monkeypatch.setattr(atomic, "exclusive", racing_exclusive)
    monkeypatch.setattr(atomic, "write", spy_write)
    git_ops.exclude_local_paths(repo.root)
    assert writes == []
