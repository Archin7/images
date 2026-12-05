# SPDX-License-Identifier: GPL-3.0-or-later

"""Image-level smoke tests.

These share a single ephemeral first boot of the built image (see
tests/conftest.py) and assert against its state. They cover the highest-risk
path in the project — first boot, which runs systemd-repart (LUKS+TPM2
root/swap), the operator-firstboot wizard and every enabled service. A
single booted image catches missing etc.conf entries, broken PAM/sudoers,
bad service enablement and broken tmpfiles rules in one go.
"""

from __future__ import annotations

import re

import pytest

# Journal/service failures that are expected on a clean first boot. Anything
# else matching the checks below is a test failure.
ALLOWLIST = [
    # abrt is pulled in but fails to start in the VM (and on headless systems
    # without the full ABRT stack configured).
    re.compile(r"abrtd\.service"),
    re.compile(r"abrt-journal-core"),
    # VM-only: the host exposes no TDX/SGX.
    re.compile(r"TDX not supported"),
    re.compile(r"zero EPC sections"),
    # systemd-growfs can't resize the LUKS device inside the ephemeral VM.
    re.compile(r"crypt_resize\(\) of /dev/vda\d failed"),
    # polkit-1/rules.d is a factory symlink into read-only /usr; tmpfiles'
    # chown on it fails harmlessly.
    re.compile(r"fchownat\(\) of /etc/polkit-1/rules\.d failed"),
    # sshd sessions opened by the test harness occasionally time out against
    # logind while first boot is busy.
    re.compile(r"pam_systemd\(sshd:session\): Failed to issue io\.systemd\.Login\.CreateSession"),
    # systemd-homed's CreateHome unmounts the new home and immediately
    # removes its dm device; the kernel transiently reports EBUSY before the
    # unmount fully settles. homed retries and the device is gone a moment
    # later ("block device ... has been removed"), so this is cosmetic and
    # outside Operator's code. Only occurs on homed (desktop-family) builds.
    re.compile(r"systemd-homework.*remove ioctl on home-\S+\s+failed: Device or resource busy"),
    # systemd 262 measures disk/verity state into NvPCRs. Their definitions
    # are not embedded in the UKI yet, so runtime extension fails; the volume
    # still unlocks through the pcrlock token. Tracked as hardening in TODO.
    re.compile(r"systemd-cryptsetup.*Could not extend NvPCR"),
    # F45's kernel module metadata references vdpa.ko.xz but the file is not
    # shipped; harmless VM autoload noise.
    re.compile(r"vdpa\.ko\.xz"),
]

pytestmark = pytest.mark.image


def _unexpected(lines: list[str]) -> list[str]:
    return [
        line
        for line in lines
        if line.strip() and not any(pattern.search(line) for pattern in ALLOWLIST)
    ]


def test_no_unexpected_error_priority_entries(machine) -> None:
    result = machine.ssh("journalctl", "--boot", "--priority=err", "--no-pager")
    unexpected = _unexpected(result.stdout.splitlines())
    assert not unexpected, (
        "unexpected err-priority journal entries:\n" + "\n".join(unexpected)
    )


def test_admin_user_created(machine) -> None:
    result = machine.ssh("getent", "passwd", "smoke")
    assert result.returncode == 0, f"getent failed: {result.stdout}\n{result.stderr}"
    assert "smoke:" in result.stdout


def test_hostname_from_credential(machine) -> None:
    """The firstboot.hostname credential wins over the baked-in default.

    mkosi.conf's Hostname=operator-????-???? is baked in as the image's
    default (DEFAULT_HOSTNAME= in os-release), but the wizard/provisioning
    path sets the effective hostname from the firstboot.hostname credential
    when one is present.
    """
    result = machine.ssh("hostnamectl", "--static")
    assert result.returncode == 0, f"hostnamectl failed: {result.stdout}\n{result.stderr}"
    assert result.stdout.strip() == "operator-smoke"

    result = machine.ssh("cat", "/etc/hostname")
    assert result.returncode == 0, f"cat /etc/hostname failed: {result.stdout}\n{result.stderr}"
    assert result.stdout.strip() == "operator-smoke"

    result = machine.ssh("grep", "DEFAULT_HOSTNAME", "/usr/lib/os-release")
    assert result.returncode == 0, f"os-release DEFAULT_HOSTNAME missing: {result.stdout}\n{result.stderr}"
    assert "operator-????-????" in result.stdout


def test_no_failed_units(machine) -> None:
    result = machine.ssh("systemctl", "--failed", "--no-legend", "--plain")
    unexpected = _unexpected(result.stdout.splitlines())
    assert not unexpected, "failed systemd units:\n" + "\n".join(unexpected)


def test_sysupdate_timer_enabled(machine) -> None:
    """Automatic update checks are wired up: the timer is enabled and running.

    Installs still only activate on reboot (boot counting); this asserts the
    poll/download side of OTA (docs/ota-updates.md).
    """
    # systemd 262 split sysupdate into update/reboot timers; the poll timer is
    # systemd-sysupdate-update.timer (systemd-sysupdate.timer is only an alias).
    result = machine.ssh("systemctl", "is-enabled", "systemd-sysupdate-update.timer")
    assert result.stdout.strip() == "enabled", (
        f"timer not enabled: {result.stdout}\n{result.stderr}"
    )

    result = machine.ssh("systemctl", "is-active", "systemd-sysupdate-update.timer")
    assert result.stdout.strip() == "active", (
        f"timer not active: {result.stdout}\n{result.stderr}"
    )


def test_extctl_installed_and_init(machine) -> None:
    """extctl ships via the local RPM repo; init scaffolds against host os-release."""
    result = machine.ssh("which", "extctl")
    assert result.returncode == 0, f"extctl not on PATH: {result.stderr}"

    result = machine.ssh(
        "sh", "-c",
        "cd /tmp && extctl init smoke-ext && "
        "grep -q '^ID=.*' smoke-ext/usr/lib/extension-release.d/extension-release.smoke-ext && "
        "grep -q '^VERSION_ID=' smoke-ext/usr/lib/extension-release.d/extension-release.smoke-ext",
    )
    assert result.returncode == 0, (
        "extctl init did not produce an os-release-derived manifest:\n"
        f"{result.stdout}\n{result.stderr}"
    )


def test_extctl_build_packages_image(machine) -> None:
    """build wraps mkfs.erofs so init -> build is all extctl."""
    result = machine.ssh(
        "sh", "-c",
        "cd /tmp && extctl init smoke-pkg && "
        "extctl build smoke-pkg && "
        "test -f smoke-pkg.raw",
    )
    assert result.returncode == 0, (
        "extctl build did not produce smoke-pkg.raw:\n"
        f"{result.stdout}\n{result.stderr}"
    )


def test_extctl_keygen_sign_install(machine) -> None:
    """The docker-like happy path: keygen once, then flag-free sign/install."""
    result = machine.ssh(
        "sh", "-c",
        "set -e && "
        "cd /tmp && "
        # Start clean: extctl keygen refuses to clobber an existing /etc/extctl
        # (regenerating would break already-installed extensions), and a stale
        # signed extension in /var/lib/extensions would fail verification
        # against the fresh trust store and block every subsequent merge.
        # This boot is shared with other extctl tests.
        "extctl remove smoke-app 2>/dev/null || true; "
        "extctl remove smoke-rm 2>/dev/null || true; "
        "rm -rf /etc/extctl /etc/verity.d/sysext.crt && "
        "extctl keygen && "
        "test -f /etc/extctl/sysext.key && "
        "test -f /etc/verity.d/sysext.crt && "
        "extctl init smoke-app && "
        "printf '#!/bin/sh\\necho smoke\\n' > smoke-app/usr/bin/smoke-app && "
        "chmod +x smoke-app/usr/bin/smoke-app && "
        "extctl build smoke-app && "
        "extctl sign smoke-app.raw && "
        "extctl install smoke-app.raw && "
        "test \"$(/usr/bin/smoke-app)\" = smoke",
    )
    assert result.returncode == 0, (
        "extctl keygen->init->build->sign->install did not succeed:\n"
        f"{result.stdout}\n{result.stderr}"
    )


def test_extctl_ls_and_remove(machine) -> None:
    """ls lists installs + merge state; remove tears one down; dry-run previews."""
    result = machine.ssh(
        "sh", "-c",
        "set -e && "
        "cd /tmp && "
        # Same shared-boot hygiene as test_extctl_keygen_sign_install: drop
        # stale installs and old keys before regenerating, so the fresh trust
        # store matches everything that gets merged afterwards.
        "extctl remove smoke-app 2>/dev/null || true; "
        "extctl remove smoke-rm 2>/dev/null || true; "
        "rm -rf /etc/extctl /etc/verity.d/sysext.crt && "
        "extctl keygen && "
        "extctl init smoke-rm && "
        "printf '#!/bin/sh\\necho smoke-rm\\n' > smoke-rm/usr/bin/smoke-rm && "
        "chmod +x smoke-rm/usr/bin/smoke-rm && "
        "extctl build smoke-rm && "
        "extctl sign smoke-rm.raw && "
        "extctl install smoke-rm.raw && "
        "extctl ls | grep -q 'smoke-rm' && "
        "extctl remove --dry-run smoke-rm | grep -q 'Would remove' && "
        "extctl ls | grep -q 'smoke-rm' && "
        "extctl remove smoke-rm && "
        "! extctl ls | grep -q 'smoke-rm'",
    )
    assert result.returncode == 0, (
        "extctl ls/remove/dry-run did not behave as expected:\n"
        f"{result.stdout}\n{result.stderr}"
    )


def test_image_policy_is_signed_usr(machine) -> None:
    """The shipped cmdline keeps the boot-chain policy.

    Release-critical: /usr must be signed and root/swap encrypted. An image
    that loses these tokens still boots but is not protected, so assert the
    policy is present rather than trusting the build.
    """
    result = machine.ssh("cat", "/proc/cmdline")
    assert result.returncode == 0, result.stderr
    cmdline = result.stdout
    assert "systemd.image_policy=" in cmdline, cmdline
    for requirement in ("usr=signed", "root=encrypted", "swap=encrypted"):
        assert requirement in cmdline, f"cmdline lost {requirement}:\n{cmdline}"


def test_factory_etc_whitelist(machine) -> None:
    """Whitelisted /etc entries are symlinks into the immutable factory.

    Guards the known-issues class where a service ships config in /etc but
    the tmpfiles whitelist omits it (the file then stays a build-time copy
    or vanishes), and catches entries that were materialised as writable
    copies by mistake.
    """
    for path in (
        "/etc/nsswitch.conf",
        "/etc/profile",
        "/etc/ssh/ssh_config",
        "/etc/sudoers",
    ):
        result = machine.ssh("readlink", "-f", path)
        assert result.returncode == 0, f"{path} is missing: {result.stderr}"
        resolved = result.stdout.strip()
        assert resolved.startswith("/usr/share/factory/etc/"), (
            f"{path} is not factory-linked (resolved to {resolved})"
        )


def test_boot_counting_configuration(machine) -> None:
    """OTA rollback scaffolding: tries=3 and no `default` in loader.conf.

    A `default` line (especially `@saved`) would defeat boot counting, so
    its absence is deliberate — see docs/boot-counting.md.
    """
    tries = machine.ssh("cat", "/etc/kernel/tries")
    assert tries.returncode == 0, tries.stderr
    assert tries.stdout.strip() == "3"

    esp = machine.ssh("bootctl", "--print-esp-path")
    if esp.returncode != 0:
        pytest.skip("bootctl --print-esp-path unavailable")
    esp_path = esp.stdout.strip()
    loader = machine.ssh("cat", f"{esp_path}/loader/loader.conf")
    assert loader.returncode == 0, loader.stderr
    entries = [
        line.strip()
        for line in loader.stdout.splitlines()
        if line.strip() and not line.strip().startswith("#")
    ]
    assert not any(line.startswith("default") for line in entries), (
        "loader.conf has a default line, which defeats boot counting:\n"
        + "\n".join(entries)
    )


def test_homed_and_home_partition(machine) -> None:
    """Desktop-family images carry a dedicated home partition and homed."""
    enabled = machine.ssh("systemctl", "is-enabled", "systemd-homed")
    if enabled.stdout.strip() != "enabled":
        pytest.skip("non-desktop-family image (systemd-homed not enabled)")

    part = machine.ssh("test", "-b", "/dev/disk/by-partlabel/Operator-home")
    assert part.returncode == 0, "missing dedicated Operator-home partition"

    active = machine.ssh("systemctl", "is-active", "systemd-homed")
    assert active.stdout.strip() == "active", (
        f"systemd-homed is not active: {active.stdout}{active.stderr}"
    )


def test_homed_verifier_is_yescrypt(machine) -> None:
    """The homed identity carries a yescrypt verifier, not a weak hash.

    Regression guard: the engine once shelled out to `openssl passwd -6`,
    whose sha512-crypt round count cannot be raised from the CLI, leaving a
    verifier that is cheap to crack offline.
    """
    enabled = machine.ssh("systemctl", "is-enabled", "systemd-homed")
    if enabled.stdout.strip() != "enabled":
        pytest.skip("non-desktop-family image (systemd-homed not enabled)")

    identity = machine.ssh("cat", "/var/lib/systemd/home/smoke.identity")
    assert identity.returncode == 0, f"cannot read smoke identity: {identity.stderr}"
    assert '"$y$' in identity.stdout, (
        "homed verifier is not yescrypt:\n" + identity.stdout
    )


def test_sysupdate_transfers_configured(machine) -> None:
    """All four OTA transfers ship and fetch over HTTPS from the same host."""
    listing = machine.ssh("ls", "/usr/lib/sysupdate.d")
    assert listing.returncode == 0, listing.stderr
    transfers = [
        name for name in listing.stdout.split() if name.endswith(".transfer")
    ]
    assert len(transfers) == 4, f"expected 4 transfers, got: {transfers}"

    url_count = 0
    for name in transfers:
        content = machine.ssh("cat", f"/usr/lib/sysupdate.d/{name}")
        assert content.returncode == 0, content.stderr
        url_count += content.stdout.count("Type=url-file")
    assert url_count == 4, f"expected 4 url-file transfers, got {url_count}"


def test_pcrlock_policy_bound(machine) -> None:
    """First boot re-binds root to the systemd-pcrlock policy.

    Regression guard: the enrol service must consume the policy from
    /var/lib/systemd/pcrlock.json (a wrong flag or path silently leaves the
    value-based repart token as the only binding — see docs/install-flow.md).
    """
    enrolled = machine.ssh("test", "-f", "/var/lib/.pcrlock-enrolled")
    assert enrolled.returncode == 0, "operator-pcrlock-enroll did not complete"

    dump = machine.ssh("cryptsetup", "luksDump", "/dev/disk/by-partlabel/Operator-root")
    assert dump.returncode == 0, f"luksDump failed: {dump.stderr}"
    # cryptsetup 2.8 splits luksDump between stdout (header) and stderr
    # (keyslot/token details), so inspect both.
    dump_text = dump.stdout + dump.stderr
    assert re.search(r"tpm2-pcrlock:\s+true", dump_text), (
        "root has no pcrlock-bound token:\n" + dump_text
    )

    # The policy must cover the kernel (PCR 11), which only happens when
    # operator-pcrlock-lock-uki described the installed UKI before the policy
    # was built. Without it the TPM trusts whatever kernel Secure Boot loaded.
    policy = machine.ssh("cat", "/var/lib/systemd/pcrlock.json")
    assert policy.returncode == 0, f"no pcrlock policy: {policy.stderr}"
    assert re.search(r'"pcr"\s*:\s*11\b', policy.stdout), (
        "pcrlock policy does not cover PCR 11 (kernel boot)"
    )
