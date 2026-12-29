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
import time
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


def make_tree(root: Path, mode: int = 0o555, marker: str = "x") -> Path:
    """A miniature tools tree shaped like mkosi leaves one: read-only dirs."""
    (root / "usr" / "bin").mkdir(parents=True)
    (root / "usr" / "bin" / "marker").write_text(marker)
    (root / "usr" / "lib").mkdir()
    (root / "usr" / "lib" / "data").write_text("y" * 1024)
    for d in (root / "usr" / "lib", root / "usr" / "bin", root / "usr", root):
        os.chmod(d, mode)
    return root


INIT_SCRIPT = f"""
set -euo pipefail
. "{ROOT}/tools/lib.sh"
init_keys() {{ :; }}
init_shared
"""


def init_env(cache_home: Path, data_home: Path) -> dict[str, str]:
    env = {k: v for k, v in os.environ.items() if k != "OPERATOR_ALLOW_PRIVATE_CACHE"}
    env["XDG_CACHE_HOME"] = str(cache_home)
    env["XDG_DATA_HOME"] = str(data_home)
    return env


def init_shared_worktree(
    worktree: Path, cache_home: Path, data_home: Path
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["bash", "-c", INIT_SCRIPT],
        cwd=worktree,
        env=init_env(cache_home, data_home),
        capture_output=True,
        text=True,
    )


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


def test_init_shared_waits_for_the_adoption_lock(tmp_path: Path) -> None:
    """Adoption is serialised: init cannot finish while the lock is held.

    Behavioural, not wall-clock: while the holder keeps the flock the
    contender must stay running and must not have linked the cache; once
    the holder releases, the contender completes and links it.
    """
    cache = tmp_path / "cache"
    data = tmp_path / "data"
    work = tmp_path / "wt"
    work.mkdir()
    lock = cache / "operator" / "init.lock"
    lock.parent.mkdir(parents=True)
    held = tmp_path / "held"
    release = tmp_path / "release"
    holder = subprocess.Popen(
        [
            "flock",
            str(lock),
            "bash",
            "-c",
            f'touch "{held}"; while [ ! -f "{release}" ]; do sleep 0.05; done',
        ]
    )
    contender: subprocess.Popen[str] | None = None
    try:
        deadline = time.monotonic() + 5
        while not held.exists():
            assert time.monotonic() < deadline, "the lock holder never started"
            time.sleep(0.01)
        contender = subprocess.Popen(
            ["bash", "-c", INIT_SCRIPT],
            cwd=work,
            env=init_env(cache, data),
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        deadline = time.monotonic() + 2
        while time.monotonic() < deadline:
            assert contender.poll() is None, (
                "init_shared finished while the adoption lock was held"
            )
            assert not (work / "mkosi.cache").is_symlink(), (
                "cache linked while the adoption lock was held"
            )
            time.sleep(0.05)
        release.touch()
        _, err = contender.communicate(timeout=30)
        assert contender.returncode == 0, err
        assert (work / "mkosi.cache").is_symlink()
    finally:
        release.touch()
        holder.wait()
        if contender is not None and contender.poll() is None:
            contender.kill()


def test_parallel_init_adopts_exactly_one_cache(tmp_path: Path) -> None:
    """Two worktrees starting at once leave one shared package cache, not a swap.

    The tools tree is mkosi's own per-worktree artifact (it validates and
    rebuilds it), so init must leave it alone.
    """
    cache = tmp_path / "cache"
    data = tmp_path / "data"
    worktrees = {}
    for name in ("a", "b"):
        worktree = tmp_path / name
        worktree.mkdir()
        make_tree(worktree / "mkosi.cache", marker=name)
        worktrees[name] = worktree
    procs = {
        name: subprocess.Popen(
            ["bash", "-c", INIT_SCRIPT],
            cwd=worktree,
            env=init_env(cache, data),
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        for name, worktree in worktrees.items()
    }
    outputs = {name: proc.communicate() for name, proc in procs.items()}
    for name, proc in procs.items():
        assert proc.returncode == 0, outputs[name][1]
    shared = cache / "operator" / "mkosi-cache"
    for name, worktree in worktrees.items():
        link = worktree / "mkosi.cache"
        assert link.is_symlink(), f"{name} kept a private cache"
        assert link.resolve() == shared.resolve()
        assert not (worktree / "mkosi.tools").is_symlink(), (
            f"{name} linked the tools tree, which mkosi owns"
        )
    adopted = (shared / "usr" / "bin" / "marker").read_text()
    assert adopted in ("a", "b")
    assert not list(shared.parent.glob("*.adopting.*")), "left a temporary tree behind"


RESET_SCRIPT = f"""
set -euo pipefail
. "{ROOT}/tools/lib.sh"
cd "$1"
reset_stale_tpmstate
"""


def reset_stale_tpmstate(worktree: Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["bash", "-c", RESET_SCRIPT, "reset_stale_tpmstate", str(worktree)],
        capture_output=True,
        text=True,
    )


def make_tpmstate(worktree: Path, name: str, *, image_at: int, state_at: int) -> Path:
    """A pristine image and its swtpm state with explicit mtimes."""
    out = worktree / "mkosi.output"
    out.mkdir(exist_ok=True)
    state = out / f"{name}.tpmstate"
    state.mkdir()
    (state / "tpm2-00.permall").write_text("x")
    image = out / f"{name}.raw"
    image.write_text("")
    os.utime(state, (state_at, state_at))
    os.utime(image, (image_at, image_at))
    return state


def test_tpmstate_older_than_its_image_is_dropped(tmp_path: Path) -> None:
    """A rebuilt image must not inherit the previous image's pcrlock NV state."""
    state = make_tpmstate(tmp_path, "Operator_1_x86-64", image_at=2000, state_at=1000)
    result = reset_stale_tpmstate(tmp_path)
    assert result.returncode == 0, result.stderr
    assert not state.exists()
    assert "dropping stale TPM state" in result.stdout


def test_tpmstate_newer_than_its_image_survives(tmp_path: Path) -> None:
    state = make_tpmstate(tmp_path, "Operator_1_x86-64", image_at=1000, state_at=2000)
    result = reset_stale_tpmstate(tmp_path)
    assert result.returncode == 0, result.stderr
    assert state.is_dir()


def test_tpmstate_without_image_survives(tmp_path: Path) -> None:
    """Only a state directory that belongs to a rebuilt image is removed."""
    out = tmp_path / "mkosi.output"
    out.mkdir()
    state = out / "Operator_1_x86-64.tpmstate"
    state.mkdir()
    result = reset_stale_tpmstate(tmp_path)
    assert result.returncode == 0, result.stderr
    assert state.is_dir()


BUILD_SCRIPT = f"""
set -euo pipefail
. "{ROOT}/tools/lib.sh"
cd "$1"
drop_stale_vendor_build
"""


def test_stale_vendor_build_is_dropped(tmp_path: Path) -> None:
    """A leftover setuptools build tree gets packaged into the installed mkosi."""
    build = tmp_path / "vendor" / "mkosi" / "build" / "lib" / "mkosi"
    build.mkdir(parents=True)
    (build / "stale.py").write_text("x")
    result = subprocess.run(
        ["bash", "-c", BUILD_SCRIPT, "drop_stale_vendor_build", str(tmp_path)],
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, result.stderr
    assert not (tmp_path / "vendor" / "mkosi" / "build").exists()
    assert "mixed-install trap" in result.stdout


def test_missing_vendor_build_is_not_an_error(tmp_path: Path) -> None:
    (tmp_path / "vendor" / "mkosi").mkdir(parents=True)
    result = subprocess.run(
        ["bash", "-c", BUILD_SCRIPT, "drop_stale_vendor_build", str(tmp_path)],
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, result.stderr

SUMMARY_SCRIPT = f"""
set -euo pipefail
. "{ROOT}/tools/lib.sh"
cd "$1"
uv() {{ printf '%s\\n' "$@"; }}
mkosi_summary "$2"
"""


def summary_args(worktree: Path, profiles: str) -> list[str]:
    result = subprocess.run(
        ["bash", "-c", SUMMARY_SCRIPT, "summary", str(worktree), profiles],
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, result.stderr
    return result.stdout.splitlines()


def test_summary_passes_explicit_profiles(tmp_path: Path) -> None:
    """`make summary PROFILES=a,b` must describe the image that build made.

    Regression: the summary target used to run bare `mkosi summary`, so a
    throwaway profile passed to the build never appeared in the summary and
    its absence looked like an overlay bug.
    """
    assert summary_args(tmp_path, "desktop,shell") == [
        "run",
        "mkosi",
        "--profile=desktop",
        "--profile=shell",
        "summary",
    ]


def test_summary_falls_back_to_local_conf(tmp_path: Path) -> None:
    (tmp_path / "mkosi.local.conf").write_text("[Config]\nProfiles=devel\n")
    assert summary_args(tmp_path, "") == [
        "run",
        "mkosi",
        "--profile=devel",
        "summary",
    ]


def test_summary_without_profiles_passes_none(tmp_path: Path) -> None:
    assert summary_args(tmp_path, "") == ["run", "mkosi", "summary"]


def _make_dry_run(*args: str) -> str:
    """`make -n` output: what the target would run, without running it."""
    result = subprocess.run(
        ["make", "-n", *args], cwd=ROOT, capture_output=True, text=True
    )
    assert result.returncode == 0, result.stderr
    return result.stdout


def test_make_run_target_expands_to_shell_verb() -> None:
    """mkosi 28 removed `run`; `make run` must expand to `shell --`."""
    out = _make_dry_run("run", "RUN_CMD=true")
    assert "mkosi -f shell" in out
    assert "mkosi -f run" not in out


def test_make_spice_target_expands_headless_spice() -> None:
    """`make spice` boots headless with SPICE on the worktree port."""
    out = _make_dry_run("spice")
    assert "--console=headless" in out
    assert "-spice addr=" in out
    assert "wt_port spice" in out


def test_spice_packages_stay_in_tools_tree_canary() -> None:
    """Contract canary: SPICE QEMU modules must stay in ToolsTreePackages.

    mkosi runs QEMU from its tools-tree sandbox, whose gui profile ships
    SDL/OpenGL only, so `-spice` died with "no option group 'spice'".
    Parsing mkosi.conf is the direct check; a boot-level check would need
    the display stack this host suite deliberately avoids.
    """
    conf = (ROOT / "mkosi.conf").read_text()
    assert "ToolsTreePackages=" in conf
    for pkg in (
        "qemu-ui-spice-core",
        "qemu-ui-spice-app",
        "qemu-char-spice",
        "qemu-audio-spice",
    ):
        assert pkg in conf


def test_tools_tree_distribution_stays_fedora_canary() -> None:
    """Contract canary: the default tools tree must always be Fedora.

    Unpinned, mkosi follows the host distribution (Ubuntu -> Debian), so a
    hosted build tries to bootstrap a Debian tools tree for a Fedora image
    and dies demanding debian-archive-keyring on the host. Fedora hosts
    masked it because the default already resolved to Fedora there.
    Parsing mkosi.conf is the direct check; a cross-distro bootstrap
    belongs in CI, not this host suite.
    """
    conf = (ROOT / "mkosi.conf").read_text()
    assert "ToolsTreeDistribution=fedora" in conf


def test_make_no_tpm_targets_expand_tpm_no() -> None:
    """`make vm-no-tpm` boots with --tpm=no; `make test-no-tpm` sets the gate.

    Regression: the no-TPM flow is opt-in. The manual target records
    itself as vm-no-tpm for ssh/stop, and the test target sets the
    conftest gate so the VM-backed tests run only on request.
    """
    assert "--tpm=no" in _make_dry_run("vm-no-tpm")
    out = _make_dry_run("test-no-tpm")
    assert "OPERATOR_TEST_NO_TPM=1" in out
    assert "tests/test_no_tpm.py" in out
