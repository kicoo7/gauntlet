import json
from pathlib import Path

import pytest

from gauntlet import freshness
from gauntlet.config import Config
from tests.conftest import Repo, RunCli

DAY = 86_400
NO_SETUP_NEXT = (
    "next: tell the user there is no usable .gauntlet/setup.md and scan the repository to write it"
)


def _setup(repo: Repo, first_line: str) -> None:
    repo.write(".gauntlet/setup.md", f"{first_line}\n\n# Setup\n")


def _last_scan_path(repo: Repo) -> Path:
    return repo.root / repo.git("rev-parse", "--git-common-dir") / "gauntlet" / "last_scan"


def test_a_bare_commit_on_line_1_is_read_as_the_scanned_commit(
    python_repo: Repo, run_cli: RunCli
) -> None:
    head = python_repo.head()
    _setup(python_repo, head)

    result = run_cli("check-freshness", cwd=python_repo.root)

    assert result.out.splitlines() == [f"fresh: 0 files changed since {head[:12]}"]


@pytest.mark.parametrize("first_line", ["# Setup", "<!-- scanned: abc123 -->", ""])
def test_a_first_line_without_a_commit_is_missing(
    python_repo: Repo, run_cli: RunCli, first_line: str
) -> None:
    _setup(python_repo, first_line)

    result = run_cli("check-freshness", cwd=python_repo.root)

    assert result.code == 0
    assert result.out.startswith("missing: line 1 of .gauntlet/setup.md is not")


def test_a_commit_this_clone_does_not_have_is_missing(python_repo: Repo, run_cli: RunCli) -> None:
    _setup(python_repo, f"<!-- scanned: {'ab' * 20} -->")

    result = run_cli("check-freshness", cwd=python_repo.root)

    assert result.code == 0
    assert result.out.splitlines() == [
        f"missing: .gauntlet/setup.md names commit {'ab' * 6}, which this repository does not have"
    ]


@pytest.mark.parametrize("written", ["", "not a commit\n", "-x\n"])
def test_a_last_scan_that_names_no_commit_is_ignored_with_the_reason(
    python_repo: Repo, run_cli: RunCli, written: str
) -> None:
    head = python_repo.head()
    _setup(python_repo, head)
    path = _last_scan_path(python_repo)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(written, encoding="utf-8")

    result = run_cli("check-freshness", "--json", cwd=python_repo.root)

    found = json.loads(result.out)
    assert found["status"] == "fresh"
    assert found["setupCommit"] == head
    assert "names no commit in this repository" in found["reason"]


def test_a_setup_file_that_is_a_folder_is_missing(python_repo: Repo, run_cli: RunCli) -> None:
    (python_repo.root / ".gauntlet" / "setup.md").mkdir(parents=True)

    result = run_cli("check-freshness", cwd=python_repo.root)

    assert result.out.splitlines() == ["missing: no .gauntlet/setup.md"]


def test_a_first_line_without_a_commit_says_what_line_1_must_be(
    python_repo: Repo, run_cli: RunCli
) -> None:
    _setup(python_repo, "# Setup")

    result = run_cli("check-freshness", cwd=python_repo.root)

    assert result.out.splitlines() == [
        "missing: line 1 of .gauntlet/setup.md is not '<!-- scanned: <40-character commit sha> -->'"
    ]
    assert result.next_lines == [NO_SETUP_NEXT]


def test_a_byte_order_mark_before_line_1_is_skipped(python_repo: Repo, run_cli: RunCli) -> None:
    head = python_repo.head()
    path = python_repo.root / ".gauntlet" / "setup.md"
    path.parent.mkdir(parents=True)
    path.write_bytes(f"\ufeff<!-- scanned: {head} -->\n\n# Setup\n".encode())

    result = run_cli("check-freshness", cwd=python_repo.root)

    assert result.out.splitlines() == [f"fresh: 0 files changed since {head[:12]}"]


def test_each_status_names_its_next_step(python_repo: Repo, run_cli: RunCli) -> None:
    missing = run_cli("check-freshness", cwd=python_repo.root)
    _setup(python_repo, python_repo.head())
    fresh = run_cli("check-freshness", cwd=python_repo.root)
    python_repo.write("pyproject.toml", '[project]\nname = "shop"\nversion = "0.2.0"\n')
    python_repo.commit("Bump the version")
    stale = run_cli("check-freshness", cwd=python_repo.root)

    assert missing.next_lines == [NO_SETUP_NEXT]
    assert fresh.next_lines == ["next: continue, setup still describes the code"]
    assert stale.next_lines == [
        "next: tell the user setup is stale and rescan the repository before you plan from it"
    ]


def test_a_commit_this_clone_does_not_have_names_the_next_step(
    python_repo: Repo, run_cli: RunCli
) -> None:
    _setup(python_repo, f"<!-- scanned: {'ab' * 20} -->")

    result = run_cli("check-freshness", "--json", cwd=python_repo.root)

    assert json.loads(result.out)["status"] == "missing"
    assert result.next_lines == [NO_SETUP_NEXT]


@pytest.mark.parametrize(
    ("written", "shown"),
    [("", "(empty)"), ("not a commit\n", "not a commit"), ("abcdefghijklmnop\n", "abcdefghijkl")],
)
def test_a_last_scan_that_names_no_commit_is_shown_in_the_note(
    python_repo: Repo, run_cli: RunCli, written: str, shown: str
) -> None:
    head = python_repo.head()
    _setup(python_repo, head)
    path = _last_scan_path(python_repo)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(written, encoding="utf-8")

    result = run_cli("check-freshness", cwd=python_repo.root)

    assert result.out.splitlines() == [
        f"fresh: 0 files changed since {head[:12]}",
        f"note: ignored last_scan {shown}: it names no commit in this repository",
    ]


def _scan_then_change_a_source_file(repo: Repo) -> int:
    """Name HEAD in setup, commit a new source file after it, and return the committer time
    of the scanned commit."""
    scan = repo.head()
    _setup(repo, scan)
    repo.write("src/shop/extra.py", "EXTRA = 1\n")
    repo.commit("Add a module")
    return int(repo.git("show", "--no-patch", "--format=%ct", scan))


@pytest.mark.parametrize(
    ("seconds_old", "first_line"),
    [
        (3 * DAY, "fresh: 1 file changed since "),
        (3 * DAY + 1, "stale (setup is 3 days old, limit 3): 1 file changed"),
        (3 * DAY + 23 * 3_600, "stale (setup is 3 days old, limit 3): 1 file changed"),
        (4 * DAY, "stale (setup is 4 days old, limit 3): 1 file changed"),
    ],
)
def test_setup_turns_stale_once_it_is_older_than_the_limit(
    python_repo: Repo, seconds_old: int, first_line: str
) -> None:
    stamp = _scan_then_change_a_source_file(python_repo)

    found = freshness.check(python_repo.root, Config(), clock=lambda: stamp + seconds_old)

    assert freshness.lines(found)[0].startswith(first_line)


def test_a_manifest_moved_into_the_gauntlet_folder_counts_as_removed(
    python_repo: Repo, run_cli: RunCli
) -> None:
    _setup(python_repo, python_repo.head())
    python_repo.git("mv", "pyproject.toml", ".gauntlet/pyproject.toml")
    python_repo.commit("Move the manifest away")

    result = run_cli("check-freshness", cwd=python_repo.root)

    assert result.out.splitlines() == ["stale (config changed): pyproject.toml", "  pyproject.toml"]


def test_a_manifest_renamed_to_a_plain_file_is_a_config_change(
    python_repo: Repo, run_cli: RunCli
) -> None:
    _setup(python_repo, python_repo.head())
    python_repo.git("mv", "pyproject.toml", "pyproject.txt")
    python_repo.commit("Rename the manifest")

    result = run_cli("check-freshness", cwd=python_repo.root)

    assert result.out.splitlines() == ["stale (config changed): pyproject.toml", "  pyproject.txt"]


def test_a_file_moved_out_of_the_gauntlet_folder_counts_at_its_new_path(
    python_repo: Repo, run_cli: RunCli
) -> None:
    python_repo.write(".gauntlet/notes.py", "NOTES = 'a note that is long enough to match'\n")
    head = python_repo.commit("Keep notes")
    _setup(python_repo, head)
    python_repo.git("mv", ".gauntlet/notes.py", "src/shop/notes.py")
    python_repo.commit("Move the notes into the package")

    result = run_cli("check-freshness", cwd=python_repo.root)

    assert result.out.splitlines() == [
        f"fresh: 1 file changed since {head[:12]}",
        "  src/shop/notes.py",
    ]


def _signed_commit_on_head(repo: Repo, stamp: int) -> str:
    """Write a commit that carries an SSH signature header, on top of HEAD with HEAD's tree,
    move HEAD to it and return its sha."""
    lines = [
        f"tree {repo.git('rev-parse', 'HEAD^{tree}')}",
        f"parent {repo.head()}",
        f"author A <a@example.com> {stamp} +0000",
        f"committer A <a@example.com> {stamp} +0000",
        "gpgsig -----BEGIN SSH SIGNATURE-----",
        " U1NIU0lH",
        " -----END SSH SIGNATURE-----",
        "",
        "Signed",
        "",
    ]
    path = repo.root.parent / "signed-commit"
    path.write_text("\n".join(lines), encoding="utf-8")
    signed = repo.git("hash-object", "-t", "commit", "-w", str(path))
    repo.git("update-ref", "HEAD", signed)
    return signed


def test_a_signed_setup_commit_is_aged_when_git_shows_signatures(python_repo: Repo) -> None:
    stamp = 1_700_000_000
    signed = _signed_commit_on_head(python_repo, stamp)
    python_repo.git("config", "log.showSignature", "true")
    _setup(python_repo, signed)
    python_repo.write("src/shop/extra.py", "EXTRA = 1\n")
    python_repo.commit("Add a module")

    found = freshness.check(python_repo.root, Config(), clock=lambda: stamp + 5 * DAY)

    assert freshness.lines(found)[0] == "stale (setup is 5 days old, limit 3): 1 file changed"


def test_an_annotated_tag_on_line_1_counts_from_the_commit_it_tags(
    python_repo: Repo, run_cli: RunCli
) -> None:
    head = python_repo.head()
    python_repo.git("tag", "--annotate", "--message", "Scanned", "scanned")
    tag = python_repo.git("rev-parse", "scanned")
    _setup(python_repo, tag)

    result = run_cli("check-freshness", "--json", cwd=python_repo.root)

    assert result.code == 0
    found = json.loads(result.out)
    assert (found["status"], found["setupCommit"]) == ("fresh", head)


def test_an_unborn_branch_has_no_commit_to_compare_with(python_repo: Repo, run_cli: RunCli) -> None:
    head = python_repo.head()
    _setup(python_repo, head)
    python_repo.git("checkout", "--orphan", "fresh-start")

    result = run_cli("check-freshness", cwd=python_repo.root)

    assert result.code == 0
    assert result.out.splitlines() == [
        f"missing: .gauntlet/setup.md names commit {head[:12]}, but HEAD has no commit yet"
    ]
    assert result.next_lines == [NO_SETUP_NEXT]


def test_a_file_named_head_is_not_read_as_a_revision(python_repo: Repo, run_cli: RunCli) -> None:
    head = python_repo.head()
    _setup(python_repo, head)
    python_repo.write("HEAD", "a file\n")
    python_repo.commit("Add a file named HEAD")

    result = run_cli("check-freshness", cwd=python_repo.root)

    assert result.code == 0
    assert result.out.splitlines() == [f"fresh: 1 file changed since {head[:12]}", "  HEAD"]
