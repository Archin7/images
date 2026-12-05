# SPDX-License-Identifier: GPL-3.0-or-later
"""Behaviour of the shared-cache helper in tools/lib.sh.

`link_shared` decides whether a worktree reuses the shared mkosi package cache
and tools tree, or silently builds its own. A regression there costs every
build a fresh ~2 GB tools tree, so the cases are pinned here.
"""

from __future__ import annotations

import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

SCRIPT = f"""
set -euo pipefail
. "{ROOT}/tools/lib.sh"
link_shared "$1" "$2" "${{3:-file}}"
"""


def link_shared(src: Path, dst: Path, kind: str | None = None) -> subprocess.CompletedProcess[str]:
    args = ["bash", "-c", SCRIPT, "link_shared", str(src), str(dst)]
    if kind is not None:
        args.append(kind)
    return subprocess.run(args, capture_output=True, text=True)


def test_missing_directory_target_is_created(tmp_path: Path) -> None:
    """The tools tree must exist before the link does.

    mkosi replaces a tools-tree symlink whose target is missing with a private
    directory, so a dangling link means every build rebuilds the tree.
    """
    src = tmp_path / "mkosi.tools"
    dst = tmp_path / "shared" / "mkosi-tools"
    result = link_shared(src, dst, "dir")
    assert result.returncode == 0, result.stderr
    assert src.is_symlink()
    assert dst.is_dir(), "link points at a target that was never created"


def test_populated_local_directory_is_adopted(tmp_path: Path) -> None:
    src = tmp_path / "mkosi.tools"
    (src / "usr").mkdir(parents=True)
    (src / "usr" / "marker").write_text("x")
    dst = tmp_path / "shared" / "mkosi-tools"
    result = link_shared(src, dst, "dir")
    assert result.returncode == 0, result.stderr
    assert (dst / "usr" / "marker").read_text() == "x"
    assert src.is_symlink()


def test_populated_shared_directory_wins(tmp_path: Path) -> None:
    src = tmp_path / "mkosi.tools"
    (src / "local").mkdir(parents=True)
    dst = tmp_path / "shared" / "mkosi-tools"
    (dst / "shared").mkdir(parents=True)
    result = link_shared(src, dst, "dir")
    assert result.returncode == 0, result.stderr
    assert (dst / "shared").exists()
    assert not (dst / "local").exists()
    assert src.is_symlink()


def test_identical_file_is_replaced_by_the_link(tmp_path: Path) -> None:
    src = tmp_path / "mkosi.key"
    src.write_text("key")
    dst = tmp_path / "shared" / "mkosi.key"
    dst.parent.mkdir()
    dst.write_text("key")
    result = link_shared(src, dst)
    assert result.returncode == 0, result.stderr
    assert src.is_symlink()
    assert dst.read_text() == "key"


def test_differing_files_are_an_error(tmp_path: Path) -> None:
    src = tmp_path / "mkosi.key"
    src.write_text("local")
    dst = tmp_path / "shared" / "mkosi.key"
    dst.parent.mkdir()
    dst.write_text("shared")
    result = link_shared(src, dst)
    assert result.returncode != 0
    assert "both" in result.stderr
    assert src.is_file() and not src.is_symlink()


def test_symlink_to_elsewhere_is_repointed(tmp_path: Path) -> None:
    old = tmp_path / "old"
    old.mkdir()
    dst = tmp_path / "shared" / "mkosi-tools"
    dst.mkdir(parents=True)
    src = tmp_path / "mkosi.tools"
    src.symlink_to(old)
    result = link_shared(src, dst, "dir")
    assert result.returncode == 0, result.stderr
    assert src.resolve() == dst.resolve()
