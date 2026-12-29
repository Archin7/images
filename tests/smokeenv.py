# SPDX-License-Identifier: GPL-3.0-or-later
"""Constants shared by the image smoke suite and its fixtures."""

from __future__ import annotations

import hashlib
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

# The Autolith/Nix shell exports an LD_LIBRARY_PATH that makes Fedora binaries
# (the system openssl, qemu helpers, gpg) fail with symbol errors; tools/lib.sh
# unsets it for the same reason. Host children must not inherit it.
CHILD_ENV = {
    k: v for k, v in os.environ.items() if k not in ("LD_LIBRARY_PATH", "LD_PRELOAD")
}


def strict_tests() -> bool:
    """Strict mode: a missing capability is a failure, not a skip.

    The Makefile `test` targets set OPERATOR_TEST_STRICT=1 by default, so a
    green `make test` really exercised the covered paths. Backend skips
    (--skip-image, nspawn vm_only, the no-TPM gate) are collection-time and
    stay skips even in strict mode; only runtime capability skips (see
    capability_skip) become failures. Set OPERATOR_TEST_STRICT=0 for a
    production-image local run whose missing devel keyring is expected.
    """
    return os.environ.get("OPERATOR_TEST_STRICT", "").lower() in ("1", "true", "yes")


def capability_skip(reason: str) -> None:
    """Skip for a missing host/guest capability, or fail in strict mode.

    Use at the runtime skip sites that would otherwise green-out real
    coverage (missing pubring, missing dev key, non-desktop image, missing
    host tools). Never returns: pytest.skip and the strict AssertionError
    both unwind the test. Imported lazily so smokeenv stays pytest-free
    for importers outside a test session.
    """
    import pytest

    if strict_tests():
        raise AssertionError(f"{reason} [strict mode: OPERATOR_TEST_STRICT]")
    pytest.skip(reason)


def pid_alive(pid: int) -> bool:
    """True when `pid` exists (permission errors still mean it exists)."""
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return False
    return True


def proc_cmdline(pid: int) -> str:
    """The NUL-separated cmdline of `pid` as one string, or empty."""
    try:
        raw = Path(f"/proc/{pid}/cmdline").read_bytes()
    except OSError:
        return ""
    return raw.replace(b"\0", b" ").decode(errors="replace").strip()


def stale_machine_blocker(
    machine: str,
    state_path: Path | None = None,
    cmdline: str | None = None,
) -> str | None:
    """Actionable blocker when a leaked test VM owns `machine`, else None.

    Machine names are deterministic per worktree, so a VM leaked by a dead
    pytest session blocks every later run with an opaque mkosi error and a
    cascade of fixture errors. Detect that state before booting: the mkosi
    state file names the pid, and the pid must still be alive with a cmdline
    that is the smoke VM for exactly this machine name. Anything else (no
    state, dead pid, unrelated process reusing the pid) is not a blocker.
    """
    path = state_path or machine_state_path(machine)
    try:
        state = json.loads(path.read_text())
    except (OSError, ValueError):
        return None
    if not isinstance(state, dict) or state.get("Machine") != machine:
        return None
    pid = state.get("Pid")
    if not isinstance(pid, int) or pid <= 0 or not pid_alive(pid):
        return None
    cmd = proc_cmdline(pid) if cmdline is None else cmdline
    if "mkosi vm" not in cmd:
        return None
    if f"--machine {machine}" not in cmd and f"--machine={machine}" not in cmd:
        return None
    return (
        f"stale test VM '{machine}' is still running (mkosi pid {pid}): "
        f"{cmd[:300]}\n"
        f"stop that recorded pid (verify /proc/{pid}/cmdline first, then "
        f"SIGTERM its process group), or `make stop` if this worktree "
        f"started it; then rerun. Refusing to cascade fixture errors."
    )


def is_pcrlock_token(token: dict) -> bool:
    """True for a systemd-tpm2 token bound through the pcrlock NV index.

    Only the explicit `tpm2_pcrlock` flag counts. The neighbouring
    `tpm2_pcrlock_nv` field is the NV policy blob and says nothing about the
    token type, so a substring/key-presence fallback would misclassify
    tokens and could green a boot the pcrlock token never carried.
    """
    value = token.get("tpm2_pcrlock", token.get("tpm2-pcrlock"))
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        return value.strip().lower() == "true"
    return False


def pcrlock_token_ok(token: dict) -> bool:
    """True for a pcrlock token carrying an NV policy and a real hash.

    Mirrors operator-pcrlock-enroll.sh's proof: the token must carry the
    pcrlock NV policy (`tpm2_pcrlock_nv`) and a non-zero policy hash. An
    empty/zero hash is the value-based repart token's shape, which
    libcryptsetup tries first and which makes PCR 11 protect nothing.
    systemd-cryptenroll exports `tpm2-policy-hash` as a string on older
    versions and as a list of hashes on current ones (measured on the
    systemd 262 guest: a two-entry list); both shapes count, an absent
    or all-zero field does not.
    """
    if not is_pcrlock_token(token):
        return False
    nv = token.get("tpm2_pcrlock_nv", token.get("pcrlock"))
    if nv is None or nv is False or nv == "" or nv == [] or nv == {}:
        return False
    raw = token.get("tpm2-policy-hash", token.get("tpm2_policy_hash"))
    if isinstance(raw, str):
        hashes = [raw]
    elif isinstance(raw, (list, tuple)):
        hashes = [item for item in raw if isinstance(item, str)]
    else:
        return False
    return any(
        item.strip() and set(item.strip().lower()) != {"0"} for item in hashes
    )


def value_token_ids(tokens: dict[int, dict]) -> list[int]:
    """Token ids of systemd-tpm2 value-based (non-pcrlock) tokens."""
    return [
        token_id
        for token_id, token in sorted(tokens.items())
        if token.get("type") == "systemd-tpm2" and not is_pcrlock_token(token)
    ]


def pcrlock_enrollment_problems(tokens: dict[int, dict]) -> list[str]:
    """Why this token inventory does not prove pcrlock enrollment, or [].

    Green requires all of: no value-based token (it masks the pcrlock
    token), a pcrlock token carrying an NV policy with a non-empty policy
    hash, and a systemd-recovery fallback token. Used by the guest pcrlock
    tests and, with synthetic inventories, as their negative control.
    """
    problems: list[str] = []
    value = value_token_ids(tokens)
    if value:
        problems.append(
            f"value-based systemd-tpm2 token(s) {value} still present; "
            "libcryptsetup tries them first, so PCR 11 protects nothing"
        )
    pcrlocks = [token for token in tokens.values() if is_pcrlock_token(token)]
    if not pcrlocks:
        problems.append("no pcrlock token")
    elif not any(pcrlock_token_ok(token) for token in pcrlocks):
        problems.append(
            "pcrlock token lacks an NV policy or has an empty/zero policy hash"
        )
    if not any(token.get("type") == "systemd-recovery" for token in tokens.values()):
        problems.append("no systemd-recovery token")
    return problems


def run_host(
    *args: str, timeout: float | None = None
) -> subprocess.CompletedProcess[str]:
    """Run a repository tool on the host with the cleaned environment."""
    return subprocess.run(
        list(args),
        cwd=ROOT,
        capture_output=True,
        text=True,
        env=CHILD_ENV,
        timeout=timeout,
    )

def test_backend() -> str:
    """Which guest backend the session `machine` fixture boots: vm or nspawn."""
    backend = (os.environ.get("OPERATOR_TEST_BACKEND") or "vm").lower()
    if backend not in ("vm", "nspawn"):
        raise ValueError(
            f"OPERATOR_TEST_BACKEND={backend!r}: expected 'vm' or 'nspawn'"
        )
    return backend


def sudo_prefix() -> list[str]:
    """Prefix for host commands that need root (nspawn, systemd-run, machinectl).

    Empty when already root; otherwise passwordless sudo when available.
    On GitHub hosted runners the job user has passwordless sudo.
    """
    if os.geteuid() == 0:
        return []
    if shutil.which("sudo"):
        return ["sudo", "-n"]
    return []


# Dissect the production disk image in nspawn without dm-verity keys or
# encrypted volumes: /usr readable, ESP mounted at /efi, root/swap/home
# absent so the volatile root is used. Boot-chain trust is deliberately
# not exercised here; the VM backend owns that coverage.
NSPAWN_IMAGE_POLICY = (
    "esp=unprotected:xbootldr=unprotected+unused+absent:"
    "usr=unprotected:root=unprotected+absent:"
    "swap=unprotected+unused+absent:home=unprotected+absent:=ignore"
)


def nspawn_argv(image: Path, machine: str) -> list[str]:
    """systemd-nspawn PID1 boot argv for `image` under host name `machine`."""
    argv = [
        *sudo_prefix(),
        "systemd-nspawn",
        "--boot",
        "--ephemeral",
        "--volatile=yes",
        "--private-network",
        f"--machine={machine}",
        "--no-pager",
        "--private-users=0",
        f"--image={image}",
        f"--image-policy={NSPAWN_IMAGE_POLICY}",
    ]
    for cred in FIRSTBOOT_CREDENTIALS:
        # '--credential=<name>=<value>' -> '--set-credential=<name>:<value>'
        body = cred.removeprefix("--credential=")
        name, _, value = body.partition("=")
        argv.append(f"--set-credential={name}:{value}")
    return argv


def nspawn_run_argv(machine: str, command: tuple[str, ...]) -> list[str]:
    """systemd-run argv executing `command` in a running nspawn container."""
    return [
        *sudo_prefix(),
        "systemd-run",
        f"--machine={machine}",
        "--collect",
        "--wait",
        "--pipe",
        "--quiet",
        *command,
    ]


def nspawn_terminate(machine: str) -> None:
    """Terminate a running nspawn container by its recorded machine name."""
    try:
        subprocess.run(
            [*sudo_prefix(), "machinectl", "terminate", machine],
            cwd=ROOT, capture_output=True, env=CHILD_ENV, timeout=30,
        )
    except (OSError, subprocess.TimeoutExpired):
        pass

def machine_state_path(machine: str) -> Path:
    """Where mkosi records a running VM's ssh state for `machine`."""
    runtime = os.environ.get("XDG_RUNTIME_DIR") or str(Path("/tmp"))
    return Path(runtime) / "mkosi" / "machine" / f"{machine}.json"



VSOCK_PROXY = Path(__file__).with_name("vsock_proxy.py")


def _proxy_command(proxy: str) -> str | None:
    """The ProxyCommand to use, or None when no usable proxy is available.

    mkosi records a `socat - VSOCK-CONNECT:<cid>:%p` command, but socat is
    not always on the host (mkosi runs its own ssh inside its tools
    sandbox, where it is). Without socat, substitute the bundled
    vsock_proxy.py, which forwards the same vsock connection.
    """
    if shutil.which("socat"):
        return proxy
    match = re.search(r"VSOCK-CONNECT:(\d+):%p", proxy)
    if not match:
        return None
    return (
        f"{shlex.quote(sys.executable)} {shlex.quote(str(VSOCK_PROXY))} "
        f"{match.group(1)} %p"
    )
def ssh_argv(machine: str, command: tuple[str, ...]) -> list[str] | None:
    """Direct ssh argv for `machine`, or None when mkosi has no state for it.

    `mkosi ssh` costs a `uv run` + Python startup per call and the suite
    makes hundreds of calls. mkosi writes the key and the vsock proxy
    command it would use to `$XDG_RUNTIME_DIR/mkosi/machine/<machine>.json`;
    run the same ssh directly, multiplexed over one control socket so
    later calls skip the handshake. The socket path must stay short
    (sun_path limit), hence /tmp rather than the runtime dir.
    """
    state_path = machine_state_path(machine)
    try:
        state = json.loads(state_path.read_text())
    except (OSError, ValueError):
        return None
    key = state.get("SshKey")
    proxy = state.get("ProxyCommand")
    if not key or not proxy:
        return None
    proxy_cmd = _proxy_command(proxy)
    if proxy_cmd is None:
        return None
    control_path = f"/tmp/operator-ssh-{machine}.sock"
    return [
        "ssh",
        "-i", str(key),
        "-F", "none",
        "-o", "UserKnownHostsFile=/dev/null",
        "-o", "StrictHostKeyChecking=no",
        "-o", "LogLevel=ERROR",
        "-o", "BatchMode=yes",
        "-o", f"ProxyCommand={proxy_cmd}",
        "-o", "ControlMaster=auto",
        "-o", f"ControlPath={control_path}",
        "-o", "ControlPersist=600",
        "root@mkosi",
        *command,
    ]


def ssh_control_exit(machine: str) -> None:
    """Drop `machine`'s multiplexed ssh master, if one is running.

    A master held across a reboot or VM exit points at a dead vsock
    connection, so reset it where the guest restarts.
    """
    control_path = Path(f"/tmp/operator-ssh-{machine}.sock")
    if not control_path.exists():
        return
    try:
        subprocess.run(
            [
                "ssh", "-F", "none",
                "-o", "UserKnownHostsFile=/dev/null",
                "-o", "StrictHostKeyChecking=no",
                "-o", "LogLevel=ERROR",
                "-o", f"ControlPath={control_path}",
                "-O", "exit", "root@mkosi",
            ],
            cwd=ROOT,
            capture_output=True,
            env=CHILD_ENV,
            timeout=10,
        )
    except (OSError, subprocess.TimeoutExpired):
        pass
    control_path.unlink(missing_ok=True)


def ssh_bytes(
    machine: str, command: tuple[str, ...], data: bytes, *, timeout: float = 300
) -> subprocess.CompletedProcess[bytes]:
    """Upload `data` to the guest's stdin via ssh (direct, else `mkosi ssh`)."""
    argv = ssh_argv(machine, command)
    if argv is not None:
        return subprocess.run(
            argv, cwd=ROOT, input=data, capture_output=True, env=CHILD_ENV,
            timeout=timeout,
        )
    return subprocess.run(
        ["uv", "run", "mkosi", "--machine", machine, "ssh", "--", *command],
        cwd=ROOT, input=data, capture_output=True, env=CHILD_ENV, timeout=timeout,
    )

# One machine name per worktree: two checkouts running the suite at the same
# time must not share a VM or an ssh port.
MACHINE = "operator-smoke-" + hashlib.sha1(str(ROOT).encode()).hexdigest()[:8]

# The hostname the firstboot credential sets. Deliberately different from the
# baked-in default (operator-????-????), so asserting it proves the credential
# won rather than restating the default.
HOSTNAME = "operator-smoke"

ADMIN_USER = "smoke"
ADMIN_PASSWORD = "smoke-pass-12345"

# Credentials that make operator-firstboot run to completion without touching
# the TTY: every setting it can prompt for must be provisioned, plus an admin
# user (see components/operator-firstboot/app/src/main.rs).
FIRSTBOOT_CREDENTIALS = [
    "--credential=firstboot.locale=C",
    "--credential=firstboot.keymap=us",
    "--credential=firstboot.timezone=UTC",
    f"--credential=firstboot.hostname={HOSTNAME}",
    f"--credential=firstboot.username={ADMIN_USER}",
    f"--credential=passwd.plaintext-password.{ADMIN_USER}={ADMIN_PASSWORD}",
]
