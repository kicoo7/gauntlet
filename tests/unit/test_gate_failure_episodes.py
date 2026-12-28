import json

import pytest

from gauntlet.core import config, git_ops
from gauntlet.core.config import Config
from gauntlet.core.errors import UsageError
from gauntlet.gate import gate
from gauntlet.memory import episodes, gate_runs, lint_candidates, recall, repo_memory, retro, story
from gauntlet.memory.episodes import Episode, Handoff
from tests.conftest import FakeTime, Repo, RunCli
from tests.hook_calls import own_home
from tests.stories import BRANCH, SAMPLES, plan_text, write_plan


def _broken_story_key(*_args: object, **_kwargs: object) -> tuple[str, int]:
    raise UsageError("broken story key")


def _no_head(*args: object, **_kwargs: object) -> str | None:
    if args[:2] == ("rev-parse", "HEAD"):
        return None
    return "ok"


def _seed_two_failures(js_repo: Repo) -> str:
    js_repo.story_branch(BRANCH)
    js_repo.write("src/shop.ts", f'export const token = "{SAMPLES["github-token"]}";\n')
    head = js_repo.commit("Add shop with sample secret")
    js_repo.write("dirty.txt", "dirty\n")
    return head


def test_s614_failed_gate_logs_deduped_episode_and_skips_only_ci_and_corrupt(
    js_repo: Repo, fake_time: FakeTime, run_cli: RunCli, monkeypatch: pytest.MonkeyPatch
) -> None:
    head1 = _seed_two_failures(js_repo)

    res = run_cli("gate", cwd=js_repo.root)
    assert res.code == 1
    items = episodes.read_all(js_repo.root)
    assert len(items) == 1
    ep = items[0]
    assert isinstance(ep, Episode)
    assert episodes.is_gate_failure(ep)
    assert (ep.at, ep.branch, ep.part, ep.role, ep.task, ep.outcome, ep.head) == (
        fake_time.at,
        BRANCH,
        1,
        "coder",
        "gate",
        "fail",
        head1,
    )
    assert ep.tried == "gate failed: clean-tree, secrets"
    assert ep.reason.startswith("clean-tree:") and "dirty.txt" in ep.reason

    # Repeated failure on same (head, failing_checks) is deduped.
    assert run_cli("gate", "--fast", cwd=js_repo.root).code == 1
    assert len(episodes.read_all(js_repo.root)) == 1

    # A --fast failure on a new head logs a new failure episode.
    (js_repo.root / "dirty.txt").unlink()
    js_repo.write("src/shop.ts", "export const ok = 2;\n")
    head2 = js_repo.commit("Clean secret")
    js_repo.write("dirty.txt", "dirty2\n")
    assert run_cli("gate", "--fast", cwd=js_repo.root).code == 1
    items2 = episodes.read_all(js_repo.root)
    assert len(items2) == 2
    assert isinstance(items2[-1], Episode)
    assert items2[-1].head == head2 and items2[-1].tried == "gate failed: clean-tree"

    # --only and Options(ci=True) must NOT log failure episodes.
    (js_repo.root / "dirty.txt").unlink()
    js_repo.write("src/shop.ts", "export const ok = 3;\n")
    js_repo.commit("Advance head")
    js_repo.write("dirty.txt", "dirty3\n")
    assert run_cli("gate", "--only", "clean-tree", cwd=js_repo.root).code == 1
    assert len(episodes.read_all(js_repo.root)) == 2
    ci_verdict = gate.run(js_repo.root, config.load(js_repo.root), gate.Options(ci=True))
    assert ci_verdict.ok is False
    assert len(episodes.read_all(js_repo.root)) == 2

    # Detached HEAD, story.key failure, and corrupt episodes.jsonl never crash gate.
    js_repo.git("checkout", "--detach", "HEAD")
    assert run_cli("gate", "--fast", cwd=js_repo.root).code == 1
    assert len(episodes.read_all(js_repo.root)) == 2
    js_repo.git("checkout", BRANCH)

    with monkeypatch.context() as mp:
        mp.setattr(story, "key", _broken_story_key)
        gate_runs.maybe_record_failure(js_repo.root, None, 1, ["clean-tree"], "dirty")
    assert len(episodes.read_all(js_repo.root)) == 2

    episodes.store_file(js_repo.root).write_text("{corrupt json\n", encoding="utf-8")
    gate_runs.maybe_record_failure(js_repo.root, None, 1, ["clean-tree"], "dirty")
    assert episodes.store_file(js_repo.root).read_text(encoding="utf-8") == "{corrupt json\n"


def test_s614_gate_failure_episodes_never_stop_ask_and_are_excluded_from_retro_lint_and_churn(
    python_repo: Repo,
    fake_time: FakeTime,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path_factory: pytest.TempPathFactory,
) -> None:
    own_home(monkeypatch, tmp_path_factory)
    root = python_repo.root
    python_repo.story_branch(BRANCH)
    write_plan(
        python_repo,
        plan_text(
            "  Scenario: S1 — works\n    Given a cart\n    Then ok\n",
            ["tests/test_cart.py"],
            ["src/shop/tax.py"],
        ),
    )
    python_repo.write("src/shop/tax.py", "RATE = 1\n")
    head = python_repo.commit("Add tax")

    # Logging > max_repeats gate failures never raises StopAsk.
    for idx in range(4):
        episodes.log_gate_failure(
            root,
            BRANCH,
            1,
            f"{idx}" * 40,
            ("lint",),
            "lint: ruff E722 bare except: in src/shop/tax.py",
        )
    episodes.log_gate_failure(
        root,
        "feat/other",
        1,
        "f" * 40,
        ("lint",),
        "lint: ruff E722 bare except: in src/shop/other.py",
    )
    assert len(episodes.read_all(root)) == 5

    report = retro.analyze(root, Config(), part=1)
    assert report.facts["failed_episodes"] == 0
    assert all(a.key != "repetition" for a in report.anomalies)
    assert lint_candidates.rank(root, Config(), episodes.read_all(root)) == ((), ())
    assert repo_memory.compact(root, branch=BRANCH, part=1).episodes_raw == 0

    # Non-gate failed episodes still count in retro, lint_candidates, and episodes_raw.
    for br in (BRANCH, BRANCH, "feat/other"):
        episodes.add_episode(
            root,
            Episode(
                fake_time.at,
                br,
                1,
                "coder",
                "TASK-01",
                "ruff E722 bare except",
                "fail",
                "lint",
                head,
            ),
            10,
        )
    report2 = retro.analyze(root, Config(), part=1)
    assert report2.facts["failed_episodes"] == 2
    assert any(a.key == "repetition" for a in report2.anomalies)
    cands2, _ = lint_candidates.rank(root, Config(), episodes.read_all(root))
    assert [c.rule_id for c in cands2] == ["E722"]
    assert repo_memory.compact(root, branch=BRANCH, part=1).episodes_raw == 2


def test_s615_auto_logged_gate_failures_appear_in_recall_for_non_reviewer_roles(
    js_repo: Repo, run_cli: RunCli
) -> None:
    js_repo.story_branch(BRANCH)
    js_repo.write("src/shop.ts", "export const x = 1;\n")
    js_repo.commit("Add shop")
    js_repo.write("untracked_leak.txt", "oops\n")

    assert run_cli("gate", "--fast", cwd=js_repo.root).code == 1

    for role in ("planner", "plan-reviewer", "coder"):
        ctx = recall.for_role(js_repo.root, role)
        assert "## Story Episodes" in ctx, role
        assert "gate failed: clean-tree" in ctx, role
        assert "untracked_leak.txt" in ctx, role

    cr_ctx = recall.for_role(js_repo.root, "code-reviewer")
    assert "## Story Episodes" not in cr_ctx
    assert "gate failed: clean-tree" not in cr_ctx


def test_is_gate_failure_and_log_gate_failure_edge_cases(
    js_repo: Repo, fake_time: FakeTime
) -> None:
    root = js_repo.root
    js_repo.story_branch(BRANCH)
    h1, h2 = "a" * 40, "b" * 40

    gate_ep = Episode(fake_time.at, BRANCH, 1, "coder", "gate", "gate failed: lint", "fail", "", h1)
    assert episodes.is_gate_failure(gate_ep) is True
    assert (
        episodes.is_gate_failure(Episode(1.0, BRANCH, 1, "coder", "gate", "x", "pass", "", h1))
        is False
    )
    assert (
        episodes.is_gate_failure(Episode(1.0, BRANCH, 1, "coder", "TASK-01", "x", "fail", "", h1))
        is False
    )
    assert (
        episodes.is_gate_failure(
            Episode(1.0, BRANCH, 1, "orchestrator", "gate", "x", "fail", "", h1)
        )
        is False
    )
    assert (
        episodes.is_gate_failure(
            Handoff(1.0, BRANCH, 1, "coder", "done", "s1", "ok", h1, None, None)
        )
        is False
    )

    # Empty failed_names logs nothing.
    episodes.log_gate_failure(root, BRANCH, 1, h1, (), "ignored")
    assert episodes.read_all(root) == []

    # A non-gate episode with the exact same (branch, part, head, tried) must not block logging.
    episodes.add_episode(
        root,
        Episode(fake_time.at, BRANCH, 1, "coder", "TASK-01", "gate failed: lint", "fail", "x", h1),
        10,
    )
    episodes.log_gate_failure(root, BRANCH, 1, h1, ("lint",), "line1\n  line2")
    episodes.log_gate_failure(root, BRANCH, 1, h1, ("lint",), "duplicate ignored")
    assert len(episodes.read_all(root)) == 2
    logged = episodes.read_all(root)[-1]
    assert isinstance(logged, Episode)
    assert logged.reason == "line1 line2"
    raw_line = episodes.store_file(root).read_text(encoding="utf-8").splitlines()[-1]
    assert raw_line == json.dumps(json.loads(raw_line), sort_keys=True)
    raw_line = episodes.store_file(root).read_text(encoding="utf-8").splitlines()[-1]
    assert raw_line == json.dumps(logged.to_dict(), sort_keys=True)

    # Distinct part, branch, head, and check set each log separately; long fields truncate cleanly.
    long_names = tuple(f"check-{i:03d}" for i in range(60))
    episodes.log_gate_failure(root, BRANCH, 2, h1, ("lint",), "part 2")
    episodes.log_gate_failure(root, "feat/other", 1, h1, ("lint",), "other branch")
    episodes.log_gate_failure(root, BRANCH, 1, h2, ("lint",), "other head")
    episodes.log_gate_failure(root, BRANCH, 1, h1, long_names, "x" * 500)
    rows = episodes.read_all(root)
    assert len(rows) == 6
    last = rows[-1]
    assert isinstance(last, Episode)
    assert len(last.tried) == episodes.MAX_FIELD
    assert len(last.reason) == episodes.MAX_FIELD

    # OSError while reading/opening episodes store is suppressed without crashing.
    store = episodes.store_file(root)
    store.unlink()
    store.mkdir()
    episodes.log_gate_failure(root, BRANCH, 1, h1, ("types",), "oserror suppressed")


def test_maybe_record_failure_and_ci_pass_edge_cases(
    js_repo: Repo, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = js_repo.root
    js_repo.story_branch(BRANCH)
    js_repo.write("README.md", "# Shop\n\nUpdated.\n")
    js_repo.commit("Update README")

    # Passing gate with Options(ci=True) must NOT record a gate pass.
    verdict = gate.run(root, config.load(root), gate.Options(ci=True))
    assert verdict.ok is True
    assert gate_runs.last_pass(root, BRANCH, 1) is None

    # Guard branches in maybe_record_failure: only, ci, empty failed_names, missing HEAD.
    gate_runs.maybe_record_failure(root, "lint", 1, ("lint",), "lint: bad")
    gate_runs.maybe_record_failure(root, None, 1, ("lint",), "lint: bad", ci=True)
    gate_runs.maybe_record_failure(root, None, 1, (), "empty")
    with monkeypatch.context() as mp:
        mp.setattr(git_ops, "try_git", _no_head)
        gate_runs.maybe_record_failure(root, None, 1, ("lint",), "no head")
    assert episodes.read_all(root) == []

    # Valid call logs the failure episode.
    gate_runs.maybe_record_failure(root, None, 1, ("lint", "types"), "lint: failed")
    saved = episodes.read_all(root)
    assert len(saved) == 1
    assert isinstance(saved[0], Episode)
    assert saved[0].tried == "gate failed: lint, types"
    assert saved[0].reason == "lint: failed"
