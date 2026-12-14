import json
from pathlib import Path

import pytest

from gauntlet import approvals
from gauntlet.approvals import APPROVALS_FILE, Approvals
from gauntlet.errors import UsageError

HASH = "a" * 64


def record(root: Path, content: object) -> None:
    path = root / APPROVALS_FILE
    path.parent.mkdir(parents=True, exist_ok=True)
    text = content if isinstance(content, str) else json.dumps(content)
    path.write_text(text, encoding="utf-8")


def test_the_record_of_a_branch_holds_its_approved_items_and_its_local_files(
    tmp_path: Path,
) -> None:
    items = ["protected-path:package.json", "assertions:src/cart.test.ts"]
    record(tmp_path, {"feat/cart": {"localFiles": {".env": HASH}, "items": items}})

    found = approvals.load(tmp_path, "feat/cart")

    assert found == Approvals(frozenset(items), {".env": HASH}, None)


def test_the_record_of_a_branch_holds_the_hash_of_its_approved_plan(tmp_path: Path) -> None:
    record(tmp_path, {"feat/cart": {"planHash": HASH}, "feat/other": {"planHash": "b" * 64}})

    assert approvals.load(tmp_path, "feat/cart") == Approvals(plan_hash=HASH)
    assert approvals.load(tmp_path, "feat/cart").local_files is None


def test_a_missing_file_approves_nothing(tmp_path: Path) -> None:
    assert approvals.load(tmp_path, "feat/cart") == Approvals(frozenset(), None)


def test_the_record_of_another_branch_approves_nothing_here(tmp_path: Path) -> None:
    record(tmp_path, {"feat/other": {"localFiles": {".env": HASH}, "items": ["assertions:a"]}})

    assert approvals.load(tmp_path, "feat/cart") == Approvals()


def test_a_detached_head_has_no_record(tmp_path: Path) -> None:
    record(tmp_path, {"feat/cart": {"items": ["assertions:a"]}})

    assert approvals.load(tmp_path, None) == Approvals()


def test_a_record_without_local_files_has_no_plan_approval(tmp_path: Path) -> None:
    record(tmp_path, {"feat/cart": {"items": ["assertions:a"]}})

    assert approvals.load(tmp_path, "feat/cart") == Approvals(frozenset({"assertions:a"}), None)


def test_a_record_without_items_approves_nothing_and_keeps_its_local_files(
    tmp_path: Path,
) -> None:
    record(tmp_path, {"feat/cart": {"localFiles": {}}})

    assert approvals.load(tmp_path, "feat/cart") == Approvals(frozenset(), {})


@pytest.mark.parametrize(
    ("content", "problem"),
    [
        ("{not json", "cannot be read as JSON: "),
        (b"\xff\xfe".decode("latin-1"), "cannot be read as JSON: "),
        (["feat/cart"], "must hold one JSON object with a record for each branch"),
        ({"feat/cart": ["assertions:a"]}, "must hold an object for the branch 'feat/cart'"),
        ({"feat/cart": None}, "must hold an object for the branch 'feat/cart'"),
        (
            {"feat/cart": {"items": "assertions:a"}},
            "must hold a list of approval ids in 'items' of the branch 'feat/cart'",
        ),
        (
            {"feat/cart": {"items": ["assertions:a", 3]}},
            "must hold a list of approval ids in 'items' of the branch 'feat/cart'",
        ),
        ({"feat/cart": {"planHash": "abc"}}, "must hold a SHA-256 in 'planHash' of the branch"),
        ({"feat/cart": {"planHash": None}}, "must hold a SHA-256 in 'planHash' of the branch"),
        ({"feat/cart": {"planHash": HASH + "a"}}, "must hold a SHA-256 in 'planHash'"),
        (
            {"feat/cart": {"localFiles": [".env"]}},
            "must hold an object of file paths with their SHA-256 in 'localFiles' of the branch "
            "'feat/cart'",
        ),
        (
            {"feat/cart": {"localFiles": {".env": "abc"}}},
            "must hold an object of file paths with their SHA-256 in 'localFiles'",
        ),
        (
            {"feat/cart": {"localFiles": {".env": HASH.upper()}}},
            "must hold an object of file paths with their SHA-256 in 'localFiles'",
        ),
        (
            {"feat/cart": {"localFiles": {".env": HASH + "a"}}},
            "must hold an object of file paths with their SHA-256 in 'localFiles'",
        ),
        (
            {"feat/cart": {"localFiles": {".env": 7}}},
            "must hold an object of file paths with their SHA-256 in 'localFiles'",
        ),
    ],
)
def test_a_malformed_file_is_a_usage_error_that_names_the_file(
    tmp_path: Path, content: object, problem: str
) -> None:
    record(tmp_path, content)

    with pytest.raises(UsageError) as stop:
        approvals.load(tmp_path, "feat/cart")

    assert str(stop.value).startswith(f"{APPROVALS_FILE} {problem}")
    assert APPROVALS_FILE in stop.value.next_step


def test_a_file_that_is_not_utf_8_is_a_usage_error(tmp_path: Path) -> None:
    (tmp_path / ".gauntlet").mkdir()
    (tmp_path / APPROVALS_FILE).write_bytes(b"\xff\xfe{}")

    with pytest.raises(UsageError, match="cannot be read as JSON"):
        approvals.load(tmp_path, "feat/cart")


def test_a_file_that_cannot_be_opened_is_a_usage_error(tmp_path: Path) -> None:
    (tmp_path / APPROVALS_FILE).mkdir(parents=True)

    with pytest.raises(UsageError, match="cannot be read as JSON"):
        approvals.load(tmp_path, "feat/cart")


def test_the_malformed_record_of_another_branch_does_not_stop_this_one(tmp_path: Path) -> None:
    record(tmp_path, {"feat/other": 5, "feat/cart": {"items": ["assertions:a"]}})

    assert approvals.load(tmp_path, "feat/cart").items == {"assertions:a"}
