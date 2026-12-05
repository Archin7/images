# SPDX-License-Identifier: GPL-3.0-or-later
"""Constants shared by the image smoke suite and its fixtures."""

from __future__ import annotations

import hashlib
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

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
