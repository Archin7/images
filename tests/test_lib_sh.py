# SPDX-License-Identifier: GPL-3.0-or-later
"""Behaviour of the shared-cache helper in tools/lib.sh.

`link_shared` decides whether a worktree reuses the shared mkosi package cache
and tools tree, or silently builds its own. A regression there costs every
build a fresh ~2 GB tools tree, so the cases are pinned here, including the
read-only trees mkosi produces and the failure paths that used to leave a
half-moved tree behind.
"""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

SCRIPT = (
    "set -euo pipefail\n"
    f'. "{ROOT}/tools/lib.sh"\n'
    "{prelude}\n"
    'link_shared "$1" "$2" "${3:-file}"\n'
)


def link_shared(
    src: Path, dst: Path, kind: str | None = None, prelude: str = ""
) -> subprocess.CompletedProcess[str]:
    script = SCRIPT.replace("{prelude}", prelude)
    args = ["bash", "-c", script, "link_shared", str(src), str(dst)]
    if kind is not None:
        args.append(kind)
    return subprocess.run(args, capture_output=True, text=True)


def make_tree(root: Path, mode: int = 0o555) -> Path:
    """A miniature tools tree shaped like mkosi leaves one: read-only dirs."""
    (root / "usr" / "bin").mkdir(parents=True)
    (root / "usr" / "bin" / "marker").write_text("x")
    (root / "usr" / "lib").mkdir()
    (root / "usr" / "lib" / "data").write_text("y" * 1024)
    for d in (root / "usr" / "lib", root / "usr" / "bin", root / "usr", root):
        os.chmod(d, mode)
    return root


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
    assert src.resolve() == dst.resolve()
    assert (src / ".").exists(), "the link is dangling"


def test_populated_local_directory_is_adopted(tmp_path: Path) -> None:
    src = tmp_path / "mkosi.tools"
    (src / "usr").mkdir(parents=True)
    (src / "usr" / "marker").write_text("x")
    dst = tmp_path / "shared" / "mkosi-tools"
    result = link_shared(src, dst, "dir")
    assert result.returncode == 0, result.stderr
    assert (dst / "usr" / "marker").read_text() == "x"
    assert src.is_symlink()


def test_read_only_local_tree_is_adopted(tmp_path: Path) -> None:
    """mkosi leaves 0555 directories; the write bit has to be restored first.

    The kernel refuses to rename a directory that is not writable by its owner,
    and rm cannot unlink entries inside one, so a bare `mv` fell back to
    copy-then-delete and died halfway through.
    """
    src = make_tree(tmp_path / "mkosi.tools")
    dst = tmp_path / "shared" / "mkosi-tools"
    result = link_shared(src, dst, "dir")
    assert result.returncode == 0, result.stderr
    assert (dst / "usr" / "bin" / "marker").read_text() == "x"
    assert (dst / "usr" / "lib" / "data").read_text() == "y" * 1024
    assert src.is_symlink()
    assert (dst / "usr").stat().st_mode & 0o200, "tree stayed unwritable"


def test_symlink_inside_a_half_adopted_tree_is_removed(tmp_path: Path) -> None:
    """The old failure left the link inside the tree; re-running must heal it."""
    src = make_tree(tmp_path / "mkosi.tools")
    dst = tmp_path / "shared" / "mkosi-tools"
    os.chmod(src, 0o755)
    (src / "mkosi-tools").symlink_to(dst)
    result = link_shared(src, dst, "dir")
    assert result.returncode == 0, result.stderr
    assert src.is_symlink()
    assert not (dst / "mkosi-tools").exists()
    assert (dst / "usr" / "bin" / "marker").exists()


def test_populated_shared_directory_wins(tmp_path: Path) -> None:
    src = make_tree(tmp_path / "mkosi.tools")
    dst = tmp_path / "shared" / "mkosi-tools"
    (dst / "shared").mkdir(parents=True)
    result = link_shared(src, dst, "dir")
    assert result.returncode == 0, result.stderr
    assert (dst / "shared").exists()
    assert not (dst / "usr").exists()
    assert src.is_symlink()


def test_copy_fallback_adopts_when_rename_is_impossible(tmp_path: Path) -> None:
    """A cache on another filesystem is copied, then verified."""
    src = make_tree(tmp_path / "mkosi.tools")
    dst = tmp_path / "shared" / "mkosi-tools"
    prelude = """
mv() { if [ -z "${MV_STUBBED:-}" ]; then MV_STUBBED=1; return 1; fi; command mv "$@"; }
"""
    result = link_shared(src, dst, "dir", prelude=prelude)
    assert result.returncode == 0, result.stderr
    assert src.is_symlink()
    assert (dst / "usr" / "bin" / "marker").read_text() == "x"
    assert not list(dst.parent.glob("*.adopting.*")), "left a temporary tree behind"


def test_failed_copy_keeps_the_local_tree_and_makes_no_link(tmp_path: Path) -> None:
    """A half-copied tree must never replace the local one."""
    src = make_tree(tmp_path / "mkosi.tools")
    dst = tmp_path / "shared" / "mkosi-tools"
    prelude = """
mv() { if [ -z "${MV_STUBBED:-}" ]; then MV_STUBBED=1; return 1; fi; command mv "$@"; }
cp() { return 1; }
"""
    result = link_shared(src, dst, "dir", prelude=prelude)
    assert result.returncode != 0
    assert "could not adopt" in result.stderr
    assert not src.is_symlink()
    assert (src / "usr" / "bin" / "marker").read_text() == "x"
    assert dst.is_dir() and not any(dst.iterdir())
    assert not (src / "mkosi-tools").exists()
    assert not list(dst.parent.glob("*.adopting.*")), "left a temporary tree behind"


def test_incomplete_copy_is_rejected(tmp_path: Path) -> None:
    """A copy that succeeds but drops files is still a failure."""
    src = make_tree(tmp_path / "mkosi.tools")
    dst = tmp_path / "shared" / "mkosi-tools"
    prelude = """
mv() { if [ -z "${MV_STUBBED:-}" ]; then MV_STUBBED=1; return 1; fi; command mv "$@"; }
cp() { command cp -a "$@" && rm -f "${@: -1}usr/bin/marker"; }
"""
    result = link_shared(src, dst, "dir", prelude=prelude)
    assert result.returncode != 0
    assert "did not copy exactly" in result.stderr
    assert not src.is_symlink()
    assert (src / "usr" / "bin" / "marker").read_text() == "x"
    assert not any(dst.iterdir())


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
