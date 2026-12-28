import json
import subprocess
from collections.abc import Callable, Iterator, Mapping, Sequence
from dataclasses import replace
from pathlib import Path
from typing import cast

import pytest

from gauntlet.core import config, state
from gauntlet.core.config import Config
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
MEMORY_NEXT = retro.MEMORY_NEXT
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
    assert none_text.next_lines == [f"next: {DONE_NEXT}; {MEMORY_NEXT}"]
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
    assert text.next_lines == [f"next: {ISSUE_NEXT}; {CANDIDATES_NEXT}; {MEMORY_NEXT}"]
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
    assert as_json.next_lines == [f"next: {CANDIDATES_NEXT}; {MEMORY_NEXT}"]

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


# Unit tests of the detection, the config skips and the ranking. They call `rank` with records
# built in memory and a plain folder as the repository root: ranking needs no git.

RUFF_PREFIXES = [
    "E",
    "W",
    "F",
    "B",
    "S",
    "N",
    "D",
    "I",
    "C",
    "T",
    "UP",
    "PT",
    "SIM",
    "RUF",
    "TRY",
    "DTZ",
    "PTH",
    "RET",
    "ARG",
    "ERA",
    "ANN",
    "PLC",
    "PLE",
    "PLR",
    "PLW",
    "PERF",
    "FURB",
]
OX_PLUGINS = {
    "eslint": "eslint",
    "typescript-eslint": "typescript",
    "oxc": "oxc",
    "eslint-plugin-unicorn": "unicorn",
    "eslint-plugin-react": "react",
    "eslint-plugin-react-hooks": "react-hooks",
    "eslint-plugin-import": "import",
    "eslint-plugin-jest": "jest",
    "eslint-plugin-vitest": "vitest",
    "eslint-plugin-jsx-a11y": "jsx-a11y",
    "eslint-plugin-promise": "promise",
    "eslint-plugin-node": "node",
    "eslint-plugin-next": "nextjs",
}
SETTINGS = Config()


def _fail(text: str, story: str = "a#p1", outcome: str = "fail") -> Episode:
    branch, part = story.split("#p")
    return Episode(0.0, branch, int(part), "coder", None, text, outcome, "", "abc")


def _rejected(summary: str, story: str = "a#p1", role: str = "code-reviewer") -> Handoff:
    branch, part = story.split("#p")
    return Handoff(0.0, branch, int(part), role, "changes", "s-1", summary, "abc", None, None)


def _twice(*texts: str) -> list[Episode | Handoff]:
    return [_fail(text, story) for text in texts for story in ("a#p1", "b#p1")]


def _found(root: Path, *texts: str, settings: Config = SETTINGS) -> list[tuple[str, str]]:
    candidates, _ = lint_candidates.rank(root, settings, _twice(*texts))
    return [(c.tool, c.rule_id) for c in candidates]


@pytest.mark.parametrize("prefix", RUFF_PREFIXES)
def test_ruff_codes_of_every_allowlisted_prefix_are_found(tmp_path: Path, prefix: str) -> None:
    assert _found(tmp_path, f"ruff flags {prefix}123 here") == [("ruff", f"{prefix}123")]
    assert _found(tmp_path, f"({prefix}1234).") == [("ruff", f"{prefix}1234")]


@pytest.mark.parametrize(
    "text", ["SHA256", "S10", "TASK-01", "X123", "a.E722", "E722x", "v1.E722x", "utf-8", "E12"]
)
def test_words_that_only_look_like_ruff_codes_are_not_found(tmp_path: Path, text: str) -> None:
    assert _found(tmp_path, f"see {text} again") == []


@pytest.mark.parametrize(("plugin", "named"), sorted(OX_PLUGINS.items()))
def test_oxlint_diagnostics_are_normalized_to_plugin_slash_rule(
    tmp_path: Path, plugin: str, named: str
) -> None:
    assert _found(tmp_path, f"x {plugin}(no-thing-here) y") == [
        ("oxlint", f"{named}/no-thing-here")
    ]


@pytest.mark.parametrize(
    "text",
    ["xeslint(no-console)", "src/eslint(no-console)", "eslint(No-console)", "jsx-a11y(alt-text)"],
)
def test_text_that_only_looks_like_an_oxlint_diagnostic_is_not_found(
    tmp_path: Path, text: str
) -> None:
    assert _found(tmp_path, text) == []


@pytest.mark.parametrize(
    ("text", "rule_id"),
    [
        ("react/jsx-key is missing", "react/jsx-key"),
        ("cycle: import/no-cycle", "import/no-cycle"),
        ("it broke typescript/no-explicit-any.", "typescript/no-explicit-any"),
        ("react-hooks/rules-of-hooks, again", "react-hooks/rules-of-hooks"),
        ("nextjs/no-img-element", "nextjs/no-img-element"),
        ("'unicorn/prefer-node-protocol'", "unicorn/prefer-node-protocol"),
    ],
)
def test_oxlint_rule_ids_are_found_in_config_form(tmp_path: Path, text: str, rule_id: str) -> None:
    assert _found(tmp_path, text) == [("oxlint", rule_id)]


@pytest.mark.parametrize(
    "text",
    [
        "src/foo.py",
        "src/import/order.ts",
        "react/components",
        "react/user-profile.tsx",
        "import/utils/no-op.ts",
        "@scope/react/no-x",
        "react/no-x.tsx",
        "myreact/no-x",
        "react/no-x/y",
    ],
)
def test_paths_are_not_read_as_oxlint_rule_ids(tmp_path: Path, text: str) -> None:
    assert _found(tmp_path, f"changed {text} today") == []


@pytest.mark.parametrize(
    ("text", "tool", "rule_id"),
    [
        ("a bare except swallowed it", "ruff", "E722"),
        ("used except: pass", "ruff", "E722"),
        ("a Mutable Default list", "ruff", "B006"),
        ("unused imports in cart", "ruff", "F401"),
        ("left print( in", "ruff", "T201"),
        ("two print statements", "ruff", "T201"),
        ("run with shell=True", "ruff", "S602"),
        ("stamp datetime.now() here", "ruff", "DTZ005"),
        ("left console.log in", "oxlint", "eslint/no-console"),
        ("a debugger stayed", "oxlint", "eslint/no-debugger"),
        ("explicit any in props", "oxlint", "typescript/no-explicit-any"),
        ("cast as any", "oxlint", "typescript/no-explicit-any"),
        ("describe.only was left", "oxlint", "jest/no-focused-tests"),
        ("it.only and test.only", "oxlint", "jest/no-focused-tests"),
        ("time.sleep in a test", "ast-grep", "gauntlet-no-sleep-in-tests"),
        ("pytest.mark.skip on it", "ast-grep", "gauntlet-no-skipped-tests"),
        ("unittest.skip on it", "ast-grep", "gauntlet-no-skipped-tests"),
    ],
)
def test_each_pattern_row_names_its_rule(
    tmp_path: Path, text: str, tool: str, rule_id: str
) -> None:
    assert _found(tmp_path, text) == [(tool, rule_id)]


def test_the_pattern_rows_name_twelve_distinct_rules_of_the_three_tools(tmp_path: Path) -> None:
    """Six rows at a time, since at most ten candidates are kept."""
    halves = (
        "bare except, mutable default, unused import, print(, shell=True, datetime.now()",
        "console.log, debugger, as any, it.only, time.sleep, pytest.mark.skip",
    )
    found = [
        c for half in halves for c in lint_candidates.rank(tmp_path, SETTINGS, _twice(half))[0]
    ]

    assert len({(c.tool, c.rule_id) for c in found}) == len(found) == 12
    assert [c.tool for c in found] == ["ruff"] * 6 + ["oxlint"] * 4 + ["ast-grep"] * 2
    assert lint_candidates.TOOL_ORDER == ("ruff", "oxlint", "ast-grep")


def test_an_explicit_code_and_a_pattern_row_in_one_item_count_once(tmp_path: Path) -> None:
    found, _ = lint_candidates.rank(tmp_path, SETTINGS, _twice("ruff E722: bare except: pass"))

    assert [(c.rule_id, c.evidence.count, c.summary) for c in found] == [
        ("E722", 2, "bare `except:`")
    ]


def test_a_code_outside_the_table_gets_a_plain_summary(tmp_path: Path) -> None:
    found, _ = lint_candidates.rank(tmp_path, SETTINGS, _twice("ruff PLR0913"))

    assert found[0].summary == "ruff rule PLR0913"


def test_passing_episodes_and_other_handoffs_are_no_evidence(tmp_path: Path) -> None:
    history: list[Episode | Handoff] = [
        _fail("ruff E722", "a#p1", "pass"),
        _fail("ruff E722", "b#p1", "pass"),
        _rejected("ruff E722", "a#p1", role="plan-reviewer"),
        _rejected("ruff E722", "b#p1", role="plan-reviewer"),
    ]

    assert lint_candidates.rank(tmp_path, SETTINGS, history) == ((), ())


@pytest.mark.parametrize(
    ("ruff_toml", "configured"),
    [
        ('[lint]\nselect = ["E722"]\n', True),
        ('[lint]\nselect = ["E"]\n', True),
        ('[lint]\nselect = ["E7"]\n', True),
        ("[lint]\nselect = ['ALL']\n", True),
        ('[lint]\nselect = ["F"]\nignore = ["E722"]\n', True),
        ('[lint]\nselect = ["F", "E501"]\n', False),
        ('[lint]\nselect = ["e"]\n', False),
    ],
)
def test_a_ruff_code_already_selected_or_ignored_is_skipped(
    tmp_path: Path, ruff_toml: str, configured: bool
) -> None:
    (tmp_path / "ruff.toml").write_text(ruff_toml, encoding="utf-8")

    assert _found(tmp_path, "ruff E722") == ([] if configured else [("ruff", "E722")])


@pytest.mark.parametrize(
    ("name", "table"),
    [("ruff.toml", "lint"), (".ruff.toml", "lint"), ("pyproject.toml", "tool.ruff.lint")],
)
def test_every_ruff_config_file_counts(tmp_path: Path, name: str, table: str) -> None:
    (tmp_path / name).write_text(f'[{table}]\nselect = ["B"]\n', encoding="utf-8")

    assert _found(tmp_path, "ruff B006", "ruff E722") == [("ruff", "E722")]


@pytest.mark.parametrize(
    ("name", "table"),
    [("ruff.toml", "lint"), (".ruff.toml", "lint"), ("pyproject.toml", "tool.ruff.lint")],
)
def test_a_ruff_config_file_that_starts_with_a_utf8_bom_is_read(
    tmp_path: Path, name: str, table: str
) -> None:
    (tmp_path / name).write_bytes(b"\xef\xbb\xbf" + f'[{table}]\nselect = ["B"]\n'.encode())

    found, notes = lint_candidates.rank(tmp_path, SETTINGS, _twice("ruff B006", "ruff E722"))

    assert [(c.tool, c.rule_id) for c in found] == [("ruff", "E722")]
    assert notes == ()


@pytest.mark.parametrize(
    ("name", "text"),
    [
        (".oxlintrc.json", '{"rules": {"eslint/no-console": "error"}}'),
        (".oxlintrc.json", '{"rules": {"no-console": "off"}}'),
        (".oxlintrc.jsonc", "// off\n{'rules': {'no-console': 'off'}}"),
        ("oxlint.config.ts", "export default { rules: { 'eslint/no-console': 'off' } }"),
    ],
)
def test_an_oxlint_rule_already_configured_is_skipped_while_oxlint_is_off(
    tmp_path: Path, name: str, text: str
) -> None:
    (tmp_path / name).write_text(text, encoding="utf-8")
    settings = Config(linters={"ruff": None})

    assert _found(tmp_path, "console.log left", settings=settings) == []


def test_a_bare_rule_name_skips_only_an_eslint_rule(tmp_path: Path) -> None:
    (tmp_path / ".oxlintrc.json").write_text(
        '{"rules": {"no-explicit-any": "off", "no-cycle": "off"}}', encoding="utf-8"
    )

    assert _found(tmp_path, "as any", "import/no-cycle") == [
        ("oxlint", "import/no-cycle"),
        ("oxlint", "typescript/no-explicit-any"),
    ]


@pytest.mark.parametrize(
    ("name", "text"),
    [
        ("rules/gauntlet-no-sleep-in-tests.yml", "id: other\n"),
        ("rules/gauntlet-no-sleep-in-tests.yaml", "id: other\n"),
        ("rules/sleep.yml", "language: python\nid: gauntlet-no-sleep-in-tests\n"),
        ("rules/nested/sleep.yaml", 'id: "gauntlet-no-sleep-in-tests"\n'),
    ],
)
def test_an_ast_grep_rule_already_in_a_rule_folder_is_skipped(
    tmp_path: Path, name: str, text: str
) -> None:
    (tmp_path / name).parent.mkdir(parents=True, exist_ok=True)
    (tmp_path / name).write_text(text, encoding="utf-8")

    assert _found(tmp_path, "time.sleep in a test") == []


def test_the_rule_folders_of_sgconfig_yml_are_the_ones_read(tmp_path: Path) -> None:
    (tmp_path / "sgconfig.yml").write_text("ruleDirs:\n  - lint/rules\n", encoding="utf-8")
    (tmp_path / "rules").mkdir()
    (tmp_path / "rules" / "gauntlet-no-sleep-in-tests.yml").write_text("id: x\n", "utf-8")

    assert _found(tmp_path, "time.sleep") == [("ast-grep", "gauntlet-no-sleep-in-tests")]

    (tmp_path / "lint" / "rules").mkdir(parents=True)
    (tmp_path / "lint" / "rules" / "a.yml").write_text("id: gauntlet-no-sleep-in-tests\n", "utf-8")

    assert _found(tmp_path, "time.sleep") == []


def test_a_malformed_sgconfig_yml_leaves_out_only_ast_grep(tmp_path: Path) -> None:
    (tmp_path / "sgconfig.yml").write_text("ruleDirs: [rules\n", encoding="utf-8")

    found, notes = lint_candidates.rank(
        tmp_path, SETTINGS, _twice("ruff E722", "time.sleep", "console.log")
    )

    assert [c.rule_id for c in found] == ["E722", "eslint/no-console"]
    assert notes == ("sgconfig.yml could not be read; ast-grep candidates left out",)


def test_an_unreadable_ruff_toml_leaves_out_only_ruff(tmp_path: Path) -> None:
    (tmp_path / "ruff.toml").mkdir()

    found, notes = lint_candidates.rank(
        tmp_path, SETTINGS, _twice("ruff E722", "time.sleep", "console.log")
    )

    assert [c.rule_id for c in found] == ["eslint/no-console", "gauntlet-no-sleep-in-tests"]
    assert notes == ("ruff.toml could not be read; ruff candidates left out",)


def test_an_unreadable_rule_file_leaves_out_only_ast_grep(tmp_path: Path) -> None:
    (tmp_path / "rules" / "broken.yml").mkdir(parents=True)
    (tmp_path / "rules" / "ok.yml").write_bytes(b"id: \xff\xfe\n")

    found, notes = lint_candidates.rank(tmp_path, SETTINGS, _twice("ruff E722", "time.sleep"))

    assert [c.rule_id for c in found] == ["E722", "gauntlet-no-sleep-in-tests"]
    assert notes == ()


def test_no_config_is_read_when_nothing_reaches_the_evidence_minimum(tmp_path: Path) -> None:
    (tmp_path / "sgconfig.yml").write_text("ruleDirs: [rules\n", encoding="utf-8")

    assert lint_candidates.rank(tmp_path, SETTINGS, [_fail("ruff E722")]) == ((), ())


def test_at_most_ten_candidates_are_kept_and_numbered(tmp_path: Path) -> None:
    codes = [f"E{n}" for n in range(101, 113)]
    found, _ = lint_candidates.rank(tmp_path, SETTINGS, _twice(*codes))

    assert lint_candidates.MAX_CANDIDATES == 10
    assert [c.rule_id for c in found] == codes[:10]
    assert [c.rank for c in found] == list(range(1, 11))


def test_weights_are_three_for_a_rejection_two_for_a_named_check_and_one_otherwise(
    tmp_path: Path,
) -> None:
    history: list[Episode | Handoff] = [
        _rejected("ruff E101", "a#p1"),
        _rejected("ruff E101", "b#p1"),
        _fail("the lint check: ruff E102", "a#p1"),
        _fail("ruff E102 under Types and rules", "b#p1", "blocked"),
        _fail("ruff E103", "a#p1"),
        _fail("ruff E103 linting", "b#p1"),
        _rejected("ruff E104", "c#p1"),
        _fail("ruff E104", "b#p1"),
    ]

    found, _ = lint_candidates.rank(tmp_path, SETTINGS, history)

    assert [(c.rule_id, c.score, c.evidence.checks) for c in found] == [
        ("E101", 6, ()),
        ("E104", 6, ()),
        ("E102", 4, ("lint", "rules", "types")),
        ("E103", 2, ()),
    ]


def test_ties_break_on_stories_then_count_then_tool_order_then_rule_id(tmp_path: Path) -> None:
    """Every candidate but the last four scores 4: E201 has the most stories, E203 more than
    E206, and E206 more items than E202. The last four tie on everything but tool and rule id."""
    history: list[Episode | Handoff] = [
        *(_fail("ruff E201", s) for s in ("a#p1", "b#p1", "a#p2", "b#p2")),
        *(_fail("ruff E202 in lint", s) for s in ("a#p1", "b#p1")),
        *(_fail("ruff E203", s) for s in ("a#p1", "b#p1", "c#p1", "c#p1")),
        *(_fail("ruff E206", s) for s in ("a#p1", "a#p1", "b#p1", "b#p1")),
        *_twice("time.sleep", "console.log", "ruff E205", "ruff E204"),
    ]

    found, _ = lint_candidates.rank(tmp_path, SETTINGS, history)

    assert [(c.rule_id, c.score, len(c.evidence.stories), c.evidence.count) for c in found] == [
        ("E201", 4, 4, 4),
        ("E203", 4, 3, 4),
        ("E206", 4, 2, 4),
        ("E202", 4, 2, 2),
        ("E204", 2, 2, 2),
        ("E205", 2, 2, 2),
        ("eslint/no-console", 2, 2, 2),
        ("gauntlet-no-sleep-in-tests", 2, 2, 2),
    ]


def test_candidates_say_whether_their_tool_is_enabled(tmp_path: Path) -> None:
    settings = Config(linters={"oxlint": None})
    found, _ = lint_candidates.rank(tmp_path, settings, _twice("ruff E722", "console.log"))

    assert {c.rule_id: c.tool_enabled for c in found} == {"E722": False, "eslint/no-console": True}


TAGS = (
    ("ratchet: ruff:BLE001", "ruff", "BLE001"),
    ("ratchet: oxlint:unicorn/filename-case", "oxlint", "unicorn/filename-case"),
    ("ratchet: ast-grep:gauntlet-no-raw-fetch", "ast-grep", "gauntlet-no-raw-fetch"),
)


@pytest.mark.parametrize(("tag", "tool", "rule_id"), TAGS)
@pytest.mark.parametrize("form", ["the pager drops a page; {}.", "{}; and more", "(see {})", "{}"])
def test_a_ratchet_tag_is_read_at_a_sentence_end_before_a_semicolon_or_a_parenthesis(
    tmp_path: Path, tag: str, tool: str, rule_id: str, form: str
) -> None:
    found, _ = lint_candidates.rank(tmp_path, SETTINGS, _twice(form.format(tag)))

    assert [(c.tool, c.rule_id, c.summary) for c in found] == [
        (tool, rule_id, lint_candidates.TAG_SUMMARY)
    ]


@pytest.mark.parametrize(
    "text",
    [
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
    ],
)
def test_text_that_only_looks_like_a_ratchet_tag_is_no_hit(tmp_path: Path, text: str) -> None:
    assert _found(tmp_path, text) == []


def _counted(root: Path, text: str) -> list[tuple[str, int, str]]:
    found, _ = lint_candidates.rank(root, SETTINGS, _twice(text))
    return [(c.rule_id, c.evidence.count, c.summary) for c in found]


def test_a_pattern_row_and_the_tag_of_its_rule_in_one_item_count_once(tmp_path: Path) -> None:
    text = "the poller waits with time.sleep(5); ratchet: ast-grep:gauntlet-no-sleep-in-tests"

    assert _counted(tmp_path, text) == [
        ("gauntlet-no-sleep-in-tests", 2, "`time.sleep($SECONDS)` in a test file")
    ]


def test_a_ruff_code_and_the_tag_of_that_code_in_one_item_count_once(tmp_path: Path) -> None:
    assert _counted(tmp_path, "E722 swallows the error; ratchet: ruff:E722") == [
        ("E722", 2, "bare `except:`")
    ]


def test_a_tagged_ruff_code_with_no_pattern_row_counts_once_per_rejection(tmp_path: Path) -> None:
    # PLR0912 has no `_PATTERNS` row, so the code and its tag would carry different summaries
    # and a set alone would not merge them: each rejection must still count once.
    text = "the parser branches too much; ratchet: ruff:PLR0912"
    rank = lint_candidates.rank

    assert rank(tmp_path, SETTINGS, [_rejected(text)]) == ((), ())
    found, _ = rank(tmp_path, SETTINGS, [_rejected(text), _rejected(text, "b#p1")])
    assert [(c.rule_id, c.evidence.count, c.summary) for c in found] == [
        ("PLR0912", 2, "ruff rule PLR0912")
    ]


def test_a_tagged_ast_grep_id_that_a_rule_file_holds_is_skipped(tmp_path: Path) -> None:
    (tmp_path / "rules").mkdir()
    (tmp_path / "rules" / "fetch.yml").write_text("id: gauntlet-no-raw-fetch\n", encoding="utf-8")

    assert _found(tmp_path, "ratchet: ast-grep:gauntlet-no-raw-fetch") == []


def test_a_tagged_ruff_code_that_ruff_toml_selects_is_skipped(tmp_path: Path) -> None:
    (tmp_path / "ruff.toml").write_text('[lint]\nselect = ["BLE"]\n', encoding="utf-8")

    assert _found(tmp_path, "ratchet: ruff:BLE001") == []
