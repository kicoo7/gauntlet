import json
import subprocess
from collections.abc import Callable, Iterator, Mapping, Sequence
from dataclasses import replace
from pathlib import Path
from typing import cast

import pytest

from gauntlet import config, state
from gauntlet.config import Config
from gauntlet.memory import episodes, lint_candidates, retro, retro_ledger
from gauntlet.memory.episodes import Episode, Handoff
from tests.conftest import FakeTime, Repo, RunCli, add_script
from tests.hook_calls import own_home
from tests.stories import BRANCH, write_plan

MEMORY = config.Memory(max_repeats=10, max_plan_rounds=10)
OTHER, THIRD = "feat/other", "feat/third"
LINTER_PROGRAMS = ("ruff", "oxlint", "ast-grep", "sg", "npx", "gh")
HEADING = "Lint-rule candidates (advisory: nothing was changed; each needs the user's approval):"
CANDIDATES_NEXT = (
    "show the lint-rule candidates to the user and ask which, if any, they approve; "
    "edit no linter config or rule file without that approval"
)
ISSUE_NEXT = "ask the user whether to open a GitHub issue with gh issue create"
DONE_NEXT = "go on with the delivery; retro has no new issue to propose"
SG_NOTE = "sgconfig.yml could not be read; ast-grep candidates left out"
PLAN = (
    "# Plan: Audit the shop\n\n"
    f"- **Branch:** `{BRANCH}` · **Base:** `origin/main`\n\n"
    "## 1. Problem & Goal\nAudit the shop.\n\n"
    "## 2. Gherkin Scenarios\n```gherkin\nFeature: Shop\n\n"
    "  Scenario: S1 Tax\n    Given a cart\n\n"
    "  Scenario: S2 Fee\n    Given a cart\n```\n\n"
    "## 3. Tasks\n\n"
    "### Part 1 of 2: Tax [S1]\n\n"
    "Estimated non-test diff: ~20 lines (`src/shop/tax.py`).\n\n"
    "<details><summary><strong>TASK-01</strong> · [S1] · Tax</summary>\n\n"
    "- **Change:** `src/shop/tax.py`\n\n</details>\n\n"
    "### Part 2 of 2: Fee [S2]\n\n"
    "Estimated non-test diff: ~5 lines (`src/shop/fee.py`).\n\n"
    "<details><summary><strong>TASK-02</strong> · [S2] · Fee</summary>\n\n"
    "- **Change:** `src/shop/fee.py`\n\n</details>\n"
)


@pytest.fixture
def home(monkeypatch: pytest.MonkeyPatch, tmp_path_factory: pytest.TempPathFactory) -> Path:
    return own_home(monkeypatch, tmp_path_factory)


def _story(repo: Repo, files: Mapping[str, str] | None = None) -> str:
    """A committed story branch with a plan of two parts, a product file, a test and `files`."""
    repo.story_branch(BRANCH)
    write_plan(repo, PLAN)
    repo.write("src/shop/tax.py", "RATE = 1\n")
    repo.write("tests/test_tax.py", "def test_tax() -> None:\n    assert True\n")
    for name, text in (files or {}).items():
        repo.write(name, text)
    return repo.commit("Add tax")


def _ep(
    root: Path, branch: str, part: int, tried: str, outcome: str = "fail", reason: str = ""
) -> None:
    ep = Episode(state.now(), branch, part, "coder", "TASK-01", tried, outcome, reason, "abc")
    episodes.add_episode(root, ep, MEMORY.max_repeats)


def _review(root: Path, branch: str, part: int, summary: str, role: str = "code-reviewer") -> None:
    verdict = "changes"
    ho = Handoff(state.now(), branch, part, role, verdict, "s-1", summary, "abc", None, "h" * 8)
    episodes.add_handoff(root, ho, MEMORY)


def _settings(root: Path, *enabled: str) -> Config:
    return replace(config.load(root), linters=dict.fromkeys(enabled))


def _dicts(found: Sequence[lint_candidates.Candidate]) -> list[dict[str, object]]:
    return [c.to_dict() for c in found]


def _ids(found: Sequence[lint_candidates.Candidate]) -> list[str]:
    return [c.rule_id for c in found]


def _no_program(*args: object, **options: object) -> object:
    raise AssertionError(f"a program was started: {args!r}")


def _s11_history(root: Path) -> None:
    """Repo-wide history over three branches. E722 (score 2x3=6, three stories) ranks before
    eslint/no-console (3x2=6, two stories); T201, eslint/no-debugger and the sleep rule tie at
    score 2 with two stories and two items, so the tool order decides between them."""
    _ep(root, BRANCH, 1, "ruff E722 in the lint check", reason="bare except: in cart.py")
    _ep(root, OTHER, 1, "fix the lint failure", reason="ruff E722 again")
    _ep(root, THIRD, 2, "rewrite the handler", "blocked", "E722 is still flagged")
    _review(root, BRANCH, 1, "eslint(no-console) in cart.ts")
    _review(root, OTHER, 1, "console.log left in checkout; eslint(no-console)")
    _ep(root, BRANCH, 1, "wait for the server with time.sleep in tests", reason="flaky")
    _ep(root, THIRD, 1, "time.sleep(2) in test_api", reason="slow")
    _ep(root, BRANCH, 2, "drop the print( call in fee.py")
    _ep(root, OTHER, 2, "a print statement in fee.py", "blocked")
    _ep(root, BRANCH, 2, "debugger left in cart.ts")
    _ep(root, THIRD, 1, "remove the debugger statement")
    # Noise: one-off evidence, a passing episode, and a plan review, which never count.
    _ep(root, OTHER, 1, "ruff F401 once")
    _ep(root, OTHER, 2, "ruff E722 fixed", "pass")
    _ep(root, THIRD, 2, "ruff E722 fixed again", "pass")
    _review(root, THIRD, 1, "E722 and eslint(no-console) in the plan", role="plan-reviewer")


def _expected_s11() -> list[dict[str, object]]:
    def row(
        rank: int,
        tool: str,
        rule_id: str,
        summary: str,
        score: int,
        stories: list[str],
        checks: list[str],
    ) -> dict[str, object]:
        count = 3 if rule_id == "E722" else 2
        rationale = (
            f"{count} failed episodes or review rejections across {len(stories)} stories point "
            f"at {rule_id}; a {tool} rule would catch it before review"
        )
        return {
            "rank": rank,
            "tool": tool,
            "ruleId": rule_id,
            "summary": summary,
            "score": score,
            "evidence": {"count": count, "stories": stories, "checks": checks},
            "rationale": rationale,
            "toolEnabled": tool in ("ruff", "ast-grep"),
        }

    cart1, cart2 = f"{BRANCH}#p1", f"{BRANCH}#p2"
    other1, other2, third1 = f"{OTHER}#p1", f"{OTHER}#p2", f"{THIRD}#p1"
    return [
        row(1, "ruff", "E722", "bare `except:`", 6, [cart1, other1, f"{THIRD}#p2"], ["lint"]),
        row(2, "oxlint", "eslint/no-console", "`console.log` left in code", 6, [cart1, other1], []),
        row(3, "ruff", "T201", "`print` left in code", 2, [cart2, other2], []),
        row(4, "oxlint", "eslint/no-debugger", "`debugger` statement", 2, [cart2, third1], []),
        row(
            5,
            "ast-grep",
            "gauntlet-no-sleep-in-tests",
            "`time.sleep($SECONDS)` in a test file",
            2,
            [cart1, third1],
            [],
        ),
    ]


def test_s11_metric11_ranks_and_classifies_lint_rule_candidates_deterministically(
    python_repo: Repo, home: Path, fake_time: FakeTime, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = python_repo.root
    _story(python_repo)
    _s11_history(root)
    settings = _settings(root, "ruff", "ast-grep")
    history = episodes.read_all(root)
    shuffled = history[::-1][3:] + history[::-1][:3]

    with monkeypatch.context() as patched:
        patched.setattr(subprocess, "Popen", _no_program)
        found, notes = lint_candidates.rank(root, settings, history)
        again, _ = lint_candidates.rank(root, settings, shuffled)

    assert _dicts(found) == _expected_s11()
    assert notes == ()
    assert json.dumps(_dicts(again)) == json.dumps(_dicts(found))
    by_id = {c.rule_id: c for c in found}
    assert by_id["E722"].tool == "ruff"
    assert by_id["eslint/no-console"].tool == "oxlint"
    assert by_id["gauntlet-no-sleep-in-tests"].tool == "ast-grep"
    assert by_id["E722"].evidence.stories == (f"{BRANCH}#p1", f"{OTHER}#p1", f"{THIRD}#p2")
    assert "F401" not in by_id

    report = retro.analyze(root, settings)
    other_part = retro.analyze(root, settings, part=2)

    assert report.candidates == found
    assert other_part.candidates == found
    assert report.candidate_notes == ()


def _s12_evidence(root: Path) -> None:
    _ep(root, OTHER, 1, "ruff E722")
    for part in (1, 2):
        _ep(root, OTHER, part, "mutable default in add_item")
        _ep(root, OTHER, part, "print statement in fee.py")
        _ep(root, OTHER, part, "ruff F401 in cart.py")
        _ep(root, OTHER, part, "console.log in cart.ts")
        _ep(root, OTHER, part, "cast it as any to pass the build")
        _ep(root, OTHER, part, "time.sleep in the api test")
        _ep(root, OTHER, part, "left pytest.mark.skip on the slow test")


S12_ALL = {
    "E722",
    "B006",
    "T201",
    "F401",
    "eslint/no-console",
    "typescript/no-explicit-any",
    "gauntlet-no-sleep-in-tests",
    "gauntlet-no-skipped-tests",
}
NOT_RULES = (
    "hash SHA256, scenario S10, TASK-01, src/foo.py, src/import/order.ts, react/components "
    "and react/user-profile.tsx"
)


def test_s12_metric11_proposes_nothing_for_empty_one_off_path_like_or_configured_evidence(
    python_repo: Repo, home: Path, fake_time: FakeTime
) -> None:
    root = python_repo.root
    _story(python_repo)
    settings = _settings(root, "ruff")
    clean = retro.analyze(root, settings)

    assert lint_candidates.rank(root, settings, episodes.read_all(root)) == ((), ())
    assert clean.candidates == () and clean.candidate_notes == ()

    _ep(root, OTHER, 1, "ruff E722", reason="bare except: once")
    _ep(root, OTHER, 1, NOT_RULES)
    _ep(root, OTHER, 2, NOT_RULES, "blocked")
    _review(root, OTHER, 2, NOT_RULES)

    assert lint_candidates.rank(root, settings, episodes.read_all(root)) == ((), ())

    _s12_evidence(root)
    unconfigured, _ = lint_candidates.rank(root, settings, episodes.read_all(root))

    assert set(_ids(unconfigured)) == S12_ALL

    python_repo.write("ruff.toml", '[lint]\nselect = ["E", "B006"]\nignore = ["T201"]\n')
    python_repo.write(
        ".oxlintrc.json",
        '{"rules": {"no-console": "off", "typescript/no-explicit-any": "error"}}\n',
    )
    python_repo.write("rules/gauntlet-no-sleep-in-tests.yml", "id: something-else\n")
    python_repo.write("rules/skips.yml", "id: gauntlet-no-skipped-tests\nlanguage: python\n")
    partly, _ = lint_candidates.rank(root, settings, episodes.read_all(root))

    assert _ids(partly) == ["F401"]

    python_repo.write("ruff.toml", '[lint]\nselect = ["ALL"]\n')
    configured = retro.analyze(root, settings)

    assert lint_candidates.rank(root, settings, episodes.read_all(root)) == ((), ())
    assert configured.candidates == () and configured.candidate_notes == ()
    assert configured.anomalies == clean.anomalies

    (root / "ruff.toml").unlink()
    (root / ".oxlintrc.json").unlink()
    python_repo.write("sgconfig.yml", "ruleDirs: [rules\n  - : :\n")
    left, notes = lint_candidates.rank(root, settings, episodes.read_all(root))
    degraded = retro.analyze(root, settings)

    assert set(_ids(left)) == S12_ALL - {"gauntlet-no-sleep-in-tests", "gauntlet-no-skipped-tests"}
    assert notes == (SG_NOTE,)
    assert degraded.candidates == left and degraded.candidate_notes == (SG_NOTE,)
    assert degraded.anomalies == clean.anomalies


CONFIGS = {
    "ruff.toml": '[lint]\nselect = ["F"]\n',
    ".oxlintrc.json": '{"rules": {"eqeqeq": "error"}}\n',
    "sgconfig.yml": "ruleDirs:\n  - rules\n",
    "rules/gauntlet-other.yml": "id: gauntlet-other\nlanguage: python\nrule:\n  pattern: x\n",
    "rules/.ignore": "__tests__/\n",
}
S13_IDS = ("eslint/no-console", "E722", "gauntlet-no-sleep-in-tests")


def _snapshot(repo: Repo) -> tuple[dict[str, bytes], str]:
    names = ["ruff.toml", "pyproject.toml", ".oxlintrc.json", "sgconfig.yml"]
    names += [p.relative_to(repo.root).as_posix() for p in (repo.root / "rules").rglob("*")]
    files = {name: (repo.root / name).read_bytes() for name in sorted(names)}
    return files, repo.git("status", "--porcelain", "--untracked-files=all")


@pytest.fixture
def started(monkeypatch: pytest.MonkeyPatch) -> Iterator[list[str]]:
    """The programs started during the test: `git` runs, anything else fails the test."""
    real = cast(Callable[..., object], subprocess.Popen)
    names: list[str] = []

    def spy(*args: object, **options: object) -> object:
        program = cast(Sequence[object], args[0])[0]
        names.append(Path(str(program)).name)
        if names[-1] != "git":
            raise AssertionError(f"retro started {program!r}")
        return real(*args, **options)

    monkeypatch.setattr(subprocess, "Popen", spy)
    yield names


def _s13_history(root: Path) -> None:
    _review(root, OTHER, 1, "console.log left in checkout")
    _review(root, THIRD, 1, "eslint(no-console) in cart.ts")
    _ep(root, OTHER, 1, "ruff E722 in the lint check")
    _ep(root, THIRD, 2, "the lint check flags E722")
    _ep(root, OTHER, 2, "time.sleep in the api test")
    _ep(root, THIRD, 1, "time.sleep(1) in test_cart")


def _issue_tail(out: str) -> str:
    return out.split("GitHub issue draft, not filed:", 1)[1]


def test_s13_retro_cli_presents_ranked_candidates_for_approval_and_never_edits_linter_configs(
    python_repo: Repo,
    home: Path,
    fake_time: FakeTime,
    run_cli: RunCli,
    bin_dir: Path,
    started: list[str],
) -> None:
    root = python_repo.root
    for name in LINTER_PROGRAMS:
        add_script(bin_dir, name, f"echo ran > {bin_dir / (name + '-ran')}")
    _story(python_repo, CONFIGS)

    none_text = run_cli("retro", cwd=root)
    none_json = run_cli("retro", "--json", cwd=root)

    assert none_text.code == 0 and none_json.code == 0
    assert "Lint-rule candidates: none" in none_text.out
    assert HEADING not in none_text.out
    assert none_text.next_lines == [f"next: {DONE_NEXT}"]
    found = json.loads(none_json.out)
    assert found["lintCandidates"] == [] and found["lintCandidateNotes"] == []

    state.resume_clock(root, BRANCH, 1)
    fake_time.wait(30)
    state.pause_clock(root, BRANCH, 1, tokens=1_200_000)
    _s13_history(root)
    before = _snapshot(python_repo)

    text = run_cli("retro", cwd=root)
    as_json = run_cli("retro", "--json", cwd=root)

    assert _snapshot(python_repo) == before
    assert text.code == 0 and as_json.code == 0
    lines = text.out.splitlines()
    at = lines.index(HEADING)
    assert lines[at + 1] == (
        "  1. [oxlint] eslint/no-console — `console.log` left in code (score 6; 2 items; "
        f"stories {OTHER}#p1, {THIRD}#p1; checks none) — 2 failed episodes or review "
        "rejections across 2 stories point at eslint/no-console; a oxlint rule would catch it "
        "before review"
    )
    assert lines[at + 2].startswith("  2. [ruff] E722 — bare `except:` (score 4; 2 items; ")
    assert "checks lint)" in lines[at + 2]
    assert lines[at + 3].startswith("  3. [ast-grep] gauntlet-no-sleep-in-tests — ")
    assert "(score 2; 2 items; " in lines[at + 3]
    assert text.next_lines == [f"next: {ISSUE_NEXT}; {CANDIDATES_NEXT}"]
    issue = _issue_tail(text.out)
    assert "token-cap" in issue
    assert not [rule for rule in S13_IDS if rule in issue]

    found = json.loads(as_json.out)
    assert [(c["rank"], c["tool"], c["ruleId"]) for c in found["lintCandidates"]] == [
        (1, "oxlint", "eslint/no-console"),
        (2, "ruff", "E722"),
        (3, "ast-grep", "gauntlet-no-sleep-in-tests"),
    ]
    assert found["lintCandidates"][1]["evidence"] == {
        "count": 2,
        "stories": [f"{OTHER}#p1", f"{THIRD}#p2"],
        "checks": ["lint"],
    }
    assert all(c["toolEnabled"] is False for c in found["lintCandidates"])
    assert found["lintCandidateNotes"] == []
    assert found["issue"] is None
    assert as_json.next_lines == [f"next: {CANDIDATES_NEXT}"]

    logged = [
        x.tried + x.reason
        for x in episodes.read_all(root)
        if isinstance(x, Episode) and x.task == "retro"
    ]
    assert logged and not [rule for rule in S13_IDS if any(rule in ep for ep in logged)]
    ledger = retro_ledger.ledger_file(root).read_text(encoding="utf-8")
    assert not [rule for rule in S13_IDS if rule in ledger]
    assert "lint" not in json.dumps([e.anomalies for e in retro_ledger.entries(root)])

    python_repo.write("sgconfig.yml", "ruleDirs: [rules\n  - : :\n")
    broken = _snapshot(python_repo)

    broken_json = run_cli("retro", "--json", cwd=root)
    broken_text = run_cli("retro", cwd=root)

    assert _snapshot(python_repo) == broken
    assert broken_json.code == 0 and broken_text.code == 0
    found = json.loads(broken_json.out)
    assert [c["ruleId"] for c in found["lintCandidates"]] == ["eslint/no-console", "E722"]
    assert found["lintCandidateNotes"] == [SG_NOTE]
    assert SG_NOTE in broken_text.out.splitlines()
    assert started and set(started) == {"git"}
    assert not [name for name in LINTER_PROGRAMS if (bin_dir / f"{name}-ran").exists()]

    skill = (Path(__file__).parents[2] / "skills" / "gauntlet-run" / "SKILL.md").read_text(
        encoding="utf-8"
    )
    each_part = skill.split("## Each part", 1)[1].split("\n## ", 1)[0]
    retro_step = [line for line in each_part.splitlines() if line[:1].isdigit()][-1]
    assert len(skill.splitlines()) <= 60
    assert "gauntlet-next retro --part <n>" in retro_step
    assert "lint-rule candidates" in retro_step
    assert "never edit a linter config or rule file without their approval" in retro_step
