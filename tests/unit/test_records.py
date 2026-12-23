import json
from pathlib import Path

import pytest

from gauntlet.agents.shared import records
from gauntlet.agents.shared.records import Event, Install
from gauntlet.core.errors import UsageError
from tests.conftest import Repo


@pytest.fixture(autouse=True)
def home(monkeypatch: pytest.MonkeyPatch, tmp_path_factory: pytest.TempPathFactory) -> Path:
    folder = tmp_path_factory.mktemp("home").resolve()
    monkeypatch.setenv("HOME", str(folder))
    return folder


def test_events_read_back_as_written(js_repo: Repo) -> None:
    assert records.events(js_repo.root) == []
    event = Event(
        1.5, "commits", "s", "a1", "gauntlet-coder", "feat/cart", "abc", commits=(("abc", "p"),)
    )
    receipt = Event(2.0, "receipt", "s", "a2", None, None, None, role="coder", verdict="done")
    denial = Event(
        3.0, "denial", "s", "a1", "gauntlet-coder", "feat/cart", "abc", role="coder", tool="Write"
    )
    failure = Event(4.0, "failure", "s", "a2", None, "feat/cart", "abc", tool="Edit")
    for item in (event, receipt, denial, failure):
        records.append(js_repo.root, item)
    assert records.events(js_repo.root) == [event, receipt, denial, failure]
    for item in (event, receipt, denial, failure):
        assert Event.from_dict(item.to_dict(), "events.jsonl") == item


def test_legacy_event_without_tool_deserializes_and_bad_tool_is_refused() -> None:
    legacy = Event.from_dict({"at": 1.0, "kind": "start", "session": "s"}, "events.jsonl")
    assert legacy.tool is None
    with pytest.raises(UsageError, match="tool missing"):
        Event.from_dict({"at": 1.0, "kind": "failure", "session": "s", "tool": 123}, "events.jsonl")


@pytest.mark.parametrize(
    ("line", "named"),
    [
        ("not json", "line 2 is not JSON"),
        ('{"kind": "start", "session": "s"}', "line 2: at missing"),
        ('{"at": 1, "kind": "start"}', "line 2: session missing"),
        ('{"at": 1, "kind": "begin", "session": "s"}', "line 2: not a valid"),
        ('{"at": 1, "kind": "start", "session": "s", "agent_id": 3}', "line 2: agent_id missing"),
        ('{"at": 1, "kind": "commits", "session": "s", "commits": [["a"]]}', "line 2: not a valid"),
        (
            '{"at": 1, "kind": "commits", "session": "s", "commits": [["a", 2]]}',
            "line 2: not a valid",
        ),
        ('{"at": true, "kind": "start", "session": "s"}', "line 2: at missing"),
        ("[]", "line 2: kind, session missing"),
    ],
)
def test_a_malformed_event_names_its_file_and_line(js_repo: Repo, line: str, named: str) -> None:
    records.append(js_repo.root, Event(1.0, "start", "s", "a1", "gauntlet-coder", "b", "h"))
    path = records.records_dir(js_repo.root) / "events.jsonl"
    with path.open("a", encoding="utf-8") as out:
        out.write(line + "\n")
    with pytest.raises(UsageError, match=named) as raised:
        records.events(js_repo.root)
    assert str(path) in str(raised.value)
    assert raised.value.next_step.startswith("stop and ask the user")


def test_unreadable_events_file_and_non_finite_timestamp_are_refused(js_repo: Repo) -> None:
    with pytest.raises(UsageError, match="at missing"):
        Event.from_dict({"at": float("nan"), "kind": "start", "session": "s"}, "events.jsonl")
    path = records.records_dir(js_repo.root) / "events.jsonl"
    path.mkdir()
    try:
        with pytest.raises(UsageError, match="cannot be read") as raised:
            records.events(js_repo.root)
        assert raised.value.next_step.startswith("stop and ask the user")
    finally:
        path.rmdir()


def test_the_install_record_reads_back_as_written(js_repo: Repo) -> None:
    assert records.read_install(js_repo.root) is None
    install = Install(
        1.0, "/bin/gauntlet-next guard", "/x/.claude/settings.local.json", {"/x/a.md": "f0"}, "d1"
    )
    records.write_install(js_repo.root, install)
    assert records.read_install(js_repo.root) == install
    saved = json.loads((records.records_dir(js_repo.root) / "installed.json").read_text())
    assert saved[records.HOOKS_KEY] == "d1"


@pytest.mark.parametrize(
    "saved",
    [
        {"at": 1, "command": "g", "settings_file": "s", "files": {}},
        {"at": 1, "command": "g", "settings_file": "s", "hooks": "d", "files": {"a": 1}},
        {"at": 1, "command": "g", "settings_file": "s", "hooks": "d"},
        "not an object",
    ],
)
def test_a_malformed_install_record_is_refused(js_repo: Repo, saved: object) -> None:
    path = records.records_dir(js_repo.root) / "installed.json"
    path.write_text(json.dumps(saved), encoding="utf-8")
    with pytest.raises(UsageError, match="installed.json"):
        records.read_install(js_repo.root)


def test_an_unreadable_heads_file_is_refused(js_repo: Repo) -> None:
    (records.records_dir(js_repo.root) / "heads.json").write_text("{", encoding="utf-8")
    with pytest.raises(UsageError, match="heads.json cannot be read"):
        records.last_head(js_repo.root, "feat/cart")


def test_heads_are_kept_per_branch(js_repo: Repo) -> None:
    records.set_head(js_repo.root, "feat/a", "1")
    records.set_head(js_repo.root, "feat/b", "2")
    records.set_head(js_repo.root, "feat/a", "3")
    assert [records.last_head(js_repo.root, b) for b in ("feat/a", "feat/b", "x")] == [
        "3",
        "2",
        None,
    ]


HOOKS = {
    "PreToolUse": [
        {"matcher": "Bash|Edit", "hooks": [{"type": "command", "command": "/bin/g guard"}]},
        {"matcher": "Bash", "hooks": [{"type": "command", "command": "./mine.sh"}]},
    ],
    "SubagentStart": [
        {"matcher": "^gauntlet-", "hooks": [{"command": "/bin/g guard", "type": "command"}]}
    ],
}


def _settings(path: Path, settings: object) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(settings), encoding="utf-8")
    return path


def test_the_hooks_digest_ignores_hooks_of_other_commands(tmp_path: Path) -> None:
    gauntlet = {"PreToolUse": HOOKS["PreToolUse"][:1], "SubagentStart": HOOKS["SubagentStart"]}
    alone = records.hooks_digest(
        _settings(tmp_path / "a.json", {"hooks": gauntlet}), "/bin/g guard"
    )
    mixed = records.hooks_digest(_settings(tmp_path / "b.json", {"hooks": HOOKS}), "/bin/g guard")
    assert alone == mixed
    assert records.hooks_digest(tmp_path / "b.json", "./other.sh") is None


def test_the_hooks_digest_ignores_the_key_order_of_a_handler(tmp_path: Path) -> None:
    handler = {"type": "command", "command": "/bin/g guard", "timeout": 5}
    flipped = dict(reversed(handler.items()))
    first, second = (
        _settings(tmp_path / f"{n}.json", {"hooks": {"Stop": [{"matcher": "", "hooks": [h]}]}})
        for n, h in (("a", handler), ("b", flipped))
    )
    assert records.hooks_digest(first, "/bin/g guard") == records.hooks_digest(
        second, "/bin/g guard"
    )


def test_the_hooks_digest_ignores_key_order_and_other_hooks(tmp_path: Path) -> None:
    first = _settings(tmp_path / "a.json", {"hooks": HOOKS, "permissions": {"allow": []}})
    reordered = {event: list(reversed(groups)) for event, groups in reversed(HOOKS.items())}
    second = _settings(tmp_path / "b.json", {"hooks": reordered})
    digest = records.hooks_digest(first, "/bin/g guard")
    assert digest is not None
    assert records.hooks_digest(second, "/bin/g guard") == digest


def _hooks(matcher: str = "Bash|Edit", timeout: int | None = None, start: bool = True) -> object:
    handler: dict[str, object] = {"type": "command", "command": "/bin/g guard"}
    handler.update({"timeout": timeout} if timeout else {})
    hooks: dict[str, object] = {"PreToolUse": [{"matcher": matcher, "hooks": [handler]}]}
    hooks.update(
        {"SubagentStart": [{"matcher": "^gauntlet-", "hooks": [handler]}]} if start else {}
    )
    return hooks


@pytest.mark.parametrize(
    "changed", [_hooks(matcher="Bash"), _hooks(timeout=5), _hooks(start=False)]
)
def test_the_hooks_digest_changes_with_any_entry_of_gauntlet(
    tmp_path: Path, changed: object
) -> None:
    before = records.hooks_digest(
        _settings(tmp_path / "a.json", {"hooks": _hooks()}), "/bin/g guard"
    )
    after = records.hooks_digest(_settings(tmp_path / "b.json", {"hooks": changed}), "/bin/g guard")
    assert before is not None
    assert after != before


@pytest.mark.parametrize("text", ["{", "[]", '{"hooks": {"PreToolUse": "x"}}', '{"hooks": []}'])
def test_the_hooks_digest_is_none_without_gauntlets_entries(tmp_path: Path, text: str) -> None:
    path = tmp_path / "settings.json"
    path.write_text(text, encoding="utf-8")
    assert records.hooks_digest(path, "/bin/g guard") is None
    assert records.hooks_digest(tmp_path / "missing.json", "/bin/g guard") is None


def test_hooks_disabled_names_the_first_file_that_turns_hooks_off(tmp_path: Path) -> None:
    off = _settings(tmp_path / "off.json", {"disableAllHooks": True})
    on = _settings(tmp_path / "on.json", {"disableAllHooks": False})
    broken = tmp_path / "broken.json"
    broken.write_text("{", encoding="utf-8")
    assert records.hooks_disabled([on, broken, tmp_path / "none.json", off, off]) == off
    assert records.hooks_disabled([on, broken]) is None


def test_the_local_settings_of_a_linked_worktree_are_the_main_checkouts(
    js_repo: Repo, home: Path
) -> None:
    linked = js_repo.linked_worktree()
    assert records.settings_files(linked) == [
        home / ".claude" / "settings.json",
        linked / ".claude" / "settings.json",
        js_repo.root / ".claude" / "settings.local.json",
    ]
    assert (
        records.settings_files(js_repo.root)[2] == js_repo.root / ".claude" / "settings.local.json"
    )
    assert records.records_dir(linked) == records.records_dir(js_repo.root)
