import json

from gauntlet.core import config
from gauntlet.gate.protocol.plan import parse
from gauntlet.memory import commands as memory_commands
from gauntlet.memory import episodes
from tests.conftest import Repo, RunCli
from tests.stories import BRANCH, approve, plan_text, publish, write_plan

SCENARIO = "  Scenario: S1 — adds discount\n    Given a cart\n    When total runs\n    Then 2\n"


def test_s1_s2_cli_episode_add_stops_at_max_repeats_and_allows_other_tried(
    js_repo: Repo, run_cli: RunCli
) -> None:
    js_repo.story_branch(BRANCH)
    for _ in range(2):
        res = run_cli(
            "episode",
            "add",
            "--role",
            "coder",
            "--task",
            "TASK-03",
            "--tried",
            "retry the parse with a regex",
            "--outcome",
            "fail",
            cwd=js_repo.root,
        )
        assert res.code == 0

    stopped = run_cli(
        "episode",
        "add",
        "--role",
        "coder",
        "--task",
        "TASK-03",
        "--tried",
        "Retry the  parse with a regex",
        "--outcome",
        "fail",
        cwd=js_repo.root,
    )
    assert stopped.code == 3
    assert "stop and ask the user" in stopped.err
    assert len(episodes.read_all(js_repo.root)) == 2

    other = run_cli(
        "episode",
        "add",
        "--role",
        "coder",
        "--task",
        "TASK-03",
        "--tried",
        "parse with tree-sitter",
        "--outcome",
        "fail",
        cwd=js_repo.root,
    )
    assert other.code == 0
    assert len(episodes.read_all(js_repo.root)) == 3


def test_s3_s4_s5_cli_receipt_record_and_summary_file(js_repo: Repo, run_cli: RunCli) -> None:
    publish(js_repo, {".gauntlet.json": json.dumps({"memory": {"maxPlanRounds": 2}}) + "\n"})
    js_repo.story_branch(BRANCH)
    text = plan_text(SCENARIO, ["src/cart.test.ts"], ["src/cart.ts"], branch=BRANCH)
    write_plan(js_repo, text)

    r1 = run_cli(
        "receipt",
        "record",
        "--role",
        "plan-reviewer",
        "--verdict",
        "changes",
        "--session",
        "s1",
        "--summary",
        "tighten S1",
        cwd=js_repo.root,
    )
    assert r1.code == 0
    assert "send the review to a fresh Planner" in r1.err

    write_plan(js_repo, text.replace("Then 2", "Then 3"))
    r2 = run_cli(
        "receipt",
        "record",
        "--role",
        "plan-reviewer",
        "--verdict",
        "changes",
        "--session",
        "s2",
        "--summary",
        "still ambiguous",
        cwd=js_repo.root,
    )
    assert r2.code == 3
    assert "stop and ask the user" in r2.err
    assert len(episodes.handoffs(js_repo.root, BRANCH)) == 2

    h1 = parse(text).content_hash
    approve(js_repo, branch=BRANCH, planHash=h1, commit=js_repo.head())
    assert (
        run_cli(
            "receipt",
            "record",
            "--role",
            "plan-reviewer",
            "--verdict",
            "changes",
            "--session",
            "s3",
            "--summary",
            "amendment round 1",
            cwd=js_repo.root,
        ).code
        == 0
    )
    write_plan(js_repo, text.replace("Then 2", "Then 4"))
    assert (
        run_cli(
            "receipt",
            "record",
            "--role",
            "plan-reviewer",
            "--verdict",
            "changes",
            "--session",
            "s4",
            "--summary",
            "amendment round 2",
            cwd=js_repo.root,
        ).code
        == 3
    )

    approve(js_repo, branch=BRANCH, planHash="2" * 64, commit=js_repo.head())
    summary_file = js_repo.root / ".gauntlet" / "summary.txt"
    summary_file.parent.mkdir(parents=True, exist_ok=True)
    summary_file.write_text("approved after amendment", encoding="utf-8")
    ok = run_cli(
        "receipt",
        "record",
        "--role",
        "plan-reviewer",
        "--verdict",
        "approved",
        "--session",
        "s5",
        "--summary-file",
        str(summary_file),
        cwd=js_repo.root,
    )
    assert ok.code == 0
    assert (
        "ask the user to confirm the plan and to run gauntlet-next approve plan"
        " in their own terminal"
    ) in ok.err

    blocked = run_cli(
        "receipt",
        "record",
        "--role",
        "coder",
        "--verdict",
        "blocked",
        "--session",
        "c0",
        "--summary",
        "need credentials",
        cwd=js_repo.root,
    )
    assert blocked.code == 0
    assert "stop and ask the user" in blocked.err

    too_long = run_cli(
        "receipt",
        "record",
        "--role",
        "coder",
        "--verdict",
        "done",
        "--session",
        "c1",
        "--summary",
        "x" * 3201,
        cwd=js_repo.root,
    )
    assert too_long.code == 2
    assert "3200" in too_long.err

    bad_verdict = run_cli(
        "receipt",
        "record",
        "--role",
        "code-reviewer",
        "--verdict",
        "done",
        "--session",
        "r1",
        "--summary",
        "ok",
        cwd=js_repo.root,
    )
    assert bad_verdict.code == 2
    assert "approved, changes, plan-blocker" in bad_verdict.err
    assert "stop and ask the user" not in bad_verdict.err

    missing_file = run_cli(
        "receipt",
        "record",
        "--role",
        "coder",
        "--verdict",
        "done",
        "--session",
        "c2",
        "--summary-file",
        str(js_repo.root / "no-such-file.txt"),
        cwd=js_repo.root,
    )
    assert missing_file.code == 2
    assert "cannot read" in missing_file.err


def test_s6_s9_cli_episode_list_digest_json_and_malformed(js_repo: Repo, run_cli: RunCli) -> None:
    js_repo.story_branch("feat/other")
    assert (
        run_cli(
            "episode",
            "add",
            "--role",
            "coder",
            "--tried",
            "other branch try",
            "--outcome",
            "pass",
            cwd=js_repo.root,
        ).code
        == 0
    )
    js_repo.git("switch", "main")
    js_repo.story_branch(BRANCH)
    for i in range(1, 51):
        assert (
            run_cli(
                "episode",
                "add",
                "--role",
                "coder",
                "--task",
                "TASK-02",
                "--tried",
                f"try-{i:02d}-" + ("z" * 160),
                "--outcome",
                "pass",
                cwd=js_repo.root,
            ).code
            == 0
        )

    listed = run_cli("episode", "list", "--task", "TASK-02", cwd=js_repo.root)
    assert listed.code == 0
    assert "try-50-" in listed.out.splitlines()[0]
    assert len(listed.out.rstrip("\n")) <= 3200

    as_json = run_cli("episode", "list", "--task", "TASK-02", "--json", cwd=js_repo.root)
    assert as_json.code == 0
    payload = json.loads(as_json.out)
    assert len(payload["items"]) == 50

    two_part = plan_text(SCENARIO, ["src/cart.test.ts"], ["src/cart.ts"], branch=BRANCH).replace(
        "Part 1 of 1", "Part 1 of 2"
    ) + (
        "\n### Part 2 of 2 · Follow up · [S1]\n\n"
        "<details>\n<summary><strong>TASK-03</strong> · [S1] · Follow up</summary>\n\n"
        "- **Read:** `src/cart.ts`\n- **Change:** `src/cart.ts`\n"
        "- **Steps:**\n  1. Finish.\n\n</details>\n"
    )
    write_plan(js_repo, two_part)
    assert (
        run_cli(
            "episode",
            "add",
            "--role",
            "coder",
            "--part",
            "2",
            "--tried",
            "part two try",
            "--outcome",
            "pass",
            cwd=js_repo.root,
        ).code
        == 0
    )
    part_two = run_cli("episode", "list", "--part", "2", "--json", cwd=js_repo.root)
    assert part_two.code == 0
    part_two_items = json.loads(part_two.out)["items"]
    assert len(part_two_items) == 1
    assert part_two_items[0]["part"] == 2

    episodes.store_file(js_repo.root).write_text("bad json\n", encoding="utf-8")
    broken = run_cli("episode", "list", cwd=js_repo.root)
    assert broken.code == 2
    assert "ask the user" in broken.err


def test_s8_memory_settings_read_from_base_commit_and_validated(
    js_repo: Repo, run_cli: RunCli
) -> None:
    publish(js_repo, {".gauntlet.json": json.dumps({"memory": {"maxRepeats": 5}}) + "\n"})
    js_repo.story_branch(BRANCH)
    js_repo.write(".gauntlet.json", json.dumps({"memory": {"maxRepeats": 1}}) + "\n")

    for _ in range(3):
        res = run_cli(
            "episode",
            "add",
            "--role",
            "coder",
            "--task",
            "TASK-03",
            "--tried",
            "same approach",
            "--outcome",
            "fail",
            cwd=js_repo.root,
        )
        assert res.code == 0

    js_repo.git("switch", "main")
    publish(js_repo, {".gauntlet.json": json.dumps({"memory": {"maxRepeats": 0}}) + "\n"})
    js_repo.story_branch("feat/bad-memory")
    bad = run_cli(
        "episode",
        "add",
        "--role",
        "coder",
        "--tried",
        "x",
        "--outcome",
        "fail",
        cwd=js_repo.root,
    )
    assert bad.code == 2
    assert "memory.maxRepeats" in bad.err
    assert config.Memory().max_repeats == 2
    assert callable(memory_commands.run_episode)


def test_s10_cli_episode_follows_honest_branch_rename(js_repo: Repo, run_cli: RunCli) -> None:
    js_repo.story_branch(BRANCH)
    text = plan_text(SCENARIO, ["src/cart.test.ts"], ["src/cart.ts"], branch=BRANCH)
    write_plan(js_repo, text)
    js_repo.write("src/cart.ts", "export const x = 1;\n")
    commit = js_repo.commit("Start")
    expected_hash = parse(text).content_hash
    approve(js_repo, branch=BRANCH, planHash=expected_hash, commit=commit)
    js_repo.git("branch", "-m", "feat/cart-v2")

    res = run_cli(
        "episode",
        "add",
        "--role",
        "coder",
        "--tried",
        "rename-safe try",
        "--outcome",
        "pass",
        cwd=js_repo.root,
    )
    assert res.code == 0
    rec = run_cli(
        "receipt",
        "record",
        "--role",
        "coder",
        "--verdict",
        "done",
        "--session",
        "c-rename",
        "--summary",
        "finished after rename",
        cwd=js_repo.root,
    )
    assert rec.code == 0
    stored = episodes.read_all(js_repo.root)
    assert len(stored) == 2
    assert stored[0].branch == BRANCH
    ho = episodes.handoffs(js_repo.root, BRANCH)
    assert len(ho) == 1
    assert ho[0].plan_hash == expected_hash
    assert ho[0].approved_hash == expected_hash


def test_cli_missing_subcommands_and_required_flags(js_repo: Repo, run_cli: RunCli) -> None:
    for argv in (
        ("episode",),
        ("receipt",),
        ("episode", "add", "--role", "coder", "--outcome", "pass"),
        ("episode", "add", "--role", "coder", "--tried", "x"),
        ("receipt", "record", "--role", "coder", "--verdict", "done", "--summary", "ok"),
        ("receipt", "record", "--role", "coder", "--verdict", "done", "--session", "s1"),
    ):
        assert run_cli(*argv, cwd=js_repo.root).code == 2, argv
