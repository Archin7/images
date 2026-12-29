# SPDX-License-Identifier: GPL-3.0-or-later
"""End-to-end OTA upgrade (`make test`, or `make test-update` alone).

This is the one test that runs a real upgrade. It costs two image builds and
four guest boots, so it is much slower than the rest of `make test`.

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
5. Reboot: v2 must be running; the entry is either marked good (the
   counter dropped by systemd-bless-boot) or still counted with the tries
   reduced.
6. Remove every value-based TPM2 token from root and swap and reboot
   again: v2 must keep running without rollback, the boot counter must
   decrement, the pcrlock token alone must carry the boot, and the policy
   must still cover PCR 11 (kernel boot).
7. Boot a copy of the running UKI whose PCR 11 value the policy does not
   authorise (one changed kernel argument): root must not unlock from the TPM.

Each boot's journal and console are kept as evidence in
`.state/update-output/`, with the updated boot's token inventory and pcrlock
policy; the upgrade is too expensive to re-run just to read a line.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import signal
import socket
import struct
import subprocess
import time
from pathlib import Path

import pytest

from smokeenv import (
    CHILD_ENV,
    FIRSTBOOT_CREDENTIALS,
    ROOT,
    capability_skip,
    is_pcrlock_token,
    pcrlock_token_ok,
    ssh_argv,
    ssh_bytes,
    ssh_control_exit,
)
from update_build import PendingBuild

pytestmark = pytest.mark.update

MACHINE = "operator-update-" + hashlib.sha1(str(ROOT).encode()).hexdigest()[:8]
SSH_TIMEOUT = 300
REBOOT_TIMEOUT = 360
UKI_DIR = "/boot/EFI/Linux"
SYSUPDATE = "/usr/lib/systemd/systemd-sysupdate"

PARTITIONS = ("Operator-root", "Operator-swap")
# A boot that is waiting for a passphrase never becomes reachable. A normal boot
# is reachable in well under a minute, so the controlled boot is bounded tightly.
UNLOCK_BOOT_TIMEOUT = 60
# systemd-cryptsetup does not log which token unlocked a volume, so everything
# that could describe the path is collected and the token inventory is evidence
# in its own right.
UNLOCK_LOG = re.compile(
    r"systemd-cryptsetup|pcrlock|tpm2|ask-password|recovery|token|unlock|luks",
    re.IGNORECASE,
)
# systemd-cryptsetup asks for help only through a prompt, so these lines are what
# a TPM unlock failure looks like from outside the initrd.
PROMPT = re.compile(r"please enter|enter passphrase", re.IGNORECASE)


def _images(directory: Path = ROOT / "mkosi.output") -> list[Path]:
    return sorted(
        directory.glob("Operator_*_x86-64.raw"), key=lambda p: p.stat().st_mtime
    )


def _version(image: Path) -> str:
    match = re.match(r"Operator_(\d+)_", image.name)
    assert match, f"cannot read an image version from {image.name}"
    return match.group(1)


class Machine:
    """The guest, driven over ssh, with its console log kept."""

    name = MACHINE

    def __init__(self, proc: subprocess.Popen[bytes], log: Path) -> None:
        self.proc = proc
        self.log = log

    def ssh(
        self, *command: str, timeout: float = 120
    ) -> subprocess.CompletedProcess[str]:
        argv = ssh_argv(MACHINE, command)
        if argv is not None:
            return subprocess.run(
                argv, cwd=ROOT, capture_output=True, text=True,
                env=CHILD_ENV, timeout=timeout,
            )
        return subprocess.run(
            ["uv", "run", "mkosi", "--machine", MACHINE, "ssh", "--", *command],
            cwd=ROOT, capture_output=True, text=True, env=CHILD_ENV,
            timeout=timeout,
        )

    def ssh_bytes(
        self, *command: str, data: bytes, timeout: float = 300
    ) -> subprocess.CompletedProcess[bytes]:
        return ssh_bytes(MACHINE, command, data, timeout=timeout)

    def reset_ssh(self) -> None:
        ssh_control_exit(MACHINE)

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
        time.sleep(0.25)
    raise TimeoutError(f"the guest was not reachable within {timeout:.0f}s")


def _stop(machine: Machine) -> None:
    """Stop the guest immediately; it may be intentionally left at a prompt."""
    machine.reset_ssh()
    proc = machine.proc
    if proc.poll() is not None:
        return
    try:
        os.killpg(proc.pid, signal.SIGTERM)
    except ProcessLookupError:
        return
    try:
        proc.wait(timeout=10)
    except subprocess.TimeoutExpired:
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        proc.wait(timeout=5)


def _boot(workdir: Path) -> Machine:
    """Boot the current build, which the fixture has established is v1.

    The console is captured read-only into `vm.log`. mkosi's headless mode
    discards the console, and an unlock prompt or a systemd-cryptsetup failure
    on the console is the evidence the negative boot tests assert.
    """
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
                "--console=read-only",
                "--machine", MACHINE,
                *FIRSTBOOT_CREDENTIALS,
            ],
            cwd=ROOT,
            stdout=handle,
            stderr=subprocess.STDOUT,
            env=CHILD_ENV,
            start_new_session=True,
        )
    machine = Machine(proc, log)
    try:
        _wait_for_ssh(machine)
    except Exception:
        _stop(machine)
        raise AssertionError("the guest never became reachable\n" + machine.console())
    return machine


def _reboot(machine: Machine, timeout: float = REBOOT_TIMEOUT) -> str:
    """Reboot the guest and return the new boot id once it is back.

    Fails as soon as an unlock prompt reaches the console instead of waiting for
    the full timeout: the negative test expects exactly that prompt.
    """
    before = _read(machine, "/proc/sys/kernel/random/boot_id").strip()
    # Skip the 10s systemd-boot menu wait on this and later boots.
    machine.ssh("bootctl", "set-timeout", "0", timeout=30)
    machine.ssh("systemctl", "reboot", timeout=30)
    machine.reset_ssh()
    console_from = machine.log.stat().st_size if machine.log.exists() else 0
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        time.sleep(0.25)
        console = _console_since(machine, console_from)
        prompts = [line for line in console.splitlines() if PROMPT.search(line)]
        if prompts:
            raise AssertionError(
                "the guest asked for an unlock prompt instead of booting:\n"
                + "\n".join(prompts)
            )
        try:
            if machine.ssh("true", timeout=20).returncode != 0:
                continue
            after = _read(machine, "/proc/sys/kernel/random/boot_id").strip()
        except (RuntimeError, subprocess.TimeoutExpired):
            continue
        if after and after != before:
            return after
    try:
        console = machine.log.read_text(errors="replace").splitlines()
    except OSError:
        console = []
    prompts = [line for line in console if PROMPT.search(line)]
    hint = ""
    if prompts:
        hint = "the console shows an unlock prompt:\n" + "\n".join(prompts) + "\n"
    raise AssertionError(
        f"the guest did not come back within {timeout:.0f}s\n{hint}"
        + machine.console()
    )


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


def _journal(machine: Machine) -> str:
    """The running boot's journal, initrd included (journald forwards it)."""
    result = machine.ssh("journalctl", "-b", "--no-pager", timeout=180)
    assert result.returncode == 0, f"journalctl failed: {result.stderr}"
    return result.stdout


def _console_since(machine: Machine, offset: int) -> str:
    """The guest console output written after `offset` bytes of the host log."""
    try:
        with machine.log.open("rb") as handle:
            handle.seek(offset)
            return handle.read().decode(errors="replace")
    except OSError as exc:
        return f"(cannot read {machine.log}: {exc})"


def _luks_dump(machine: Machine, part: str) -> str:
    """luksDump for one Operator volume; cryptsetup 2.8 prints tokens on stderr."""
    dumped = machine.ssh("cryptsetup", "luksDump", f"/dev/disk/by-partlabel/{part}")
    assert dumped.returncode == 0, f"luksDump {part} failed: {dumped.stderr}"
    return dumped.stdout + dumped.stderr


def _tokens(machine: Machine, part: str) -> dict[int, dict]:
    """Every LUKS2 token of one volume, as exported JSON, keyed by token id.

    One guest process for all ids: each `mkosi ssh` costs a second, and the
    ids are not known up front.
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
        if body.strip().startswith("@@ absent"):
            continue
        try:
            tokens[int(header.strip())] = json.loads(body.strip())
        except ValueError:
            tokens[int(header.strip())] = {"unparsed": body.strip()}
    return tokens


def _is_pcrlock(token: dict) -> bool:
    """A systemd-tpm2 token that unseals through the pcrlock NV index.

    Delegates to smokeenv: only the explicit flag counts, not the
    neighbouring NV-policy blob field.
    """
    return is_pcrlock_token(token)


def _policy_pcrs(policy: dict) -> str:
    """Which PCRs a pcrlock policy authorises, and how many values each."""
    covered = [
        f"PCR {entry.get('pcr')}={len(entry.get('values', []))}"
        for entry in policy.get("pcrValues", [])
    ]
    return " ".join(covered) or "(no PCR values)"


def _token_kind(token: dict) -> str:
    """How a systemd-tpm2 token unseals: a PCR value, or an authorised NV policy."""
    if _is_pcrlock(token):
        return "pcrlock token (authorised through the pcrlock NV index)"
    if token.get("type") == "systemd-recovery":
        return "recovery key"
    return f"value-based TPM2 token, PCR mask {token.get('tpm2_pcrs')}"


def _token_inventory(machine: Machine) -> list[str]:
    lines = []
    for part in PARTITIONS:
        exported = _tokens(machine, part)
        if not exported:
            lines.append(f"{part}: no LUKS2 tokens")
        for token_id, token in sorted(exported.items()):
            lines.append(f"{part}: token {token_id} = {_token_kind(token)}")
            fields = {
                key: (value if len(str(value)) <= 80 else str(value)[:77] + "...")
                for key, value in token.items()
                if key not in ("tpm2-blob", "tpm2-pubkey", "unparsed")
            }
            lines.append("  fields: " + json.dumps(fields, sort_keys=True))
    return lines


def _policy_evidence(machine: Machine, directory: Path, slug: str) -> list[str]:
    """The pcrlock policy in force, and whether the kernel is in its mask."""
    lines = ["", "### pcrlock policy (/var/lib/systemd/pcrlock.json)"]
    policy_text = machine.ssh("cat", "/var/lib/systemd/pcrlock.json")
    if policy_text.returncode != 0:
        lines.append(f"(no policy: {policy_text.stderr.strip()})")
        return lines
    (directory / f"{slug}-pcrlock.json").write_text(policy_text.stdout)
    try:
        policy = json.loads(policy_text.stdout)
    except ValueError:
        lines.append("(policy is not valid JSON)")
        return lines
    lines.append(_policy_pcrs(policy))
    covered = any(entry.get("pcr") == 11 for entry in policy.get("pcrValues", []))
    lines.append(f"covers PCR 11 (kernel boot): {covered}")
    predict = machine.ssh("/usr/lib/systemd/systemd-pcrlock", "predict")
    for line in (predict.stdout + predict.stderr).splitlines():
        if "protection mask" in line:
            lines.append(line.strip())
    return lines


def _uki_evidence(machine: Machine, directory: Path, slug: str) -> list[str]:
    """The UKIs on the ESP, and what describing them says on this boot.

    Repeating the description the boot-time unit attempts separates "the UKI
    changed" from "the description step itself fails on this boot". A copy on
    tmpfs is described too, so a failure can be attributed to the file content
    rather than to the ESP's filesystem.
    """
    lines = ["", "### ESP UKIs and their pcrlock descriptions"]
    listing = machine.ssh("ls", "-la", UKI_DIR)
    lines += (listing.stdout or listing.stderr).rstrip().splitlines()
    probed = machine.ssh(
        f"for uki in {UKI_DIR}/*.efi; do "
        'echo "@@ $uki"; '
        'stat -c "size=%s" "$uki"; '
        'head -c 4 "$uki" | od -An -c; '
        'cp "$uki" /run/copy.efi; '
        "/usr/lib/systemd/systemd-pcrlock lock-uki /run/copy.efi "
        '--pcrlock=/run/copy.pcrlock 2>&1; echo "tmpfs rc=$?"; '
        "/usr/lib/systemd/systemd-pcrlock lock-uki \"$uki\" "
        '--pcrlock=/run/check.pcrlock 2>&1; echo "esp rc=$?"; '
        "done"
    )
    text = probed.stdout + probed.stderr
    (directory / f"{slug}-uki-probe.txt").write_text(text)
    lines += text.rstrip().splitlines()
    return lines


def _attach_probe(machine: Machine, directory: Path, slug: str) -> list[str]:
    """Unlock root a second time at debug level, to see the token chosen.

    systemd-cryptsetup names only the token *type* at the default level, and
    libcryptsetup reports the token it tries only at debug. The pcrlock policy
    in force does not cover PCR 11 (recorded in the evidence above), so the
    runtime PCR state does not change which tokens can unseal and this probe
    reflects the initrd's choice.
    """
    lines = ["", "### re-attach probe (SYSTEMD_LOG_LEVEL=debug)"]
    probed = machine.ssh(
        "SYSTEMD_LOG_LEVEL=debug timeout 2 systemd-cryptsetup attach ALprobe "
        "/dev/disk/by-partlabel/Operator-root - tpm2-device=auto 2>&1; "
        'echo "attach rc=$?"; '
        "systemd-cryptsetup detach ALprobe 2>&1; "
        'echo "detach rc=$?"',
        timeout=90,
    )
    text = probed.stdout + probed.stderr
    (directory / f"{slug}-attach-probe.txt").write_text(text)
    interesting = re.compile(
        r"token|keyslot|activate|tpm2|pcrlock|unlock", re.IGNORECASE
    )
    lines += [line for line in text.splitlines() if interesting.search(line)]
    return lines


def _unlock_evidence(
    machine: Machine, directory: Path, slug: str, console_from: int, *, full: bool = True
) -> tuple[list[str], list[str]]:
    """Record what a boot says about how root and swap unlocked.

    Returns the report section and the prompt lines it found. The raw journal
    and console go next to it: three boots are too expensive to re-run just to
    read a line that was already there.
    """
    journal = _journal(machine)
    console = _console_since(machine, console_from)
    directory.mkdir(parents=True, exist_ok=True)
    (directory / f"{slug}-journal.txt").write_text(journal)
    (directory / f"{slug}-console.txt").write_text(console)

    lines = [f"## {slug}"]
    if full:
        lines += ["", "### LUKS2 tokens"]
        lines += _token_inventory(machine)
        lines += _policy_evidence(machine, directory, slug)

    lines += ["", "### journalctl -b, lines on the unlock path"]
    lines += [line for line in journal.splitlines() if UNLOCK_LOG.search(line)]

    prompts = [
        line
        for line in console.splitlines() + journal.splitlines()
        if PROMPT.search(line)
    ]
    lines += ["", "### prompts seen on the console or in the journal"]
    lines += prompts or ["none"]
    return lines, prompts


def _record_unlock(
    machine: Machine, path: Path, slug: str, console_from: int, *, full: bool = True
) -> list[str]:
    """Append one boot's unlock evidence to `path` and return its prompt lines."""
    lines, prompts = _unlock_evidence(machine, path.parent, slug, console_from, full=full)
    with path.open("a") as handle:
        handle.write("\n".join(lines) + "\n")
    return prompts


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


def _next_image(output: Path, pending: PendingBuild | None = None) -> Path:
    """Return the next version's disk image, building it if needed.

    The build goes to `output` instead of mkosi.output: mkosi prunes older
    builds from its output directory, which would delete the image and the
    live TPM state of the guest that is running v1. Normally `pending` is
    the session's background build, already running since the VM booted;
    without one the build runs here, synchronously.
    """
    build = pending if pending is not None else PendingBuild(output=output).start()
    try:
        return build.result()
    except RuntimeError as exc:
        raise AssertionError(str(exc)) from exc
    finally:
        if pending is None:
            build.close()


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
        time.sleep(0.25)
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
def upgrade(
    machine: Machine, background_update_build: PendingBuild | None
) -> Upgrade:
    """Boot v1, wait for the background v2 build, and serve it.

    v2 is built into a scratch output directory by the session-scoped
    background build (see tests/update_build.py): mkosi prunes older builds
    from its output directory, and the booted image's TPM state lives there,
    so a build into mkosi.output would delete the live state of the running
    guest. If no background build was started, one is built here on demand.
    The version pointer and build histories are restored by the build
    harness when it closes.
    """
    if not (ROOT / "updates/gnupg").is_dir():
        capability_skip("no dev update-signing key (`make update-key`)")

    images = _images()
    assert images, "no built image; run `make build PROFILES=devel` first"
    version_before = _version(images[-1])

    output = ROOT / ".state" / "update-output"

    server = None
    try:
        port = _update_port(machine)
        assert _os_release(machine)["VERSION_ID"] == version_before, (
            "the booted image does not report the version of the newest build"
        )

        image = _next_image(output, background_update_build)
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
    unlock_path = evidence_path.parent / "unlock-evidence.txt"
    unlock_path.unlink(missing_ok=True)
    _record_unlock(machine, unlock_path, "v1-boot", 0, full=False)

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
    # Capture the notify hook's own attempt while the update is still pending:
    # this is the boot whose PCR state the NV index policy was written with.
    console_from = machine.log.stat().st_size if machine.log.exists() else 0
    _record_unlock(machine, unlock_path, "v1-after-sysupdate", console_from, full=False)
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

    # 3. The reboot activates v2 and systemd-boot counts the attempt. This is
    #    the boot that has to unseal an updated UKI, so record how it did before
    #    anything else touches the machine.
    console_from = machine.log.stat().st_size if machine.log.exists() else 0
    _reboot(machine)
    running = _os_release(machine)["VERSION_ID"]
    entries = _entries(machine)
    record("", f"after first reboot: running {running}", f"entries: {sorted(entries)}")
    unlock_path = evidence_path.parent / "unlock-evidence.txt"
    prompts = _record_unlock(machine, unlock_path, "v2-first-boot", console_from)
    record("", f"unlock path recorded in {unlock_path}")
    assert not prompts, (
        "the first boot of the updated UKI asked for a passphrase or a recovery "
        "key instead of unlocking unattended:\n" + "\n".join(prompts)
    )

    journal = (evidence_path.parent / "v2-first-boot-journal.txt").read_text()
    assert "TPM2 token unlocks volume" in journal, (
        "the first boot of the updated UKI did not unlock through a TPM2 token:\n"
        + machine.console()
    )
    assert running == v2, (
        f"the reboot did not activate v2 ({v2}):\n" + machine.console()
    )
    # Boot counting has two documented safe outcomes: systemd-bless-boot
    # marked the clean boot good and dropped the counter, or the entry is
    # still counted with one try used. Which one happens depends on the
    # mark-good chain reaching boot-complete.target, i.e. on the boot being
    # clean. Either way the entry must have moved off +3-0.
    blessed = f"Operator_{v2}_{arch}.efi"
    counted = f"Operator_{v2}_{arch}+2-1.efi"
    assert blessed in entries or counted in entries, (
        "the v2 entry is neither marked good (counter dropped) nor "
        f"decremented ({blessed} or {counted}): {sorted(entries)}"
    )
    record("", f"v2 entry after first reboot: {'blessed' if blessed in entries else 'counted'}")


@pytest.mark.after_upgrade
def test_pcrlock_policy_covers_the_kernel_after_an_update(upgrade: Upgrade) -> None:
    """The pcrlock policy must still cover PCR 11 on the updated boot.

    This is the property the OTA depends on: the policy is built from the UKI
    descriptions, and a policy without PCR 11 authorises any kernel.
    """
    captured = upgrade.directory.parent / "v2-first-boot-pcrlock.json"
    policy = json.loads(captured.read_text())
    pcrs = {entry["pcr"] for entry in policy.get("pcrValues", [])}
    assert 11 in pcrs, (
        "the pcrlock policy after the OTA does not cover PCR 11 (kernel boot); "
        f"it covers {sorted(pcrs)}"
    )


@pytest.mark.after_upgrade
def test_pcrlock_alone_unlocks_the_updated_uki(upgrade: Upgrade) -> None:
    """Root must unlock from the pcrlock token after the UKI was replaced.

    The unmodified first boot of v2 cannot say which token unlocked it:
    systemd-cryptsetup does not log the token, and a value-based and a pcrlock
    token are both enrolled. Removing the value-based one makes the answer
    unambiguous: what is left is the pcrlock token and the recovery key.
    """
    machine = upgrade.machine
    v2 = upgrade.version_after
    arch = upgrade.arch
    evidence_path = upgrade.directory.parent / "unlock-evidence.txt"
    exports: dict[str, dict[int, dict]] = {}
    value: dict[str, list[int]] = {}
    for part in PARTITIONS:
        exported = _tokens(machine, part)
        exports[part] = exported
        value[part] = sorted(
            token_id
            for token_id, token in exported.items()
            if token.get("type") == "systemd-tpm2" and not _is_pcrlock(token)
        )
        assert any(_is_pcrlock(token) for token in exported.values()), (
            f"{part} has no pcrlock token; there is no binding to test"
        )
        assert any(pcrlock_token_ok(token) for token in exported.values()), (
            f"{part} pcrlock token lacks an NV policy or a non-empty policy hash"
        )
        assert any(
            token.get("type") == "systemd-recovery" for token in exported.values()
        ), f"{part} has no recovery token; enrollment is incomplete"
        # The enrol removes the value-based tokens on the first boot. If they
        # are already gone the test starts from its controlled state; any that
        # remain are removed below.

    lines = ["", "## controlled boot: every value-based TPM2 token removed"]
    for part in PARTITIONS:
        device = f"/dev/disk/by-partlabel/{part}"
        exported = exports[part]
        for token_id in value[part]:
            lines.append(
                f"removed {part} token {token_id}: " + _token_kind(exported[token_id])
            )
            removed = machine.ssh(
                "cryptsetup", "token", "remove", "--token-id", str(token_id), device
            )
            assert removed.returncode == 0, (
                f"could not remove {part} token {token_id}: {removed.stderr}"
            )
    for part in PARTITIONS:
        remaining = sorted(
            token_id
            for token_id, token in _tokens(machine, part).items()
            if token.get("type") == "systemd-tpm2" and not _is_pcrlock(token)
        )
        assert not remaining, (
            f"{part} still has value-based TPM tokens {remaining} before the "
            "controlled boot"
        )

    console_from = machine.log.stat().st_size if machine.log.exists() else 0
    try:
        _reboot(machine, timeout=UNLOCK_BOOT_TIMEOUT)
    except AssertionError:
        lines += ["", "the boot did not complete", ""]
        lines += _console_since(machine, console_from).splitlines()[-60:]
        with evidence_path.open("a") as handle:
            handle.write("\n".join(lines) + "\n")
        raise

    running = _os_release(machine)["VERSION_ID"]
    entries = _entries(machine)
    lines += ["", f"the controlled boot completed on v2 (running {running})"]
    with evidence_path.open("a") as handle:
        handle.write("\n".join(lines) + "\n")
    prompts = _record_unlock(machine, evidence_path, "pcrlock-only-boot", console_from, full=False)
    assert not prompts, (
        "the pcrlock-only boot asked for a passphrase or a recovery key:\n"
        + "\n".join(prompts)
    )
    assert running == v2, f"the controlled boot rolled back to {running}"
    blessed = f"Operator_{v2}_{arch}.efi"
    counted = f"Operator_{v2}_{arch}+1-2.efi"
    assert blessed in entries or counted in entries, (
        "the controlled boot neither kept the blessed entry nor decremented the "
        f"boot counter: {sorted(entries)}"
    )

def _cmdline_section(data: bytearray) -> tuple[int, int]:
    """(file offset, raw size) of the .cmdline section of a PE/UKI."""
    pe = struct.unpack_from("<I", data, 0x3C)[0]
    assert data[pe : pe + 4] == b"PE\0\0", "not a PE image"
    count = struct.unpack_from("<H", data, pe + 6)[0]
    optional = struct.unpack_from("<H", data, pe + 20)[0]
    table = pe + 24 + optional
    for index in range(count):
        entry = table + index * 40
        if data[entry : entry + 8].rstrip(b"\0") == b".cmdline":
            _, _, size, offset = struct.unpack_from("<IIII", data, entry + 8)
            return offset, size
    raise AssertionError("the UKI carries no .cmdline section")


def _mutate_kernel_argument(source: Path, target: Path) -> None:
    """Copy a UKI and change one kernel argument so its PCR 11 value moves.
    The command line is measured into PCR 11, so the copy boots (`audit=0` is a
    valid argument) while no description of the original can authorise it.
    Deleting the description and rewriting the policy is not an option: the
    policy's NV index refuses a rewrite once the boot has advanced PCR 11 (see
    docs/known-issues.md), which is why the negative case changes the kernel.
    """
    data = bytearray(source.read_bytes())
    offset, size = _cmdline_section(data)
    line = bytes(data[offset : offset + size]).split(b"\0", 1)[0]
    assert b"audit=1" in line, f"no audit=1 to change in the UKI cmdline: {line!r}"
    changed = line.replace(b"audit=1", b"audit=0", 1)
    data[offset : offset + size] = changed + bytes(size - len(changed))
    target.write_bytes(data)


def _sign_uki(source: Path, target: Path) -> None:
    """Sign a mutated UKI with the image's Secure Boot test key.

    A mutated UKI no longer matches its Authenticode signature, so firmware
    refuses to load it before the kernel runs and the TPM is never asked.
    Signing keeps the mutation (the changed PCR 11) while making the image
    bootable, which is what the negative test needs.
    """
    data_root = Path(os.environ.get("XDG_DATA_HOME", Path.home() / ".local/share"))
    keys = data_root / "operator/test-keys"
    key, cert = keys / "mkosi.key", keys / "mkosi.crt"
    assert key.is_file() and cert.is_file(), f"no image signing key at {keys}"
    target.unlink(missing_ok=True)
    signed = subprocess.run(
        [
            "sbsign",
            "--key",
            str(key),
            "--cert",
            str(cert),
            "--output",
            str(target),
            str(source),
        ],
        capture_output=True,
        text=True,
        env=CHILD_ENV,
    )
    assert signed.returncode == 0, (
        f"could not sign {source}: {signed.stdout}{signed.stderr}"
    )


@pytest.mark.after_upgrade
def test_pcrlock_refuses_an_undescribed_uki(upgrade: Upgrade) -> None:
    """A kernel the policy does not authorise must not unlock root.

    The policy authorises exactly the PCR 11 values that a .pcrlock
    description predicted. A copy of the running UKI with one changed kernel
    argument, re-signed with the image key so Secure Boot loads it, still
    boots, but PCR 11 no longer matches the policy, so the pcrlock token
    cannot unseal. The value-based tokens are removed first: while one exists
    it carries the boot regardless of PCR 11.
    """
    machine = upgrade.machine
    v2 = upgrade.version_after
    arch = upgrade.arch
    workdir = upgrade.directory.parent
    evidence_path = workdir / "undescribed-uki-evidence.txt"
    lines = ["## undescribed UKI: the TPM must refuse to unlock root", ""]

    def record(*extra: str) -> None:
        lines.extend(extra)
        evidence_path.write_text("\n".join(lines) + "\n")

    for part in PARTITIONS:
        device = f"/dev/disk/by-partlabel/{part}"
        exported = _tokens(machine, part)
        assert any(_is_pcrlock(token) for token in exported.values()), (
            f"{part} has no pcrlock token; there is no kernel binding to test"
        )
        assert any(pcrlock_token_ok(token) for token in exported.values()), (
            f"{part} pcrlock token lacks an NV policy or a non-empty policy hash"
        )
        assert any(
            token.get("type") == "systemd-recovery" for token in exported.values()
        ), f"{part} has no recovery token; enrollment is incomplete"
        for token_id, token in sorted(exported.items()):
            if token.get("type") != "systemd-tpm2" or _is_pcrlock(token):
                continue
            record(f"{part}: removing value token {token_id} ({_token_kind(token)})")
            removed = machine.ssh(
                "cryptsetup", "token", "remove", "--token-id", str(token_id), device
            )
            assert removed.returncode == 0, (
                f"could not remove {part} token {token_id}: {removed.stderr}"
            )

    source = workdir / f"Operator_{v2}_x86-64.efi"
    assert source.is_file(), f"no v2 UKI artifact at {source}"
    mutant = workdir / f"Operator_{int(v2) + 1}_{arch}+3-0.efi"
    unsigned = workdir / f"{mutant.name}.unsigned"
    _mutate_kernel_argument(source, unsigned)
    _sign_uki(unsigned, mutant)
    unsigned.unlink()
    verified = subprocess.run(
        ["sbverify", "--list", str(mutant)],
        capture_output=True,
        text=True,
        env=CHILD_ENV,
    )
    assert verified.returncode == 0, (
        "the re-signed mutant does not verify under Secure Boot: "
        f"{verified.stdout}{verified.stderr}"
    )

    installed = sorted(
        name for name in _entries(machine) if name.startswith(f"Operator_{v2}_")
    )
    assert installed, f"no v2 UKI on the ESP: {sorted(_entries(machine))}"
    installed_path = f"{UKI_DIR}/{installed[-1]}"
    mutant_path = f"{UKI_DIR}/{mutant.name}"

    uploaded = machine.ssh_bytes(
        "tee", mutant_path, data=mutant.read_bytes(), timeout=300
    )
    assert uploaded.returncode == 0, (
        "could not install the mutant UKI on the ESP: "
        + uploaded.stderr.decode(errors="replace")
    )
    record("", f"installed {mutant_path} on the ESP")

    def describe(uki: str, name: str) -> Path:
        out = f"/run/{name}.pcrlock"
        described = machine.ssh(
            "/usr/lib/systemd/systemd-pcrlock", "lock-uki", uki, f"--pcrlock={out}"
        )
        assert described.returncode == 0, (
            f"could not describe {uki}:\n{described.stdout}{described.stderr}"
        )
        fetched = machine.ssh("cat", out)
        assert fetched.returncode == 0, fetched.stderr
        path = workdir / f"{name}.pcrlock"
        path.write_text(fetched.stdout)
        return path

    reference = machine.ssh(
        "cat", f"/var/lib/pcrlock.d/650-uki.pcrlock.d/{installed[-1]}.pcrlock"
    )
    assert reference.returncode == 0, (
        "the running UKI has no installed .pcrlock description: " + reference.stderr
    )
    installed_description = workdir / "installed.pcrlock"
    installed_description.write_text(reference.stdout)
    described_now = describe(installed_path, "installed-now")
    mutated = describe(mutant_path, "mutant")

    def pcr11_records(path: Path) -> list[dict]:
        payload = json.loads(path.read_text())
        return [
            record for record in payload.get("records", []) if record.get("pcr") == 11
        ]

    installed_records = pcr11_records(installed_description)
    fresh_records = pcr11_records(described_now)
    mutant_records = pcr11_records(mutated)
    record(
        "",
        f"installed UKI: {installed_path}",
        f"mutant UKI: {mutant_path}",
        f"installed description PCR 11 records: {len(installed_records)}",
        f"fresh description PCR 11 records: {len(fresh_records)}",
        f"mutant description PCR 11 records: {len(mutant_records)}",
    )
    assert installed_records == fresh_records, (
        "the installed .pcrlock description does not match the running UKI; "
        "the policy may not authorise the kernel that is running"
    )
    assert mutant_records != installed_records, (
        "the mutant's PCR 11 description is identical to the installed one: the "
        "changed kernel argument did not move the measurement"
    )

    # Nothing describes the mutant, and nothing runs before the initrd unlock,
    # so the TPM must refuse to unseal the volume key.
    console_from = machine.log.stat().st_size if machine.log.exists() else 0
    with pytest.raises(AssertionError):
        _reboot(machine, timeout=UNLOCK_BOOT_TIMEOUT)

    console = _console_since(machine, console_from)
    prompts = [line for line in console.splitlines() if PROMPT.search(line)]
    record(
        "",
        f"the boot did not come back within {UNLOCK_BOOT_TIMEOUT}s (expected)",
        "",
        "### prompts seen on the console",
        *(prompts or ["none"]),
    )
    assert prompts, (
        "root stayed locked, but the console shows no unlock prompt; it may have "
        "failed for a reason other than the TPM refusing\n" + console
    )
