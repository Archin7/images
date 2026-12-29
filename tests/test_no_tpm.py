# SPDX-License-Identifier: GPL-3.0-or-later
"""End-to-end no-TPM first-boot flow (`make test-no-tpm`).

Boots the built image with no TPM device at all (`mkosi vm --tpm=no`)
on a persistent (mutable) disk and drives the real interactive
paths over the serial console:

1. The disk-passphrase prompt appears before any volume exists and
   survives past the root-device timeout with nothing entered
   (killing the VM then is the reboot-during-prompt case: the next
   boot asks again).
2. A mismatched pair retries, the correct pair creates root and
   swap with that passphrase as a password keyslot, and the wizard
   enrolls recovery keys for both volumes. Kill before the wizard
   creates a user.
3. The next boot prompts once to unlock, the wizard resumes
   (recovery already enrolled) and creates the admin user
   interactively; ssh comes up as that user, there is no TPM
   device, no pcrlock marker, and recovery tokens are present.
4. A guest reboot prompts again: a wrong passphrase retries and
   the correct one unlocks (cached for swap).
5. A reboot unlocked with the recovery keys parsed from boot 2's
   console unlocks both volumes.
6. A factory-reset boot returns to the passphrase prompt, recreates
   the volumes and re-enrolls recovery keys.

A second test boots a fresh disk fully credentialed (including
`operator.disk-passphrase`) and proves no passphrase prompt ever
appears, on creation or on reboot.

Hermetic: the image is staged under `.state/` on the workspace
filesystem (a persistent mutable copy must fit, and `/tmp` is a
small tmpfs); staging, console log and VM are removed in
`finally`. Each VM-backed test gets its own function-scoped VM, so
teardown releases the disk lock between tests. Plymouth is disabled
on the kernel command line (`plymouth.enable=0`): on desktop images
it would otherwise capture the ask-password prompts away from the
serial console this driver talks to. Set `OPERATOR_NOTPM_IMAGE_DIR`
to stage from a build made with `OUTPUT_DIR=` instead of the
default `mkosi.output`.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shlex
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

import pytest
from smokeenv import (
    CHILD_ENV,
    FIRSTBOOT_CREDENTIALS,
    ROOT,
    machine_state_path,
    ssh_control_exit,
)

DISK_PASS = "correcthorsebatterystaple"
WRONG_PASS = "wrongpassphrase99"
ADMIN_USER = "notpmuser"
ADMIN_PASSWORD = "r0sebudmaelstrom11/20/91aaaa"
MACHINE = "operator-notpm-" + hashlib.sha1(str(ROOT).encode()).hexdigest()[:8]
ANSI = re.compile(r"\x1b\[[0-9;?]*[ -/]*[@-~]|\x1b\][^\x07]*\x07|\x1b[@-Z\\-_]\r?")
PROMPTS = (
    "Choose a disk encryption passphrase",
    "Please enter passphrase or recovery key for disk",
    "Please enter passphrase for disk Operator-root",
    "Disk encryption passphrase for Operator-",
)
SETTINGS_CREDS = [
    c for c in FIRSTBOOT_CREDENTIALS if "username" not in c and "passwd" not in c
]


def clean(text: str) -> str:
    return ANSI.sub("", text)


def parse_recovery_key(text: str, part: str) -> str:
    """Join the two displayed recovery-key lines for `part` from console text."""
    idx = text.rfind(f"Recovery key ({part})")
    assert idx >= 0, f"no {part} recovery screen in console"
    groups = re.findall(r"[A-Za-z0-9]{8}(?:-[A-Za-z0-9]{8}){3}", text[idx:])
    assert len(groups) >= 2, f"only {groups} for {part}"
    return groups[0] + "-" + groups[1]


def test_parse_recovery_key_from_console() -> None:
    text = (
        "Recovery key (Operator-root)\n"
        "iefdvebv-gvlcetkg-crhvkeif-ctibning-\n"
        "tlncjeii-ulevfnvk-utnetkgi-ngdtrctf\n"
    )
    assert parse_recovery_key(text, "Operator-root") == (
        "iefdvebv-gvlcetkg-crhvkeif-ctibning"
        "-tlncjeii-ulevfnvk-utnetkgi-ngdtrctf"
    )


class NoTpmVM:
    """One persistent no-TPM VM lifetime across repeated mkosi launches."""

    def __init__(self, staging: Path, key: Path, cert: Path, work: Path) -> None:
        self.staging = staging
        self.key = key
        self.cert = cert
        self.work = work
        self.proc: subprocess.Popen[bytes] | None = None
        self._relay: threading.Thread | None = None
        self.log_path = work / "console.log"
        self.pos = 0

    def launch(
        self, extra_creds: list[str], label: str, kcl_extra: str | None = None
    ) -> None:
        self._reap_staging_leftovers()
        pubfile = self.work / "ssh" / f"ssh.authorized_keys.{ADMIN_USER}"
        pubfile.parent.mkdir(parents=True, exist_ok=True)
        pub = subprocess.run(
            ["ssh-keygen", "-y", "-f", str(self.key)],
            capture_output=True, text=True, check=True, env=CHILD_ENV,
        ).stdout
        pubfile.write_text(pub)
        args = [
            "uv", "run", "mkosi", "vm",
            f"--output-directory={self.staging}",
            "--ssh=always", f"--ssh-key={self.key}",
            f"--ssh-certificate={self.cert}",
            "--vsock=yes", "--register=no", "--tpm=no", "--console=native",
            f"--credential={pubfile}",
            "--machine", MACHINE,
        ]
        # Desktop images boot Plymouth (InitrdProfiles=plymouth), which
        # captures ask-password input on the graphical console; input
        # sent over serial would never reach the passphrase prompts.
        # plymouth.enable=0 keeps every prompt on the serial console.
        kcl = "plymouth.enable=0"
        if kcl_extra:
            kcl = f"{kcl} {kcl_extra}"
        args.append(f"--kernel-command-line-extra={kcl}")
        args += extra_creds
        self.pos = len(self.clean_text())
        # Relay mkosi stdout through a pipe we append ourselves: mkosi
        # reopens its stdout for QEMU via /proc/self/fd without O_APPEND,
        # so a plain log file would be overwritten from offset 0 and the
        # search cursor would never see the new guest output.
        log_handle = self.log_path.open("ab")

        def relay() -> None:
            stream = self.proc.stdout  # type: ignore[union-attr]
            try:
                while True:
                    chunk = os.read(stream.fileno(), 65536)
                    if not chunk:
                        break
                    log_handle.write(chunk)
                    log_handle.flush()
            except (OSError, ValueError):
                pass
            finally:
                log_handle.close()

        self.proc = subprocess.Popen(
            args, cwd=ROOT, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT, env=CHILD_ENV, start_new_session=True,
        )
        self._relay = threading.Thread(target=relay, daemon=True)
        self._relay.start()

    def send(self, data: str) -> None:
        assert self.proc is not None and self.proc.stdin is not None
        self.proc.stdin.write(data.encode())
        self.proc.stdin.flush()

    def clean_text(self) -> str:
        try:
            return clean(self.log_path.read_bytes().decode(errors="replace"))
        except OSError:
            return ""

    def wait_for(
        self, needle: str, timeout: float = 300, since: int | None = None
    ) -> str:
        start = self.pos if since is None else max(self.pos, since)
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if self.proc is not None and self.proc.poll() is not None:
                raise RuntimeError(
                    f"VM exited status={self.proc.returncode} waiting for {needle!r}\n"
                    + self.clean_text()[start:][-4000:]
                )
            text = self.clean_text()
            idx = text.find(needle, start)
            if idx >= 0:
                self.pos = idx + len(needle)
                return text[start:]
            time.sleep(0.5)
        raise TimeoutError(
            f"never saw {needle!r}\n" + self.clean_text()[start:][-6000:]
        )

    def wait_for_output_growth(self, timeout: float = 10) -> bool:
        """Poll until the console emits new output; False on timeout.

        Replaces blind sleeps between TUI keystrokes: the wizard redraws
        after each accepted key, so growth is the observable condition.
        Returns False (rather than raising) so a screen that does not
        redraw does not abort a flow the following wait_for will judge.
        """
        start = len(self.clean_text())
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if len(self.clean_text()) > start:
                return True
            if self.proc is not None and self.proc.poll() is not None:
                return False
            time.sleep(0.25)
        return False

    def _pids_referencing_staging(self) -> list[int]:
        needle = str(self.staging).encode()
        found = []
        for entry in os.listdir("/proc"):
            if not entry.isdigit():
                continue
            pid = int(entry)
            if pid == os.getpid():
                continue
            try:
                with open(f"/proc/{pid}/cmdline", "rb") as fh:
                    if needle in fh.read():
                        found.append(pid)
            except OSError:
                continue
        return found

    def _signal_targets(self, targets: set[int], sig: signal.Signals) -> None:
        for pid in targets:
            try:
                os.kill(pid, sig)
            except (ProcessLookupError, PermissionError):
                pass

    def _wait_gone(self, pids: set[int], timeout: float) -> bool:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if not [p for p in pids if os.path.exists(f"/proc/{p}")]:
                return True
            time.sleep(0.25)
        return not [p for p in pids if os.path.exists(f"/proc/{p}")]

    def _reap_staging_leftovers(self) -> None:
        # A previous launch's QEMU holding the .mutable disk makes the next
        # mkosi vm hang before the guest ever boots. Kill leftovers by the
        # full staging path in their cmdline and verify they are gone.
        leftovers = set(self._pids_referencing_staging())
        if not leftovers:
            return
        self._signal_targets(leftovers, signal.SIGTERM)
        if not self._wait_gone(leftovers, timeout=15):
            self._signal_targets(leftovers, signal.SIGKILL)
            self._wait_gone(leftovers, timeout=10)
        still = set(self._pids_referencing_staging())
        if still:
            raise RuntimeError(f"staging leftovers survived kill: {sorted(still)}")

    def kill(self) -> None:
        ssh_control_exit(MACHINE)
        proc = self.proc
        targets = set(self._pids_referencing_staging())
        if proc is not None:
            targets.add(proc.pid)
            if proc.poll() is None:
                try:
                    os.killpg(proc.pid, signal.SIGTERM)
                except ProcessLookupError:
                    pass
                self._signal_targets(targets, signal.SIGTERM)
                try:
                    proc.wait(timeout=15)
                except subprocess.TimeoutExpired:
                    try:
                        os.killpg(proc.pid, signal.SIGKILL)
                    except ProcessLookupError:
                        pass
                    self._signal_targets(targets, signal.SIGKILL)
                    try:
                        proc.wait(timeout=10)
                    except subprocess.TimeoutExpired:
                        pass
        self.proc = None
        if self._relay is not None:
            self._relay.join(timeout=10)
            self._relay = None
        self._reap_staging_leftovers()

    def ssh(
        self, *command: str, timeout: float = 120
    ) -> subprocess.CompletedProcess[str]:
        # Direct vsock ssh as the wizard admin: root stays locked by design
        # (passwd -l root) and sshd refuses it even with a matching key.
        state = json.loads(machine_state_path(MACHINE).read_text())
        cid = re.search(r"VSOCK-CONNECT:(\d+)", state["ProxyCommand"]).group(1)  # type: ignore[union-attr]
        proxy = (
            f"{shlex.quote(sys.executable)} "
            f"{shlex.quote(str(ROOT / 'tests' / 'vsock_proxy.py'))} {cid} %p"
        )
        argv = [
            "ssh", "-i", str(self.key), "-F", "none",
            "-o", "UserKnownHostsFile=/dev/null",
            "-o", "StrictHostKeyChecking=no", "-o", "LogLevel=ERROR",
            "-o", "BatchMode=yes", "-o", "ConnectTimeout=30",
            "-o", f"ProxyCommand={proxy}", f"{ADMIN_USER}@mkosi", *command,
        ]
        return subprocess.run(
            argv, cwd=ROOT, capture_output=True, text=True,
            env=CHILD_ENV, timeout=timeout,
        )

    def activate_home_on_console(self) -> None:
        # On desktop-family images the admin is a systemd-homed user. Its
        # area is inactive after creation and after every reboot, and sshd
        # cannot read ~/.ssh/authorized_keys from an inactive area: key
        # auth fails with PAM bad_ident ("Permission denied") even though
        # the key is installed correctly. A local password login is what
        # activates the area (pam_systemd_home), so do that first login on
        # the serial console, then log back out. This mirrors a real first
        # local login; it does not weaken the ssh check that follows.
        for _ in range(3):
            # Fresh offsets each attempt: a username sent before agetty
            # has started reading is echoed and discarded, so only trust
            # the login once its Password: prompt actually appears.
            off = len(self.clean_text())
            try:
                self.wait_for("login:", timeout=90, since=off)
            except Exception:
                return
            self.send(ADMIN_USER + "\r")
            try:
                self.wait_for("Password:", timeout=30, since=off)
            except Exception:
                continue
            self.send(ADMIN_PASSWORD + "\r")
            try:
                self.wait_for("~]$", timeout=60, since=off)
            except Exception:
                continue
            off = len(self.clean_text())
            self.send("exit\r")
            try:
                self.wait_for("login:", timeout=30, since=off)
            except Exception:
                pass
            return

    def wait_ssh(self, timeout: float = 360) -> None:
        deadline = time.monotonic() + timeout
        last = ""
        activated = False
        while time.monotonic() < deadline:
            try:
                res = self.ssh("true", timeout=20)
                if res.returncode == 0:
                    return
                last = (res.stderr or "").strip()[-500:]
                if not activated and "Permission denied" in last:
                    activated = True
                    self.activate_home_on_console()
            except Exception as exc:
                last = repr(exc)
            if self.proc is not None and self.proc.poll() is not None:
                raise RuntimeError(
                    f"VM exited waiting for ssh status={self.proc.returncode}"
                )
            time.sleep(1)
        raise TimeoutError(
            f"ssh never came up\nlast ssh error: {last}\n"
            + self.clean_text()[-6000:]
        )

    def sh(
        self, script: str, timeout: float = 180
    ) -> subprocess.CompletedProcess[str]:
        return self.ssh(
            f"printf '%s\\n' {shlex.quote(ADMIN_PASSWORD)} "
            f"| sudo -S -- sh -c {shlex.quote(script)}",
            timeout=timeout,
        )


def _stage_image(source: Path, image: Path, staging: Path) -> None:
    prefix = image.name.removesuffix(".raw")
    wanted = {image.name, prefix, f"{prefix}.efi", f"{prefix}.manifest"}
    for entry in sorted(source.iterdir()):
        if entry.name not in wanted:
            continue
        target = staging / entry.name
        if entry.is_symlink():
            target.symlink_to(os.readlink(entry))
        elif entry.is_file():
            # Copy, never hardlink: mkosi locks the staged disk while a VM
            # runs, and a hardlink shares the source inode, so a second
            # staging of the same build collides with the first VM's lock.
            if entry.stat().st_size > 1_000_000:
                subprocess.run(
                    ["cp", "--sparse=always", str(entry), str(target)],
                    check=True, env=CHILD_ENV, capture_output=True, text=True,
                )
            else:
                shutil.copy2(entry, target)
    history_dir = staging / ".mkosi-private" / "history"
    history_dir.mkdir(parents=True, exist_ok=True)
    source_history = source / ".mkosi-private" / "history" / "latest.json"
    history: dict = {}
    if source_history.is_file():
        try:
            history = json.loads(source_history.read_text())
        except ValueError:
            history = {}
    history["OutputDirectory"] = str(staging)
    (history_dir / "latest.json").write_text(
        json.dumps(history, indent=2) + "\n"
    )


def _generate_ssh_key(directory: Path) -> tuple[Path, Path]:
    directory.mkdir(parents=True, exist_ok=True)
    key = directory / "notpm.key"
    cert = directory / "notpm.crt"
    subprocess.run(
        ["openssl", "req", "-new", "-x509", "-newkey", "rsa:2048",
         "-keyout", str(key), "-out", str(cert), "-nodes", "-days", "1",
         "-subj", "/CN=operator-notpm"],
        check=True, env=CHILD_ENV, capture_output=True, text=True,
    )
    return key, cert


def _make_vm(work: Path) -> NoTpmVM:
    source = Path(
        os.environ.get("OPERATOR_NOTPM_IMAGE_DIR", ROOT / "mkosi.output")
    )
    images = sorted(
        source.glob("Operator_*_x86-64.raw"), key=lambda p: p.stat().st_mtime
    )
    assert images, (
        f"no built image in {source}; run `make build` first "
        "(or set OPERATOR_NOTPM_IMAGE_DIR to a scratch build output)"
    )
    # Stage on the workspace filesystem (.state/, gitignored): /tmp is a
    # small tmpfs that fills with stale multi-GiB .mutable images.
    staging_root = ROOT / ".state" / "no-tpm-test"
    staging_root.mkdir(parents=True, exist_ok=True)
    staging = Path(tempfile.mkdtemp(prefix="opnotpm-", dir=staging_root))
    _stage_image(source, images[-1], staging)
    key, cert = _generate_ssh_key(work / "ssh")
    return NoTpmVM(staging, key, cert, work)


def _cleanup(vm: NoTpmVM) -> None:
    try:
        vm.kill()
    except Exception:
        pass
    ssh_control_exit(MACHINE)
    # mkosi locks the staged disk while its VM lives; never delete it
    # from under a survivor, or the next launch fails with a lock error.
    deadline = time.monotonic() + 15
    while time.monotonic() < deadline:
        if not vm._pids_referencing_staging():
            break
        time.sleep(0.5)
    survivors = vm._pids_referencing_staging()
    if survivors:
        raise RuntimeError(f"VM processes still hold staging {vm.staging}: {survivors}")
    shutil.rmtree(vm.staging, ignore_errors=True)


def _enter_recovery(vm: NoTpmVM) -> None:
    vm.wait_for("Recovery key (Operator-root)", timeout=300)
    vm.send("\r")
    vm.wait_for("Press Enter once you have written it down", timeout=120)
    vm.send("\r")
    vm.wait_for("Recovery key (Operator-swap)", timeout=300)
    vm.send("\r")
    vm.wait_for("Press Enter once you have written it down", timeout=120)
    vm.send("\r")


def _create_volumes(vm: NoTpmVM) -> None:
    vm.wait_for("Choose a disk encryption passphrase", timeout=420)
    vm.send(DISK_PASS + "\r")
    vm.wait_for("Repeat the disk encryption passphrase", timeout=120)
    vm.send(DISK_PASS + "\r")
    vm.wait_for("Disk encryption passphrase set", timeout=180)
    vm.wait_for("Disk encryption passphrase for Operator-root", timeout=600)
    vm.send(DISK_PASS + "\r")
    vm.wait_for("Disk encryption passphrase for Operator-swap", timeout=600)
    vm.send(DISK_PASS + "\r")


@pytest.fixture  # function-scoped: teardown must release the disk lock before the next test launches
def notpm_vm(tmp_path_factory: pytest.TempPathFactory) -> NoTpmVM:
    work = tmp_path_factory.mktemp("notpm")
    vm = _make_vm(work)
    try:
        yield vm
    finally:
        _cleanup(vm)


@pytest.mark.notpm
def test_no_tpm_end_to_end(notpm_vm: NoTpmVM) -> None:
    vm = notpm_vm
    # Boot 0: prompt appears, poll past the 90s root-device timeout with
    # nothing entered (failing as soon as the boot gives up), then kill
    # (reboot-during-prompt must resume next boot).
    vm.launch(SETTINGS_CREDS, "boot0-reboot-during-prompt")
    vm.wait_for("Choose a disk encryption passphrase", timeout=420)
    deadline = time.monotonic() + 95
    while time.monotonic() < deadline:
        tail = vm.clean_text()[vm.clean_text().rfind(
            "Choose a disk encryption passphrase"
        ):]
        assert "Timed out waiting for device" not in tail, tail[-3000:]
        assert "You are in emergency mode" not in tail, tail[-3000:]
        if vm.proc is not None and vm.proc.poll() is not None:
            raise AssertionError(
                f"VM exited during prompt wait status={vm.proc.returncode}\n"
                + tail[-3000:]
            )
        time.sleep(0.5)
    vm.kill()

    # Boot 1: mismatch retry, correct pair, recovery enrollment, kill before
    # wizard completion (no user yet).
    vm.launch(SETTINGS_CREDS, "boot1-create")
    vm.wait_for("Choose a disk encryption passphrase", timeout=420)
    vm.send(DISK_PASS + "\r")
    vm.wait_for("Repeat the disk encryption passphrase", timeout=120)
    vm.send(WRONG_PASS + "\r")
    vm.wait_for("passphrases do not match", timeout=120)
    vm.wait_for("Choose a disk encryption passphrase", timeout=120)
    vm.send(DISK_PASS + "\r")
    vm.wait_for("Repeat the disk encryption passphrase", timeout=120)
    vm.send(DISK_PASS + "\r")
    vm.wait_for("Disk encryption passphrase set", timeout=180)
    vm.wait_for("Disk encryption passphrase for Operator-root", timeout=600)
    vm.send(DISK_PASS + "\r")
    vm.wait_for("Disk encryption passphrase for Operator-swap", timeout=600)
    vm.send(DISK_PASS + "\r")
    _enter_recovery(vm)
    vm.kill()

    # Boot 2: single unlock prompt, wizard resumes (recovery done), create
    # the admin user interactively, then ssh checks.
    vm.launch(SETTINGS_CREDS, "boot2-resume")
    vm.wait_for(
        "Please enter passphrase or recovery key for disk Operator-root",
        timeout=600,
    )
    vm.send(DISK_PASS + "\r")
    vm.wait_for("Operator First Boot", timeout=600)
    vm.wait_for_output_growth()
    for _ in range(4):
        vm.send("\x1b[B")
        vm.wait_for_output_growth(timeout=2)
    vm.send("\r")  # Admin user form
    vm.wait_for_output_growth()
    vm.send(ADMIN_USER)
    vm.send("\r")
    vm.wait_for_output_growth(timeout=5)
    vm.send(ADMIN_PASSWORD)
    vm.send("\r")
    vm.wait_for_output_growth(timeout=5)
    vm.send(ADMIN_PASSWORD)
    vm.send("\r")
    vm.wait_for_output_growth(timeout=5)
    vm.wait_for("Username and password look good", timeout=120)
    vm.send("\r")
    vm.wait_for_output_growth()
    vm.send("\x1b[B\x1b[B")
    vm.wait_for_output_growth(timeout=5)
    vm.send("\r")  # Done
    vm.wait_for_output_growth(timeout=5)
    vm.send("\x1b[B\x1b[B")
    vm.wait_for_output_growth(timeout=5)
    vm.send("\r")  # Done
    vm.wait_ssh(timeout=600)
    ssh_control_exit(MACHINE)
    checks = vm.sh(
        "echo HOST=$(hostname); id notpmuser; "
        "ls -l /dev/tpmrm0 /dev/tpm0 2>&1; "
        "test -e /var/lib/.pcrlock-enrolled && echo MARKER_PRESENT || echo MARKER_ABSENT; "
        f"id {ADMIN_USER}; "
        "for p in Operator-root Operator-swap; do echo ==$p; "
        "cryptsetup luksDump /dev/disk/by-partlabel/$p 2>&1 "
        "| grep -iE 'token|systemd-recovery|tpm2'; done; "
        "journalctl --no-pager -b 0 2>/dev/null "
        "| grep -iE 'operator-disk-passphrase|pcrlock-enroll' | head -40"
    )
    assert checks.returncode == 0, checks.stderr
    assert ADMIN_USER in checks.stdout
    assert "MARKER_ABSENT" in checks.stdout
    assert checks.stdout.count("systemd-recovery") >= 2, checks.stdout
    assert "operator-disk-passphrase" in checks.stdout
    vm.sh("bootctl set-timeout 0", timeout=60)
    boot2_id = vm.sh("cat /proc/sys/kernel/random/boot_id").stdout.strip()

    # Boot 3: guest reboot, wrong passphrase retries, correct one unlocks.
    off = len(vm.clean_text())
    vm.sh("systemctl reboot", timeout=60)
    ssh_control_exit(MACHINE)
    vm.wait_for(
        "Please enter passphrase or recovery key for disk Operator-root",
        timeout=600, since=off,
    )
    vm.send(WRONG_PASS + "\r")
    vm.wait_for(
        "Please enter passphrase or recovery key for disk Operator-root",
        timeout=180, since=off,
    )
    vm.send(DISK_PASS + "\r")
    vm.wait_ssh(timeout=600)
    boot3_id = vm.sh("cat /proc/sys/kernel/random/boot_id").stdout.strip()
    assert boot3_id and boot3_id != boot2_id

    # Boot 4: recovery-key unlock for root and swap.
    full = vm.clean_text()
    root_recovery = parse_recovery_key(full, "Operator-root")
    swap_recovery = parse_recovery_key(full, "Operator-swap")
    off = len(vm.clean_text())
    vm.sh("systemctl reboot", timeout=60)
    ssh_control_exit(MACHINE)
    vm.wait_for(
        "Please enter passphrase or recovery key for disk Operator-root",
        timeout=600, since=off,
    )
    vm.send(root_recovery + "\r")
    try:
        vm.wait_for(
            "Please enter passphrase or recovery key for disk Operator-swap",
            timeout=180,
        )
        vm.send(swap_recovery + "\r")
    except TimeoutError:
        pass  # swap may already be unlocked via the cached passphrase
    vm.wait_ssh(timeout=600)
    final = vm.sh("ls /dev/tpm* 2>&1; cat /proc/sys/kernel/random/boot_id")
    assert final.returncode == 0, final.stderr
    assert "/dev/tpm" not in final.stdout or "No such" in final.stdout
    vm.sh("systemctl poweroff", timeout=60)
    deadline = time.monotonic() + 30
    while time.monotonic() < deadline:
        if vm.proc is None or vm.proc.poll() is not None:
            break
        time.sleep(0.5)
    vm.kill()

    # Factory reset: prompt returns, volumes recreated, recovery re-enrolled,
    # wizard reruns.
    vm.launch(
        SETTINGS_CREDS, "factory-reset-boot", kcl_extra="systemd.factory_reset=1"
    )
    _create_volumes(vm)
    _enter_recovery(vm)
    vm.wait_for("Operator First Boot", timeout=300)
    vm.kill()


def _wait_ssh_no_prompt(vm: NoTpmVM, inner_start: int, timeout: float = 900) -> None:
    deadline = time.monotonic() + timeout
    last = ""
    activated = False
    while time.monotonic() < deadline:
        hit = [p for p in PROMPTS if p in vm.clean_text()[inner_start:]]
        assert not hit, f"passphrase prompt appeared despite credential: {hit}"
        try:
            res = vm.ssh("true", timeout=20)
            if res.returncode == 0:
                return
            last = (res.stderr or "").strip()[-500:]
            if not activated and "Permission denied" in last:
                activated = True
                vm.activate_home_on_console()
        except Exception as exc:
            last = repr(exc)
        if vm.proc is not None and vm.proc.poll() is not None:
            raise RuntimeError(f"VM exited status={vm.proc.returncode} waiting for ssh")
        time.sleep(1)
    raise TimeoutError(f"ssh never came up\nlast ssh error: {last}")


@pytest.mark.notpm
def test_no_tpm_credentialed_boot_no_prompt(notpm_vm: NoTpmVM) -> None:
    vm = notpm_vm
    try:
        creds = [
            *SETTINGS_CREDS,
            f"--credential=firstboot.username={ADMIN_USER}",
            f"--credential=passwd.plaintext-password.{ADMIN_USER}={ADMIN_PASSWORD}",
            f"--credential=operator.disk-passphrase={DISK_PASS}",
        ]
        start = len(vm.clean_text())
        vm.launch(creds, "cred-boot1")
        _wait_ssh_no_prompt(vm, start)
        ssh_control_exit(MACHINE)
        text = vm.clean_text()[start:]
        assert not [p for p in PROMPTS if p in text]
        assert (
            "Using disk encryption passphrase from the "
            "operator.disk-passphrase credential." in text
        )
        checks = vm.sh(
            "echo HOST=$(hostname); id notpmuser; "
            "ls -l /dev/tpmrm0 /dev/tpm0 2>&1; "
            "test -e /var/lib/.pcrlock-enrolled && echo MARKER_PRESENT || echo MARKER_ABSENT; "
            "cat /usr/lib/systemd/system/systemd-cryptsetup@.service.d/10-operator-no-tpm.conf; "
            "for p in Operator-root Operator-swap; do echo ==$p; "
            "cryptsetup luksDump /dev/disk/by-partlabel/$p 2>&1 "
            "| grep -iE 'token|systemd-recovery'; done"
        )
        assert checks.returncode == 0, checks.stderr
        assert "MARKER_ABSENT" in checks.stdout
        assert (
            "ImportCredential=operator.disk-passphrase:cryptsetup.passphrase"
            in checks.stdout
        )
        assert checks.stdout.count("systemd-recovery") >= 2, checks.stdout
        off = len(vm.clean_text())
        vm.sh("systemctl reboot", timeout=60)
        ssh_control_exit(MACHINE)
        _wait_ssh_no_prompt(vm, off)
        tail = vm.clean_text()[off:]
        assert not [p for p in PROMPTS if p in tail]
    finally:
        vm.kill()
