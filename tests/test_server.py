# SPDX-License-Identifier: GPL-3.0-or-later

"""Server-profile smoke tests.

Skipped unless the built image is a server build (os-release
VARIANT_ID=server). They assert the container-host invariants of the server
profile: firewall on by default, podman wired up (socket, setuid uidmap
helpers, rootless runnable), classic-passwd users (no systemd-homed, no home
partition). See docs/server.md.
"""

from __future__ import annotations

import time

import pytest

pytestmark = pytest.mark.image


@pytest.fixture(scope="module")
def server(machine):
    """Skip everything in this module unless the image is a server build."""
    result = machine.ssh("grep", "VARIANT_ID=", "/etc/os-release")
    if result.returncode != 0 or 'VARIANT_ID="server"' not in result.stdout:
        pytest.skip("built image is not a server build (VARIANT_ID != server)")
    return machine


def test_firewalld_enabled_and_active(server) -> None:
    result = server.ssh("systemctl", "is-enabled", "firewalld")
    assert result.stdout.strip() == "enabled", (
        f"firewalld not enabled: {result.stdout}\n{result.stderr}"
    )
    result = server.ssh("systemctl", "is-active", "firewalld")
    assert result.stdout.strip() == "active", (
        f"firewalld not active: {result.stdout}\n{result.stderr}"
    )


def test_firewalld_public_zone_opens_web_services(server) -> None:
    """The server is a web-app host: ssh/http/https open in the default zone."""
    result = server.ssh("firewall-cmd", "--list-services")
    assert result.returncode == 0, f"firewall-cmd failed: {result.stderr}"
    services = set(result.stdout.split())
    assert {"ssh", "http", "https"} <= services, (
        f"public zone missing web services: {services}"
    )


def test_no_homed_and_no_home_partition(server) -> None:
    result = server.ssh("systemctl", "is-active", "systemd-homed")
    assert result.returncode != 0, "systemd-homed must be inactive on server"

    result = server.ssh("lsblk", "-o", "LABEL", "-n")
    assert result.returncode == 0, f"lsblk failed: {result.stderr}"
    assert "Operator-home" not in result.stdout, (
        "server must have no dedicated home partition"
    )


def test_podman_socket_enabled(server) -> None:
    """The docker-compatible API socket is the compose entry point."""
    result = server.ssh("systemctl", "is-enabled", "podman.socket")
    assert result.stdout.strip() == "enabled", (
        f"podman.socket not enabled: {result.stdout}\n{result.stderr}"
    )
    result = server.ssh("systemctl", "is-active", "podman.socket")
    assert result.stdout.strip() in ("active", "listening"), (
        f"podman.socket not active: {result.stdout}\n{result.stderr}"
    )


def test_uidmap_helpers_setuid(server) -> None:
    """File capabilities don't survive the erofs /usr build; the postinst
    gives newuidmap/newgidmap the classic setuid bit so rootless podman can
    write the container uid/gid maps."""
    result = server.ssh("ls", "-l", "/usr/bin/newuidmap", "/usr/bin/newgidmap")
    assert result.returncode == 0, f"ls failed: {result.stderr}"
    for line in result.stdout.splitlines():
        assert line.startswith("-rwsr-xr-x"), f"helper not setuid: {line}"


def test_rootless_podman_runs(server) -> None:
    """The admin user (provisioned as `smoke`) can run rootless podman."""
    result = server.ssh("loginctl", "enable-linger", "smoke")
    assert result.returncode == 0, f"enable-linger failed: {result.stderr}"

    # Poll for the user manager (and thus a proper podman session) instead of
    # a fixed sleep, which races on a loaded host.
    deadline = time.monotonic() + 30
    result = None
    while time.monotonic() < deadline:
        result = server.ssh("su", "-", "smoke", "-c", "'podman info'")
        if result.returncode == 0 and "rootless: true" in result.stdout:
            break
        time.sleep(2)

    assert result is not None
    assert result.returncode == 0, (
        f"rootless podman info failed: {result.stdout}\n{result.stderr}"
    )
    assert "rootless: true" in result.stdout, (
        f"podman did not run rootless:\n{result.stdout}\n{result.stderr}"
    )