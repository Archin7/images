# SPDX-License-Identifier: GPL-3.0-or-later
"""Shared fixtures for the Operator image smoke tests.

The `machine` fixture boots the built image once per pytest session in a
QEMU VM (ephemeral first boot, driven non-interactively via firstboot
credentials) and exposes `Machine.ssh()` to run commands in it. The image
and upgrade suites share that boot and assert against its state.

The image tests run by default: they are the project's only automated
evidence that an image is sound, so a run that silently skips all of them is
worse than no run. Pass `--skip-image` to run only the pure helper tests. A
missing image, a VM that never boots, or an ssh command that hangs are hard
failures with the console log attached.
"""

from __future__ import annotations

import os
import signal
import subprocess
import time
from pathlib import Path

import pytest

from smokeenv import FIRSTBOOT_CREDENTIALS, MACHINE, ROOT, run_host

SSH_TIMEOUT = 180
SSH_COMMAND_TIMEOUT = 120

# The Autolith/Nix shell exports an LD_LIBRARY_PATH that makes Fedora binaries
# (system openssl, qemu helpers) fail with symbol errors; tools/lib.sh unsets
# it for the same reason. pytest children must not inherit it.
_CHILD_ENV = {
    k: v for k, v in os.environ.items() if k not in ("LD_LIBRARY_PATH", "LD_PRELOAD")
}


def pytest_addoption(parser: pytest.Parser) -> None:
    parser.addoption(
        "--run-image",
        action="store_true",
        default=False,
        help="accepted for compatibility; the image tests already run by default",
    )
    parser.addoption(
        "--skip-image",
        action="store_true",
        default=False,
        help="skip the VM-backed tests (no VM boot) and run only the pure tests",
    )


def pytest_collection_modifyitems(config: pytest.Config, items: list[pytest.Item]) -> None:
    if not config.getoption("--skip-image"):
        return
    for item in items:
        if "image" in item.keywords or "update" in item.keywords:
            item.add_marker(
                pytest.mark.skip(reason="VM-backed tests skipped with --skip-image")
            )


def run_mkosi(
    args: list[str], *, check: bool = False, timeout: float | None = None
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["uv", "run", "mkosi", *args],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=check,
        env=_CHILD_ENV,
        timeout=timeout,
    )


def _require_fresh_image() -> None:
    result = run_host(
        "/bin/bash", "-c", ". tools/lib.sh\nrequire_fresh_image", timeout=30
    )
    if result.returncode != 0:
        pytest.fail((result.stderr or result.stdout).strip())

@pytest.fixture(scope="session")
def image() -> Path:
    """The most recently built disk image. A missing image is an error.

    mkosi.output also holds older builds and split artifacts; pick by mtime,
    not by name, or a stale image with a higher version sorts ahead of the one
    just built.
    """
    _require_fresh_image()
    images = list(ROOT.glob("mkosi.output/Operator_*_x86-64.raw"))
    if not images:
        pytest.fail(
            "no built image in mkosi.output/; run `make build` first "
            "(refusing to report a green suite that tested nothing)"
        )
    return max(images, key=lambda p: p.stat().st_mtime)


class Machine:
    """A running Operator VM reachable via `mkosi ssh`."""

    def __init__(
        self, proc: subprocess.Popen[bytes] | None, log: Path, name: str
    ) -> None:
        self.proc = proc
        self._proc = proc
        self.log = log
        self.name = name

    def ssh(
        self, *command: str, timeout: float = SSH_COMMAND_TIMEOUT
    ) -> subprocess.CompletedProcess[str]:
        try:
            return run_mkosi(
                ["--machine", self.name, "ssh", "--", *command],
                check=False,
                timeout=timeout,
            )
        except subprocess.TimeoutExpired:
            raise RuntimeError(
                f"`mkosi ssh {' '.join(command)}` hung for {timeout:.0f}s"
            ) from None


    def console(self, lines: int = 60) -> str:
        try:
            text = self.log.read_text(errors="replace").splitlines()
        except OSError as exc:
            return f"(cannot read {self.log}: {exc})"
        return f"VM console log {self.log}:\n" + "\n".join(text[-lines:])

def _generate_ssh_key(directory: Path) -> tuple[Path, Path]:
    key = directory / "smoke.key"
    cert = directory / "smoke.crt"
    subprocess.run(
        [
            "openssl", "req", "-new", "-x509",
            "-newkey", "rsa:2048",
            "-keyout", str(key),
            "-out", str(cert),
            "-nodes", "-days", "1", "-subj", "/CN=operator-smoke",
        ],
        check=True,
        env=_CHILD_ENV,
        capture_output=True,
        text=True,
    )
    return key, cert


@pytest.fixture(scope="session")
def machine(tmp_path_factory: pytest.TempPathFactory, image: Path) -> Machine:
    """Boot the image once (ephemeral first boot) and keep it running for the session."""
    key, cert = _generate_ssh_key(tmp_path_factory.mktemp("ssh"))

    # Keep the VM console output: on a boot failure it is the only telemetry.
    vm_log = tmp_path_factory.mktemp("vm") / "vm.log"
    log = vm_log.open("wb")
    proc = subprocess.Popen(
        [
            "uv", "run", "mkosi", "vm",
            "--ephemeral=yes",
            "--ssh=always",
            f"--ssh-key={key}",
            f"--ssh-certificate={cert}",
            "--vsock=yes",
            "--register=no",
            "--console=read-only",
            "--machine", MACHINE,
            *FIRSTBOOT_CREDENTIALS,
        ],
        cwd=ROOT,
        stdout=log,
        stderr=subprocess.STDOUT,
            env=_CHILD_ENV,
            start_new_session=True,
        )

    machine = Machine(proc, vm_log, MACHINE)

    def console_tail() -> str:
        try:
            lines = vm_log.read_text(errors="replace").splitlines()
        except OSError as exc:
            return f"(cannot read {vm_log}: {exc})"
        return f"VM console log: {vm_log}\n" + "\n".join(lines[-40:])

    try:
        _wait_for_ssh(machine)
    except Exception as exc:
        proc.terminate()
        try:
            proc.wait(timeout=30)
        except subprocess.TimeoutExpired:
            proc.kill()
        raise RuntimeError(f"{exc}\n{console_tail()}") from None
    finally:
        log.close()

    try:
        yield machine
    finally:
        if proc.poll() is None:
            try:
                machine.ssh("systemctl", "poweroff", timeout=10)
            except (RuntimeError, subprocess.TimeoutExpired):
                pass
            try:
                proc.wait(timeout=20)
            except subprocess.TimeoutExpired:
                proc.terminate()
                try:
                    proc.wait(timeout=10)
                except subprocess.TimeoutExpired:
                    proc.kill()


def _wait_for_ssh(machine: Machine) -> None:
    deadline = time.monotonic() + SSH_TIMEOUT
    while time.monotonic() < deadline:
        try:
            if machine.ssh("true", timeout=20).returncode == 0:
                return
        except RuntimeError:
            pass  # transient: sshd is not up yet
        if machine._proc is not None and machine._proc.poll() is not None:
            raise RuntimeError(
                "VM exited before becoming ssh-accessible "
                f"(exit {machine._proc.returncode})"
            )
        time.sleep(1)
    raise TimeoutError(f"VM did not become ssh-accessible within {SSH_TIMEOUT}s")


@pytest.fixture(scope="module")
def extctl_trust_store(machine: Machine) -> None:
    """One signing key per boot, created before the extctl signing tests.

    `extctl keygen` refuses to clobber /etc/extctl, and regenerating the trust
    store invalidates every already-installed signed extension. Generating it
    once per boot keeps the extctl tests independent of their order.
    """
    result = machine.ssh(
        "sh", "-c",
        "extctl remove smoke-app 2>/dev/null || true; "
        "extctl remove smoke-rm 2>/dev/null || true; "
        "rm -rf /etc/extctl /etc/verity.d/sysext.crt && "
        "extctl keygen && "
        "test -f /etc/extctl/sysext.key && test -f /etc/verity.d/sysext.crt",
    )
    assert result.returncode == 0, (
        "could not create the extctl trust store:\n"
        f"{result.stdout}\n{result.stderr}"
    )
