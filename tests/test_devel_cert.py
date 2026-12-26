# SPDX-License-Identifier: GPL-3.0-or-later
"""mkosi.crt is staged only for devel builds.

Regression: ship_cert used to copy the build signing cert into the
always-on operator-core overlay, so every production image shipped it
at /usr/lib/operator/mkosi.crt. gen_devel_profile now stages it into
the devel tree only, and drops any stale copy at the old path so it
cannot leak into a production build.
"""

from __future__ import annotations

import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
CORE_CERT = Path("components/operator-core/mkosi.extra/usr/lib/operator/mkosi.crt")
DEVEL_CERT = Path("mkosi.profiles/devel/mkosi.extra/usr/lib/operator/mkosi.crt")

GEN_SCRIPT = f"""
set -euo pipefail
. "{ROOT}/tools/lib.sh"
cd "$1"
gen_devel_profile "$2"
"""


def make_worktree(tmp_path: Path) -> Path:
    core = tmp_path / CORE_CERT
    core.parent.mkdir(parents=True)
    core.write_text("stale core cert\n")
    templates = tmp_path / "mkosi.profiles/devel/templates"
    templates.mkdir(parents=True)
    (templates / "10-test.transfer").write_text("http://10.0.2.2:@UPDATE_PORT@/\n")
    (tmp_path / "mkosi.crt").write_text("build cert\n")
    return tmp_path


def gen(worktree: Path, profiles: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["bash", "-c", GEN_SCRIPT, "gen_devel_profile", str(worktree), profiles],
        capture_output=True,
        text=True,
    )


def test_production_profiles_stage_no_cert(tmp_path: Path) -> None:
    """No devel in the selection: stale core copy dropped, nothing staged."""
    wt = make_worktree(tmp_path)
    result = gen(wt, "desktop,shell")
    assert result.returncode == 0, result.stderr
    assert not (wt / CORE_CERT).exists()
    assert not (wt / DEVEL_CERT).exists()


def test_devel_profile_stages_the_build_cert(tmp_path: Path) -> None:
    wt = make_worktree(tmp_path)
    result = gen(wt, "desktop,shell,devel")
    assert result.returncode == 0, result.stderr
    assert not (wt / CORE_CERT).exists(), "old always-on path must stay empty"
    assert (wt / DEVEL_CERT).read_text() == "build cert\n"


def test_devel_without_cert_is_an_error(tmp_path: Path) -> None:
    wt = make_worktree(tmp_path)
    (wt / "mkosi.crt").unlink()
    result = gen(wt, "devel")
    assert result.returncode != 0
    assert "make keys" in result.stderr


def test_ship_cert_is_gone_and_clean_covers_both_paths() -> None:
    lib = (ROOT / "tools/lib.sh").read_text()
    makefile = (ROOT / "Makefile").read_text()
    assert "ship_cert" not in lib
    assert "ship_cert" not in makefile
    assert "mkosi.profiles/devel/mkosi.extra/usr/lib/operator/mkosi.crt" in makefile
    gitignore = (ROOT / ".gitignore").read_text()
    assert "mkosi.profiles/devel/mkosi.extra/usr/lib/operator/mkosi.crt" in gitignore


def test_images_ship_no_verity_trust_anchor() -> None:
    """mkosi copies the cwd signing cert into /usr/lib/verity.d/ on every
    build; operator-core must remove it so no image auto-trusts the build
    signer. Devel images carry the cert only as the untrusted
    /usr/lib/operator/mkosi.crt copy."""
    core = (ROOT / "components/operator-core/mkosi.conf").read_text()
    assert "/usr/lib/verity.d/*.crt" in core
