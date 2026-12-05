# SPDX-License-Identifier: GPL-3.0-or-later
"""End-to-end OTA upgrade (`make test-update`).

This is the one test that runs a real upgrade. It costs two image builds and
three guest boots, which is why it is not part of `make test` (one image, one
boot, no builds).

The flow, and why each step asserts an outcome rather than restating config:

1. Boot the newest built image (v1) and record the version it runs. The image
   must be a devel build: its transfers point at the host's dev update server
   through the qemu gateway.
2. Build the next version (v2) from the same tree while v1 runs, and serve v2's
   artifacts with `updates/serve.py`, which signs SHA256SUMS with the dev key.
3. Tamper with the served manifest. systemd-sysupdate must refuse the update
   and leave the system on v1 - the signature no longer covers the bytes.
4. Restore the manifest and upgrade for real. v2 must land in the inactive A/B
   slot with a fresh 3-try boot counter.
5. Reboot: v2 must be running and the counter must have been decremented.
6. Reboot again: the counter decrements again and the system does not roll
   back.
"""

from __future__ import annotations

import hashlib
import os
import re
import shutil
import socket
import subprocess
import time
from pathlib import Path

import pytest

from smokeenv import CHILD_ENV, FIRSTBOOT_CREDENTIALS, ROOT

pytestmark = pytest.mark.update

MACHINE = "operator-update-" + hashlib.sha1(str(ROOT).encode()).hexdigest()[:8]
SSH_TIMEOUT = 300
REBOOT_TIMEOUT = 360
UKI_DIR = "/boot/EFI/Linux"
SYSUPDATE = "/usr/lib/systemd/systemd-sysupdate"


def _images(directory: Path = ROOT / "mkosi.output") -> list[Path]:
    return sorted(
        directory.glob("Operator_*_x86-64.raw"), key=lambda p: p.stat().st_mtime
    )


def _version(image: Path) -> str:
    match = re.match(r"Operator_(\d+)_", image.name)
    assert match, f"cannot read an image version from {image.name}"
    return match.group(1)


class Machine:
    """The guest, driven over `mkosi ssh`, with its console log kept."""

    def __init__(self, proc: subprocess.Popen[bytes], log: Path) -> None:
        self.proc = proc
        self.log = log

    def ssh(
        self, *command: str, timeout: float = 120
    ) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            ["uv", "run", "mkosi", "--machine", MACHINE, "ssh", "--", *command],
            cwd=ROOT,
            capture_output=True,
            text=True,
            env=CHILD_ENV,
            timeout=timeout,
        )

    def console(self, lines: int = 60) -> str:
        try:
            text = self.log.read_text(errors="replace").splitlines()
        except OSError as exc:
            return f"(cannot read {self.log}: {exc})"
        return f"VM console log {self.log}:\n" + "\n".join(text[-lines:])


def _generate_ssh_key(workdir: Path) -> tuple[Path, Path]:
    key = workdir / "ssh.key"
    cert = workdir / "ssh.crt"
    subprocess.run(
        [
            "openssl", "req", "-new", "-x509", "-newkey", "rsa:2048",
            "-keyout", str(key), "-out", str(cert), "-nodes", "-days", "1",
            "-subj", "/CN=operator-update",
        ],
        check=True,
        capture_output=True,
        text=True,
        env=CHILD_ENV,
    )
    return key, cert


def _wait_for_ssh(machine: Machine, timeout: float = SSH_TIMEOUT) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if machine.ssh("true", timeout=20).returncode == 0:
            return
        if machine.proc.poll() is not None:
            raise RuntimeError(f"the VM exited early (status {machine.proc.returncode})")
        time.sleep(2)
    raise TimeoutError(f"the guest was not reachable within {timeout:.0f}s")


def _stop(machine: Machine) -> None:
    try:
        machine.ssh("systemctl", "poweroff", timeout=30)
    except subprocess.TimeoutExpired:
        pass
    try:
        machine.proc.wait(timeout=90)
    except subprocess.TimeoutExpired:
        machine.proc.terminate()
        try:
            machine.proc.wait(timeout=60)
        except subprocess.TimeoutExpired:
            machine.proc.kill()


def _boot(workdir: Path) -> Machine:
    """Boot the current build, which the fixture has established is v1."""
    key, cert = _generate_ssh_key(workdir)
    log = workdir / "vm.log"
    with log.open("wb") as handle:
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
            stdout=handle,
            stderr=subprocess.STDOUT,
            env=CHILD_ENV,
        )
    machine = Machine(proc, log)
    try:
        _wait_for_ssh(machine)
    except Exception:
        _stop(machine)
        raise AssertionError("the guest never became reachable\n" + machine.console())
    return machine


def _reboot(machine: Machine) -> str:
    """Reboot the guest and return the new boot id once it is back."""
    before = _read(machine, "/proc/sys/kernel/random/boot_id").strip()
    machine.ssh("systemctl", "reboot", timeout=30)
    deadline = time.monotonic() + REBOOT_TIMEOUT
    while time.monotonic() < deadline:
        time.sleep(3)
        try:
            if machine.ssh("true", timeout=20).returncode != 0:
                continue
            after = _read(machine, "/proc/sys/kernel/random/boot_id").strip()
        except subprocess.TimeoutExpired:
            continue
        if after and after != before:
            return after
    raise AssertionError("the guest did not come back after a reboot\n" + machine.console())


def _read(machine: Machine, path: str) -> str:
    result = machine.ssh("cat", path)
    assert result.returncode == 0, f"cannot read {path}: {result.stderr}"
    return result.stdout


def _os_release(machine: Machine) -> dict[str, str]:
    fields = {}
    for line in _read(machine, "/usr/lib/os-release").splitlines():
        if "=" in line and not line.startswith("#"):
            key, value = line.split("=", 1)
            fields[key] = value.strip().strip('"')
    return fields


def _entries(machine: Machine) -> set[str]:
    listing = machine.ssh("ls", UKI_DIR)
    assert listing.returncode == 0, listing.stderr
    return set(listing.stdout.split())


def _partitions(machine: Machine) -> dict[str, str]:
    """Partition label to UUID, as the kernel currently sees them."""
    result = machine.ssh("lsblk", "-P", "-o", "PARTLABEL,PARTUUID")
    assert result.returncode == 0, result.stderr
    found = {}
    for line in result.stdout.splitlines():
        fields = dict(re.findall(r'(\w+)="([^"]*)"', line))
        if fields.get("PARTLABEL"):
            found[fields["PARTLABEL"]] = fields.get("PARTUUID", "")
    return found


def _update_port(machine: Machine) -> int:
    """The dev update server port baked into the transfers by the devel profile.

    The glob is expanded by the guest's shell, so the arguments need no quoting
    (mkosi ssh joins its arguments before the guest parses them).
    """
    result = machine.ssh("grep", "-h", "^Path=", "/usr/lib/sysupdate.d/*.transfer")
    assert result.returncode == 0, result.stderr
    # Target sections carry Path= too (Path=auto for the partitions), so only
    # the URL sources are considered.
    urls = [
        line.split("=", 1)[1]
        for line in result.stdout.splitlines()
        if "://" in line
    ]
    assert urls, (
        "the image is not a devel build: no transfer fetches from the qemu host "
        "gateway. Build v1 with PROFILES=devel (or put `Profiles=devel` in "
        "mkosi.local.conf)."
    )
    ports = set()
    for url in urls:
        match = re.fullmatch(r"http://10\.0\.2\.2:(\d+)/", url)
        assert match, (
            f"the image is not a devel build: its transfers point at {url!r}, "
            "not the qemu host gateway. Build v1 with PROFILES=devel."
        )
        ports.add(int(match.group(1)))
    assert len(ports) == 1, f"transfers use different dev ports: {sorted(ports)}"
    return ports.pop()


def _next_image(output: Path) -> Path:
    """Build the next version from this tree and return its disk image.

    The build goes to `output` instead of mkosi.output: mkosi prunes older
    builds from its output directory, which would delete the image and the live
    TPM state of the guest that is running v1.
    """
    profiles = Path(ROOT, "mkosi.local.conf").exists()
    command = ["make", "build", f"OUTPUT_DIR={output}"]
    override = os.environ.get("OPERATOR_TEST_UPDATE_PROFILES", "")
    if override:
        command.append(f"PROFILES={override}")
    elif not profiles:
        command.append("PROFILES=devel")
    result = subprocess.run(
        command, cwd=ROOT, capture_output=True, text=True, env=CHILD_ENV, timeout=None
    )
    assert result.returncode == 0, (
        "the v2 build failed; the last lines of its log follow\n"
        + "\n".join((result.stdout + result.stderr).splitlines()[-40:])
    )
    return _images(output)[-1]


def _stage_artifacts(image: Path, version: str) -> Path:
    """Link v2's four update artifacts into a directory to serve and sign."""
    directory = image.parent / f"update-test-serve-{version}"
    shutil.rmtree(directory, ignore_errors=True)
    directory.mkdir(parents=True)
    for name in (f"Operator_{version}_x86-64.efi",):
        (directory / name).symlink_to(image.parent / name)
    for path in sorted(image.parent.glob(f"Operator_{version}_x86-64.usr-*.raw")):
        (directory / path.name).symlink_to(path)
    assert len(list(directory.iterdir())) == 4, (
        f"expected four v2 artifacts for {version}, staged "
        f"{sorted(p.name for p in directory.iterdir())}"
    )
    return directory


def _serve(directory: Path, port: int, log: Path) -> subprocess.Popen[bytes]:
    handle = log.open("wb")
    proc = subprocess.Popen(
        [
            "uv", "run", "python", "updates/serve.py",
            "--dir", str(directory), "--port", str(port),
        ],
        cwd=ROOT,
        stdout=handle,
        stderr=subprocess.STDOUT,
        env=CHILD_ENV,
    )
    handle.close()
    return proc


def _wait_for_server(port: int, directory: Path, timeout: float = 300) -> None:
    deadline = time.monotonic() + timeout
    manifest = directory / "SHA256SUMS"
    while time.monotonic() < deadline:
        if manifest.exists() and (directory / "SHA256SUMS.gpg").exists():
            with socket.socket() as sock:
                if sock.connect_ex(("127.0.0.1", port)) == 0:
                    return
        time.sleep(1)
    raise TimeoutError(
        f"updates/serve.py did not come up on port {port} (is the dev key present?)"
    )


class Upgrade:
    """State shared by the phases of the upgrade test."""

    def __init__(
        self,
        machine: Machine,
        directory: Path,
        version_before: str,
        version_after: str,
        arch: str,
    ) -> None:
        self.machine = machine
        self.directory = directory
        self.version_before = version_before
        self.version_after = version_after
        self.arch = arch
        self.manifest = (directory / "SHA256SUMS").read_bytes()

    def tamper(self) -> None:
        """Change one digest and leave the signature over the original bytes."""
        digest, separator, rest = self.manifest.partition(b" *")
        flipped = bytes([ord("0") if digest[:1] != b"0" else ord("1")]) + digest[1:]
        (self.directory / "SHA256SUMS").write_bytes(flipped + separator + rest)

    def restore(self) -> None:
        (self.directory / "SHA256SUMS").write_bytes(self.manifest)


@pytest.fixture(scope="module")
def upgrade(tmp_path_factory: pytest.TempPathFactory) -> Upgrade:
    """Boot v1, build and serve v2, and hand the scenario to the test.

    v2 is built into a scratch output directory: mkosi prunes older builds from
    its output directory, and the booted image's TPM state lives there, so a
    build into mkosi.output would delete the live state of the running guest.
    The version pointer is restored afterwards.
    """
    if not (ROOT / "updates/gnupg").is_dir():
        pytest.skip("no dev update-signing key (`make update-key`)")

    images = _images()
    assert images, "no built image; run `make build PROFILES=devel` first"
    version_before = _version(images[-1])

    version_file = ROOT / "mkosi.version"
    saved_version = version_file.read_text() if version_file.exists() else None
    # A build into another output directory also rewrites the history in the
    # config dir; without it `mkosi vm` cannot resolve the built image.
    history = ROOT / "mkosi.output" / ".mkosi-private" / "history" / "latest.json"
    saved_history = history.read_bytes() if history.exists() else None
    output = ROOT / ".state" / "update-output"
    output.parent.mkdir(parents=True, exist_ok=True)
    shutil.rmtree(output, ignore_errors=True)

    machine = _boot(tmp_path_factory.mktemp("update"))
    server = None
    try:
        port = _update_port(machine)
        assert _os_release(machine)["VERSION_ID"] == version_before, (
            "the booted image does not report the version of the newest build"
        )

        image = _next_image(output)
        version_after = _version(image)
        assert version_after > version_before, (
            f"the rebuild produced version {version_after}, not newer than "
            f"{version_before}"
        )

        directory = _stage_artifacts(image, version_after)
        server = _serve(directory, port, directory / "serve.log")
        _wait_for_server(port, directory)

        entry = [name for name in _entries(machine) if f"_{version_before}_" in name]
        assert entry, f"no boot entry for v1 in {UKI_DIR}"
        arch = entry[0].split("_")[2].split("+")[0]

        yield Upgrade(machine, directory, version_before, version_after, arch)
    finally:
        if server is not None:
            server.terminate()
            try:
                server.wait(timeout=30)
            except subprocess.TimeoutExpired:
                server.kill()
        _stop(machine)
        if saved_version is not None:
            version_file.write_text(saved_version)
        history.unlink(missing_ok=True)


def test_upgrade(upgrade: Upgrade) -> None:
    machine = upgrade.machine
    v1 = upgrade.version_before
    v2 = upgrade.version_after
    arch = upgrade.arch

    # Keep a transcript next to the artifacts: on a failure it says how far the
    # run got, and on success it is the evidence of what the guest reported.
    evidence_path = upgrade.directory.parent / "upgrade-evidence.txt"
    evidence: list[str] = [f"v1 {v1} -> v2 {v2} ({arch})"]

    def record(*lines: str) -> None:
        evidence.extend(lines)
        evidence_path.write_text("\n".join(evidence) + "\n")

    # 1. A manifest whose bytes do not match its signature is refused, and the
    #    system stays exactly where it was.
    before_entries = _entries(machine)
    before_partitions = _partitions(machine)
    upgrade.tamper()
    refused = machine.ssh(SYSUPDATE, "update", timeout=1200)
    refused_output = refused.stdout + refused.stderr
    record(
        "",
        f"$ systemd-sysupdate update (tampered SHA256SUMS) -> {refused.returncode}",
        refused_output.rstrip(),
        f"entries unchanged: {sorted(before_entries)}",
    )
    assert refused.returncode != 0, (
        "systemd-sysupdate accepted a manifest that does not match its "
        f"signature:\n{refused_output}"
    )
    assert re.search(r"verif|signature|SHA256SUMS", refused_output, re.IGNORECASE), (
        "the update failed, but not because of verification:\n" + refused_output
    )
    assert _os_release(machine)["VERSION_ID"] == v1
    assert _entries(machine) == before_entries, (
        "a rejected update still changed the boot entries: "
        f"{sorted(_entries(machine))}"
    )
    assert _partitions(machine) == before_partitions, (
        "a rejected update still wrote to a partition"
    )

    # 2. The same update with an intact manifest installs v2 into the inactive
    #    slot and gives its boot entry a fresh three-try counter.
    upgrade.restore()
    updated = machine.ssh(SYSUPDATE, "update", timeout=1800)
    updated_output = updated.stdout + updated.stderr
    record("", f"$ systemd-sysupdate update -> {updated.returncode}", updated_output.rstrip())
    assert updated.returncode == 0, f"the update failed:\n{updated_output}"
    entries = _entries(machine)
    installed = f"Operator_{v2}_{arch}+3-0.efi"
    assert installed in entries, (
        f"v2 was not installed with a fresh boot counter ({installed}): "
        f"{sorted(entries)}"
    )
    labels = _partitions(machine)
    for suffix in ("", "_verity", "_verity_sig"):
        label = f"Operator_{v2}{suffix}"
        assert label in labels, (
            f"the update did not write the {label} partition: {sorted(labels)}"
        )
    pending = machine.ssh(SYSUPDATE, "pending")
    pending_output = pending.stdout + pending.stderr
    record(
        "",
        f"$ systemd-sysupdate pending -> {pending.returncode}",
        pending_output.rstrip(),
        f"entries: {sorted(entries)}",
    )
    assert pending.returncode == 0, (
        "systemd-sysupdate does not report the installed version as pending:\n"
        + pending_output
    )
    assert v2 in pending_output, (
        f"the pending version is not {v2} (it is reported on stderr):\n"
        + pending_output
    )
    assert _os_release(machine)["VERSION_ID"] == v1, (
        "the running system changed before the reboot"
    )

    # 3. The reboot activates v2 and systemd-boot counts the attempt.
    _reboot(machine)
    running = _os_release(machine)["VERSION_ID"]
    entries = _entries(machine)
    record("", f"after first reboot: running {running}", f"entries: {sorted(entries)}")
    assert running == v2, (
        f"the reboot did not activate v2 ({v2}):\n" + machine.console()
    )
    counted = f"Operator_{v2}_{arch}+2-1.efi"
    assert counted in entries, (
        f"systemd-boot did not decrement the boot counter ({counted}): "
        f"{sorted(entries)}"
    )

    # 4. A second reboot keeps counting and does not roll back to v1.
    _reboot(machine)
    running = _os_release(machine)["VERSION_ID"]
    entries = _entries(machine)
    record("", f"after second reboot: running {running}", f"entries: {sorted(entries)}")
    assert running == v2, (
        "the second reboot rolled the system back\n" + machine.console()
    )
    assert f"Operator_{v2}_{arch}+1-2.efi" in entries, (
        "the boot counter did not decrement on the second boot: "
        f"{sorted(entries)}"
    )
