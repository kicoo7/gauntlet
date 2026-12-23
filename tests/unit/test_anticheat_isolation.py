"""Which files the `test-isolation` check scans, and how it treats a test file that does not
parse on the branch or on the base commit."""

from gauntlet.gate.testing import anticheat
from tests.conftest import Repo, RunCli
from tests.stories import only, publish, story

NAME = anticheat.TEST_ISOLATION
GIT_TEST = (
    "import subprocess\n"
    "\n"
    "\n"
    "def test_history() -> None:\n"
    '    assert subprocess.run(["git", "status"]).returncode == 0\n'
)


def lines(run_cli: RunCli, repo: Repo) -> tuple[int, list[str]]:
    result = only(run_cli, repo, NAME)
    return result.code, result.out.splitlines()


def test_a_changed_test_file_that_does_not_parse_fails_with_its_line(
    python_repo: Repo, run_cli: RunCli
) -> None:
    story(python_repo, {"tests/test_cart.py": "def test_x(:\n    pass\n"})

    assert lines(run_cli, python_repo) == (
        1,
        [f"FAIL {NAME}: tests/test_cart.py does not parse: syntax error on line 1"],
    )


def test_a_base_content_that_does_not_parse_counts_every_call_as_new(
    python_repo: Repo, run_cli: RunCli
) -> None:
    publish(python_repo, {"tests/test_history.py": GIT_TEST + "def (:\n"})
    story(python_repo, {"tests/test_history.py": GIT_TEST})

    assert lines(run_cli, python_repo) == (
        1,
        [
            f"FAIL {NAME}: new product source reads or git calls in tests: "
            "tests/test_history.py:5 runs git status [test-runs-git:tests/test_history.py]"
        ],
    )


def test_a_base_call_is_allowed_once_for_each_time_the_base_content_makes_it(
    python_repo: Repo, run_cli: RunCli
) -> None:
    twice = GIT_TEST + '    assert subprocess.run(["git", "status"]).returncode == 0\n'
    publish(python_repo, {"tests/test_history.py": twice})
    story(python_repo, {"tests/test_history.py": GIT_TEST})

    assert lines(run_cli, python_repo) == (
        0,
        [f"PASS {NAME}: no new product source read or git call in 1 changed test file"],
    )


def test_a_helper_that_product_code_imports_and_files_of_other_languages_are_not_scanned(
    python_repo: Repo, run_cli: RunCli
) -> None:
    story(
        python_repo,
        {
            "tests/support.py": GIT_TEST,
            "src/shop/cart.py": "from tests.support import test_history\n",
            "tests/notes.md": "subprocess.run(['git', 'status'])\n",
        },
    )

    assert lines(run_cli, python_repo) == (0, [f"SKIP {NAME}: no changed test file"])


def test_a_test_helper_no_product_file_imports_is_scanned(
    python_repo: Repo, run_cli: RunCli
) -> None:
    story(python_repo, {"tests/support.py": GIT_TEST})

    assert lines(run_cli, python_repo) == (
        1,
        [
            f"FAIL {NAME}: new product source reads or git calls in tests: "
            "tests/support.py:5 runs git status [test-runs-git:tests/support.py]"
        ],
    )
