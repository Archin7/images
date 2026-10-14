# SPDX-License-Identifier: GPL-3.0-or-later

"""Shared fixtures for the Operator image smoke tests.

The `machine` fixture boots the built image once in a QEMU VM (ephemeral
first boot, driven non-interactively via firstboot credentials) and exposes
`Machine.ssh()` to run commands in it. Tests share this single boot and
assert against its state, so the whole suite costs one boot instead of one
per test.
"""

from __future__ import annotations

import subprocess
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent

MACHINE = "operator-smoke"

# Credentials that make operator-firstboot run to completion without touching
# the TTY: every setting it can prompt for must be provisioned, plus an admin
# user (see components/operator-firstboot/app/src/main.rs).
FIRSTBOOT_CREDENTIALS = [
    "--credential=firstboot.locale=C",
    "--credential=firstboot.keymap=us",
    "--credential=firstboot.timezone=UTC",
    "--credential=firstboot.hostname=operator-smoke",
    "--credential=firstboot.username=smoke",
    "--credential=passwd.plaintext-password.smoke=smoke-pass-12345",
]

SSH_TIMEOUT = 180


def pytest_addoption(parser: pytest.Parser) -> None:
    parser.addoption(
        "--run-image",
        action="store_true",
        default=False,
        help="run the image smoke tests (boots the built image in a VM)",
    )


def pytest_collection_modifyitems(config: pytest.Config, items: list[pytest.Item]) -> None:
    if config.getoption("--run-image"):
        return
    for item in items:
        if "image" in item.keywords:
            item.add_marker(
                pytest.mark.skip(reason="image smoke tests need --run-image (boots a VM)")
            )


def run_mkosi(args: list[str], *, check: bool = False) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["uv", "run", "mkosi", *args],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=check,
    )


@pytest.fixture(scope="session")
def image() -> Path:
    """The most recently built disk image, or a skip if none has been built."""
    images = sorted(ROOT.glob("mkosi.output/Operator_*_x86-64.raw"))
    if not images:
        pytest.skip("no built image in mkosi.output/ — run `scripts/build` first")
    return images[-1]


class Machine:
    """A running Operator VM reachable via `mkosi ssh`."""

    def __init__(self, proc: subprocess.Popen[bytes]) -> None:
        self._proc = proc

    def ssh(self, *command: str) -> subprocess.CompletedProcess[str]:
        return run_mkosi(
            ["--machine", MACHINE, "ssh", "--", *command],
            check=False,
        )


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
        capture_output=True,
        text=True,
    )
    return key, cert


@pytest.fixture(scope="session")
def machine(tmp_path_factory: pytest.TempPathFactory, image: Path) -> Machine:
    """Boot the image once (ephemeral first boot) and keep it running for the session."""
    key, cert = _generate_ssh_key(tmp_path_factory.mktemp("ssh"))

    # Keep the VM console output instead of discarding it: on a boot failure
    # this log is the only telemetry available.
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
            "--console=headless",
            "--machine", MACHINE,
            *FIRSTBOOT_CREDENTIALS,
        ],
        cwd=ROOT,
        stdout=log,
        stderr=subprocess.STDOUT,
    )

    machine = Machine(proc)

    try:
        _wait_for_ssh(machine)
    except Exception:
        proc.terminate()
        proc.wait(timeout=30)
        print(f"VM console log: {vm_log}", flush=True)
        raise
    finally:
        log.close()

    try:
        yield machine
    finally:
        machine.ssh("systemctl", "poweroff")
        try:
            proc.wait(timeout=60)
        except subprocess.TimeoutExpired:
            proc.terminate()
            proc.wait(timeout=30)


def _wait_for_ssh(machine: Machine) -> None:
    deadline = time.monotonic() + SSH_TIMEOUT
    while time.monotonic() < deadline:
        if machine.ssh("true").returncode == 0:
            return
        if machine._proc.poll() is not None:
            raise RuntimeError(
                f"VM exited before becoming ssh-accessible (exit {machine._proc.returncode})"
            )
        time.sleep(2)
    raise TimeoutError(f"VM did not become ssh-accessible within {SSH_TIMEOUT}s")
