import importlib.resources
import itertools
import json
import re
from pathlib import Path

import pytest

from gauntlet.agents.shared import installer, role_rules
from gauntlet.agents.shared.guard import Call
from gauntlet.agents.shared.roles import ROLES, Role
from gauntlet.core import git_ops
from gauntlet.core.config import Config
from gauntlet.gate.protocol.review_quotes import REVIEW_FILE
from gauntlet.memory import lint_candidates
from gauntlet.memory.episodes import Episode, Handoff
from tests.conftest import JS_FILES, Repo, RunCli
from tests.hook_calls import own_home
from tests.stories import only, story

SKILLS = Path(__file__).parents[2] / "skills"
PROMPT = importlib.resources.files("gauntlet.agents").joinpath("code_reviewer", "prompt.md")
REVIEWER = "gauntlet-code-reviewer"
TAG_SUMMARY = "anti-pattern the Code Reviewer tagged"
SETTINGS = Config()
_SPAN = re.compile(r"`(ratchet: [^`]*)`")
VERIFIER_ONLY = (
    "Only the Verifier writes the tag in a receipt summary; the Review receipt names no rule "
    "code and no tag."
)
ADDED = "export const pageSize = (total: number): number => total - 1;\n"


@pytest.fixture(autouse=True)
def home(monkeypatch: pytest.MonkeyPatch, tmp_path_factory: pytest.TempPathFactory) -> Path:
    return own_home(monkeypatch, tmp_path_factory)


def _skill(name: str) -> str:
    path = SKILLS / name / "SKILL.md"
    return path.read_text(encoding="utf-8") if path.is_file() else ""


def _spans(text: str) -> list[str]:
    """The backticked spans of the text that start `ratchet: `."""
    return _SPAN.findall(text)


def _section(text: str, heading: str) -> list[str]:
    """The lines from the heading to the next `## ` heading."""
    lines = text.splitlines()
    if heading not in lines:
        return []
    start = lines.index(heading) + 1
    end = next((i for i in range(start, len(lines)) if lines[i].startswith("## ")), len(lines))
    return lines[start:end]


def _sentences(text: str) -> list[str]:
    return re.split(r"(?<=[.:])\s+|\n", text)


def test_s41_the_gauntlet_retro_skill_walks_from_the_retro_output_to_the_users_choice() -> None:
    text = _skill("gauntlet-retro")
    head = text.split("---")[1] if text.startswith("---") else ""

    assert "name: gauntlet-retro" in head.splitlines()
    assert 0 < len(text.splitlines()) <= 60
    for needle in (
        "gauntlet-next retro --part <n>",
        "--json",
        "lintCandidates",
        "lintCandidateNotes",
        "gauntlet-next episode list --part <n> --json",
    ):
        assert needle in text
    close = _section(text, "## Close the review")
    assert close
    assert [line for line in close if ".gauntlet/review.json" in line] == []
    spans = _spans(text)
    assert len(spans) == 3
    prefixes = ("ratchet: ruff:", "ratchet: oxlint:", "ratchet: ast-grep:gauntlet-")
    assert [sum(s.startswith(p) for s in spans) for p in prefixes] == [1, 1, 1]
    assert VERIFIER_ONLY in text
    for needle in ("Reuse an id that exists", "gauntlet-no-sleep-in-tests"):
        assert needle in text
    assert "gauntlet-no-skipped-tests" in text
    assert re.search(r"ask the user which candidates to adopt", text, re.IGNORECASE)


def test_s42_the_skill_adopts_a_rule_only_by_a_follow_up_story_the_user_approves() -> None:
    text = _skill("gauntlet-retro")

    assert "Never edit a linter config or rule file yourself" in text
    assert "follow-up story" in text
    for needle in (
        "ruff.toml",
        ".oxlintrc.json",
        "rules/<id>.yml",
        "rules/__tests__/<id>-test.yml",
        "gauntlet-next rule verify <id>",
    ):
        assert needle in text
    approve = [s for s in _sentences(text) if "gauntlet-next approve protected-path:<path>" in s]
    assert approve
    assert [s for s in approve if "user" not in s] == []
    assert [line for line in text.splitlines() if re.search(r"(?<![\w-])gh\s", line)] == []


def _frontmatter(key: str) -> str:
    role: Role = next(r for r in ROLES if r.key == key)
    return installer.frontmatter(role, {}, 1)


def test_s43_install_agents_preloads_gauntlet_retro_for_the_code_reviewer_only() -> None:
    reviewer = _frontmatter("code-reviewer").splitlines()

    assert reviewer[-3:] == ["skills:", "  - gauntlet-retro", "---"]
    assert "  - gauntlet-plan" in _frontmatter("planner").splitlines()
    assert "  - gauntlet-code" in _frontmatter("coder").splitlines()
    assert "skills:" not in _frontmatter("plan-reviewer").splitlines()
    assert {r.key for r in ROLES} == {"planner", "plan-reviewer", "coder", "code-reviewer"}


def _line(lines: list[str], anchor: str) -> str:
    found = [line for line in lines if anchor in line]
    assert len(found) == 1, anchor
    return found[0]


def test_s44_the_code_reviewer_prompt_teaches_the_ratchet_tag_without_growing() -> None:
    text = PROMPT.read_text(encoding="utf-8")
    lines = text.splitlines()

    review = _line(lines, "No style remarks")
    for needle in (
        '"ratchet": "<tool>:<rule>"',
        "gauntlet-retro",
        "only in that key",
        "never as a rule code or tag in your receipt summary",
    ):
        assert needle in review
    assert "ratchet: <tool>:<rule>" not in review
    verify = _line(lines, "common, rare or contrived")
    for needle in ("ratchet: <tool>:<rule>", "confirmed", "Only the Verifier writes that tag"):
        assert needle in verify
    assert [line for line in lines if "ratchet" in line] == [review, verify]
    assert len(lines) <= 80
    assert "gauntlet-next retro" not in text


def _receipt(summary: str, branch: str) -> Handoff:
    return Handoff(0.0, branch, 1, "code-reviewer", "changes", "s-1", summary, "abc", None, None)


def _tagged(tag: str, *branches: str) -> list[Episode | Handoff]:
    return [_receipt(f"pager drops the last page; {tag}", b) for b in branches]


def _rank(root: Path, history: list[Episode | Handoff]) -> list[lint_candidates.Candidate]:
    found, _ = lint_candidates.rank(root, SETTINGS, history)
    return list(found)


def _skill_tag(tool: str) -> str:
    spans = [s for s in _spans(_skill("gauntlet-retro")) if s.startswith(f"ratchet: {tool}:")]
    return spans[0] if spans else ""


@pytest.mark.parametrize(
    ("tag", "summary"),
    [
        ("skill:ruff", None),
        ("skill:oxlint", None),
        ("skill:ast-grep", TAG_SUMMARY),
        ("ratchet: ruff:BLE001", TAG_SUMMARY),
        ("ratchet: ruff:ASYNC100", TAG_SUMMARY),
        ("ratchet: oxlint:eslint/eqeqeq", TAG_SUMMARY),
        ("ratchet: oxlint:unicorn/filename-case", TAG_SUMMARY),
        ("ratchet: ast-grep:gauntlet-no-raw-fetch", TAG_SUMMARY),
    ],
)
def test_s45_metric11_ranks_every_valid_ratchet_tag(
    tmp_path: Path, tag: str, summary: str | None
) -> None:
    if tag.startswith("skill:"):
        tag = _skill_tag(tag.removeprefix("skill:"))
    tool, rule_id = tag.removeprefix("ratchet: ").partition(":")[::2]

    found = _rank(tmp_path, _tagged(tag, "feat/a", "feat/b"))

    assert tag
    assert [(c.tool, c.rule_id, c.evidence.count) for c in found] == [(tool, rule_id, 2)]
    assert summary is None or found[0].summary == summary


NEGATIVES = (
    "pratchet: ruff:BLE001",
    "ratchet:ruff:BLE001",
    "ratchet: ruff:ble001",
    "ratchet: ruff:BLE001x",
    "ruff:BLE001",
    "ratchet: oxlint:src/foo.py",
    "ratchet: oxlint:eslint/eqeqeq/x",
    "ratchet: oxlint:Eslint/eqeqeq",
    "ast-grep:gauntlet-x",
    "ratchet: ast-grep:other-x",
    "ratchet: ast-grep:Gauntlet-x",
    "ratchet: ast-grep: gauntlet-x",
    "ratchet: ast-grep:gauntlet-x_y",
)


def test_s45_a_tag_counts_once_per_bug_and_only_in_its_exact_form(tmp_path: Path) -> None:
    tag = "ratchet: ast-grep:gauntlet-no-raw-fetch"
    review = _receipt("off-by-one in the pager loop", "feat/a")
    verified = _receipt(f"off-by-one in the pager loop; {tag}", "feat/a")

    assert len(_rank(tmp_path, _tagged(tag, "feat/a", "feat/b"))) == 1
    assert _rank(tmp_path, _tagged(tag, "feat/a")) == []
    assert _rank(tmp_path, [review, verified]) == []
    assert [s for s in NEGATIVES if _rank(tmp_path, _tagged(s, "feat/a", "feat/b"))] == []
    (tmp_path / "rules").mkdir()
    rule = "id: gauntlet-no-raw-fetch\nlanguage: python\n"
    (tmp_path / "rules" / "gauntlet-no-raw-fetch.yml").write_text(rule, encoding="utf-8")
    assert _rank(tmp_path, _tagged(tag, "feat/a", "feat/b")) == []


def _outputs(root: Path, history: list[Episode | Handoff]) -> set[str]:
    return {
        json.dumps([c.to_dict() for c in _rank(root, list(order))])
        for order in itertools.permutations(history)
    }


def test_s45_the_canonical_summary_wins_over_the_tag_in_any_order(tmp_path: Path) -> None:
    sleep = [
        _receipt("the poller waits with time.sleep(5) between pages", "feat/a"),
        *_tagged("ratchet: ast-grep:gauntlet-no-sleep-in-tests", "feat/b", "feat/c"),
    ]
    eqeqeq = [
        _receipt("loose compare flagged by eslint(eqeqeq) in the pager", "feat/a"),
        *_tagged("ratchet: oxlint:eslint/eqeqeq", "feat/b", "feat/c"),
    ]

    slept = _outputs(tmp_path, sleep)
    compared = _outputs(tmp_path, eqeqeq)

    assert len(slept) == len(compared) == 1
    sleep_found = json.loads(next(iter(slept)))
    eqeqeq_found = json.loads(next(iter(compared)))
    assert [(c["ruleId"], c["evidence"]["count"]) for c in sleep_found] == [
        ("gauntlet-no-sleep-in-tests", 3)
    ]
    assert sleep_found[0]["summary"] == "`time.sleep($SECONDS)` in a test file"
    assert [(c["ruleId"], c["evidence"]["count"]) for c in eqeqeq_found] == [("eslint/eqeqeq", 3)]
    assert eqeqeq_found[0]["summary"] != TAG_SUMMARY


def test_s46_the_code_reviewer_stays_read_only_and_a_tagged_review_passes_the_quotes_gate(
    js_repo: Repo, run_cli: RunCli
) -> None:
    role: Role = next(r for r in ROLES if r.agent_name == REVIEWER)

    def rule(tool: str, **tool_input: object) -> str | None:
        call = Call(
            js_repo.root, "PreToolUse", tool, tool_input, REVIEWER, "a-1", "s", js_repo.root
        )
        return role_rules.role_rule(call)

    assert role.writes == (REVIEW_FILE,) == (".gauntlet/review.json",)
    words = {word for command in role.allowed for word in command}
    assert words.isdisjoint({"retro", "approve", "rule"})
    for path in ("ruff.toml", ".oxlintrc.json", "pyproject.toml", "sgconfig.yml"):
        assert rule("Edit", file_path=path) is not None
    assert rule("Edit", file_path="rules/gauntlet-x.yml") is not None
    for command in ("gauntlet-next retro --part 1", "gauntlet-next rule verify gauntlet-x"):
        assert rule("Bash", command=command) is not None
    story(js_repo, {"src/cart.ts": JS_FILES["src/cart.ts"] + ADDED})
    bug = {
        "file": "src/cart.ts",
        "line": 5,
        "quote": ADDED.strip(),
        "rating": "common",
        "ratchet": "ast-grep:gauntlet-no-raw-fetch",
    }
    git_ops.exclude_local_paths(js_repo.root)
    js_repo.write(REVIEW_FILE, json.dumps({"missingScenarios": [], "bugs": [bug]}))

    result = only(run_cli, js_repo, "review-quotes")

    assert (result.code, result.out) == (0, "PASS review-quotes: 1 bug, all quote a changed line\n")


def test_s47_gauntlet_run_closes_each_review_with_the_gauntlet_retro_skill() -> None:
    text = _skill("gauntlet-run")
    step = _line(_section(text, "## Each part"), "gauntlet-next retro --part <n>")

    assert "`gauntlet-retro` skill" in step
    assert "gh issue create" in step
    assert "never edit a linter config or rule file without their approval" in step
    assert len(text.splitlines()) <= 60
