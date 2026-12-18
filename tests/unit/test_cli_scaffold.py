import importlib.metadata
import subprocess
import sys
from pathlib import Path

import pytest

from gauntlet import __version__, cli, config, git_ops
from tests.conftest import Repo, RunCli, check_lines, run_git


def test_base_commit_is_where_the_branch_left_origin_main_with_no_run_id(
    repo: Repo, run_cli: RunCli
) -> None:
    fork = repo.head()
    repo.write("README.md", "# Shop\n\nMain moved on.\n")
    repo.commit("Reword the README")
    repo.git("push", "origin", "main")
    repo.git("switch", "--create", "feat/cart", fork)
    repo.write(repo.source, "changed\n")
    repo.commit("Change the cart")

    help_page = run_cli("gate", "--help", cwd=repo.root)
    created = run_cli("tree", "create", "--name", "base", cwd=repo.root)

    assert help_page.code == 0
    assert "--base" in help_page.out
    assert "--run" not in help_page.out
    assert git_ops.base_commit(repo.root, config.load(repo.root).default_branch) == fork
    assert run_git(Path(created.out.strip()), "rev-parse", "HEAD") == fork


def test_gate_on_the_default_branch_exits_2_and_asks_for_a_story_branch(
    repo: Repo, run_cli: RunCli
) -> None:
    result = run_cli("gate", cwd=repo.root)

    assert result.code == 2
    assert "default branch 'main'" in result.err
    assert "create a story branch" in result.next_lines[0]
    assert result.out == ""


def test_gate_names_the_configured_default_branch(repo: Repo, run_cli: RunCli) -> None:
    repo.git("switch", "--create", "trunk")
    repo.write(".gauntlet.json", '{"defaultBranch": "trunk"}')

    result = run_cli("gate", cwd=repo.root)

    assert result.code == 2
    assert "default branch 'trunk'" in result.err


def test_gate_on_a_story_branch_runs_the_checks(repo: Repo, run_cli: RunCli) -> None:
    repo.story_branch()

    result = run_cli("gate", cwd=repo.root)

    assert result.code == 0
    assert check_lines(result)[0].startswith("PASS clean-tree: ")
    assert "story branch" not in result.err


def test_tree_create_takes_exactly_the_given_ref_not_where_head_left_it(
    repo: Repo, run_cli: RunCli
) -> None:
    fork = repo.head()
    repo.write("README.md", "# Shop\n\nMain moved on.\n")
    moved = repo.commit("Reword the README")
    repo.git("switch", "--create", "feat/cart", fork)

    created = run_cli("tree", "create", "--ref", "main", "--name", "main", cwd=repo.root)

    assert run_git(Path(created.out.strip()), "rev-parse", "HEAD") == moved != fork


def test_tree_create_checks_out_origin_main_with_linked_dependencies_and_remove_cleans_up(
    repo: Repo, run_cli: RunCli
) -> None:
    origin_main = repo.git("rev-parse", "origin/main")
    repo.story_branch()
    repo.write(repo.source, "changed\n")
    repo.commit("Change the cart")

    created = run_cli("tree", "create", "--ref", "origin/main", "--name", "base", cwd=repo.root)
    tree = Path(created.out.strip())
    link = tree / repo.dep_dir

    assert created.code == 0
    assert tree == git_ops.trees_dir(repo.root) / "base"
    assert ".git" not in tree.parts
    assert run_git(tree, "rev-parse", "HEAD") == origin_main
    assert run_git(tree, "branch", "--show-current") == ""
    assert link.is_symlink()
    assert link.resolve() == repo.root / repo.dep_dir
    assert "tree remove base" in created.next_lines[0]

    removed = run_cli("tree", "remove", "base", cwd=repo.root)

    assert removed.code == 0
    assert not tree.exists()
    assert str(tree) not in repo.git("worktree", "list", "--porcelain")
    assert (repo.root / repo.dep_file).is_file()


def test_local_state_of_a_linked_worktree_lands_in_the_common_dir_and_leaves_status_clean(
    repo: Repo,
) -> None:
    linked = repo.linked_worktree()
    assert (linked / ".git").is_file()

    stats = git_ops.state_dir(linked) / "stats.jsonl"
    stats.write_text('{"event": "gate"}\n', encoding="utf-8")
    git_ops.exclude_local_paths(linked)
    for name in ("cache/base.json", "qa/cart.png", "plan.md", "approvals.json", "review.json"):
        path = linked / ".gauntlet" / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("local\n", encoding="utf-8")

    assert stats == repo.root / ".git" / "gauntlet" / "stats.jsonl"
    assert run_git(linked, "status", "--porcelain", "--untracked-files=all") == ""
    assert repo.git("status", "--porcelain", "--untracked-files=all") == ""
    assert not (linked / ".git" / "gauntlet").exists()


@pytest.mark.parametrize("command", cli.NOT_BUILT)
def test_a_command_of_a_later_version_exits_2_with_one_line(
    command: str, js_repo: Repo, run_cli: RunCli
) -> None:
    result = run_cli(command, "plan", "--wait", cwd=js_repo.root)

    assert result.code == 2
    assert result.out == ""
    assert result.err.splitlines()[:-1] == [f"gauntlet-next: '{command}' is not built yet"]


def test_retro_is_built_and_listed_in_the_help(tmp_path: Path, run_cli: RunCli) -> None:
    listed = run_cli("--help", cwd=tmp_path)
    page = run_cli("retro", "--help", cwd=tmp_path)

    assert "retro" not in cli.NOT_BUILT
    assert "retro" in cli._BUILT  # pyright: ignore[reportPrivateUsage]
    assert any(line.split()[:1] == ["retro"] for line in listed.out.splitlines())
    assert page.code == 0
    assert "--part" in page.out and "--json" in page.out


def test_hook_api_prints_2(tmp_path: Path, run_cli: RunCli) -> None:
    result = run_cli("hook-api", cwd=tmp_path)

    assert (result.code, result.out) == (0, "2\n")


def test_version_prints_the_package_version(tmp_path: Path, run_cli: RunCli) -> None:
    result = run_cli("version", cwd=tmp_path)

    assert (result.code, result.out) == (0, f"gauntlet-next {__version__}\n")
    assert __version__ == "2.0.0.dev0"


@pytest.mark.parametrize(
    "arguments",
    [
        ["version"],
        ["hook-api"],
        ["gate"],
        ["gate", "--help"],
        ["tree", "create", "--name", "one"],
        ["tree", "remove", "missing"],
        ["tree"],
        ["rule"],
        ["rule", "verify", "no-raw-fetch"],
        ["rule", "retire", "no-raw-fetch"],
        ["stats"],
        ["retro"],
        ["--help"],
        ["no-such-command"],
        ["version", "--loud"],
        [],
    ],
)
def test_every_command_ends_with_one_next_line_on_stderr(
    arguments: list[str], js_repo: Repo, run_cli: RunCli
) -> None:
    result = run_cli(*arguments, cwd=js_repo.root)

    assert len(result.next_lines) == 1
    assert result.err.splitlines()[-1] == result.next_lines[0]
    assert len(result.next_lines[0]) > len("next: ")
    assert "next: " not in result.out


@pytest.mark.parametrize("arguments", [["no-such-command"], ["version", "--loud"], ["tree"], []])
def test_a_wrong_command_line_exits_2(
    arguments: list[str], tmp_path: Path, run_cli: RunCli
) -> None:
    assert run_cli(*arguments, cwd=tmp_path).code == 2


@pytest.mark.parametrize("arguments", [["gate"], ["tree", "create"], ["tree", "remove", "base"]])
def test_outside_a_git_checkout_exits_2(
    arguments: list[str], tmp_path: Path, run_cli: RunCli
) -> None:
    result = run_cli(*arguments, cwd=tmp_path)

    assert result.code == 2
    assert "is not inside a git checkout" in result.err


def test_a_broken_config_file_exits_2_and_names_the_key(repo: Repo, run_cli: RunCli) -> None:
    repo.write(".gauntlet.json", '{"crapMax": "six"}')

    result = run_cli("gate", cwd=repo.root)

    assert result.code == 2
    assert "'crapMax'" in result.err
    assert ".gauntlet.json" in result.next_lines[0]


def test_the_only_console_command_is_gauntlet_next() -> None:
    entry_points = importlib.metadata.distribution("gauntlet").entry_points
    scripts = [entry.name for entry in entry_points if entry.group == "console_scripts"]

    assert scripts == ["gauntlet-next"]


def test_the_installed_command_runs(tmp_path: Path) -> None:
    command = Path(sys.executable).parent / "gauntlet-next"

    done = subprocess.run(
        [str(command), "version"], cwd=tmp_path, capture_output=True, text=True, check=False
    )

    assert done.returncode == 0
    assert done.stdout == f"gauntlet-next {__version__}\n"
    assert done.stderr.startswith("next: ")


def test_an_unexpected_exception_exits_2_with_one_error_line_and_a_next_step(
    tmp_path: Path, run_cli: RunCli, monkeypatch: pytest.MonkeyPatch
) -> None:
    def crash() -> Path:
        raise RuntimeError("boom")

    monkeypatch.setattr(cli.config, "repo_root", crash)

    result = run_cli("gate", cwd=tmp_path)

    assert result.code == 2
    assert result.out == ""
    assert result.err.splitlines() == [
        "gauntlet-next: internal error (RuntimeError): boom",
        "next: report this internal error to the user and stop",
    ]
