import json

import pytest

from gauntlet.core import git_ops
from gauntlet.gate import gate
from gauntlet.gate.protocol import review_quotes
from gauntlet.gate.protocol.review_quotes import REVIEW_FILE
from tests.conftest import JS_FILES, Repo, Result, RunCli
from tests.stories import checks, only, story

NAME = "review-quotes"
CART = JS_FILES["src/cart.ts"]
ADDED = (
    "export function discounted(total: number, code: string): number {\n"
    "  return code === 'SAVE10' ? total - total * 0.1 : total;   \n"
    "}\n"
)
RETURN = "return code === 'SAVE10' ? total - total * 0.1 : total;"
OLD_RETURN = "return prices.reduce((sum, price) => sum + price, 0);"


def review(repo: Repo, *bugs: object, **more: object) -> None:
    git_ops.exclude_local_paths(repo.root)
    repo.write(REVIEW_FILE, json.dumps({"missingScenarios": [], "bugs": list(bugs), **more}))


def bug(quote: str, file: str = "src/cart.ts", **more: object) -> dict[str, object]:
    return {"file": file, "line": 5, "quote": quote, "rating": "common", **more}


def reviewed(repo: Repo, *bugs: object) -> None:
    """A committed story that adds a function to the cart and a new module, and its review."""
    story(repo, {"src/cart.ts": CART + ADDED, "src/discount.ts": "export const rate = 0.1;\n"})
    review(repo, *bugs)


def refused(count: str, *problems: str) -> str:
    return f"FAIL {NAME}: {count} without a quote of a changed line: {'; '.join(problems)}\n"


def not_added(quote: str, where: str = "src/cart.ts:5") -> str:
    return f'{where}: "{quote}" is not a line the branch added to src/cart.ts'


def quotes(run_cli: RunCli, repo: Repo, *options: str) -> Result:
    return only(run_cli, repo, NAME, *options)


def test_bugs_that_quote_added_lines_pass(js_repo: Repo, run_cli: RunCli) -> None:
    reviewed(js_repo, bug(RETURN), bug("export const rate = 0.1;", "src/discount.ts"))

    result = quotes(run_cli, js_repo)

    assert (result.code, result.out) == (0, f"PASS {NAME}: 2 bugs, all quote a changed line\n")
    assert result.next_lines == [
        "next: work on the bugs of the review, each one quotes a changed line"
    ]


@pytest.mark.parametrize(
    ("bugs", "detail"),
    [([], "0 bugs, all quote a changed line"), ([bug("}")], "1 bug, all quote a changed line")],
)
def test_the_passing_line_counts_the_bugs(
    js_repo: Repo, run_cli: RunCli, bugs: list[object], detail: str
) -> None:
    reviewed(js_repo, *bugs)

    assert quotes(run_cli, js_repo).out == f"PASS {NAME}: {detail}\n"


@pytest.mark.parametrize(
    "quote",
    [
        f"  {RETURN}   ",
        f"\t{RETURN}\n",
        "ode === 'SAVE10' ? t",
        "export function discounted(total: number, code: string): number {",
        "discounted(total: number, code: string)",
    ],
    ids=["spaces around", "tab and line end", "20 characters", "whole line", "a part"],
)
def test_a_quote_is_a_whole_added_line_without_the_space_around_it_or_20_characters_of_one(
    js_repo: Repo, run_cli: RunCli, quote: str
) -> None:
    reviewed(js_repo, bug(quote))

    assert quotes(run_cli, js_repo).code == 0


def test_the_shortest_part_of_a_line_that_counts_has_20_characters() -> None:
    assert (len("ode === 'SAVE10' ? t"), len("code === 'SAVE10' ?")) == (20, 19)
    assert review_quotes.PART_LENGTH == 20


@pytest.mark.parametrize(
    ("quote", "shown"),
    [
        ("code === 'SAVE10' ? ", "code === 'SAVE10' ?"),
        ("return total;", "return total;"),
        (OLD_RETURN, OLD_RETURN),
        ("export const rate = 0.1;", "export const rate = 0.1;"),
        (f"number {{\n  {RETURN}", f"number {{\n  {RETURN}"),
        ("x" * 100, "x" * 80),
    ],
    ids=["19 characters", "made up", "unchanged line", "line of another file", "2 lines", "long"],
)
def test_a_quote_that_is_no_added_line_of_its_file_fails(
    js_repo: Repo, run_cli: RunCli, quote: str, shown: str
) -> None:
    reviewed(js_repo, bug(quote))

    result = quotes(run_cli, js_repo)

    assert result.code == 1
    assert result.out == refused("1 of 1 bug", not_added(shown))
    assert result.next_lines == [
        f"next: drop each bug the failing '{NAME}' check names, or have its reviewer quote the "
        f"line as the branch wrote it, then run gauntlet-next gate --only {NAME} again"
    ]


def test_a_removed_line_is_no_added_line(js_repo: Repo, run_cli: RunCli) -> None:
    story(js_repo, {"src/cart.ts": CART.replace(f"  {OLD_RETURN}\n", "  return 0;\n")})
    review(js_repo, bug(OLD_RETURN), bug("return 0;"))

    assert quotes(run_cli, js_repo).out == refused("1 of 2 bugs", not_added(OLD_RETURN))


@pytest.mark.parametrize("file", ["README.md", "src/missing.ts", "src/gone.ts"])
def test_a_bug_in_a_file_the_branch_did_not_change_or_deleted_fails(
    js_repo: Repo, run_cli: RunCli, file: str
) -> None:
    js_repo.write("src/gone.ts", "export const gone = 1;\n")
    js_repo.commit("Add a file the story deletes")
    js_repo.git("push", "origin", "main")
    reviewed(js_repo, bug("# Shop", file), bug(RETURN))
    js_repo.git("rm", "--quiet", "src/gone.ts")
    js_repo.commit("Delete a file")

    assert quotes(run_cli, js_repo).out == refused(
        "1 of 2 bugs", f"{file}:5: {file} is not a changed file"
    )


def test_uncommitted_and_untracked_lines_count_and_a_leading_dot_slash_is_dropped(
    js_repo: Repo, run_cli: RunCli
) -> None:
    reviewed(js_repo, bug("const later = 1;"), bug("export const tax = 2;", "./src/tax.ts"))
    before = quotes(run_cli, js_repo)
    js_repo.write("src/cart.ts", CART + ADDED + "const later = 1;\n")
    js_repo.write("src/tax.ts", "export const tax = 2;\n")

    assert before.out == refused(
        "2 of 2 bugs",
        not_added("const later = 1;"),
        "src/tax.ts:5: src/tax.ts is not a changed file",
    )
    assert quotes(run_cli, js_repo).code == 0


def test_a_bug_without_a_line_is_named_by_its_file(js_repo: Repo, run_cli: RunCli) -> None:
    reviewed(js_repo, {"file": "src/cart.ts", "quote": "made up"})

    assert quotes(run_cli, js_repo).out == refused(
        "1 of 1 bug", not_added("made up", "src/cart.ts")
    )


@pytest.mark.parametrize(
    "wrong",
    [
        {"file": "src/cart.ts"},
        {"quote": RETURN},
        {"file": "src/cart.ts", "quote": "   "},
        {"file": "src/cart.ts", "quote": 7},
        {"file": ["src/cart.ts"], "quote": RETURN},
    ],
    ids=["no quote", "no file", "empty quote", "quote is a number", "file is a list"],
)
def test_a_bug_without_a_file_or_a_quote_fails(
    js_repo: Repo, run_cli: RunCli, wrong: dict[str, object]
) -> None:
    reviewed(js_repo, bug(RETURN), wrong)

    assert quotes(run_cli, js_repo).out == refused("1 of 2 bugs", "a bug without a file or a quote")


def test_a_missing_review_file_fails(js_repo: Repo, run_cli: RunCli) -> None:
    story(js_repo, {"src/cart.ts": CART + ADDED})

    result = quotes(run_cli, js_repo)

    assert (result.code, result.out) == (1, f"FAIL {NAME}: no .gauntlet/review.json\n")


@pytest.mark.parametrize(
    ("content", "problem"),
    [
        ("{", "Expecting property name enclosed in double quotes"),
        ("[]", "it must hold one JSON object with a list 'bugs'"),
        ('{"missingScenarios": []}', "it must hold one JSON object with a list 'bugs'"),
        ('{"bugs": {}}', "it must hold one JSON object with a list 'bugs'"),
        ('{"bugs": ["src/cart.ts"]}', "every bug must be a JSON object"),
    ],
)
def test_a_review_file_that_is_no_review_fails(
    js_repo: Repo, run_cli: RunCli, content: str, problem: str
) -> None:
    story(js_repo, {"src/cart.ts": CART + ADDED})
    git_ops.exclude_local_paths(js_repo.root)
    js_repo.write(REVIEW_FILE, content)

    result = quotes(run_cli, js_repo)

    assert result.code == 1
    assert result.out.startswith(f"FAIL {NAME}: .gauntlet/review.json cannot be read as a review: ")
    assert problem in result.out


def test_json_holds_the_check(js_repo: Repo, run_cli: RunCli) -> None:
    reviewed(js_repo, bug(RETURN))

    result = quotes(run_cli, js_repo, "--json")

    assert result.code == 0
    assert checks(result) == {
        NAME: {"name": NAME, "status": "pass", "detail": "1 bug, all quote a changed line"}
    }


def test_the_check_runs_only_when_it_is_asked_for_and_leaves_the_checkout_clean(
    js_repo: Repo, run_cli: RunCli
) -> None:
    reviewed(js_repo, bug("made up"))

    whole = run_cli("gate", cwd=js_repo.root)

    assert NAME not in gate.CHECKS
    assert NAME not in whole.out
    assert whole.code == 0
    assert js_repo.git("status", "--porcelain", "--untracked-files=all") == ""
