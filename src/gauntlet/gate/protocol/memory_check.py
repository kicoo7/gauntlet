"""Strict append-only guard for git-tracked `.gauntlet/memory/` files."""

import json
import os
from collections import Counter
from collections.abc import Collection, Sequence
from pathlib import Path
from typing import cast

from gauntlet.core.errors import UsageError
from gauntlet.gate.gate_checks import Result
from gauntlet.gate.testing import anticheat
from gauntlet.gate.testing.anticheat import Item, Scope
from gauntlet.memory import recall, repo_memory
from gauntlet.memory.repo_memory import CompactedEpisode

NAME = "repo-memory"
MEMORY_DIR = ".gauntlet/memory"
MEMORY_PREFIX = ".gauntlet/memory/"
LESSONS = ".gauntlet/memory/lessons.md"
EPISODES = ".gauntlet/memory/episodes.jsonl"
ALLOWED = frozenset({LESSONS, EPISODES})
_SYMLINK_TARGETS = (".gauntlet", MEMORY_DIR, LESSONS, EPISODES)


def _is_memory_path(path: str) -> bool:
    return path == MEMORY_DIR or path.startswith(MEMORY_PREFIX)


def _symlink_errors(root: Path) -> list[str]:
    return [f"{rel} must not be a symlink" for rel in _SYMLINK_TARGETS if (root / rel).is_symlink()]


def _folder_problems(folder: Path) -> list[str]:
    problems: list[str] = []
    for entry in sorted(folder.iterdir()):
        rel = f"{MEMORY_PREFIX}{entry.name}"
        if rel not in ALLOWED:
            problems.append(f"unexpected path under {MEMORY_PREFIX}: {rel}")
        elif entry.is_dir():
            problems.append(f"{rel} must be a regular file")
    return problems


def _disk_unexpected(root: Path) -> list[str]:
    folder = root / MEMORY_DIR
    if not os.path.lexists(folder):
        return []
    if not folder.is_dir():
        return [f"{MEMORY_DIR} must be a directory"]
    return _folder_problems(folder)


def _duplicate_episode_keys(rows: Sequence[CompactedEpisode]) -> list[str]:
    counts = Counter((ep.branch, ep.part) for ep in rows)
    return [f"{b} part {p}" for (b, p), count in sorted(counts.items()) if count > 1]


def _parse_episodes(text: str, where: str) -> list[CompactedEpisode]:
    rows: list[CompactedEpisode] = []
    for idx, line in enumerate(text.splitlines(), 1):
        if line.strip():
            raw = cast(object, json.loads(line))
            rows.append(CompactedEpisode.from_dict(raw, f"{where}:{idx}"))
    return rows


def _schema_errors(root: Path) -> tuple[list[str], list[CompactedEpisode]]:
    checked = repo_memory.check_memory(root)
    if not checked.ok:
        return list(checked.problems), []
    head_rows = repo_memory.read_compacted(root)
    dups = _duplicate_episode_keys(head_rows)
    if dups:
        return [f"{EPISODES}: duplicate (branch, part) entries: {', '.join(dups)}"], []
    return [], head_rows


def _hard_errors(root: Path) -> tuple[list[str], list[CompactedEpisode]]:
    if symlinks := _symlink_errors(root):
        return symlinks, []
    if unexpected := _disk_unexpected(root):
        return unexpected, []
    return _schema_errors(root)


def _non_empty(text: str) -> list[str]:
    return [line for line in text.splitlines() if line.strip()]


def _is_subsequence(needles: Sequence[str], haystack: Sequence[str]) -> bool:
    it = iter(haystack)
    return all(line in it for line in needles)


def _broken_sections(base_text: str, head_text: str) -> list[str]:
    base_sections = recall.parse_lessons(base_text)
    head_sections = recall.parse_lessons(head_text)
    return [
        tag
        for tag, body in base_sections.items()
        if not _is_subsequence(_non_empty(body), _non_empty(head_sections.get(tag, "")))
    ]


def _lessons_items(base_text: str | None, head_text: str | None) -> list[Item]:
    if base_text is None:
        return []
    if head_text is None:
        return [Item(f"memory-edit:{LESSONS}", f"{LESSONS} was deleted")]
    if broken := _broken_sections(base_text, head_text):
        return [
            Item(
                f"memory-edit:{LESSONS}",
                f"{LESSONS} modified or reordered base lines in {', '.join(broken)}",
            )
        ]
    return []


def _base_episodes(base_text: str | None) -> list[CompactedEpisode]:
    if base_text is None:
        return []
    try:
        return _parse_episodes(base_text, f"base:{EPISODES}")
    except (ValueError, UsageError):
        return []


def _strip_current(
    rows: Sequence[CompactedEpisode], branch: str | None, part: int
) -> list[CompactedEpisode]:
    if branch is None:
        return list(rows)
    return [ep for ep in rows if (ep.branch, ep.part) != (branch, part)]


def _is_allowed_new(
    ep: CompactedEpisode, branch: str | None, allowed_parts: Collection[int]
) -> bool:
    return branch is not None and ep.branch == branch and ep.part in allowed_parts


def _forged_rows(
    base_rows: Sequence[CompactedEpisode],
    head_rows: Sequence[CompactedEpisode],
    branch: str | None,
    allowed_parts: Collection[int],
) -> list[str]:
    base_keys = {(ep.branch, ep.part) for ep in base_rows}
    return [
        f"{ep.branch} part {ep.part}"
        for ep in head_rows
        if (ep.branch, ep.part) not in base_keys and not _is_allowed_new(ep, branch, allowed_parts)
    ]


def _episodes_items(
    base_text: str | None,
    head_exists: bool,
    head_rows: Sequence[CompactedEpisode],
    branch: str | None,
    allowed_parts: Collection[int],
    part: int,
) -> list[Item]:
    if not head_exists:
        return (
            [Item(f"memory-edit:{EPISODES}", f"{EPISODES} was deleted")]
            if base_text is not None
            else []
        )
    base_rows = _base_episodes(base_text)
    base_other = _strip_current(base_rows, branch, part)
    head_other = _strip_current(head_rows, branch, part)
    if head_other[: len(base_other)] != base_other:
        return [
            Item(
                f"memory-edit:{EPISODES}",
                f"{EPISODES} deleted, modified, or reordered prior episode rows",
            )
        ]
    if forged := _forged_rows(base_rows, head_rows, branch, allowed_parts):
        return [
            Item(
                f"memory-edit:{EPISODES}",
                f"{EPISODES} added rows outside current branch/plan: {', '.join(forged)}",
            )
        ]
    return []


def _has_memory(root: Path, scope: Scope) -> bool:
    if os.path.lexists(root / MEMORY_DIR):
        return True
    present, deleted = scope.changes
    return any(_is_memory_path(p) for p in (*present, *deleted))


def _read_optional(path: Path) -> str | None:
    return path.read_text(encoding="utf-8") if path.is_file() else None


def _settle(items: Sequence[Item], scope: Scope, *, waive_edits: bool) -> Result:
    if waive_edits and items:
        return Result(NAME, "pass", "repo memory valid (edits waived in CI)")
    return anticheat.settled(
        NAME,
        items,
        scope,
        "repo memory valid and append-only",
        "repo memory append-only violation",
    )


def check(
    scope: Scope,
    branch: str | None,
    part: int,
    valid_parts: Collection[int] | None = None,
    *,
    waive_edits: bool = False,
) -> Result:
    """Validate `.gauntlet/memory/` allowlist, symlinks, schema/caps, and append-only rules."""
    root = scope.context.root
    hard, head_rows = _hard_errors(root)
    if hard:
        return Result(NAME, "fail", "; ".join(hard))
    if not _has_memory(root, scope):
        return Result(NAME, "skip", "no repo memory files")
    base_texts = scope.base_texts(ALLOWED)
    lessons_items = _lessons_items(base_texts.get(LESSONS), _read_optional(root / LESSONS))
    allowed_parts = set(valid_parts) if valid_parts is not None else {part}
    episodes_items = _episodes_items(
        base_texts.get(EPISODES),
        (root / EPISODES).is_file(),
        head_rows,
        branch,
        allowed_parts,
        part,
    )
    return _settle([*lessons_items, *episodes_items], scope, waive_edits=waive_edits)
