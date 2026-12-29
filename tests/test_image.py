# SPDX-License-Identifier: GPL-3.0-or-later
"""Image-level smoke tests.

These share a single ephemeral first boot of the built image (see
tests/conftest.py) and assert against its state. They cover the highest-risk
path in the project - first boot, which runs systemd-repart (LUKS+TPM2
root/swap), the operator-firstboot wizard and every enabled service.

Each test asserts a mechanism (a service is active, a credential was applied,
a password verifies, a token is bound), not that a file exists or that the
configuration which produced it is still spelled the same way.
"""

from __future__ import annotations

import base64
import ctypes
import hashlib
import json
import re
import shlex
import time
from pathlib import Path

import pytest

from smokeenv import (
    ADMIN_PASSWORD,
    ADMIN_USER,
    HOSTNAME,
    ROOT,
    capability_skip,
    is_pcrlock_token,
    pcrlock_enrollment_problems,
    run_host,
)

# Journal/service failures that are expected on a clean first boot. Anything
# else matching the checks below is a test failure. Keep every pattern
# anchored to the message a real boot produces: a bare unit or module name
# swallows unrelated failures in the same subsystem.
JOURNAL_ALLOW = [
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
    # F45's kernel module metadata references vdpa.ko.xz but the file is not
    # shipped; harmless VM autoload noise.
    re.compile(r"vdpa\.ko\.xz"),
    # nspawn backend noise: no securityfs/BPF-LSM in the container, no
    # real-time scheduling permission, homed cannot allocate a user
    # namespace, and greetd (no seat) crashes without a coredump. Anchored
    # to the container messages; none of these occur in the VM.
    re.compile(r"bpf-lsm support not available"),
    re.compile(r"Failed to make ourselves RT"),
    re.compile(r"Failed to allocate user namespace"),
    re.compile(r"terminated abnormally without generating a coredump"),
]

# Units that may legitimately be failed in the smoke VM. This is a unit-name
# set, not a regex list: the journal allowlist must not silently excuse a
# failed unit.
FAILED_UNIT_ALLOW = {"abrtd.service"}

# Shipped by the desktop component only. Presence means the image claims to be
# desktop-family, so systemd-homed must be enabled and active; absence means a
# base image where the homed tests do not apply.
DESKTOP_PRESET = "/usr/lib/systemd/system-preset/05-operator-desktop.preset"

pytestmark = pytest.mark.image


def _unexpected(lines: list[str]) -> list[str]:
    return [
        line
        for line in lines
        if line.strip() and not any(pattern.search(line) for pattern in JOURNAL_ALLOW)
    ]


def _is_desktop_image(machine) -> bool:
    return machine.ssh("test", "-f", DESKTOP_PRESET).returncode == 0


PCRLOCK_DESCRIPTIONS = "/var/lib/pcrlock.d/650-uki.pcrlock.d"
ESP_UKI_DIR = "/boot/EFI/Linux"


def _esp_ukis(machine) -> list[str]:
    """Absolute paths of the UKIs installed on the ESP."""
    result = machine.ssh("find", ESP_UKI_DIR, "-name", "*.efi", "-type", "f")
    assert result.returncode == 0, f"cannot list {ESP_UKI_DIR}: {result.stderr}"
    return [line.strip() for line in result.stdout.splitlines() if line.strip()]


def _predicted_values(output: str, pcr: int) -> list[str]:
    """The sha256 values `systemd-pcrlock predict` reports for one PCR."""
    marker = f"Results for PCR {pcr} ("
    if marker not in output:
        return []
    block = output.split(marker, 1)[1].split("Results for PCR ", 1)[0]
    return re.findall(r"sha256: ([0-9a-f]{64})", block)


def _tokens(machine, part: str) -> dict[int, dict]:
    """Every LUKS2 token of one Operator volume, keyed by token id.

    `cryptsetup token export` is the authoritative view: `luksDump` prints the
    token type, but only the exported JSON records the pcrlock binding.
    """
    script = (
        "for i in 0 1 2 3 4 5 6 7; do "
        'echo "@@ token $i"; '
        'cryptsetup token export --token-id "$i" '
        f"/dev/disk/by-partlabel/{part} 2>/dev/null || echo '@@ absent'; "
        "done"
    )
    result = machine.ssh(script)
    tokens: dict[int, dict] = {}
    for section in result.stdout.split("@@ token ")[1:]:
        header, _, body = section.partition("\n")
        if body.strip().startswith("@@ absent") or not body.strip():
            continue
        tokens[int(header.strip())] = json.loads(body.strip())
    return tokens


def _is_pcrlock(token: dict) -> bool:
    """A systemd-tpm2 token that unseals through the pcrlock NV index.

    Delegates to smokeenv so only the explicit flag counts; a key-presence
    fallback would misclassify the neighbouring NV-policy field.
    """
    return is_pcrlock_token(token)


def test_no_unexpected_error_priority_entries(machine) -> None:
    result = machine.ssh("journalctl", "--boot", "--priority=err", "--no-pager")
    assert result.returncode == 0, f"journalctl failed: {result.stderr}"
    unexpected = _unexpected(result.stdout.splitlines())
    assert not unexpected, (
        "unexpected err-priority journal entries:\n" + "\n".join(unexpected)
    )


def test_no_failed_units(machine) -> None:
    result = machine.ssh("systemctl", "--failed", "--no-legend", "--plain")
    assert result.returncode == 0, f"systemctl --failed failed: {result.stderr}"
    units = [line.split()[0] for line in result.stdout.splitlines() if line.strip()]
    unexpected = [unit for unit in units if unit not in FAILED_UNIT_ALLOW]
    assert not unexpected, "failed systemd units:\n" + "\n".join(unexpected)


def test_admin_user_created(machine) -> None:
    """The wizard created a usable admin account, not just a passwd entry."""
    result = machine.ssh("getent", "passwd", ADMIN_USER)
    assert result.returncode == 0, (
        f"getent passwd {ADMIN_USER} failed: {result.stdout}\n{result.stderr}"
    )
    fields = result.stdout.strip().split(":")
    assert len(fields) == 7, f"malformed passwd entry: {result.stdout!r}"
    uid = int(fields[2])
    # systemd-homed allocates from its own range (60 000+), so "not a system
    # account" is the property to assert, not the classic 1000-59999 band.
    assert uid >= 1000 and uid != 65534, f"{ADMIN_USER} has an implausible uid: {uid}"
    home = fields[5]
    assert home == f"/home/{ADMIN_USER}", f"unexpected home directory: {home}"
    exists = machine.ssh("test", "-d", home)
    assert exists.returncode == 0, (
        f"{home} does not exist (homed home inactive or never created)"
    )

    groups = machine.ssh("id", "-nG", ADMIN_USER)
    assert groups.returncode == 0, groups.stderr
    assert "wheel" in groups.stdout.split(), (
        f"{ADMIN_USER} is not in wheel: {groups.stdout}"
    )

    # The sudoers rule is what makes the account an admin. `sudo -l -U` reads
    # it as root, so it needs no password and no TTY.
    sudo = machine.ssh("sudo", "-l", "-U", ADMIN_USER)
    assert sudo.returncode == 0, (
        f"sudo -l -U {ADMIN_USER} failed: {sudo.stdout}\n{sudo.stderr}"
    )
    assert "may run the following" in sudo.stdout, (
        f"{ADMIN_USER} has no sudo privileges:\n{sudo.stdout}"
    )


def test_hostname_from_credential(machine) -> None:
    """The firstboot.hostname credential wins over the baked-in default.

    mkosi.conf's Hostname=operator-????-???? is baked in as the image's
    default (DEFAULT_HOSTNAME= in os-release), but the wizard/provisioning
    path sets the effective hostname from the firstboot.hostname credential
    when one is present.
    """
    result = machine.ssh("hostnamectl", "--static")
    assert result.returncode == 0, f"hostnamectl failed: {result.stdout}\n{result.stderr}"
    assert result.stdout.strip() == HOSTNAME

    result = machine.ssh("cat", "/etc/hostname")
    assert result.returncode == 0, f"cat /etc/hostname failed: {result.stdout}\n{result.stderr}"
    assert result.stdout.strip() == HOSTNAME

    # The control: the baked-in default is still the placeholder, so the
    # assertion above proves the credential changed it rather than the image
    # shipping the test hostname.
    result = machine.ssh("grep", "DEFAULT_HOSTNAME", "/usr/lib/os-release")
    assert result.returncode == 0, f"os-release DEFAULT_HOSTNAME missing: {result.stdout}\n{result.stderr}"
    assert "operator-????-????" in result.stdout


def test_hostnamectl_shows_image_version(machine) -> None:
    """hostnamectl reports the image id, version and CPE of the running build.

    The fleet question "is this device on the latest update?" is answered from
    the OS Image / OS Image Version / CPE OS Name lines, which hostnamed reads
    from IMAGE_ID / IMAGE_VERSION / CPE_NAME in os-release. The image version
    is the build's mkosi.bump timestamp, so it changes with every build and
    sysupdate.
    """
    os_release = _os_release(machine)
    assert os_release["ID"] == "operator"
    assert os_release["IMAGE_ID"]
    assert os_release["IMAGE_VERSION"] == os_release["VERSION_ID"]

    result = machine.ssh("hostnamectl")
    assert result.returncode == 0, f"hostnamectl failed: {result.stdout}\n{result.stderr}"
    shown = {}
    for line in result.stdout.splitlines():
        label, sep, value = line.partition(": ")
        if sep:
            shown[label.strip()] = value.strip()
    assert shown["OS Image"] == os_release["IMAGE_ID"]
    assert shown["OS Image Version"] == os_release["IMAGE_VERSION"]
    assert shown["CPE OS Name"] == os_release["CPE_NAME"]


def test_firstboot_settings_applied(machine) -> None:
    """Every firstboot credential was applied, not only the hostname."""
    locale = machine.ssh("cat", "/etc/locale.conf")
    assert locale.returncode == 0, f"locale.conf missing: {locale.stderr}"
    assert locale.stdout.strip() == "LANG=C", f"locale.conf: {locale.stdout!r}"

    keymap = machine.ssh("cat", "/etc/vconsole.conf")
    assert keymap.returncode == 0, f"vconsole.conf missing: {keymap.stderr}"
    assert keymap.stdout.strip() == "KEYMAP=us", f"vconsole.conf: {keymap.stdout!r}"

    localtime = machine.ssh("readlink", "/etc/localtime")
    assert localtime.returncode == 0, (
        f"/etc/localtime is not a symlink: {localtime.stderr}"
    )
    assert localtime.stdout.strip() == "/usr/share/zoneinfo/UTC", (
        f"/etc/localtime -> {localtime.stdout!r}"
    )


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

    if getattr(machine, "backend", "vm") == "nspawn":
        # systemd-sysupdate-update.timer carries
        # ConditionVirtualization=!container, so it never activates in a
        # container; the enablement assert above is the portable half.
        return

    result = machine.ssh("systemctl", "is-active", "systemd-sysupdate-update.timer")
    assert result.stdout.strip() == "active", (
        f"timer not active: {result.stdout}\n{result.stderr}"
    )


def test_coredump_captures_crash(machine) -> None:
    """Local crash collection works end to end, not just enabled.

    systemd 262's manager (`systemd-coredumpd.service`) upholds the
    register unit that points `kernel.core_pattern` at it. Assert
    that chain (enabled, active, pattern), then crash a throwaway
    shell and require `coredumpctl` to find the dump. It must run
    after the journal-error assertions in the same session (collection
    skips it otherwise): a deliberate crash legitimately logs at error
    priority. The dump is removed again afterwards.
    """
    result = machine.ssh("systemctl", "is-enabled", "systemd-coredumpd.service")
    assert result.stdout.strip() == "enabled", (
        f"coredump manager not enabled: {result.stdout}\n{result.stderr}"
    )

    if getattr(machine, "backend", "vm") == "nspawn":
        # systemd-coredumpd is ConditionVirtualization=!container and the
        # container shares the host kernel core_pattern, so only the
        # enablement and config halves can run here; crash capture
        # stays with the VM backend.
        config = machine.ssh("systemd-analyze", "cat-config", "systemd/coredump.conf")
        assert config.returncode == 0, f"coredump config unreadable: {config.stderr}"
        for setting in ("Storage=external", "Compress=yes", "MaxUse=2G"):
            assert setting in config.stdout, f"{setting} missing from effective config:\n{config.stdout}"
        pytest.skip("coredump crash capture requires the VM backend")

    for unit in ("systemd-coredumpd.service", "systemd-coredump-register.service"):
        result = machine.ssh("systemctl", "is-active", unit)
        assert result.stdout.strip() == "active", (
            f"{unit} not active: {result.stdout}\n{result.stderr}"
        )

    pattern = machine.ssh("cat", "/proc/sys/kernel/core_pattern")
    assert pattern.returncode == 0, pattern.stderr
    assert "coredumpd/kernel" in pattern.stdout, pattern.stdout

    config = machine.ssh("systemd-analyze", "cat-config", "systemd/coredump.conf")
    assert config.returncode == 0, f"coredump config unreadable: {config.stderr}"
    for setting in ("Storage=external", "Compress=yes", "MaxUse=2G"):
        assert setting in config.stdout, f"{setting} missing from effective config:\n{config.stdout}"

    crashed = machine.ssh("sh", "-c", "ulimit -c unlimited; kill -SEGV $$")
    assert crashed.returncode != 0, "throwaway shell did not crash"

    listing = ""
    deadline = time.monotonic() + 30
    while time.monotonic() < deadline:
        result = machine.ssh("coredumpctl", "list", "--no-legend")
        listing = result.stdout
        if listing.strip():
            break
        time.sleep(1)
    assert listing.strip(), "coredumpctl list stayed empty after a deliberate crash"

    info = machine.ssh("coredumpctl", "info")
    assert info.returncode == 0, f"coredumpctl info failed: {info.stderr}"

    removed = machine.ssh("find", "/var/lib/systemd/coredump", "-name", "core.*", "-delete")
    assert "SIGSEGV" in info.stdout or "Signal: 11" in info.stdout, info.stdout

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


@pytest.mark.vm_only
def test_extctl_keygen_sign_install(machine, extctl_trust_store) -> None:
    """The docker-like happy path: keygen once, then flag-free sign/install."""
    result = machine.ssh(
        "sh", "-c",
        "set -e && cd /tmp && "
        "extctl remove smoke-app 2>/dev/null || true; "
        "extctl remove smoke-rm 2>/dev/null || true; "
        "extctl init smoke-app && "
        "printf '#!/bin/sh\\necho smoke\\n' > smoke-app/usr/bin/smoke-app && "
        "chmod +x smoke-app/usr/bin/smoke-app && "
        "extctl build smoke-app && "
        "extctl sign smoke-app.raw && "
        "extctl install smoke-app.raw && "
        "test \"$(/usr/bin/smoke-app)\" = smoke",
    )
    assert result.returncode == 0, (
        "extctl init->build->sign->install did not succeed:\n"
        f"{result.stdout}\n{result.stderr}"
    )


@pytest.mark.vm_only
def test_extctl_ls_and_remove(machine, extctl_trust_store) -> None:
    """ls lists installs + merge state; remove tears one down; dry-run previews."""
    result = machine.ssh(
        "sh", "-c",
        "set -e && cd /tmp && "
        "extctl remove smoke-app 2>/dev/null || true; "
        "extctl remove smoke-rm 2>/dev/null || true; "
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


@pytest.mark.vm_only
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

    A `default` line (especially `@saved`) would defeat boot counting, so its
    absence is deliberate - see docs/boot-counting.md.
    """
    tries = machine.ssh("cat", "/etc/kernel/tries")
    assert tries.returncode == 0, tries.stderr
    assert tries.stdout.strip() == "3"

    esp = machine.ssh("bootctl", "--print-esp-path")
    # A missing bootctl would otherwise skip this half of the test and leave
    # the suite green without checking boot counting at all.
    assert esp.returncode == 0, f"bootctl --print-esp-path failed: {esp.stderr}"
    esp_path = esp.stdout.strip()
    loader = machine.ssh("cat", f"{esp_path}/loader/loader.conf")
    assert loader.returncode == 0, (
        f"cannot read {esp_path}/loader/loader.conf: {loader.stderr}"
    )
    entries = [
        line.strip()
        for line in loader.stdout.splitlines()
        if line.strip() and not line.strip().startswith("#")
    ]
    assert not any(line.startswith("default") for line in entries), (
        "loader.conf has a default line, which defeats boot counting:\n"
        + "\n".join(entries)
    )


def _ini(text: str) -> dict[str, dict[str, str]]:
    sections: dict[str, dict[str, str]] = {}
    current = None
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("[") and line.endswith("]"):
            current = line[1:-1]
            sections.setdefault(current, {})
        elif current is not None and "=" in line:
            key, value = line.split("=", 1)
            sections[current][key.strip()] = value.strip()
    return sections


SYSUPDATE_DEFINITIONS = "/usr/lib/sysupdate.d"
IMPORT_PUBRING = "/usr/lib/systemd/import-pubring.pgp"

# Where a transfer may fetch from: the production server over HTTPS, or - on a
# devel build - the qemu host gateway that updates/serve.py listens on.
SOURCE_URL = re.compile(r"^(?:https://[^/]+/|http://10\.0\.2\.2:\d+/)$")

# systemd-sysupdate logs a transfer file it cannot use and carries on with exit
# status 0, so a typo in the shipped config is only visible in its output.
PARSE_DIAGNOSTIC = re.compile(
    r"Failed to parse|Invalid argument|Unknown key|Unknown section|ignoring"
)

# A transfer systemd must reject: Type= takes an enum and an unknown value is
# reported (an unknown key is only warned about, and never fails an update).
MALFORMED_TRANSFER = """\
[Transfer]
ProtectVersion=%A

[Source]
Type=not-a-resource-type
Path=/tmp/sysupdate-malformed/source
MatchPattern=%M_@v_%a.efi

[Target]
Type=regular-file
Path=/tmp/sysupdate-malformed/target
MatchPattern=%M_@v_%a.efi
"""


def _sysupdate(machine) -> str:
    """Absolute path of systemd-sysupdate, which systemd installs outside $PATH."""
    found = machine.ssh("command", "-v", "systemd-sysupdate")
    if found.returncode == 0 and found.stdout.strip():
        return found.stdout.strip()
    if machine.ssh("test", "-x", "/usr/lib/systemd/systemd-sysupdate").returncode == 0:
        return "/usr/lib/systemd/systemd-sysupdate"
    raise AssertionError(
        "systemd-sysupdate is not installed, so the shipped OTA transfers and "
        "the enabled timer can never act"
    )


def _os_release(machine) -> dict[str, str]:
    result = machine.ssh("cat", "/usr/lib/os-release")
    assert result.returncode == 0, f"cannot read /usr/lib/os-release: {result.stderr}"
    fields = {}
    for line in result.stdout.splitlines():
        if "=" in line and not line.startswith("#"):
            key, value = line.split("=", 1)
            fields[key] = value.strip().strip('"')
    return fields


def _boot_entry(machine) -> tuple[str, str]:
    """Version and architecture of the running version's boot-counted UKI."""
    version = _os_release(machine)["VERSION_ID"]
    listing = machine.ssh("ls", "/boot/EFI/Linux")
    if listing.returncode != 0:
        # nspawn dissects the ESP at /efi instead of /boot.
        listing = machine.ssh("ls", "/efi/EFI/Linux")
    assert listing.returncode == 0, (
        f"cannot list the ESP UKI directory: {listing.stderr}"
    )
    for name in sorted(listing.stdout.split()):
        match = re.fullmatch(r"Operator_([^_]+)_([^+]+)\+[^/]*\.efi", name)
        if match and match.group(1) == version:
            return match.group(1), match.group(2)
    raise AssertionError(
        f"the ESP has no boot-counted entry for {version}: "
        f"{listing.stdout!r}"
    )


def _output(result) -> str:
    return result.stdout + result.stderr


def _push(machine, path: str, data: bytes) -> None:
    """Write a small host file into the guest without an ssh file-copy path.

    The command travels as one argv token: mkosi ssh joins its arguments and the
    guest's shell parses the result, so a script with spaces would lose its
    quoting on the way.
    """
    encoded = base64.b64encode(data).decode()
    script = f"mkdir -p $(dirname {path}) && printf %s {encoded} | base64 -d > {path}"
    result = machine.ssh("sh -c " + shlex.quote(script))
    assert result.returncode == 0, f"cannot write {path}: {result.stderr}"


def test_sysupdate_transfers_configured(machine) -> None:
    """The four OTA transfers agree on one source and carry usable settings.

    Counting the files would restate the config. What each transfer must get
    right to ever update anything is its source, its target and its match
    pattern; systemd-sysupdate's own verdict on the files is asserted in
    test_sysupdate_definitions_parse.
    """
    listing = machine.ssh("ls", SYSUPDATE_DEFINITIONS)
    assert listing.returncode == 0, listing.stderr
    transfers = sorted(
        name for name in listing.stdout.split() if name.endswith(".transfer")
    )
    assert len(transfers) == 4, f"expected 4 transfers, got: {transfers}"

    urls = set()
    partition_targets = 0
    boot_counter = None
    for name in transfers:
        content = machine.ssh("cat", f"{SYSUPDATE_DEFINITIONS}/{name}")
        assert content.returncode == 0, content.stderr
        sections = _ini(content.stdout)
        source = sections.get("Source", {})
        target = sections.get("Target", {})
        transfer = sections.get("Transfer", {})
        assert transfer.get("ProtectVersion") == "%A", (
            f"{name}: the running version is not protected: {transfer}"
        )
        assert source.get("Type") == "url-file", (
            f"{name}: Source is not url-file: {source}"
        )
        url = source.get("Path", "")
        assert SOURCE_URL.match(url), (
            f"{name}: Source.Path is neither the production server nor the dev "
            f"gateway: {url!r}"
        )
        urls.add(url)
        assert source.get("MatchPattern"), f"{name}: no Source.MatchPattern"
        assert target.get("Path"), f"{name}: no Target.Path"
        assert target.get("MatchPattern"), f"{name}: no Target.MatchPattern"
        if target.get("Type") == "partition":
            partition_targets += 1
            assert target.get("ReadOnly") == "1", (
                f"{name}: the target partition is writable: {target}"
            )
        else:
            boot_counter = target
    assert len(urls) == 1, f"transfers fetch from different origins: {sorted(urls)}"
    assert partition_targets == 3, (
        "expected usr, usr-verity and usr-verity-sig partition targets, got "
        f"{partition_targets} of {len(transfers)}"
    )
    # The UKI is the entry point: boot counted, and only two versions kept.
    assert boot_counter is not None, "no regular-file (UKI) transfer"
    assert boot_counter.get("TriesLeft") == "3", boot_counter
    assert boot_counter.get("TriesDone") == "0", boot_counter
    assert boot_counter.get("InstancesMax") == "2", boot_counter


@pytest.mark.vm_only
def test_sysupdate_definitions_parse(machine) -> None:
    """systemd-sysupdate itself loads the shipped transfers and resolves them.

    --offline keeps the updater to what is installed, so this needs no server
    and no network: it is systemd's verdict on the four files in
    /usr/lib/sysupdate.d. A broken transfer is logged and skipped with exit
    status 0, which is why the output is checked for diagnostics and not only
    the exit status: a typo would otherwise never update and never fail.
    """
    version = _os_release(machine)["VERSION_ID"]
    binary = _sysupdate(machine)

    result = machine.ssh(binary, "list", "--offline", "--json=short")
    output = _output(result)
    assert result.returncode == 0, f"systemd-sysupdate could not run:\n{output}"
    assert not PARSE_DIAGNOSTIC.search(output), (
        "systemd-sysupdate reported a problem with the shipped transfers:\n" + output
    )
    payload = [line for line in result.stdout.splitlines() if line.startswith("{")]
    assert payload, f"systemd-sysupdate produced no version listing:\n{output}"
    listed = json.loads(payload[-1])
    assert listed.get("current") == version, (
        f"systemd-sysupdate resolved version {listed.get('current')!r} while the "
        f"image runs {version}"
    )
    assert version in listed.get("all", []), listed

    # Per-resource resolution: the three partitions an update writes into are
    # found by label and carry the UUIDs of the running version.
    detail = machine.ssh(binary, "list", "--offline", version)
    detail_output = _output(detail)
    assert detail.returncode == 0, f"cannot list {version}:\n{detail_output}"
    assert not PARSE_DIAGNOSTIC.search(detail_output), detail_output
    resolved = [
        line.split()
        for line in detail.stdout.splitlines()
        if line.strip().startswith("partition ")
    ]
    assert len(resolved) == 3, (
        f"systemd-sysupdate resolved {len(resolved)} of 3 partition targets:\n"
        + detail_output
    )
    on_disk = machine.ssh("lsblk", "-P", "-o", "PARTLABEL,PARTUUID")
    assert on_disk.returncode == 0, on_disk.stderr
    uuid_by_label = {}
    for line in on_disk.stdout.splitlines():
        fields = dict(re.findall(r'(\w+)="([^"]*)"', line))
        uuid_by_label[fields.get("PARTLABEL", "")] = fields.get("PARTUUID", "")
    expected = {
        uuid_by_label[f"Operator_{version}_verity_sig"],
        uuid_by_label[f"Operator_{version}_verity"],
        uuid_by_label[f"Operator_{version}"],
    }
    reported = {row[2] for row in resolved}
    assert reported == expected, (
        "systemd-sysupdate resolved partitions other than the ones the running "
        f"version owns: {sorted(reported)} != {sorted(expected)}"
    )


def test_sysupdate_reports_malformed_transfer(machine) -> None:
    """A broken transfer really is flagged, so the clean run means something.

    Negative control for test_sysupdate_definitions_parse: a copy of the
    shipped transfers plus one malformed file must produce a diagnostic naming
    that file. The exit status stays 0 (systemd skips what it cannot parse),
    which is exactly why the suite asserts on the output.
    """
    binary = _sysupdate(machine)
    scratch = "/tmp/sysupdate-malformed"
    script = (
        f"rm -rf {scratch} && mkdir -p {scratch} && "
        f"cp {SYSUPDATE_DEFINITIONS}/*.transfer {scratch}/ && "
        f"cat > {scratch}/99-broken.transfer <<'EOF'\n{MALFORMED_TRANSFER}EOF"
    )
    staged = machine.ssh("sh -c " + shlex.quote(script))
    assert staged.returncode == 0, staged.stderr

    broken = machine.ssh(binary, f"--definitions={scratch}", "list", "--offline")
    broken_output = _output(broken)
    assert PARSE_DIAGNOSTIC.search(broken_output), (
        "systemd-sysupdate accepted a malformed transfer without reporting it, "
        "so a typo in the shipped config would go unnoticed:\n" + broken_output
    )
    assert "99-broken.transfer" in broken_output, (
        "the diagnostic does not name the broken transfer:\n" + broken_output
    )

    machine.ssh("rm", "-f", f"{scratch}/99-broken.transfer")
    control = machine.ssh(binary, f"--definitions={scratch}", "list", "--offline")
    assert not PARSE_DIAGNOSTIC.search(_output(control)), (
        "the copied shipped transfers do not pass cleanly:\n" + _output(control)
    )


def test_shipped_update_manifest_trust_chain(machine, tmp_path) -> None:
    """The image's update keyring accepts a real manifest, not a tampered one.

    The manifest is produced and signed by updates/sign.py - the code behind
    `make sign-updates` - and verified in the guest with gpgv against the
    keyring baked into the image, which is the trust anchor an OTA update
    relies on. One digest is then altered and the signature left in place, so
    the same check must fail: a valid signature over different bytes cannot
    pass.
    """
    if machine.ssh("test", "-f", IMPORT_PUBRING).returncode != 0:
        capability_skip(f"{IMPORT_PUBRING} is not shipped in this image")
    dev_pubring = (
        Path(ROOT)
        / "mkosi.profiles/devel/mkosi.extra/usr/lib/systemd/import-pubring.pgp"
    )
    guest = machine.ssh("sha256sum", IMPORT_PUBRING)
    assert guest.returncode == 0, guest.stderr
    if guest.stdout.split()[0] != hashlib.sha256(dev_pubring.read_bytes()).hexdigest():
        capability_skip(
            "the image was built with a different update keyring than this "
            "checkout's dev update key"
        )

    version, arch = _boot_entry(machine)
    uuid = "0123456789abcdef0123456789abcdef"
    source = tmp_path / "update"
    source.mkdir()
    for name in (
        f"Operator_{version}_{arch}.usr-{arch}-verity-sig.{uuid}.raw",
        f"Operator_{version}_{arch}.usr-{arch}-verity.{uuid}.raw",
        f"Operator_{version}_{arch}.usr-{arch}.{uuid}.raw",
        f"Operator_{version}_{arch}.efi",
    ):
        (source / name).write_bytes(b"operator update artifact\n")

    signed = run_host(
        "uv", "run", "python", "updates/sign.py", "--dir", str(source), timeout=120
    )
    if signed.returncode != 0:
        capability_skip(
            "the dev update-signing key is unavailable in this checkout "
            f"(`make update-key`): {signed.stderr.strip()}"
        )

    guest_dir = "/tmp/sysupdate-manifest"
    manifest = (source / "SHA256SUMS").read_bytes()
    _push(machine, f"{guest_dir}/SHA256SUMS", manifest)
    _push(machine, f"{guest_dir}/SHA256SUMS.gpg", (source / "SHA256SUMS.gpg").read_bytes())

    verify = machine.ssh(
        "gpgv", "--keyring", IMPORT_PUBRING,
        f"{guest_dir}/SHA256SUMS.gpg", f"{guest_dir}/SHA256SUMS",
    )
    assert verify.returncode == 0, (
        "gpgv rejected a manifest signed by the image's update key:\n" + _output(verify)
    )

    digest, separator, rest = manifest.partition(b" *")
    tampered = bytes([ord("0") if digest[:1] != b"0" else ord("1")]) + digest[1:]
    _push(machine, f"{guest_dir}/SHA256SUMS", tampered + separator + rest)
    rejected = machine.ssh(
        "gpgv", "--keyring", IMPORT_PUBRING,
        f"{guest_dir}/SHA256SUMS.gpg", f"{guest_dir}/SHA256SUMS",
    )
    assert rejected.returncode != 0, (
        "gpgv accepted a manifest that does not match its signature:\n"
        + _output(rejected)
    )


def test_homed_and_home_partition(machine) -> None:
    """Desktop-family images carry a dedicated home partition and homed."""
    if not _is_desktop_image(machine):
        capability_skip("base image without the desktop component (homed is desktop-only)")
    if getattr(machine, "backend", "vm") != "nspawn":
        # nspawn dissects with the home volume absent, so the partition
        # device is not visible there; the homed asserts below still run.
        part = machine.ssh("test", "-b", "/dev/disk/by-partlabel/Operator-home")
        assert part.returncode == 0, "missing dedicated Operator-home partition"

    enabled = machine.ssh("systemctl", "is-enabled", "systemd-homed")
    assert enabled.stdout.strip() == "enabled", (
        "systemd-homed is not enabled on a desktop image: "
        f"{enabled.stdout}{enabled.stderr}"
    )
    active = machine.ssh("systemctl", "is-active", "systemd-homed")
    assert active.stdout.strip() == "active", (
        f"systemd-homed is not active: {active.stdout}{active.stderr}"
    )


def _verifier_strings(node) -> list[str]:
    """Every crypt(3) verifier string in a parsed homed identity record."""
    if isinstance(node, dict):
        return [s for value in node.values() for s in _verifier_strings(value)]
    if isinstance(node, list):
        return [s for value in node for s in _verifier_strings(value)]
    if isinstance(node, str) and re.match(r"^\$[a-z0-9]+\$", node):
        return [node]
    return []


def _crypt(phrase: str, setting: str) -> str | None:
    lib = ctypes.CDLL("libcrypt.so.2")
    lib.crypt.restype = ctypes.c_char_p
    lib.crypt.argtypes = [ctypes.c_char_p, ctypes.c_char_p]
    result = lib.crypt(phrase.encode(), setting.encode())
    return result.decode() if result else None


def test_homed_verifier_is_yescrypt(machine) -> None:
    """The homed identity carries a yescrypt verifier for the real password.

    Regression guard: the engine once shelled out to `openssl passwd -6`,
    whose sha512-crypt round count cannot be raised from the CLI, leaving a
    verifier that is cheap to crack offline. A scheme-only check would still
    pass if the verifier was a hash of the wrong password, so verify it
    against the credential the suite provisioned.
    """
    if not _is_desktop_image(machine):
        capability_skip("base image without the desktop component (homed is desktop-only)")
    path = f"/var/lib/systemd/home/{ADMIN_USER}.identity"
    identity = machine.ssh("cat", path)
    assert identity.returncode == 0, f"cannot read {path}: {identity.stderr}"
    record = json.loads(identity.stdout)
    verifiers = _verifier_strings(record)
    assert len(verifiers) == 1, (
        f"expected exactly one password verifier in {path}, got {verifiers}"
    )
    verifier = verifiers[0]
    assert verifier.startswith("$y$"), (
        f"homed verifier is not yescrypt: {verifier}"
    )
    assert _crypt(ADMIN_PASSWORD, verifier) == verifier, (
        "homed verifier does not match the provisioned password"
    )
    assert _crypt(ADMIN_PASSWORD + "x", verifier) != verifier, (
        "homed verifier accepts a wrong password"
    )


@pytest.mark.vm_only
def test_pcrlock_policy_bound(machine) -> None:
    """First boot re-binds root and swap to the systemd-pcrlock policy.

    Regression guard: the enrol service must consume the policy from
    /var/lib/systemd/pcrlock.json (a wrong flag or path silently leaves the
    value-based repart token as the only binding - see docs/install-flow.md).
    """
    # Enrollment runs after firstboot; with fast multiplexed ssh this test
    # can reach the guest before the service has finished.
    deadline = time.monotonic() + 120
    while True:
        try:
            done = machine.ssh("test", "-f", "/var/lib/.pcrlock-enrolled", timeout=20).returncode == 0
        except Exception:
            done = False
        if done:
            break
        assert time.monotonic() < deadline, "operator-pcrlock-enroll did not complete"
        time.sleep(0.25)

    for part in ("Operator-root", "Operator-swap"):
        dump = machine.ssh("cryptsetup", "luksDump", f"/dev/disk/by-partlabel/{part}")
        assert dump.returncode == 0, f"luksDump {part} failed: {dump.stderr}"
        # cryptsetup 2.8 splits luksDump between stdout (header) and stderr
        # (keyslot/token details), so inspect both.
        dump_text = dump.stdout + dump.stderr
        assert re.search(r"tpm2-pcrlock:\s+true", dump_text), (
            f"{part} has no pcrlock-bound token:\n" + dump_text
        )
        # A value-based repart token carries the boot regardless of PCR 11 and
        # libcryptsetup tries it first, so the pcrlock token would never be
        # consulted. It must be gone once the pcrlock token carries the boot.
        exported = _tokens(machine, part)
        assert any(_is_pcrlock(token) for token in exported.values()), (
            f"{part} exports no pcrlock token:\n" + dump_text
        )
        value = sorted(
            token_id
            for token_id, token in exported.items()
            if token.get("type") == "systemd-tpm2" and not _is_pcrlock(token)
        )
        assert not value, (
            f"{part} still carries value-based TPM2 token(s) {value}; "
            "libcryptsetup tries them first, so PCR 11 protects nothing.\n"
            + dump_text
        )
        problems = pcrlock_enrollment_problems(exported)
        assert not problems, (
            f"{part} pcrlock enrollment incomplete: " + "; ".join(problems)
        )

    # PCR 11 is only predictable because operator-pcrlock-lock-uki describes the
    # UKI on the ESP: systemd-pcrlock drops PCR 11 when the kernel-boot event log
    # records have no matching .pcrlock description. Assert the mask (the
    # description exists and was used) and that the policy authorises exactly the
    # measurements the installed descriptions predict.
    predict = machine.ssh("/usr/lib/systemd/systemd-pcrlock", "predict")
    assert predict.returncode == 0, (
        f"systemd-pcrlock predict failed: {predict.stdout}\n{predict.stderr}"
    )
    # The protection mask and the dropped-PCR notices go to stderr, the per-PCR
    # results to stdout.
    output = predict.stdout + predict.stderr
    mask = re.search(r"^PCRs in protection mask: .*$", output, re.MULTILINE)
    assert mask and re.search(r"\b11 \(kernel-boot\)", mask.group(0)), (
        "the pcrlock protection mask does not cover PCR 11 (kernel boot): the "
        "kernel-boot event log records have no matching .pcrlock description, so "
        "operator-pcrlock-lock-uki did not describe the UKI installed on the ESP\n"
        + output
    )
    predicted = _predicted_values(output, 11)
    assert predicted, f"systemd-pcrlock predicts no PCR 11 values:\n{predict.stdout}"

    policy = machine.ssh("cat", "/var/lib/systemd/pcrlock.json")
    assert policy.returncode == 0, f"no pcrlock policy: {policy.stderr}"
    values = [
        value
        for entry in json.loads(policy.stdout)["pcrValues"]
        if entry["pcr"] == 11
        for value in entry["values"]
    ]
    assert values, "pcrlock policy does not cover PCR 11 (kernel boot)"
    unauthorised = set(values) - set(predicted)
    assert not unauthorised, (
        "the pcrlock policy authorises PCR 11 values that the descriptions of the "
        f"installed UKIs do not predict: {sorted(unauthorised)}\n"
        f"predicted: {predicted}\npolicy: {values}"
    )


@pytest.mark.vm_only
def test_pcrlock_describes_installed_uki(machine) -> None:
    """The PCR 11 descriptions are derived from the UKIs on the ESP.

    operator-pcrlock-lock-uki regenerates /var/lib/pcrlock.d/650-uki.pcrlock.d
    from the ESP on every measured boot and before an OTA reboot, and the policy
    is built from those files. Each description must therefore cover a UKI that
    is actually installed and match it byte for byte: a hand-copied kernel, or a
    UKI replaced without the hook running, leaves a stale description and a
    policy that predicts measurements no boot will produce.
    """
    ukis = _esp_ukis(machine)
    assert ukis, f"no UKI in {ESP_UKI_DIR}"
    for uki in ukis:
        name = uki.rsplit("/", 1)[-1]
        description = f"{PCRLOCK_DESCRIPTIONS}/{name}.pcrlock"
        installed = machine.ssh("cat", description)
        assert installed.returncode == 0, (
            f"no pcrlock description for {name}: operator-pcrlock-lock-uki did "
            f"not describe the UKI installed on the ESP (expected {description})"
        )
        regenerated = f"/run/{name}.regen.pcrlock"
        describe = machine.ssh(
            "/usr/lib/systemd/systemd-pcrlock",
            "lock-uki",
            uki,
            f"--pcrlock={regenerated}",
        )
        assert describe.returncode == 0, (
            f"could not describe {name} again: {describe.stdout}\n{describe.stderr}"
        )
        fresh = machine.ssh("cat", regenerated)
        cleanup = machine.ssh("rm", "-f", regenerated)
        assert cleanup.returncode == 0, cleanup.stderr
        assert fresh.returncode == 0, fresh.stderr
        assert fresh.stdout == installed.stdout, (
            f"the pcrlock description of {name} does not match the UKI on the "
            "ESP: the policy predicts measurements for a kernel that is not "
            "installed (stale description; re-run operator-pcrlock-lock-uki)"
        )
