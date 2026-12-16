from pathlib import Path

import pytest

from gauntlet import conventions, scan, scan_git
from gauntlet.scan import Scan
from gauntlet.scan_git import Conventions, Prefix, Style
from tests.conftest import run_git


@pytest.mark.parametrize(
    ("subject", "style"),
    [
        ("feat(cart): add codes", "conventional"),
        ("fix: round the total", "conventional"),
        ("refactor!: split the cart", "conventional"),
        ("SHOP-12 Add refunds", "ticket"),
        ("SHOP-12: Add refunds", "ticket"),
        ("[AB2-7] Add refunds", "ticket"),
        ("Add a README", "sentence"),
        ("SHOP-12", "sentence"),
        ("S-1 Add refunds", "sentence"),
        ("shop-12 Add refunds", "sentence"),
        ("Fix: round the total", "sentence"),
    ],
)
def test_subject_style_names_the_form_of_a_subject(subject: str, style: str) -> None:
    assert conventions.subject_style(subject) == style


def test_branch_prefix_is_the_folder_of_a_branch_name() -> None:
    assert conventions.branch_prefix("feat/cart") == "feat"
    assert conventions.branch_prefix("notes") is None
    assert conventions.branch_prefix("feat/") is None


def test_counted_leaves_out_subjects_that_show_no_style() -> None:
    subjects = ["Merge branch 'x'", "Initial commit", 'Revert "Add a README"', "Add a README"]

    assert conventions.counted(subjects) == ["Add a README"]


def _checkout(folder: Path, *subjects: str) -> Path:
    """A checkout made with git init on main with one empty commit per subject."""
    root = folder.resolve() / "checkout"
    run_git(folder, "init", str(root))
    for subject in subjects:
        run_git(
            root,
            "-c",
            "user.name=Test Author",
            "-c",
            "user.email=author@example.com",
            "commit",
            "--allow-empty",
            "--message",
            subject,
        )
    return root


def _remote_branches(root: Path, *names: str) -> None:
    for name in names:
        run_git(root, "update-ref", f"refs/remotes/origin/{name}", "HEAD")


def test_read_counts_prefixes_most_used_first_then_by_name(tmp_path: Path) -> None:
    root = _checkout(tmp_path, "Add a README")
    _remote_branches(root, "main", "fix/a", "chore/b", "feat/c", "feat/d", "notes", "wip")
    run_git(root, "symbolic-ref", "refs/remotes/origin/HEAD", "refs/remotes/origin/main")

    found = scan_git.read(root)

    assert found.prefixes == (Prefix("feat/", 2), Prefix("chore/", 1), Prefix("fix/", 1))
    assert found.without_prefix == 2


def test_read_takes_head_and_every_branch_without_an_origin_default(tmp_path: Path) -> None:
    root = _checkout(tmp_path, "feat: add codes", "Initial commit", "SHOP-1 Add tax", "Add tax")
    _remote_branches(root, "main")

    found = scan_git.read(root)

    assert found == Conventions(
        (),
        1,
        "HEAD",
        (Style("conventional", 1), Style("ticket", 1), Style("sentence", 1)),
    )
    assert found.commits == 3


def test_read_counts_at_most_the_last_sample_of_subjects(tmp_path: Path) -> None:
    root = _checkout(tmp_path, "Add a README", *["fix: round"] * conventions.SAMPLE)

    found = scan_git.read(root)

    assert found.styles[0] == Style("conventional", conventions.SAMPLE)
    assert found.commits == conventions.SAMPLE


def test_read_finds_no_convention_when_the_base_names_no_commit(tmp_path: Path) -> None:
    root = _checkout(tmp_path, "Add a README")
    _remote_branches(root, "feat/a")
    run_git(root, "symbolic-ref", "refs/remotes/origin/HEAD", "refs/remotes/origin/gone")

    found = scan_git.read(root)

    assert found == Conventions(
        (), 0, "origin/gone", (Style("conventional", 0), Style("ticket", 0), Style("sentence", 0))
    )
    assert found.commits == 0


def _write(root: Path, name: str) -> None:
    path = root / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("## Summary\n", encoding="utf-8")


def test_pr_templates_list_the_default_then_the_folder_in_any_letter_case(
    tmp_path: Path,
) -> None:
    root = _checkout(tmp_path)
    for name in ("docs/pull_request_template.md", ".github/pull_request_template/b.md"):
        _write(root, name)
    for name in (".github/Pull_Request_Template/a.MD", ".github/pull_request_template/notes.txt"):
        _write(root, name)
    (root / ".github/pull_request_template/folder.md").mkdir()

    assert scan_git.pr_templates(root) == (
        "docs/pull_request_template.md",
        ".github/Pull_Request_Template/a.MD",
        ".github/pull_request_template/b.md",
    )


def test_pr_templates_without_a_default_or_a_folder(tmp_path: Path) -> None:
    root = _checkout(tmp_path)
    assert scan_git.pr_templates(root) == ()

    _write(root, ".github/PULL_REQUEST_TEMPLATE/bug.md")
    _write(root, ".github/pull_request_template")

    assert scan_git.pr_templates(root) == (".github/PULL_REQUEST_TEMPLATE/bug.md",)


def _found(git: Conventions, templates: tuple[str, ...] = ()) -> Scan:
    return Scan((), (), (), (), (), (), git, templates, (), ())


def _styles(conventional: int, ticket: int, sentence: int) -> tuple[Style, ...]:
    return (
        Style("conventional", conventional),
        Style("ticket", ticket),
        Style("sentence", sentence),
    )


def test_lines_print_the_conventions_after_the_pre_commit_hook() -> None:
    found = _found(
        Conventions((Prefix("feat/", 3), Prefix("fix/", 1)), 0, "origin/trunk", _styles(1, 0, 0)),
        (".github/pull_request_template.md", "docs/pull_request_template.md"),
    )

    assert scan.lines(found)[6:9] == [
        "branch prefixes: feat/ (3), fix/ (1)",
        "commit styles: conventional 1, ticket 0, sentence 0 (last 1 commit of origin/trunk)",
        "pr templates: .github/pull_request_template.md, docs/pull_request_template.md",
    ]


def test_lines_say_none_for_conventions_with_nothing_in_them() -> None:
    assert scan.lines(_found(Conventions((), 2, "HEAD", _styles(0, 0, 0))))[6:9] == [
        "branch prefixes: none; 2 without a prefix",
        "commit styles: none",
        "pr templates: none",
    ]


def test_lines_escape_a_character_that_would_break_a_convention_line() -> None:
    found = _found(
        Conventions((Prefix("a\nb/", 1),), 0, "origin/a\x1bb", _styles(0, 0, 2)),
        (".github/PULL_REQUEST_TEMPLATE/a\nb.md",),
    )

    assert scan.lines(found)[6:9] == [
        "branch prefixes: a\\nb/ (1)",
        "commit styles: conventional 0, ticket 0, sentence 2 (last 2 commits of origin/a\\x1bb)",
        "pr templates: .github/PULL_REQUEST_TEMPLATE/a\\nb.md",
    ]


def test_as_json_holds_the_conventions() -> None:
    found = _found(
        Conventions((Prefix("feat/", 3),), 1, "origin/main", _styles(2, 1, 0)), ("a.md",)
    )

    shown = scan.as_json(found)

    assert {key: shown[key] for key in list(shown)[6:10]} == {
        "branchPrefixes": [{"prefix": "feat/", "branches": 3}],
        "withoutPrefix": 1,
        "commitStyles": {
            "base": "origin/main",
            "commits": 3,
            "counts": {"conventional": 2, "ticket": 1, "sentence": 0},
        },
        "prTemplates": ["a.md"],
    }
