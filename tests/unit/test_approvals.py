import json
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

from gauntlet.core import approvals
from gauntlet.core.approvals import APPROVALS_FILE, Approvals, Given
from gauntlet.core.errors import UsageError
from tests.conftest import Repo

HASH = "a" * 64
SHA = "1" * 40
LATER = "2" * 40


def record(root: Path, content: object) -> None:
    path = root / APPROVALS_FILE
    path.parent.mkdir(parents=True, exist_ok=True)
    text = content if isinstance(content, str) else json.dumps(content)
    path.write_text(text, encoding="utf-8")


def given(*ids: str, commit: str = SHA) -> list[dict[str, str]]:
    return [{"id": item, "commit": commit} for item in ids]


def saved(root: Path) -> dict[str, dict[str, object]]:
    return json.loads((root / APPROVALS_FILE).read_text(encoding="utf-8"))


def test_the_record_of_a_branch_holds_its_approved_items_and_its_local_files(
    tmp_path: Path,
) -> None:
    items = ["protected-path:package.json", "assertions:src/cart.test.ts"]
    record(tmp_path, {"feat/cart": {"localFiles": {".env": HASH}, "items": given(*items)}})

    found = approvals.load(tmp_path, "feat/cart")

    assert found == Approvals(
        frozenset(items), {".env": HASH}, None, tuple(Given(item, SHA) for item in items)
    )


def test_each_approval_keeps_the_commit_it_was_given_at_and_the_latest_one_counts(
    tmp_path: Path,
) -> None:
    entries = [*given("part-size"), *given("unlock-test:S1"), *given("part-size", commit=LATER)]
    record(tmp_path, {"feat/cart": {"items": entries}})

    found = approvals.load(tmp_path, "feat/cart")

    assert found.items == {"part-size", "unlock-test:S1"}
    assert (found.commit_of("part-size"), found.commit_of("unlock-test:S1")) == (LATER, SHA)
    assert found.commit_of("plan-drift:src/a.ts") is None


def test_the_extensions_of_a_part_are_counted_one_by_one(tmp_path: Path) -> None:
    entries = [
        *given("extend-caps:1"),
        *given("extend-caps:2"),
        *given("extend-caps:1", commit=LATER),
    ]
    record(tmp_path, {"feat/cart": {"items": entries}})

    found = approvals.load(tmp_path, "feat/cart")

    assert found.extensions(1) == (Given("extend-caps:1", SHA), Given("extend-caps:1", LATER))
    assert found.extensions(2) == (Given("extend-caps:2", SHA),)
    assert found.extensions(3) == ()


def test_the_record_of_a_branch_holds_the_hash_of_its_approved_plan(tmp_path: Path) -> None:
    record(tmp_path, {"feat/cart": {"planHash": HASH}, "feat/other": {"planHash": "b" * 64}})

    assert approvals.load(tmp_path, "feat/cart") == Approvals(plan_hash=HASH)
    assert approvals.load(tmp_path, "feat/cart").local_files is None


def test_a_missing_file_approves_nothing(tmp_path: Path) -> None:
    assert approvals.load(tmp_path, "feat/cart") == Approvals(frozenset(), None)


def test_the_record_of_another_branch_approves_nothing_here(tmp_path: Path) -> None:
    record(
        tmp_path,
        {"feat/other": {"localFiles": {".env": HASH}, "items": given("assertions:a")}},
    )

    assert approvals.load(tmp_path, "feat/cart") == Approvals()


def test_a_detached_head_has_no_record(tmp_path: Path) -> None:
    record(tmp_path, {"feat/cart": {"items": given("assertions:a")}})

    assert approvals.load(tmp_path, None) == Approvals()


def test_a_record_without_local_files_has_no_plan_approval(tmp_path: Path) -> None:
    record(tmp_path, {"feat/cart": {"items": given("assertions:a")}})

    found = approvals.load(tmp_path, "feat/cart")

    assert (found.items, found.local_files) == ({"assertions:a"}, None)


def test_a_record_without_items_approves_nothing_and_keeps_its_local_files(
    tmp_path: Path,
) -> None:
    record(tmp_path, {"feat/cart": {"localFiles": {}}})

    assert approvals.load(tmp_path, "feat/cart") == Approvals(frozenset(), {})


ITEMS = "must hold a list of approvals like"
EARLIER = (
    "lists the approvals of the branch 'feat/cart' as plain ids, as an earlier development "
    "version of gauntlet-next wrote them, without the commit each was given at: the user must "
    "approve each of them again with gauntlet-next approve"
)


@pytest.mark.parametrize(
    ("content", "problem"),
    [
        ("{not json", "cannot be read as JSON: "),
        (b"\xff\xfe".decode("latin-1"), "cannot be read as JSON: "),
        (["feat/cart"], "must hold one JSON object with a record for each branch"),
        ({"feat/cart": ["assertions:a"]}, "must hold an object for the branch 'feat/cart'"),
        ({"feat/cart": None}, "must hold an object for the branch 'feat/cart'"),
        ({"feat/cart": {"items": "assertions:a"}}, ITEMS),
        ({"feat/cart": {"items": ["assertions:a"]}}, EARLIER),
        ({"feat/cart": {"items": [{"id": "assertions:a"}]}}, ITEMS),
        ({"feat/cart": {"items": [{"id": "assertions:a", "commit": "HEAD"}]}}, ITEMS),
        ({"feat/cart": {"items": [{"id": "assertions:a", "commit": "abc"}]}}, ITEMS),
        ({"feat/cart": {"items": [{"id": "", "commit": SHA}]}}, ITEMS),
        ({"feat/cart": {"items": [{"id": 3, "commit": SHA}]}}, ITEMS),
        ({"feat/cart": {"items": [*given("assertions:a"), 3]}}, ITEMS),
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
    record(tmp_path, {"feat/other": 5, "feat/cart": {"items": given("assertions:a")}})

    assert approvals.load(tmp_path, "feat/cart").items == {"assertions:a"}


@pytest.mark.parametrize(
    "item",
    [
        "protected-path:package.json",
        "test-removed:src/cart.test.ts::adds the prices",
        "test-file-removed:src/cart.test.ts",
        "assertions:src/cart.test.ts",
        "new-dep:left-pad",
        "advisory:GHSA-1234",
        "plan-drift:src/tax.ts",
        "part-size",
        "branch-name",
        "mutant:src/discount.ts:24:total >= 100#1:>=->>",
        "secret:config/app.yml:password",
        "unlock-test:S1",
        "unlock-test:S12",
        "test-reads-source:tests/test_cart.py",
        "test-runs-git:src/__tests__/helpers.ts",
    ],
)
def test_every_id_a_check_prints_can_be_approved(item: str) -> None:
    assert approvals.is_approvable(item)


@pytest.mark.parametrize(
    "item",
    [
        "",
        "plan",
        "extend-caps",
        "extend-caps:1",
        "part-size:3",
        "protected-path:",
        "protected-path: package.json",
        "unlock-test:",
        "unlock-test:S1x",
        "unlock-test:s1",
        "unlock-test S1",
        "made-up:thing",
        "new-dep:a\nnew-dep:b",
        "test-reads-source:",
        "test-runs-git:",
        "test-runs-git: tests/test_cart.py",
        "test-reads-source",
    ],
)
def test_an_id_no_check_prints_cannot_be_approved(item: str) -> None:
    assert not approvals.is_approvable(item)


def test_approving_an_item_records_it_with_its_commit_and_keeps_the_rest(js_repo: Repo) -> None:
    root = js_repo.root
    record(root, {"feat/other": {"items": given("part-size")}, "feat/cart": {"planHash": HASH}})

    approvals.approve_item(root, "feat/cart", "new-dep:left-pad", SHA)
    approvals.approve_item(root, "feat/cart", "part-size", SHA)
    approvals.approve_item(root, "feat/cart", "new-dep:left-pad", LATER)

    assert saved(root) == {
        "feat/other": {"items": given("part-size")},
        "feat/cart": {
            "planHash": HASH,
            "items": [*given("part-size"), *given("new-dep:left-pad", commit=LATER)],
        },
    }


def test_the_first_approval_makes_the_file_and_keeps_it_out_of_git(js_repo: Repo) -> None:
    approvals.approve_item(js_repo.root, "feat/cart", "part-size", SHA)

    assert approvals.load(js_repo.root, "feat/cart").given == (Given("part-size", SHA),)
    assert js_repo.git("status", "--porcelain") == ""


def test_each_extension_of_the_caps_is_recorded_on_its_own(js_repo: Repo) -> None:
    root = js_repo.root

    first = approvals.extend_caps(root, "feat/cart", 1, SHA)
    second = approvals.extend_caps(root, "feat/cart", 1, LATER)
    other = approvals.extend_caps(root, "feat/cart", 2, LATER)

    assert (first, second, other) == (1, 2, 1)
    assert approvals.load(root, "feat/cart").extensions(1) == (
        Given("extend-caps:1", SHA),
        Given("extend-caps:1", LATER),
    )


def test_approving_the_plan_records_its_hash_local_files_and_commit_and_keeps_the_items(
    js_repo: Repo,
) -> None:
    root = js_repo.root
    approvals.approve_item(root, "feat/cart", "part-size", SHA)

    approvals.approve_plan(root, "feat/cart", HASH, {".env": "b" * 64}, LATER)

    assert saved(root)["feat/cart"] == {
        "items": given("part-size"),
        "planHash": HASH,
        "localFiles": {".env": "b" * 64},
        "commit": LATER,
    }
    assert approvals.plan_records(root) == {"feat/cart": (HASH, LATER)}


def test_an_approval_is_not_written_over_a_record_that_cannot_be_read(js_repo: Repo) -> None:
    record(js_repo.root, {"feat/cart": {"items": ["part-size"]}})

    with pytest.raises(UsageError, match="as plain ids") as stop:
        approvals.approve_item(js_repo.root, "feat/cart", "new-dep:left-pad", SHA)

    assert stop.value.next_step.startswith("stop and ask the user")

    assert saved(js_repo.root) == {"feat/cart": {"items": ["part-size"]}}


def test_approvals_given_at_the_same_time_are_all_kept(js_repo: Repo) -> None:
    ids = [f"new-dep:package-{n}" for n in range(24)]

    def give(item: str) -> None:
        approvals.approve_item(js_repo.root, "feat/cart", item, SHA)

    with ThreadPoolExecutor(max_workers=12) as pool:
        list(pool.map(give, ids))

    assert approvals.load(js_repo.root, "feat/cart").items == set(ids)


def test_a_correction_is_recorded_only_on_the_approval_it_follows(js_repo: Repo) -> None:
    root = js_repo.root
    approvals.approve_item(root, "feat/cart", "unlock-test:S1", SHA)
    approvals.approve_item(root, "feat/cart", "unlock-test:S1", LATER)

    approvals.record_correction(root, "feat/cart", Given("unlock-test:S1", SHA), LATER, HASH)
    stale = approvals.load(root, "feat/cart").latest("unlock-test:S1")
    approvals.record_correction(root, "feat/cart", Given("unlock-test:S1", LATER), SHA, LATER)

    assert stale == Given("unlock-test:S1", LATER)
    assert approvals.load(root, "feat/cart").latest("unlock-test:S1") == Given(
        "unlock-test:S1", LATER, SHA, LATER
    )
