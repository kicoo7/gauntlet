import json

from gauntlet.memory import recall, repo_memory
from gauntlet.memory.repo_memory import CompactedEpisode
from tests.conftest import Repo, RunCli

LESSONS = "# Repo Lessons\n\n## [PITFALL] Traps\n- cart pitfall note\n"
FOUND = (
    "## [PITFALL] Traps\n- cart pitfall note\n\n"
    "## Matching Episodes\n"
    "- fix/cart part 1 (fix, pass, raw=2, changes=0) [src/cart.ts]: round the total\n"
)


def _remember(repo: Repo) -> None:
    lessons = repo_memory.lessons_file(repo.root)
    lessons.parent.mkdir(parents=True, exist_ok=True)
    lessons.write_text(LESSONS, encoding="utf-8")
    for name in ("cart", "stock"):
        lesson = ("round the total",)
        past = CompactedEpisode(f"fix/{name}", 1, "fix", (f"src/{name}.ts",), "pass", 2, 0, lesson)
        repo_memory.upsert_compacted(repo.root, past)


def test_context_prints_the_context_of_the_role_for_the_given_files(
    js_repo: Repo, run_cli: RunCli
) -> None:
    _remember(js_repo)
    given = ("memory", "recall", "--role", "coder", "src/cart.ts", "--context")

    printed = run_cli(*given, cwd=js_repo.root)

    expected = recall.for_role(js_repo.root, "coder", ["src/cart.ts"])
    assert (printed.code, printed.out) == (0, f"{expected}\n")
    assert "fix/cart part 1" in printed.out
    assert "fix/stock" not in printed.out


def test_context_prints_nothing_when_there_is_nothing_to_say(
    js_repo: Repo, run_cli: RunCli
) -> None:
    printed = run_cli("memory", "recall", "--context", cwd=js_repo.root)

    assert (printed.code, printed.out) == (0, "")


def test_context_is_refused_together_with_json(js_repo: Repo, run_cli: RunCli) -> None:
    _remember(js_repo)

    refused = run_cli("memory", "recall", "--context", "--json", cwd=js_repo.root)

    assert (refused.code, refused.out) == (2, "")
    assert "--context prints text and cannot go with --json" in refused.err
    assert refused.next_lines == ["next: run again with one of the two"]


def test_without_the_flag_recall_prints_what_it_printed_before(
    js_repo: Repo, run_cli: RunCli
) -> None:
    _remember(js_repo)
    given = ("memory", "recall", "--role", "coder", "src/cart.ts")

    text = run_cli(*given, cwd=js_repo.root)
    data = run_cli(*given, "--json", cwd=js_repo.root)

    assert (text.code, text.out) == (0, FOUND)
    assert json.loads(data.out)["sections"] == {
        "[PITFALL]": "## [PITFALL] Traps\n- cart pitfall note"
    }
