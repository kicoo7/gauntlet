import os
import subprocess
from pathlib import Path

import pytest

from gauntlet.core.config import Config
from gauntlet.core.errors import UsageError
from gauntlet.gate.testing import mutation_trees

DEPS = ("node_modules", ".venv")
CORE = "packages/core/src/discount.ts"


def checkout_with_workspace(folder: Path) -> Path:
    """A checkout whose node_modules holds a package, a cache and a link to its own workspace
    package `@shop/core`."""
    root = folder / "checkout"
    (root / "packages/core/src").mkdir(parents=True)
    (root / CORE).write_text("export const big = 1;\n", encoding="utf-8")
    (root / "node_modules/left-pad").mkdir(parents=True)
    (root / "node_modules/.vite/vitest").mkdir(parents=True)
    (root / "node_modules/@shop").mkdir()
    (root / "node_modules/@shop/core").symlink_to("../../packages/core")
    (root / "node_modules/@types/node").mkdir(parents=True)
    return root


def linked_tree(folder: Path, root: Path) -> Path:
    """A tree with the checkout's files and its node_modules linked in, as a new tree has."""
    tree = folder / "tree"
    (tree / "packages/core/src").mkdir(parents=True)
    (tree / CORE).write_text("export const big = 1;\n", encoding="utf-8")
    (tree / "node_modules").symlink_to(root / "node_modules")
    return tree


def test_the_tree_gets_a_node_modules_folder_of_its_own(tmp_path: Path) -> None:
    root = checkout_with_workspace(tmp_path)
    tree = linked_tree(tmp_path, root)

    mutation_trees.own_dependencies(root, tree, DEPS)

    folder = tree / "node_modules"
    assert folder.is_dir() and not folder.is_symlink()
    assert sorted(path.name for path in folder.iterdir()) == ["@shop", "@types", "left-pad"]
    assert (folder / "left-pad").readlink() == root.resolve() / "node_modules/left-pad"
    assert (folder / "@types/node").readlink() == root.resolve() / "node_modules/@types/node"
    assert (folder / "@shop/core").readlink() == tree / "packages/core"
    assert (folder / "@shop/core/src/discount.ts").resolve() == (tree / CORE).resolve()
    assert (root / "node_modules/@shop/core").readlink() == Path("../../packages/core")


def test_a_workspace_package_the_tree_lacks_stays_linked_to_the_checkout(tmp_path: Path) -> None:
    root = checkout_with_workspace(tmp_path)
    tree = tmp_path / "tree"
    tree.mkdir()
    (tree / "node_modules").symlink_to(root / "node_modules")

    mutation_trees.own_dependencies(root, tree, DEPS)

    assert (tree / "node_modules/@shop/core").resolve() == root.resolve() / "packages/core"


def test_a_tree_without_linked_node_modules_is_left_as_it_is(tmp_path: Path) -> None:
    root = checkout_with_workspace(tmp_path)
    tree = tmp_path / "tree"
    (tree / "node_modules").mkdir(parents=True)

    mutation_trees.own_dependencies(root, tree, DEPS)

    assert list((tree / "node_modules").iterdir()) == []


def test_a_node_modules_link_into_the_checkouts_copy_of_the_file_is_found(tmp_path: Path) -> None:
    root = checkout_with_workspace(tmp_path)
    tree = linked_tree(tmp_path, root)

    assert mutation_trees.stale_link(root, tree, CORE, DEPS) == "node_modules/@shop/core"
    assert mutation_trees.stale_link(root, tree, "src/cart.ts", DEPS) is None
    mutation_trees.own_dependencies(root, tree, DEPS)
    assert mutation_trees.stale_link(root, tree, CORE, DEPS) is None


def with_command(root: Path) -> None:
    """Give the checkout a workspace CLI package `@shop/cli` and its command in `.bin`."""
    (root / "packages/cli/bin").mkdir(parents=True)
    (root / "packages/cli/src").mkdir()
    (root / "packages/cli/package.json").write_text('{"name": "@shop/cli"}\n', encoding="utf-8")
    (root / "packages/cli/bin/shop.js").write_text("run()\n", encoding="utf-8")
    (root / "node_modules/@shop/cli").symlink_to("../../packages/cli")
    (root / "node_modules/.bin").mkdir()
    (root / "node_modules/.bin/shop").symlink_to("../@shop/cli/bin/shop.js")
    (root / "node_modules/.bin/tsc").symlink_to("../left-pad/index.js")


def test_the_tree_gets_a_bin_folder_whose_workspace_commands_lead_to_the_trees_copy(
    tmp_path: Path,
) -> None:
    root = checkout_with_workspace(tmp_path)
    with_command(root)
    tree = linked_tree(tmp_path, root)
    (tree / "packages/cli/bin").mkdir(parents=True)
    (tree / "packages/cli/bin/shop.js").write_text("run()\n", encoding="utf-8")

    mutation_trees.own_dependencies(root, tree, DEPS)

    commands = tree / "node_modules/.bin"
    assert commands.is_dir() and not commands.is_symlink()
    assert (commands / "shop").readlink() == tree / "packages/cli/bin/shop.js"
    assert (commands / "tsc").readlink() == root.resolve() / "node_modules/.bin/tsc"


def tree_tracking(folder: Path, *files: str) -> Path:
    """A git tree that tracks `files`."""
    tree = folder / "tree"
    for file in files:
        (tree / file).parent.mkdir(parents=True, exist_ok=True)
        (tree / file).write_text("run()\n", encoding="utf-8")
    subprocess.run(["git", "init", "-q", str(tree)], check=True)
    subprocess.run(["git", "add", "--", *files], cwd=tree, check=True)
    return tree


def test_a_command_in_bin_of_the_checkouts_package_of_the_file_is_found(tmp_path: Path) -> None:
    root = checkout_with_workspace(tmp_path)
    with_command(root)
    (root / "node_modules/@shop/cli").unlink()
    tree = tree_tracking(tmp_path, "packages/cli/bin/shop.js")
    (tree / "node_modules/.bin").mkdir(parents=True)
    (tree / "node_modules/.bin/shop").symlink_to(root / "packages/cli/bin/shop.js")

    found = mutation_trees.stale_link(root, tree, "packages/cli/src/run.ts", DEPS)

    assert found == "node_modules/.bin/shop"
    assert mutation_trees.stale_link(root, tree, CORE, DEPS) is None


def test_a_command_of_a_file_git_does_not_track_is_no_stale_link_even_with_a_copy_in_the_tree(
    tmp_path: Path,
) -> None:
    root = checkout_with_workspace(tmp_path)
    (root / "packages/cli/dist").mkdir(parents=True)
    (root / "packages/cli/package.json").write_text('{"name": "@shop/cli"}\n', encoding="utf-8")
    (root / "packages/cli/dist/shop.js").write_text("run()\n", encoding="utf-8")
    tree = tree_tracking(tmp_path, "packages/cli/src/run.ts")
    (tree / "packages/cli/dist").mkdir()
    (tree / "packages/cli/dist/shop.js").write_text("run()\n", encoding="utf-8")
    (tree / "node_modules/.bin").mkdir(parents=True)
    (tree / "node_modules/.bin/shop").symlink_to(root / "packages/cli/dist/shop.js")

    assert mutation_trees.stale_link(root, tree, "packages/cli/src/run.ts", DEPS) is None


def test_a_link_pnpm_hoists_into_its_store_is_no_stale_link(tmp_path: Path) -> None:
    root = tmp_path / "checkout"
    (root / "packages/core/src").mkdir(parents=True)
    hoisted = root / "node_modules/.pnpm/node_modules/@shop"
    hoisted.mkdir(parents=True)
    (hoisted / "core").symlink_to("../../../../packages/core")
    tree = tmp_path / "tree"
    tree.mkdir()
    (tree / "node_modules").symlink_to(root / "node_modules")

    assert mutation_trees.stale_link(root, tree, CORE, DEPS) is None


def test_a_dependency_folder_beside_the_files_that_dep_dirs_lacks_is_missing(
    tmp_path: Path,
) -> None:
    for folder in ("node_modules", "packages/web/node_modules", "packages/api/node_modules"):
        (tmp_path / folder).mkdir(parents=True)
    files = ["packages/web/src/a.ts", "packages/web/tests/a.spec.ts"]

    assert mutation_trees.missing_dep_dirs(tmp_path, files, DEPS) == ["packages/web/node_modules"]
    listed = (*DEPS, "packages/web/node_modules")
    assert mutation_trees.missing_dep_dirs(tmp_path, files, listed) == []


def git(cwd: Path, *args: str) -> str:
    done = subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True, check=True)
    return done.stdout


def committed(folder: Path, files: dict[str, str]) -> Path:
    git(folder, "init", "-q")
    for name, text in files.items():
        (folder / name).parent.mkdir(parents=True, exist_ok=True)
        (folder / name).write_text(text, encoding="utf-8")
    git(folder, "add", ".")
    git(folder, "-c", "user.name=A", "-c", "user.email=a@example.com", "commit", "-qm", "Start")
    return folder


def test_cleaning_keeps_tracked_files_dependencies_and_linked_paths_only(tmp_path: Path) -> None:
    tree = committed(tmp_path, {".gitignore": "*.log\nnode_modules/\n", "src/a.ts": "a\n"})
    made = ("new.txt", "run.log", "made/deep.txt", "node_modules/x/i.js", "conf[1].env")
    for name in (*made, "generated/api.ts", "generated/other.ts"):
        (tree / name).parent.mkdir(parents=True, exist_ok=True)
        (tree / name).write_text("x\n", encoding="utf-8")
    nested = tree / "vendor/lib"
    nested.mkdir(parents=True)
    git(nested, "init", "-q")
    settings = Config(dep_dirs=("node_modules",), link_paths=("conf[1].env", "generated/api.ts"))

    mutation_trees.clean(tree, settings)

    left = sorted(
        path.relative_to(tree).as_posix()
        for path in tree.rglob("*")
        if path.is_file() and ".git" not in path.parts
    )
    assert left == [
        ".gitignore",
        "conf[1].env",
        "generated/api.ts",
        "node_modules/x/i.js",
        "src/a.ts",
    ]


def test_a_hidden_file_looks_unchanged_to_git(tmp_path: Path) -> None:
    tree = committed(tmp_path, {"src/a.ts": "a\n", "src/b.ts": "b\n"})
    (tree / "src/new.ts").write_text("n\n", encoding="utf-8")

    mutation_trees.hide(tree, ["src/a.ts", "src/new.ts"])
    (tree / "src/a.ts").write_text("changed\n", encoding="utf-8")
    (tree / "src/b.ts").write_text("changed\n", encoding="utf-8")

    assert git(tree, "status", "--porcelain", "--untracked-files=no") == " M src/b.ts\n"


def test_a_file_is_never_written_through_a_link_out_of_the_tree(tmp_path: Path) -> None:
    tree, outside = tmp_path / "tree", tmp_path / "outside"
    tree.mkdir()
    outside.mkdir()
    os.symlink(outside, tree / "src")

    with pytest.raises(UsageError, match="leads out of the throwaway tree"):
        mutation_trees.write(tree, "src/a.ts", "a\n")

    assert list(outside.iterdir()) == []


def test_s16_a_file_a_test_run_leaves_in_the_tree_is_still_removed(tmp_path: Path) -> None:
    tree = committed(tmp_path, {"src/a.ts": "a\n"})
    (tree / "left.txt").write_text("x\n", encoding="utf-8")

    mutation_trees.clean(tree, Config())

    assert not (tree / "left.txt").exists()
    assert (tree / "src/a.ts").read_text(encoding="utf-8") == "a\n"
