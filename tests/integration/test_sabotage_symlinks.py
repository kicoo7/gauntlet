from collections.abc import Callable
from pathlib import Path
from typing import cast

import pytest

from gauntlet.core.errors import UsageError
from gauntlet.gate import sabotage


def test_sabotage_write_in_refuses_symlinked_target_and_parent(tmp_path: Path) -> None:
    write_in = cast(Callable[[Path, str, str], None], sabotage.__dict__["_write_in"])
    tree = tmp_path / "tree"
    tree.mkdir()
    outside = tmp_path / "outside.txt"
    outside.write_text("original\n", encoding="utf-8")

    # Symlinked target file
    (tree / "linked.txt").symlink_to(outside)
    with pytest.raises(UsageError, match="symlink"):
        write_in(tree, "linked.txt", "overwrite\n")
    assert outside.read_text(encoding="utf-8") == "original\n"

    # Symlinked parent directory
    outside_dir = tmp_path / "outside-dir"
    outside_dir.mkdir()
    (tree / ".gauntlet").symlink_to(outside_dir)
    with pytest.raises(UsageError, match="symlink"):
        write_in(tree, ".gauntlet/plan.md", "# hijack\n")
    assert not (outside_dir / "plan.md").exists()
