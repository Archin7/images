# SPDX-License-Identifier: GPL-3.0-or-later
"""Shared fixtures for the Operator image smoke tests.

The `machine` fixture boots the built image once per pytest session
(ephemeral first boot, driven non-interactively via firstboot
credentials) and exposes `Machine.ssh()` to run commands in it. The
image and upgrade suites share that boot and assert against its state.

Two backends boot that one guest:

- `vm` (default, `OPERATOR_TEST_BACKEND=vm`): a QEMU VM via `mkosi vm`,
  reached over vsock ssh. This is the only backend that exercises the
  real boot chain (UEFI/systemd-boot, dm-verity, LUKS/TPM enrolment).
- `nspawn` (`OPERATOR_TEST_BACKEND=nspawn`): a systemd-nspawn PID1
  container dissected from the same disk image, reached with
  `systemd-run --machine`. No KVM, no boot chain: the guest cmdline,
  block-device and `ConditionVirtualization=!container` unit behaviour
  differ, so tests that need those are marked `vm_only` and skip here.

The image tests run by default: they are the project's only automated
evidence that an image is sound, so a run that silently skips all of them is
worse than no run. Pass `--skip-image` to run only the pure helper tests. A
missing image, a guest that never boots, or a command that hangs are hard
failures with the console log attached.
"""

from __future__ import annotations

import json
import os
import shlex
import signal
import subprocess
import time

import pytest

from smokeenv import (
    ADMIN_USER,
    FIRSTBOOT_CREDENTIALS,
    HOSTNAME,
    MACHINE,
    ROOT,
    machine_state_path,
    nspawn_argv,
    nspawn_run_argv,
    nspawn_terminate,
    run_host,
    ssh_argv,
    ssh_bytes,
    ssh_control_exit,
    stale_machine_blocker,
    strict_tests,
    test_backend,
)
from update_build import PendingBuild

UPDATE_SELECTED = pytest.StashKey[bool]()
BACKGROUND_BUILD = pytest.StashKey[PendingBuild | None]()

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
    parser.addoption(
        "--strict-tests",
        action="store_true",
        default=False,
        help="fail (do not skip) on missing host/guest capabilities; "
        "equivalent to OPERATOR_TEST_STRICT=1 (the Makefile sets it)",
    )


@pytest.hookimpl(trylast=True)
def pytest_collection_modifyitems(config: pytest.Config, items: list[pytest.Item]) -> None:
    if config.getoption("strict_tests"):
        os.environ["OPERATOR_TEST_STRICT"] = "1"
    backend = test_backend()
    if config.getoption("--skip-image"):
        if strict_tests():
            raise pytest.UsageError(
                "strict mode (OPERATOR_TEST_STRICT) forbids --skip-image: "
                "it would skip the guest suites strict mode exists to "
                "protect; unset OPERATOR_TEST_STRICT for a pure-only run"
            )
        for item in items:
            if "image" in item.keywords or "update" in item.keywords or "bootcount" in item.keywords or "notpm" in item.keywords:
                item.add_marker(
                    pytest.mark.skip(reason="guest-backed tests skipped with --skip-image")
                )
    else:
        if os.environ.get("OPERATOR_TEST_NO_TPM") != "1":
            # The no-TPM flow needs several extra boots; keep it out of the
            # default suite and run it only via `make test-no-tpm`, which sets
            # the gate. The pure helper tests in that file are unmarked and
            # still run.
            for item in items:
                if "notpm" in item.keywords:
                    item.add_marker(
                        pytest.mark.skip(reason="runs only via `make test-no-tpm`")
                    )
        if backend == "nspawn":
            # nspawn has no UEFI boot chain, encrypted volumes, block-device
            # partition labels or `!container`-conditioned units, so the
            # suites that assert those stay VM-only and skip here instead
            # of failing (or passing) for the wrong reason.
            for item in items:
                if item.get_closest_marker("skip") is not None:
                    continue
                if (
                    "vm_only" in item.keywords
                    or "update" in item.keywords
                    or "bootcount" in item.keywords
                    or "notpm" in item.keywords
                ):
                    item.add_marker(
                        pytest.mark.skip(
                            reason="requires the VM backend; skipped under OPERATOR_TEST_BACKEND=nspawn"
                        )
                        )
    # Stale leaked VM guard and saga dependency run for both the
    # --skip-image and default branches: under --skip-image every guest
    # item already carries a skip marker, so the guard's any() below is
    # false and the saga check is a no-op (test_upgrade is still in
    # items). Outside it, a VM leaked by a dead pytest session (machine
    # names are deterministic per worktree) aborts here with the recorded
    # pid instead of cascading into one fixture error per guest test,
    # and the pcrlock-after-update tests skip loudly when test_upgrade
    # is not in the same session to create the state they consume.
    if backend == "vm" and any(
        (
            "image" in item.keywords
            or "update" in item.keywords
            or "bootcount" in item.keywords
            or "notpm" in item.keywords
            or "vm_only" in item.keywords
        )
        and item.get_closest_marker("skip") is None
        for item in items
    ):
        blocker = stale_machine_blocker(MACHINE)
        if blocker:
            raise pytest.UsageError(blocker)
    saga_dependents = [
        item
        for item in items
        if item.name
        in {
            "test_pcrlock_policy_covers_the_kernel_after_an_update",
            "test_pcrlock_alone_unlocks_the_updated_uki",
            "test_pcrlock_refuses_an_undescribed_uki",
        }
    ]
    if saga_dependents and not any(item.name == "test_upgrade" for item in items):
        for item in saga_dependents:
            item.add_marker(
                pytest.mark.skip(
                    reason="requires test_upgrade first in the same "
                    "session (run tests/test_update.py unfiltered)"
                )
            )
    # Coredump ordering: test_coredump_captures_crash deliberately
    # crashes a process, which legitimately logs at error priority, so
    # it must run after the journal-error assertions in the same
    # session. A -k partial run without them skips loudly.
    coredump = [i for i in items if i.name == "test_coredump_captures_crash"]
    journal_first = {
        "test_no_unexpected_error_priority_entries",
        "test_no_failed_units",
    }
    if coredump and not journal_first.issubset({i.name for i in items}):
        for item in coredump:
            if item.get_closest_marker("skip") is None:
                item.add_marker(
                    pytest.mark.skip(
                        reason="requires the journal-error tests first in "
                        "the same session (run tests/test_image.py unfiltered)"
                    )
                )
    config.stash[UPDATE_SELECTED] = not config.getoption("--skip-image") and any(
        "update" in item.keywords and item.get_closest_marker("skip") is None
        for item in items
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
    """A running Operator guest: a QEMU VM (backend `vm`) or an
    systemd-nspawn container (backend `nspawn`), reached through the
    same `ssh()` call shape so tests stay backend-agnostic."""

    def __init__(
        self,
        proc: subprocess.Popen[bytes] | None,
        log: Path,
        name: str,
        backend: str = "vm",
    ) -> None:
        self.proc = proc
        self._proc = proc
        self.log = log
        self.name = name
        self.backend = backend

    def ssh(
        self, *command: str, timeout: float = SSH_COMMAND_TIMEOUT
    ) -> subprocess.CompletedProcess[str]:
        try:
            if self.backend == "nspawn":
                # ssh joins argv into one remote-shell line, so a single
                # token already carrying a script ('sh -c ...') must be
                # handed to the guest shell verbatim; multi-token argv
                # is quoted per-token, like a remote shell would parse it.
                joined = command[0] if len(command) == 1 else shlex.join(command)
                argv = nspawn_run_argv(
                    self.name, ("/bin/sh", "-c", joined)
                )
                return subprocess.run(
                    argv, cwd=ROOT, capture_output=True, text=True,
                    env=_CHILD_ENV, timeout=timeout,
                )
            argv = ssh_argv(self.name, command)
            if argv is not None:
                return subprocess.run(
                    argv, cwd=ROOT, capture_output=True, text=True,
                    env=_CHILD_ENV, timeout=timeout,
                )
            return run_mkosi(
                ["--machine", self.name, "ssh", "--", *command],
                check=False, timeout=timeout,
            )
        except subprocess.TimeoutExpired:
            raise RuntimeError(
                f"guest command `{' '.join(command)}` hung for {timeout:.0f}s"
            ) from None

    def ssh_bytes(
        self, *command: str, data: bytes, timeout: float = 300
    ) -> subprocess.CompletedProcess[bytes]:
        if self.backend == "nspawn":
            joined = command[0] if len(command) == 1 else shlex.join(command)
            argv = nspawn_run_argv(
                self.name, ("/bin/sh", "-c", joined)
            )
            return subprocess.run(
                argv, cwd=ROOT, input=data, capture_output=True,
                env=_CHILD_ENV, timeout=timeout,
            )
        return ssh_bytes(self.name, command, data, timeout=timeout)

    def reset_ssh(self) -> None:
        if self.backend == "nspawn":
            return  # no multiplexed ssh master to reset
        ssh_control_exit(self.name)

    def console(self, lines: int = 60) -> str:
        try:
            text = self.log.read_text(errors="replace").splitlines()
        except OSError as exc:
            return f"(cannot read {self.log}: {exc})"
        return f"guest console log {self.log}:\n" + "\n".join(text[-lines:])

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
def machine(
    tmp_path_factory: pytest.TempPathFactory,
    image: Path,
    request: pytest.FixtureRequest,
) -> Machine:
    """Boot the image once (ephemeral first boot) and keep it running for the session."""
    backend = test_backend()
    if backend == "vm":
        blocker = stale_machine_blocker(MACHINE)
        if blocker:
            raise RuntimeError(blocker)

    # Keep the guest console output: on a boot failure it is the only telemetry.
    guest_log = tmp_path_factory.mktemp("guest") / "guest.log"
    log = guest_log.open("wb")

    started_build: PendingBuild | None = None

    def start_background_build() -> None:
        nonlocal started_build
        if not request.config.stash.get(UPDATE_SELECTED, False):
            return
        if not (ROOT / "updates" / "gnupg").is_dir():
            return
        try:
            started_build = PendingBuild().start()
        except Exception as exc:
            note = (
                f"[background v2 build] failed to start ({exc!r}); "
                "the upgrade fixture will build on demand"
            )
            print(note, flush=True)
            try:
                log = ROOT / ".state" / "update-build.log"
                log.parent.mkdir(parents=True, exist_ok=True)
                with log.open("a") as fh:
                    fh.write(f"\n{note}\n")
            except OSError:
                pass
            return
        request.config.stash[BACKGROUND_BUILD] = started_build

    if backend == "nspawn":
        proc = subprocess.Popen(
            nspawn_argv(image, MACHINE),
            cwd=ROOT,
            stdout=log,
            stderr=subprocess.STDOUT,
            env=_CHILD_ENV,
            start_new_session=True,
        )
    else:
        key, cert = _generate_ssh_key(tmp_path_factory.mktemp("ssh"))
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

    machine = Machine(proc, guest_log, MACHINE, backend)

    def stop_guest() -> None:
        if backend == "nspawn":
            nspawn_terminate(MACHINE)
        else:
            ssh_control_exit(MACHINE)

    try:
        _wait_for_guest(
            machine,
            on_state=start_background_build if backend == "vm" else None,
        )
    except Exception:
        if started_build is not None:
            started_build.close()
            request.config.stash[BACKGROUND_BUILD] = None
        proc.terminate()
        stop_guest()
        raise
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
        stop_guest()


@pytest.fixture(scope="session", autouse=True)
def background_update_build(
    request: pytest.FixtureRequest,
) -> Iterator[PendingBuild | None]:
    """Yield the v2 background build started by the `machine` fixture.

    The build itself starts inside `machine`, as soon as mkosi writes the
    VM state file (the image is resolved by then), so it overlaps the
    whole boot and the image tests instead of blocking them. Only when
    update tests are selected and will run (i.e. not skipped, e.g. by
    `--skip-image`) and the dev signing key is present; otherwise yields
    None and the upgrade fixture falls back to building on demand. This
    fixture only guarantees the VM fixture ran (so the build had its
    chance to start) and owns `close()`: it restores `mkosi.version` and
    the build histories even if no test consumed the build.
    """
    pending: PendingBuild | None = None
    if request.config.stash.get(UPDATE_SELECTED, False) and (
        ROOT / "updates" / "gnupg"
    ).is_dir():
        try:
            request.getfixturevalue("machine")
        except Exception as exc:
            # Let the tests that need the VM (or the upgrade fixture's
            # on-demand build) report the failure themselves; pure tests
            # must still run. Logged, not swallowed: a silent pass here
            # hid the loss of the overlapped build in the audit.
            print(
                f"[background v2 build] machine fixture failed ({exc!r}); "
                "continuing without an overlapped build",
                flush=True,
            )
        else:
            pending = request.config.stash.get(BACKGROUND_BUILD, None)
    try:
        yield pending
    finally:
        if pending is not None:
            pending.close()


def _wait_for_guest(
    machine: Machine, on_state: Callable[[], None] | None = None
) -> None:
    deadline = time.monotonic() + SSH_TIMEOUT
    state = machine_state_path(machine.name)
    announced = False
    try:
        baseline = state.read_bytes()
    except OSError:
        baseline = None
    while time.monotonic() < deadline:
        if on_state is not None and not announced and state.is_file():
            try:
                current = state.read_bytes()
                json.loads(current)
            except (OSError, ValueError):
                pass
            else:
                if current != baseline:
                    announced = True
                    on_state()
        try:
            if machine.ssh("true", timeout=20).returncode == 0:
                # Reachable is not ready: firstboot (admin user,
                # hostname, settings) runs after the guest first
                # answers commands, and an nspawn guest answers
                # within a second, long before the wizard lands.
                # Wait until firstboot has provisioned the admin
                # user, under both backends.
                ready = machine.ssh(
                    "getent", "passwd", ADMIN_USER, timeout=20
                )
                if ready.returncode == 0:
                    return
        except RuntimeError:
            pass  # transient: the guest is not up yet
        if machine._proc is not None and machine._proc.poll() is not None:
            raise RuntimeError(
                f"guest exited before becoming reachable "
                f"(exit {machine._proc.returncode})\n" + machine.console()
            )
        time.sleep(0.25)
    raise TimeoutError(
        f"guest did not become reachable within {SSH_TIMEOUT}s\n"
        + machine.console()
    )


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
