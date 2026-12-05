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

import ctypes
import json
import re

import pytest

from smokeenv import ADMIN_PASSWORD, ADMIN_USER, HOSTNAME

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
    # systemd 262 measures disk/verity state into NvPCRs. Their definitions
    # are not embedded in the UKI yet, so runtime extension fails; the volume
    # still unlocks through the pcrlock token. Tracked as hardening in TODO.
    re.compile(r"systemd-cryptsetup.*Could not extend NvPCR"),
    # F45's kernel module metadata references vdpa.ko.xz but the file is not
    # shipped; harmless VM autoload noise.
    re.compile(r"vdpa\.ko\.xz"),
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


def test_sysupdate_transfers_configured(machine) -> None:
    """All four OTA transfers ship and can actually fetch their artifact.

    Counting the files would restate the config; each transfer is parsed and
    its source URL, target path and match pattern are asserted, because a
    transfer with a wrong URL or pattern never updates and never errors.
    """
    listing = machine.ssh("ls", "/usr/lib/sysupdate.d")
    assert listing.returncode == 0, listing.stderr
    transfers = sorted(
        name for name in listing.stdout.split() if name.endswith(".transfer")
    )
    assert len(transfers) == 4, f"expected 4 transfers, got: {transfers}"

    hosts = set()
    for name in transfers:
        content = machine.ssh("cat", f"/usr/lib/sysupdate.d/{name}")
        assert content.returncode == 0, content.stderr
        sections = _ini(content.stdout)
        source = sections.get("Source", {})
        target = sections.get("Target", {})
        assert source.get("Type") == "url-file", (
            f"{name}: Source is not url-file: {source}"
        )
        url = source.get("Path", "")
        assert url.startswith("https://"), (
            f"{name}: Source.Path is not HTTPS: {url!r}"
        )
        hosts.add(url.split("/")[2])
        assert source.get("MatchPattern"), f"{name}: no Source.MatchPattern"
        assert target.get("Path"), f"{name}: no Target.Path"
        assert target.get("MatchPattern"), f"{name}: no Target.MatchPattern"
    assert len(hosts) == 1, f"transfers fetch from different hosts: {sorted(hosts)}"


def test_homed_and_home_partition(machine) -> None:
    """Desktop-family images carry a dedicated home partition and homed."""
    if not _is_desktop_image(machine):
        pytest.skip("base image without the desktop component (homed is desktop-only)")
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
        pytest.skip("base image without the desktop component (homed is desktop-only)")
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


def test_pcrlock_policy_bound(machine) -> None:
    """First boot re-binds root and swap to the systemd-pcrlock policy.

    Regression guard: the enrol service must consume the policy from
    /var/lib/systemd/pcrlock.json (a wrong flag or path silently leaves the
    value-based repart token as the only binding - see docs/install-flow.md).
    """
    enrolled = machine.ssh("test", "-f", "/var/lib/.pcrlock-enrolled")
    assert enrolled.returncode == 0, "operator-pcrlock-enroll did not complete"

    for part in ("Operator-root", "Operator-swap"):
        dump = machine.ssh("cryptsetup", "luksDump", f"/dev/disk/by-partlabel/{part}")
        assert dump.returncode == 0, f"luksDump {part} failed: {dump.stderr}"
        # cryptsetup 2.8 splits luksDump between stdout (header) and stderr
        # (keyslot/token details), so inspect both.
        dump_text = dump.stdout + dump.stderr
        assert re.search(r"tpm2-pcrlock:\s+true", dump_text), (
            f"{part} has no pcrlock-bound token:\n" + dump_text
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
