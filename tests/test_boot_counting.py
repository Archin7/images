# SPDX-License-Identifier: GPL-3.0-or-later
"""End-to-end systemd-boot boot counting (`make test-bootcount`).

The factory UKI carries the literal `+@l-@d` placeholder and is never
counted, so the image smoke suite cannot see counting engage. This test
drives one VM lifetime through repeated *real* systemd-boot boots (the
`mkosi vm` QEMU/OVMF path, never a direct-kernel shortcut):

1. Boot the factory entry. It is the only entry, `loader.conf` has no
   `default` line, and the mark-good chain is armed (preset-enables
   `systemd-boot-check-no-failures.service`).
2. Rename the factory UKI to `+3-0` -- exactly the filename the sysupdate
   UKI transfer installs (`TriesLeft=3`, `TriesDone=0`,
   `MatchPattern=%M_@v_%a+@l-@d.efi`; `test_update.py` proves sysupdate
   itself installs that name). Reboot clean: systemd-boot must select
   the counted entry, set `LoaderBootCountPath`, and the
   check-no-failures -> boot-complete -> bless-boot chain must drop the
   counter (plain entry, "Marked boot as 'good'").
3. Copy the blessed UKI to the previous version's plain name (the
   layout sysupdate's `InstancesMax=2` keeps: current plus previous),
   install one always-failing unit, reset the counter to `+3-0`, and
   reboot three times. Each boot must decrement (`+2-1`, `+1-2`,
   `+0-3`): the health check fails, `boot-complete.target` is never
   reached, and bless-boot never runs. A failing unit is the exact
   input `systemd-boot-check-no-failures` gates on, so this exercises
   the documented rollback path, not a counter rename by hand.
4. Remove the failing unit and reboot: the exhausted `+0-3` entry must
   stay put while systemd-boot selects the previous plain entry, which
   boots clean. Reboot once more: still the previous entry (exhaustion
   is sticky, and with no `default @saved` nothing pins the old entry;
   fallback comes from the exhausted counter sorting last).

Hermetic: the built image is staged under the worktree `.state/` tree
(on the large root filesystem, not quota-capped tmpfs `/tmp`), reached
through a short `$XDG_RUNTIME_DIR` symlink so swtpm's AF_UNIX socket path
stays short, so every run gets fresh TPM state; the staging symlink,
staging directory and VM are removed in `finally`. Set
`OPERATOR_BOOTCOUNT_IMAGE_DIR` to stage from a build made with
`OUTPUT_DIR=` instead of the default `mkosi.output`.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import signal
import subprocess
import tempfile
import time
from pathlib import Path

import pytest
from smokeenv import (
    CHILD_ENV,
    FIRSTBOOT_CREDENTIALS,
    ROOT,
    ssh_argv,
    ssh_control_exit,
)

MACHINE = "operator-bootcount-" + hashlib.sha1(str(ROOT).encode()).hexdigest()[:8]
UKI_DIR = "/boot/EFI/Linux"
SSH_TIMEOUT = 300
REBOOT_TIMEOUT = 360
JOURNAL_TIMEOUT = 120
FAIL_UNIT = "bootcount-fail.service"
EPHEMERAL_COPY = re.compile(r"-[0-9a-f]{16}$")
COUNTER_NAME = re.compile(
    r"Operator_(\d+)_([^+]+?)(?:\+(\d+)-(\d+))?\.efi$"
    r"|Operator_(\d+)_([^+]+)\+@l-@d\.efi$"
)


def parse_counter(name: str) -> tuple[str, str, int | None, int | None]:
    """(version, arch, tries-left, tries-done); counters None when uncounted."""
    match = COUNTER_NAME.match(name)
    assert match, f"not an Operator UKI entry name: {name!r}"
    if match.group(5) is not None:
        return match.group(5), match.group(6), None, None
    left, done = match.group(3), match.group(4)
    return (
        match.group(1),
        match.group(2),
        int(left) if left is not None else None,
        int(done) if done is not None else None,
    )


def selected_id(bootctl_list: str) -> str | None:
    """The entry id `bootctl list` marks selected, or None."""
    lines = bootctl_list.splitlines()
    for index, line in enumerate(lines):
        if "(selected)" in line:
            for following in lines[index + 1 :]:
                found = re.search(r"id:\s+(\S+)", following)
                if found:
                    return found.group(1)
                if following.strip().startswith("type:"):
                    break
    return None


def test_parse_counter_names() -> None:
    plain = parse_counter("Operator_20261223232934_x86-64.efi")
    assert plain == ("20261223232934", "x86-64", None, None)
    factory = parse_counter("Operator_20261223232934_x86-64+@l-@d.efi")
    assert factory == ("20261223232934", "x86-64", None, None)
    counted = parse_counter("Operator_20261223232934_x86-64+2-1.efi")
    assert counted == ("20261223232934", "x86-64", 2, 1)


def test_selected_id_from_bootctl_list() -> None:
    listing = (
        "           type: Boot Loader Specification Type #2 (UKI, .efi)\n"
        "          title: Operator 20261223232934 (default) (selected)\n"
        "             id: Operator_20261223232934_x86-64.efi\n"
        "\n"
        "           type: Automatic\n"
        "          title: Reboot Into Firmware Interface\n"
        "             id: auto-reboot-to-firmware-setup\n"
    )
    assert selected_id(listing) == "Operator_20261223232934_x86-64.efi"
    assert selected_id(listing.replace(" (selected)", "")) is None


class CountedMachine:
    """One VM lifetime; every reboot goes through systemd-boot again."""

    def __init__(
        self,
        proc: subprocess.Popen[bytes],
        log: Path,
        name: str,
        evidence: Path,
    ) -> None:
        self.proc = proc
        self.log = log
        self.name = name
        self.evidence_path = evidence
        self._evidence: list[str] = []

    def record(self, *lines: str) -> None:
        self._evidence.extend(str(line) for line in lines)
        with self.evidence_path.open("a") as handle:
            handle.write("\n".join(str(line) for line in lines) + "\n")

    def evidence_tail(self, chars: int = 3000) -> str:
        return "\n".join(self._evidence)[-chars:]

    def console(self, lines: int = 40) -> str:
        try:
            text = self.log.read_text(errors="replace").splitlines()
        except OSError as exc:
            return f"(cannot read {self.log}: {exc})"
        return f"VM console log {self.log}:\n" + "\n".join(text[-lines:])

    def fail(self, message: str) -> None:
        raise AssertionError(
            message
            + "\n--- boot-counting evidence (tail) ---\n"
            + self.evidence_tail()
            + "\n"
            + self.console()
        )

    def ssh(
        self, *command: str, timeout: float = 120
    ) -> subprocess.CompletedProcess[str]:
        try:
            argv = ssh_argv(self.name, command)
            if argv is not None:
                return subprocess.run(
                    argv, cwd=ROOT, capture_output=True, text=True,
                    env=CHILD_ENV, timeout=timeout,
                )
            return subprocess.run(
                ["uv", "run", "mkosi", "--machine", self.name, "ssh", "--", *command],
                cwd=ROOT, capture_output=True, text=True, env=CHILD_ENV,
                timeout=timeout,
            )
        except subprocess.TimeoutExpired:
            raise RuntimeError(
                f"`mkosi ssh {' '.join(command)}` hung for {timeout:.0f}s\n"
                + self.console()
            ) from None

    def sh(self, script: str, timeout: float = 180) -> subprocess.CompletedProcess[str]:
        # One shell string: direct ssh joins argv with spaces, so a
        # `bash -c <script>` pair would mangle multi-word scripts; the
        # guest parses this single string exactly once.
        return self.ssh(script, timeout=timeout)

    def reset_ssh(self) -> None:
        ssh_control_exit(self.name)


def _stage_image(source: Path, image: Path, staging: Path) -> str:
    """Copy one build's artifacts into the short staging directory.

    Returns the image version. TPM state, mutable copies and mkosi's
    ephemeral leftovers are excluded: every run starts from the
    pristine image with fresh TPM state.
    """
    match = re.match(r"Operator_(\d+)_x86-64", image.name)
    assert match, f"cannot read a version from {image.name}"
    version = match.group(1)
    # Only the bootable disk image (and its version symlink/UKI/manifest)
    # is staged: the split usr/esp/verity artifacts are extracts of the
    # same partitions and `mkosi vm` boots the whole-disk image.
    prefix = image.name.removesuffix(".raw")
    wanted = {image.name, prefix, f"{prefix}.efi", f"{prefix}.manifest"}
    for entry in sorted(source.iterdir()):
        name = entry.name
        if name not in wanted:
            continue
        target = staging / name
        if entry.is_symlink():
            target.symlink_to(os.readlink(entry))
        elif entry.is_file():
            try:
                os.link(entry, target)
            except OSError:
                # Cross-device (or filesystem without hardlinks): sparse
                # copy keeps the multi-GiB images from materialising
                # their holes on tmpfs.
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
    (history_dir / "latest.json").write_text(json.dumps(history, indent=2) + "\n")
    return version


def _generate_ssh_key(directory: Path) -> tuple[Path, Path]:
    key = directory / "bootcount.key"
    cert = directory / "bootcount.crt"
    subprocess.run(
        ["openssl", "req", "-new", "-x509", "-newkey", "rsa:2048",
         "-keyout", str(key), "-out", str(cert), "-nodes", "-days", "1",
         "-subj", "/CN=operator-bootcount"],
        check=True, env=CHILD_ENV, capture_output=True, text=True,
    )
    return key, cert


def _stop(proc: subprocess.Popen[bytes]) -> None:
    if proc.poll() is not None:
        return
    try:
        os.killpg(proc.pid, signal.SIGTERM)
    except ProcessLookupError:
        return
    try:
        proc.wait(timeout=15)
    except subprocess.TimeoutExpired:
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        proc.wait(timeout=5)


@pytest.fixture(scope="module")
def counted_vm(tmp_path_factory: pytest.TempPathFactory):
    """Boot the built image once, from a short staging output directory."""
    source = Path(
        os.environ.get("OPERATOR_BOOTCOUNT_IMAGE_DIR", ROOT / "mkosi.output")
    )
    images = sorted(
        source.glob("Operator_*_x86-64.raw"), key=lambda p: p.stat().st_mtime
    )
    assert images, (
        f"no built image in {source}; run `make build` first "
        "(or set OPERATOR_BOOTCOUNT_IMAGE_DIR to a scratch build output)"
    )
    work = tmp_path_factory.mktemp("bootcount")
    key, cert = _generate_ssh_key(work)
    # Stage on the root filesystem under .state (multi-GiB image; /tmp is
    # tmpfs and quota-capped on this host), but boot through a short
    # $XDG_RUNTIME_DIR symlink: swtpm binds <output>.tpmstate/sock and the
    # deep worktree path breaks that AF_UNIX bind.
    staging_root = ROOT / ".state" / "bootcount-test"
    staging_root.mkdir(parents=True, exist_ok=True)
    staging_real = Path(tempfile.mkdtemp(prefix="opbc-", dir=staging_root))
    runtime = Path(os.environ.get("XDG_RUNTIME_DIR") or "/tmp")
    staging_link = runtime / f"opbc-{staging_real.name}"
    staging_link.unlink(missing_ok=True)
    staging_link.symlink_to(staging_real, target_is_directory=True)
    staging = staging_link
    proc: subprocess.Popen[bytes] | None = None
    log_handle = None
    try:
        _stage_image(source, images[-1], staging)
        log_path = work / "vm.log"
        log_handle = log_path.open("wb")
        proc = subprocess.Popen(
            ["uv", "run", "mkosi", "vm", f"--output-directory={staging}",
             "--ephemeral=yes", "--ssh=always", f"--ssh-key={key}",
             f"--ssh-certificate={cert}", "--vsock=yes", "--register=no",
             "--console=read-only", "--machine", MACHINE,
             *FIRSTBOOT_CREDENTIALS],
            cwd=ROOT, stdout=log_handle, stderr=subprocess.STDOUT,
            env=CHILD_ENV, start_new_session=True,
        )
        vm = CountedMachine(proc, log_path, MACHINE, work / "evidence.txt")
        vm.record(f"vm pid={proc.pid} machine={MACHINE} staging={staging} "
                  f"source image={images[-1]}")
        deadline = time.monotonic() + SSH_TIMEOUT
        while time.monotonic() < deadline:
            try:
                if vm.ssh("true", timeout=20).returncode == 0:
                    break
            except RuntimeError:
                pass
            if proc.poll() is not None:
                vm.fail(f"the VM exited early (status {proc.returncode})")
            time.sleep(0.5)
        else:
            vm.fail("the guest never became reachable on the factory boot")
        yield vm
    finally:
        if proc is not None:
            _stop(proc)
        if log_handle is not None:
            log_handle.close()
        ssh_control_exit(MACHINE)
        shutil.rmtree(staging_real, ignore_errors=True)
        staging_link.unlink(missing_ok=True)


def _entries(vm: CountedMachine) -> set[str]:
    listing = vm.ssh("ls", UKI_DIR)
    assert listing.returncode == 0, listing.stderr
    return set(listing.stdout.split())


def _version(vm: CountedMachine) -> str:
    result = vm.ssh("grep", "^VERSION_ID=", "/usr/lib/os-release", timeout=30)
    assert result.returncode == 0, result.stderr
    return result.stdout.strip().split("=", 1)[-1].strip('"')


def _boot_id(vm: CountedMachine) -> str:
    result = vm.ssh("cat", "/proc/sys/kernel/random/boot_id", timeout=30)
    return result.stdout.strip() if result.returncode == 0 else ""


def _journal(vm: CountedMachine) -> str:
    result = vm.ssh("journalctl", "-b", "--no-pager", timeout=180)
    assert result.returncode == 0, result.stderr
    return result.stdout


def _wait_journal(vm: CountedMachine, needle: str) -> str:
    deadline = time.monotonic() + JOURNAL_TIMEOUT
    text = ""
    while time.monotonic() < deadline:
        text = _journal(vm)
        if needle in text:
            return text
        time.sleep(2)
    vm.fail(f"the journal never showed {needle!r}")
    return text  # unreachable; fail() raises


def _system_running(vm: CountedMachine) -> str:
    result = vm.ssh("systemctl", "is-system-running", timeout=60)
    return result.stdout.strip()


def _wait_system_running(vm: CountedMachine, expected: str) -> None:
    deadline = time.monotonic() + JOURNAL_TIMEOUT
    while time.monotonic() < deadline:
        try:
            if _system_running(vm) == expected:
                return
        except RuntimeError:
            pass
        time.sleep(2)
    vm.fail(f"the system never reached {expected!r}")


def _assert_no_loader_default(vm: CountedMachine) -> None:
    loader = vm.ssh("cat", "/boot/loader/loader.conf")
    assert loader.returncode == 0, loader.stderr
    active = [
        line.strip() for line in loader.stdout.splitlines()
        if line.strip() and not line.strip().startswith("#")
    ]
    if any(line.startswith("default") for line in active):
        vm.fail("loader.conf gained a default line:\n" + "\n".join(active))


def _reboot(vm: CountedMachine, label: str) -> None:
    before = _boot_id(vm)
    vm.record(f"rebooting ({label}), before={before}")
    vm.ssh("systemctl", "reboot", timeout=30)
    vm.reset_ssh()
    deadline = time.monotonic() + REBOOT_TIMEOUT
    while time.monotonic() < deadline:
        time.sleep(0.5)
        try:
            if vm.ssh("true", timeout=15).returncode != 0:
                continue
            after = _boot_id(vm)
        except RuntimeError:
            continue
        if after and after != before:
            vm.record(f"back up ({label}), boot_id={after}")
            return
    vm.fail(f"the guest did not come back for {label}")


@pytest.mark.bootcount
def test_boot_counting_end_to_end(counted_vm: CountedMachine) -> None:
    vm = counted_vm
    version = _version(vm)
    arch = "x86-64"
    factory = f"Operator_{version}_{arch}+@l-@d.efi"
    plain = f"Operator_{version}_{arch}.efi"
    previous = f"Operator_{int(version) - 1}_{arch}.efi"

    def counted(left: int, done: int) -> str:
        return f"Operator_{version}_{arch}+{left}-{done}.efi"

    # 1. Factory boot: uncounted placeholder entry, no loader default.
    _wait_system_running(vm, "running")
    entries = _entries(vm)
    vm.record(f"boot1 version={version} entries={sorted(entries)}")
    if factory not in entries:
        vm.fail(f"the factory +@l-@d entry is missing: {sorted(entries)}")
    for name in entries:
        _, _, left, done = parse_counter(name)
        assert left is None and done is None, (
            f"the factory entry {name} is already counted"
        )
    _assert_no_loader_default(vm)
    vm.ssh("bootctl", "set-timeout", "0", timeout=30)

    # VM noise: abrtd fails to start in the test VM (allowlisted in
    # test_image.py). Masking it makes "clean" below mean clean, so a
    # bless can only be credited to the counter under test.
    masked = vm.sh(
        "ln -sf /dev/null /etc/systemd/system/abrtd.service; "
        "ls -l /etc/systemd/system/abrtd.service"
    )
    vm.record("mask abrtd:", (masked.stdout + masked.stderr).rstrip())
    assert "abrtd.service -> /dev/null" in masked.stdout, masked.stderr

    # 2. Counted entry, clean boot: selected, counter engaged, blessed.
    renamed = vm.sh(f"mv {UKI_DIR}/{factory} {UKI_DIR}/{counted(3, 0)}; ls {UKI_DIR}")
    vm.record("renamed to +3-0:", (renamed.stdout + renamed.stderr).rstrip())
    assert counted(3, 0) in renamed.stdout, renamed.stderr
    _reboot(vm, "counted clean")
    journal = _wait_journal(vm, "Marked boot as 'good'")
    bless_lines = [l for l in journal.splitlines() if "bless-boot" in l.lower()
                   or "Marked boot" in l or "Health check" in l]
    vm.record("bless journal:", *bless_lines)
    entries = _entries(vm)
    vm.record(f"after clean counted boot entries={sorted(entries)}")
    if plain not in entries or counted(3, 0) in entries or counted(2, 1) in entries:
        vm.fail(
            "the clean counted boot was not marked good (plain entry "
            f"missing or counter still present): {sorted(entries)}"
        )
    if "Health check: no failed units" not in journal:
        vm.fail("the health check did not pass on the clean counted boot")
    _wait_system_running(vm, "running")
    bootcount = vm.sh(
        "ls /sys/firmware/efi/efivars/LoaderBootCountPath-* 2>/dev/null"
    )
    vm.record("LoaderBootCountPath efivar:", bootcount.stdout.strip())
    assert "LoaderBootCountPath" in bootcount.stdout, (
        "systemd-boot did not set LoaderBootCountPath for the counted entry"
    )

    # 3. Previous entry + always-failing unit + fresh counter.
    copied = vm.sh(f"cp {UKI_DIR}/{plain} {UKI_DIR}/{previous}; ls {UKI_DIR}")
    vm.record("copied previous:", (copied.stdout + copied.stderr).rstrip())
    assert previous in copied.stdout and plain in copied.stdout, copied.stderr
    fail_unit = (
        f"cat > /etc/systemd/system/{FAIL_UNIT} <<'EOF'\n"
        "[Unit]\nDescription=bootcount probe always-failing unit\n"
        "After=local-fs.target\n"
        "[Service]\nType=oneshot\nExecStart=/bin/false\nRemainAfterExit=yes\n"
        "[Install]\nWantedBy=multi-user.target\nEOF\n"
        "mkdir -p /etc/systemd/system/multi-user.target.wants\n"
        f"ln -sf ../{FAIL_UNIT} "
        f"/etc/systemd/system/multi-user.target.wants/{FAIL_UNIT}\n"
        "systemctl daemon-reload; sync"
    )
    installed = vm.sh(fail_unit)
    vm.record("install fail unit rc=", str(installed.returncode),
              (installed.stdout + installed.stderr).rstrip())
    assert installed.returncode == 0, installed.stderr
    reset = vm.sh(f"mv {UKI_DIR}/{plain} {UKI_DIR}/{counted(3, 0)}; ls {UKI_DIR}")
    vm.record("reset counter +3-0:", (reset.stdout + reset.stderr).rstrip())
    assert counted(3, 0) in reset.stdout, reset.stderr

    for attempt in (1, 2, 3):
        _reboot(vm, f"failing boot {attempt}")
        journal = _wait_journal(vm, "Health check: 1 units have failed")
        entries = _entries(vm)
        expected = counted(3 - attempt, attempt)
        vm.record(f"failing boot {attempt} entries={sorted(entries)}")
        if expected not in entries:
            vm.fail(
                f"failing boot {attempt} did not leave {expected}: "
                f"{sorted(entries)}"
            )
        if "Dependency failed for systemd-bless-boot.service" not in journal:
            vm.fail("bless-boot was not gated on the failed boot")
        assert _system_running(vm) == "degraded"

    # 4. Exhausted: remove the failure, reboot into the previous entry.
    removed = vm.sh(
        f"rm -f /etc/systemd/system/multi-user.target.wants/{FAIL_UNIT} "
        f"/etc/systemd/system/{FAIL_UNIT}; "
        f"systemctl daemon-reload; sync; ls {UKI_DIR}"
    )
    vm.record("removed fail unit:", (removed.stdout + removed.stderr).rstrip())
    assert counted(0, 3) in removed.stdout, removed.stderr
    for label in ("fallback", "fallback again"):
        _reboot(vm, label)
        _wait_system_running(vm, "running")
        entries = _entries(vm)
        listing = vm.ssh("bootctl", "list", "--no-pager", timeout=60)
        chosen = selected_id(listing.stdout)
        vm.record(f"{label}: entries={sorted(entries)} selected={chosen}")
        if chosen != previous:
            vm.fail(
                f"after exhaustion systemd-boot selected {chosen!r}, "
                f"not the previous entry {previous!r}"
            )
        if counted(0, 3) not in entries:
            vm.fail(f"the exhausted entry vanished: {sorted(entries)}")
        _, _, left, done = parse_counter(counted(0, 3))
        assert (left, done) == (0, 3)
    _assert_no_loader_default(vm)
    failed = vm.ssh("systemctl", "--failed", "--no-pager", timeout=60)
    vm.record("fallback failed units:", (failed.stdout + failed.stderr).rstrip())
    assert "0 loaded units listed" in failed.stdout, failed.stdout
    vm.record("BOOT COUNTING PROVED: bless, decrement x3, exhausted fallback")
