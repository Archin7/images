# SPDX-License-Identifier: GPL-3.0-or-later
"""Constants shared by the image smoke suite and its fixtures."""

from __future__ import annotations

import hashlib
import os
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

# The Autolith/Nix shell exports an LD_LIBRARY_PATH that makes Fedora binaries
# (the system openssl, qemu helpers, gpg) fail with symbol errors; tools/lib.sh
# unsets it for the same reason. Host children must not inherit it.
CHILD_ENV = {
    k: v for k, v in os.environ.items() if k not in ("LD_LIBRARY_PATH", "LD_PRELOAD")
}


def run_host(
    *args: str, timeout: float | None = None
) -> subprocess.CompletedProcess[str]:
    """Run a repository tool on the host with the cleaned environment."""
    return subprocess.run(
        list(args),
        cwd=ROOT,
        capture_output=True,
        text=True,
        env=CHILD_ENV,
        timeout=timeout,
    )

# One machine name per worktree: two checkouts running the suite at the same
# time must not share a VM or an ssh port.
MACHINE = "operator-smoke-" + hashlib.sha1(str(ROOT).encode()).hexdigest()[:8]

# The hostname the firstboot credential sets. Deliberately different from the
# baked-in default (operator-????-????), so asserting it proves the credential
# won rather than restating the default.
HOSTNAME = "operator-smoke"

ADMIN_USER = "smoke"
ADMIN_PASSWORD = "smoke-pass-12345"

# Credentials that make operator-firstboot run to completion without touching
# the TTY: every setting it can prompt for must be provisioned, plus an admin
# user (see components/operator-firstboot/app/src/main.rs).
FIRSTBOOT_CREDENTIALS = [
    "--credential=firstboot.locale=C",
    "--credential=firstboot.keymap=us",
    "--credential=firstboot.timezone=UTC",
    f"--credential=firstboot.hostname={HOSTNAME}",
    f"--credential=firstboot.username={ADMIN_USER}",
    f"--credential=passwd.plaintext-password.{ADMIN_USER}={ADMIN_PASSWORD}",
]
