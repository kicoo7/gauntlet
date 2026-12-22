import argparse
import json
import re
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import cast

from gauntlet import cli
from gauntlet.core import git_ops, models
from gauntlet.setup import freshness
from tests.conftest import Repo, RunCli, run_git

ROOT = Path(__file__).parents[2]
SKILL_PATH = ROOT / "skills" / "gauntlet-setup" / "SKILL.md"
README_PATH = ROOT / "README.md"


def _section(text: str, heading: str) -> str:
    lines = text.splitlines()
    if heading not in lines:
        return ""
    start = lines.index(heading) + 1
    end = next((i for i in range(start, len(lines)) if lines[i].startswith("## ")), len(lines))
    return "\n".join(lines[start:end])


def _model_names() -> set[str]:
    values = models.load().values
    return {
        value.lower()
        for key, value in values.items()
        if key[0] == "families" and key[-1] in ("model", "prefix") and isinstance(value, str)
    }


def _parsers(parser: argparse.ArgumentParser) -> Iterator[argparse.ArgumentParser]:
    yield parser
    for action in cast(list[argparse.Action], vars(parser)["_actions"]):
        choices: object = action.choices
        if isinstance(choices, dict):
            for child in cast(dict[str, argparse.ArgumentParser], choices).values():
                yield from _parsers(child)


def _commit_setup(repo: Repo, sha: str | None = None) -> str:
    scanned = sha or repo.head()
    repo.write(freshness.SETUP_FILE, f"<!-- scanned: {scanned} -->\n# Setup\n")
    repo.commit("Add setup notes")
    return scanned


def _make_stale(repo: Repo) -> str:
    _commit_setup(repo)
    raw = json.loads((repo.root / "package.json").read_text(encoding="utf-8"))
    raw["description"] = "stale config change"
    repo.write("package.json", json.dumps(raw, indent=2) + "\n")
    return repo.commit("Update package metadata")


def _last_scan_path(root: Path) -> Path:
    return git_ops.common_dir(root) / "gauntlet" / freshness.LAST_SCAN


def _assert_utc_iso(stamp: str) -> datetime:
    parsed = datetime.fromisoformat(stamp)
    assert parsed.tzinfo is not None
    assert parsed.utcoffset() == timedelta(0)
    assert parsed <= datetime.now(UTC)
    return parsed


def _assert_approve_mentions_user(text: str) -> None:
    lines = [line for line in re.split(r"(?<=[.:])\s+|\n", text) if "gauntlet-next approve" in line]
    assert [line for line in lines if "user" not in line.lower()] == []


def test_s1_gauntlet_setup_skill_guides_onboarding_and_refresh_within_limits() -> None:
    assert SKILL_PATH.is_file(), f"missing {SKILL_PATH}"
    text = SKILL_PATH.read_text(encoding="utf-8")
    lines = text.splitlines()
    head = text.split("---")[1] if text.startswith("---") else ""

    assert "name: gauntlet-setup" in head.splitlines()
    assert 0 < len(lines) <= 60
    lower = text.lower()
    assert sorted(name for name in _model_names() if name in lower) == []
    _assert_approve_mentions_user(text)

    required = (
        "check-freshness --json",
        "fresh",
        "missing",
        "stale",
        "init-scan --json",
        "pytest",
        "--junitxml={out}",
        "--continue-on-collection-errors",
        "{out}",
        ".gauntlet.json",
        ".gauntlet/setup.md",
        "<!-- scanned:",
        "gauntlet-next record-scan",
        "exclude-local",
        "install-agents",
        "gate --fast",
    )
    for needle in required:
        assert needle in text, f"missing {needle!r} in gauntlet-setup skill"
    assert "vitest" in lower and "jest" in lower
    assert re.search(r"zero-hit|0[- ]hit|zero hit", lower)
    assert re.search(r"confirm|ask the user", lower)


def test_s2_record_scan_atomically_writes_head_and_utc_timestamp_to_last_scan(
    js_repo: Repo, run_cli: RunCli
) -> None:
    head = _make_stale(js_repo)
    before = json.loads(run_cli("check-freshness", "--json", cwd=js_repo.root).out)
    assert before["state"] == "stale"

    plain = run_cli("record-scan", cwd=js_repo.root)
    assert plain.code == 0, plain.err
    assert any("check-freshness" in line for line in plain.next_lines)

    last_scan = _last_scan_path(js_repo.root)
    assert last_scan.is_file()
    raw_plain = last_scan.read_text(encoding="utf-8")
    assert raw_plain.endswith("\n")
    plain_sha, plain_ts = raw_plain.strip().split(" ")
    assert plain_sha == head
    _assert_utc_iso(plain_ts)

    as_json = run_cli("record-scan", "--json", cwd=js_repo.root)
    assert as_json.code == 0, as_json.err
    payload = json.loads(as_json.out)
    assert set(payload) == {"head", "recordedAt"}
    assert payload["head"] == head
    recorded_at = payload["recordedAt"]
    _assert_utc_iso(recorded_at)
    assert last_scan.read_text(encoding="utf-8") == f"{head} {recorded_at}\n"
    assert any("check-freshness" in line for line in as_json.next_lines)
    assert js_repo.git("status", "--porcelain") == ""

    after = run_cli("check-freshness", "--json", cwd=js_repo.root)
    assert after.code == 0, after.err
    report = json.loads(after.out)
    assert report["state"] == "fresh"
    assert report["setupSource"] == freshness.LAST_SCAN
    assert report["setupCommit"] == head
    assert report["scannedCommit"] == head
    assert report["changed"] == []
    assert report["lastScan"] == {"sha": head, "used": True, "reason": None}


def test_s3_record_scan_works_in_linked_worktrees_and_rejects_shortened_flags(
    js_repo: Repo, run_cli: RunCli
) -> None:
    head = _make_stale(js_repo)
    js_repo.git("push", "origin", "main")
    linked = js_repo.linked_worktree()

    recorded = run_cli("record-scan", "--json", cwd=linked)
    assert recorded.code == 0, recorded.err
    payload = json.loads(recorded.out)
    assert payload["head"] == head

    shared_last_scan = _last_scan_path(js_repo.root)
    assert shared_last_scan.is_file()
    recorded_at = payload["recordedAt"]
    assert shared_last_scan.read_text(encoding="utf-8") == f"{head} {recorded_at}\n"
    worktree_git_dir = Path(run_git(linked, "rev-parse", "--git-dir")).resolve()
    assert not (worktree_git_dir / "gauntlet" / freshness.LAST_SCAN).exists()
    assert not (linked / "gauntlet" / freshness.LAST_SCAN).exists()

    checked = run_cli("check-freshness", "--json", cwd=linked)
    assert checked.code == 0, checked.err
    report = json.loads(checked.out)
    assert report["state"] == "fresh"
    assert report["setupSource"] == freshness.LAST_SCAN
    assert report["lastScan"] == {"sha": head, "used": True, "reason": None}

    shortened = run_cli("record-scan", "--jso", cwd=linked)
    assert shortened.code == 2
    by_prog = {parser.prog: parser for parser in _parsers(cli.build_parser())}
    assert f"{cli.PROG} record-scan" in by_prog
    assert by_prog[f"{cli.PROG} record-scan"].allow_abbrev is False


def _assert_refused(res_code: int, res_err: str, next_lines: list[str], needle: str) -> None:
    assert res_code == 2
    assert "invalid choice" not in res_err
    assert needle.lower() in res_err.lower()
    assert len(next_lines) == 1


def test_s4_record_scan_refuses_unusable_states_without_writing_last_scan(
    js_repo: Repo, run_cli: RunCli, tmp_path: Path
) -> None:
    # 1. Outside git
    outside = tmp_path / "outside"
    outside.mkdir()
    res = run_cli("record-scan", cwd=outside)
    _assert_refused(res.code, res.err, res.next_lines, "git")

    # 2. Empty git repo with no commit yet
    empty = tmp_path / "empty-repo"
    empty.mkdir()
    run_git(empty, "init")
    run_git(empty, "config", "user.name", "Test User")
    run_git(empty, "config", "user.email", "test@example.com")
    res = run_cli("record-scan", cwd=empty)
    _assert_refused(res.code, res.err, res.next_lines, "no commit")
    assert not _last_scan_path(empty).exists()

    # 3. Missing .gauntlet/setup.md
    last_scan = _last_scan_path(js_repo.root)
    res = run_cli("record-scan", cwd=js_repo.root)
    _assert_refused(res.code, res.err, res.next_lines, freshness.SETUP_FILE)
    assert not last_scan.exists()

    # 4. Malformed line 1 in .gauntlet/setup.md
    js_repo.write(freshness.SETUP_FILE, "# Not a scanned commit\n")
    res = run_cli("record-scan", cwd=js_repo.root)
    _assert_refused(res.code, res.err, res.next_lines, "line 1")
    assert not last_scan.exists()

    # 5. Invalid .gauntlet.json (must not overwrite an existing last_scan)
    _commit_setup(js_repo)
    sentinel = f"{js_repo.head()} 2026-01-01T00:00:00Z\n"
    last_scan.parent.mkdir(parents=True, exist_ok=True)
    last_scan.write_text(sentinel, encoding="utf-8")
    js_repo.write(".gauntlet.json", "{not json")
    res = run_cli("record-scan", cwd=js_repo.root)
    _assert_refused(res.code, res.err, res.next_lines, ".gauntlet.json")
    assert last_scan.read_text(encoding="utf-8") == sentinel

    # 6. Scanned commit does not lead to HEAD (must not overwrite last_scan)
    js_repo.write(".gauntlet.json", "{}")
    js_repo.git("checkout", "-b", "side")
    js_repo.write("side.txt", "side\n")
    side_sha = js_repo.commit("Side commit")
    js_repo.git("checkout", "main")
    _commit_setup(js_repo, sha=side_sha)
    res = run_cli("record-scan", cwd=js_repo.root)
    _assert_refused(res.code, res.err, res.next_lines, "head")
    assert last_scan.read_text(encoding="utf-8") == sentinel


def test_s5_readme_documents_gauntlet_setup_onboarding_and_record_scan() -> None:
    text = README_PATH.read_text(encoding="utf-8")
    what_works = _section(text, "## What works today")
    freshness_doc = _section(text, "## The freshness check")

    assert "gauntlet-next record-scan [--json]" in what_works
    assert "gauntlet-next record-scan" in freshness_doc
    assert "last_scan" in freshness_doc

    headings = [line for line in text.splitlines() if line.startswith("## ")]
    onboarding_heading = next(
        (h for h in headings if "gauntlet-setup" in h.lower() or "onboard" in h.lower()),
        "",
    )
    assert onboarding_heading, "missing onboarding section heading in README.md"
    onboarding = _section(text, onboarding_heading)
    assert "gauntlet-setup" in onboarding
    assert "init-scan" in onboarding
    assert "check-freshness" in onboarding
    assert "record-scan" in onboarding
    assert re.search(r"first[- ]time|initial", onboarding, re.IGNORECASE)
    assert re.search(r"stale|refresh", onboarding, re.IGNORECASE)


def test_s6_check_freshness_stays_read_only_and_directs_to_gauntlet_setup(
    js_repo: Repo, run_cli: RunCli
) -> None:
    last_scan = _last_scan_path(js_repo.root)
    gauntlet_dir = js_repo.root / ".gauntlet"

    missing = run_cli("check-freshness", "--json", cwd=js_repo.root)
    assert missing.code == 0, missing.err
    assert json.loads(missing.out)["state"] == "missing"
    assert not last_scan.exists()
    assert not gauntlet_dir.exists()
    assert any("gauntlet-setup" in line for line in missing.next_lines)

    _make_stale(js_repo)
    stale = run_cli("check-freshness", "--json", cwd=js_repo.root)
    assert stale.code == 0, stale.err
    assert json.loads(stale.out)["state"] == "stale"
    assert not last_scan.exists()
    assert js_repo.git("status", "--porcelain") == ""
    assert any("gauntlet-setup" in line for line in stale.next_lines)
