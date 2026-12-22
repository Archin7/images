# SPDX-License-Identifier: GPL-3.0-or-later
"""Background build of the next Operator image for the OTA upgrade test.

Building v2 takes about two minutes, as long as the rest of the suite.
Starting it as soon as the session VM has booted lets it overlap the image
tests instead of blocking the upgrade fixture. The build goes to a scratch
output directory (`.state/update-output/`): mkosi prunes older builds from
its output directory, and the booted image's TPM state lives in
`mkosi.output/`, so a build there would delete the live state of the
running guest.

A build also rewrites the `mkosi.version` pointer and mkosi's per-output
history files. `PendingBuild` snapshots both at construction and restores
them on `close()`, so a following `make vm` still boots the image the tree
was built with. The built image itself is left in place as evidence.
"""

from __future__ import annotations

import os
import shutil
import signal
import subprocess
from pathlib import Path

from smokeenv import CHILD_ENV, ROOT

OUTPUT_DIR = ROOT / ".state" / "update-output"
LOG_PATH = ROOT / ".state" / "update-build.log"

# mkosi keeps one history file per output directory: the worktree-level one
# for the default output dir, and mkosi.output/.mkosi-private for the booted
# image. A build into another output directory rewrites the worktree-level
# file, and a stale entry there makes the next `mkosi vm` resolve the
# discarded directory and report the image as not built, so both are kept.
HISTORIES = [
    ROOT / ".mkosi-private" / "history" / "latest.json",
    ROOT / "mkosi.output" / ".mkosi-private" / "history" / "latest.json",
]


def build_command(output: Path) -> list[str]:
    """The `make build` invocation for v2, with the old synchronous selection.

    `OPERATOR_TEST_UPDATE_PROFILES` (set by `make test`/`make test-update`
    from `PROFILES=`) wins; without it, `mkosi.local.conf` decides, and with
    neither the devel profile is used so the result can be served to the
    devel guest.
    """
    command = ["make", "build", f"OUTPUT_DIR={output}"]
    override = os.environ.get("OPERATOR_TEST_UPDATE_PROFILES", "")
    if override:
        command.append(f"PROFILES={override}")
    elif not (ROOT / "mkosi.local.conf").exists():
        command.append("PROFILES=devel")
    return command


class PendingBuild:
    """v2's `make build` running in the background, log captured to a file."""

    def __init__(
        self, output: Path = OUTPUT_DIR, log_path: Path = LOG_PATH
    ) -> None:
        self.output = output
        self.log_path = log_path
        self.command = build_command(output)
        self._proc: subprocess.Popen[bytes] | None = None
        self._log_handle = None
        version_file = ROOT / "mkosi.version"
        self._saved_version = (
            version_file.read_text() if version_file.exists() else None
        )
        self._saved_history = {
            path: path.read_bytes() for path in HISTORIES if path.exists()
        }

    def start(self) -> PendingBuild:
        """Clear the scratch output directory and launch the build."""
        if self._proc is not None:
            return self
        self.output.parent.mkdir(parents=True, exist_ok=True)
        shutil.rmtree(self.output, ignore_errors=True)
        self.log_path.parent.mkdir(parents=True, exist_ok=True)
        self._log_handle = self.log_path.open("wb")
        try:
            self._proc = subprocess.Popen(
                self.command,
                cwd=ROOT,
                stdout=self._log_handle,
                stderr=subprocess.STDOUT,
                env=CHILD_ENV,
                start_new_session=True,
            )
        except Exception:
            self._close_log()
            raise
        return self

    def wait(self, timeout: float | None = None) -> int:
        """Wait for the build (starting it if needed) and return its exit code."""
        if self._proc is None:
            self.start()
        assert self._proc is not None
        returncode = self._proc.wait(timeout=timeout)
        self._close_log()
        return returncode

    def result(self, timeout: float | None = None) -> Path:
        """Wait for the build and return v2's disk image, or raise with the log tail."""
        returncode = self.wait(timeout)
        if returncode != 0:
            raise RuntimeError(
                "the v2 build failed; the last lines of its log follow\n"
                + self.log_tail()
            )
        images = sorted(
            self.output.glob("Operator_*_x86-64.raw"),
            key=lambda p: p.stat().st_mtime,
        )
        if not images:
            raise RuntimeError(
                f"the v2 build succeeded but produced no image in "
                f"{self.output}; the last lines of its log follow\n"
                + self.log_tail()
            )
        return images[-1]

    def log_tail(self, lines: int = 40) -> str:
        try:
            text = self.log_path.read_text(errors="replace")
        except OSError as exc:
            return f"(cannot read the build log {self.log_path}: {exc})"
        return "\n".join(text.splitlines()[-lines:])

    def close(self) -> None:
        """Stop a still-running build and restore the version pointer and histories.

        Idempotent. The built image and the log are left in place.
        """
        proc = self._proc
        if proc is not None and proc.poll() is None:
            try:
                os.killpg(proc.pid, signal.SIGTERM)
            except (ProcessLookupError, PermissionError):
                pass
            try:
                proc.wait(timeout=10)
            except subprocess.TimeoutExpired:
                try:
                    os.killpg(proc.pid, signal.SIGKILL)
                except (ProcessLookupError, PermissionError):
                    pass
                try:
                    proc.wait(timeout=10)
                except subprocess.TimeoutExpired:
                    pass
        self._close_log()
        version_file = ROOT / "mkosi.version"
        if self._saved_version is not None:
            version_file.write_text(self._saved_version)
        else:
            version_file.unlink(missing_ok=True)
        for path in HISTORIES:
            if path in self._saved_history:
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(self._saved_history[path])
            else:
                path.unlink(missing_ok=True)

    def _close_log(self) -> None:
        if self._log_handle is not None:
            self._log_handle.close()
            self._log_handle = None

    def __enter__(self) -> PendingBuild:
        return self.start()

    def __exit__(self, *exc_info: object) -> None:
        self.close()
