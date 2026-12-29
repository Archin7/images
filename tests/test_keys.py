# SPDX-License-Identifier: GPL-3.0-or-later
"""The shared test signing identity and the check that guards its size.

mkosi's own `genkey` hardcodes RSA-2048. The shared test identity is generated
at RSA-4096 instead, and `signing_key_ok` keeps a weaker key from sneaking
back in. The check is exercised against a deliberately weak key, so these
tests fail if it ever accepts one.
"""

from __future__ import annotations

import json
import shutil
import stat
import subprocess
from pathlib import Path

import pytest
from smokeenv import CHILD_ENV, capability_skip

ROOT = Path(__file__).resolve().parent.parent
LIB = ROOT / "tools" / "lib.sh"
SIGN_IMAGE = ROOT / "tools" / "sign-image"

INIT = f"""
set -euo pipefail
. "{LIB}"
init_keys
"""

CHECK = f"""
set -euo pipefail
. "{LIB}"
signing_key_ok "$1"
"""

PCR_CHECK = f"""
set -euo pipefail
. "{LIB}"
pcr_signing_key_ok "$1"
"""


def run(
    script: str, *args: str, cwd: Path, data_home: Path
) -> subprocess.CompletedProcess[str]:
    env = {**CHILD_ENV, "XDG_DATA_HOME": str(data_home)}
    return subprocess.run(
        ["bash", "-c", script, "bash", *args],
        cwd=cwd,
        env=env,
        capture_output=True,
        text=True,
    )


def generate(directory: Path, bits: int) -> Path:
    """Write key.pem/cert.pem in DIRECTORY and return the certificate."""
    subprocess.run(
        [
            "openssl",
            "req",
            "-new",
            "-x509",
            "-newkey",
            f"rsa:{bits}",
            "-sha256",
            "-nodes",
            "-days",
            "1",
            "-subj",
            "/CN=test/",
            "-keyout",
            "key.pem",
            "-out",
            "cert.pem",
        ],
        cwd=directory,
        check=True,
        capture_output=True,
        env=CHILD_ENV,
    )
    return directory / "cert.pem"


def pubkey_bits(cert: Path) -> int:
    pem = subprocess.run(
        ["openssl", "x509", "-in", str(cert), "-noout", "-pubkey"],
        check=True,
        capture_output=True,
        text=True,
        env=CHILD_ENV,
    ).stdout
    text = subprocess.run(
        ["openssl", "pkey", "-pubin", "-noout", "-text"],
        input=pem,
        check=True,
        capture_output=True,
        text=True,
        env=CHILD_ENV,
    ).stdout
    for line in text.splitlines():
        if line.startswith("Public-Key:"):
            return int(line.split()[1].strip("("))
    raise AssertionError(f"no Public-Key line in:\n{text}")


def test_generated_identity_is_rsa_4096(tmp_path: Path) -> None:
    data = tmp_path / "data"
    work = tmp_path / "work"
    work.mkdir()
    result = run(INIT, cwd=work, data_home=data)
    assert result.returncode == 0, result.stderr
    keys = data / "operator" / "test-keys"
    assert pubkey_bits(keys / "mkosi.crt") == 4096
    assert stat.S_IMODE((keys / "mkosi.key").stat().st_mode) == 0o600
    assert (work / "mkosi.key").is_symlink()
    # The PCR identity is a separate RSA-2048 key: systemd verifies NvPCR
    # policies with RSASSA into a 256-byte buffer (EC fails the scheme
    # check, RSA-4096 overflows).
    assert pubkey_bits(keys / "mkosi.pcr.crt") == 2048
    assert stat.S_IMODE((keys / "mkosi.pcr.key").stat().st_mode) == 0o600
    assert (work / "mkosi.pcr.key").is_symlink()
    assert (work / "mkosi.pcr.crt").is_symlink()


def test_size_check_rejects_a_2048_bit_key(tmp_path: Path) -> None:
    """The check has teeth: a weak key must fail it."""
    data = tmp_path / "data"
    data.mkdir()
    weak = generate(tmp_path, 2048)
    result = run(CHECK, str(weak), cwd=tmp_path, data_home=data)
    assert result.returncode != 0, "a 2048-bit key passed the size check"


def test_size_check_accepts_a_4096_bit_key(tmp_path: Path) -> None:
    data = tmp_path / "data"
    data.mkdir()
    strong = generate(tmp_path, 4096)
    result = run(CHECK, str(strong), cwd=tmp_path, data_home=data)
    assert result.returncode == 0, result.stderr


def test_existing_weak_shared_key_is_upgraded(tmp_path: Path) -> None:
    data = tmp_path / "data"
    keys = data / "operator" / "test-keys"
    keys.mkdir(parents=True)
    generate(keys, 2048)
    (keys / "key.pem").rename(keys / "mkosi.key")
    (keys / "cert.pem").rename(keys / "mkosi.crt")
    work = tmp_path / "work"
    work.mkdir()
    result = run(INIT, cwd=work, data_home=data)
    assert result.returncode == 0, result.stderr
    assert pubkey_bits(keys / "mkosi.crt") == 4096
    assert list(keys.glob("mkosi.crt.aside-*")), "the old key was not kept aside"

def test_pcr_check_rejects_an_rsa_4096_key(tmp_path: Path) -> None:
    """An RSA-4096 PCR cert must fail: systemd verifies with a 256-byte buffer."""
    data = tmp_path / "data"
    data.mkdir()
    rsa = generate(tmp_path, 4096)
    result = run(PCR_CHECK, str(rsa), cwd=tmp_path, data_home=data)
    assert result.returncode != 0, "an RSA-4096 key passed the PCR check"


def test_wrong_pcr_key_is_upgraded(tmp_path: Path) -> None:
    data = tmp_path / "data"
    keys = data / "operator" / "test-keys"
    keys.mkdir(parents=True)
    generate(keys, 4096)
    (keys / "key.pem").rename(keys / "mkosi.pcr.key")
    (keys / "cert.pem").rename(keys / "mkosi.pcr.crt")
    work = tmp_path / "work"
    work.mkdir()
    result = run(INIT, cwd=work, data_home=data)
    assert result.returncode == 0, result.stderr
    assert pubkey_bits(keys / "mkosi.pcr.crt") == 2048
    assert list(keys.glob("mkosi.pcr.crt.aside-*")), "the old PCR key was not kept aside"


def test_sign_image_refuses_a_uri_without_a_provider_source(tmp_path: Path) -> None:
    """Contract canary: sign-image must refuse a bare token URI."""
    cert = generate(tmp_path, 4096)
    result = subprocess.run(
        [
            str(SIGN_IMAGE),
            "--key",
            "pkcs11:token=t;type=private",
            "--cert",
            str(cert),
            "--dir",
            str(tmp_path),
            "20260101000000",
        ],
        capture_output=True,
        text=True,
        env=CHILD_ENV,
    )
    assert result.returncode != 0
    assert "token URI" in result.stderr


def test_sign_image_accepts_a_provider_uri(tmp_path: Path) -> None:
    """Contract canary: a provider URI is accepted, then stops at the missing artifact."""
    cert = generate(tmp_path, 4096)
    result = subprocess.run(
        [
            str(SIGN_IMAGE),
            "--key",
            "pkcs11:token=t;type=private",
            "--private-key-source",
            "provider:pkcs11",
            "--cert",
            str(cert),
            "--dir",
            str(tmp_path),
            "20260101000000",
        ],
        capture_output=True,
        text=True,
        env=CHILD_ENV,
    )
    assert result.returncode != 0
    # The URI is accepted; the run stops at the missing artifact, not the key.
    assert "token URI" not in result.stderr
    assert "missing" in result.stderr, result.stderr


def test_sign_image_enrolls_key_on_esp(tmp_path: Path) -> None:
    """Signing an unsigned image must enroll its key on the ESP.

    Regression test for the dm-verity -ENOKEY boot failure: the signer
    signed the UKI and verity hash but left the ESP bootloaders
    unsigned and wrote no ::loader/keys/auto/*.auth enrollment files,
    so fresh firmware never enrolled the key. Builds a minimal
    unsigned image with repart, signs it, and checks the ESP.
    """
    tools = ROOT / "mkosi.tools"
    ukify = tools / "usr/bin/ukify"
    repart = tools / "usr/bin/systemd-repart"
    boot = tools / "usr/lib/systemd/boot/efi/systemd-bootx64.efi"
    stub = tools / "usr/lib/systemd/boot/efi/linuxx64.efi.stub"
    if not all(p.is_file() for p in (ukify, repart, boot, stub)):
        capability_skip("mkosi tools tree not present")
    for cmd in ("sbsign", "sbvarsign", "sbsiglist", "sbverify", "jq",
                "openssl", "mdir", "mcopy", "mmd"):
        if shutil.which(cmd) is None:
            capability_skip(f"{cmd} not found")

    cert = generate(tmp_path, 4096)
    key = tmp_path / "key.pem"
    version = "20260101000000"
    name = f"Operator_{version}_x86-64"
    out = tmp_path / "out"
    rootfs = tmp_path / "root"
    (rootfs / "usr/lib").mkdir(parents=True)
    (rootfs / "usr/share/test").mkdir(parents=True)
    (rootfs / "efi/EFI/BOOT").mkdir(parents=True)
    (rootfs / "efi/EFI/systemd").mkdir(parents=True)
    (rootfs / "efi/EFI/Linux").mkdir(parents=True)
    out.mkdir()
    (rootfs / "usr/share/test/hello.txt").write_text("testcontent\n")
    osrelease = 'ID=operator\nPRETTY_NAME="Operator test"\n'
    (rootfs / "usr/lib/os-release").write_text(osrelease)
    (out / f"{name}.osrelease").write_text(osrelease)
    uki = out / f"{name}.efi"
    (tmp_path / "vmlinuz").write_bytes(b"\0" * 1048576)
    (tmp_path / "initrd").write_bytes(b"fakeinitrd")
    env = {**CHILD_ENV,
           "LD_LIBRARY_PATH": str(tools / "usr/lib64/systemd")}
    result = subprocess.run(
        [str(ukify), "build", f"--stub={stub}",
         f"--linux={tmp_path / 'vmlinuz'}",
         f"--initrd={tmp_path / 'initrd'}", "--cmdline=root=LABEL=root",
         f"--os-release=@{rootfs / 'usr/lib/os-release'}",
         "--uname=6.0.0-test", f"--output={uki}"],
        capture_output=True, text=True, env=env, cwd=ROOT, timeout=120,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    shutil.copy(boot, rootfs / "efi/EFI/BOOT/BOOTX64.EFI")
    shutil.copy(boot, rootfs / "efi/EFI/systemd/systemd-bootx64.efi")
    shutil.copy(uki, rootfs / f"efi/EFI/Linux/{name}.efi")
    repartd = tmp_path / "repart.d"
    repartd.mkdir()
    (repartd / "00-esp.conf").write_text(
        "[Partition]\nType=esp\nFormat=vfat\nCopyFiles=/efi:/\n"
        "SizeMinBytes=64M\nSizeMaxBytes=64M\n")
    (repartd / "10-usr-verity-sig.conf").write_text(
        "[Partition]\nType=usr-verity-sig\nLabel=%M_%A_verity_sig\n"
        "Verity=signature\nVerityMatchKey=usr\nSplitName=%t.%U\n")
    (repartd / "11-usr-verity.conf").write_text(
        "[Partition]\nType=usr-verity\nLabel=%M_%A_verity\n"
        "Verity=hash\nVerityMatchKey=usr\nSizeMinBytes=16M\n"
        "SizeMaxBytes=16M\nSplitName=%t.%U\n")
    (repartd / "12-usr.conf").write_text(
        "[Partition]\nType=usr\nLabel=%M_%A\nFormat=erofs\n"
        "CopyFiles=/usr:/\nVerity=data\nVerityMatchKey=usr\n"
        "Minimize=yes\nSplitName=%t.%U\n")
    raw = out / f"{name}.raw"
    result = subprocess.run(
        [str(repart), "--empty=create", "--size=512M",
         "--defer-partitions=usr-x86-64-verity-sig,root-x86-64-verity-sig",
         f"--definitions={repartd}", f"--root={rootfs}",
         "--dry-run=no", "--split=no", "--json=short", str(raw)],
        capture_output=True, text=True, env=env, cwd=ROOT, timeout=300,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    parts = json.loads(result.stdout)
    roothash = next(p["roothash"] for p in parts
                    if p["type"] == "usr-x86-64")
    assert roothash and roothash != "null"
    (out / f"{name}.roothash").write_text(roothash)
    shutil.copytree(repartd, out / f"{name}.repart.d")

    def esp_offset() -> str:
        listed = subprocess.run(
            [str(repart), "--json=short", str(raw)],
            capture_output=True, text=True, env=env, cwd=ROOT, timeout=120,
        )
        assert listed.returncode == 0, listed.stdout + listed.stderr
        return next(p["offset"] for p in json.loads(listed.stdout)
                    if p["type"] == "esp")

    def mdir(path: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            ["mdir", "-i", f"{raw}@@{esp_offset()}", path],
            capture_output=True, text=True, env=CHILD_ENV, cwd=ROOT,
            timeout=60,
        )

    # The unsigned ESP has no enrollment files yet.
    assert mdir("::loader/keys/auto/PK.auth").returncode != 0
    result = subprocess.run(
        [str(SIGN_IMAGE), "--key", str(key), "--cert", str(cert),
         "--verify", "--dir", str(out), version],
        capture_output=True, text=True, env=CHILD_ENV, cwd=ROOT, timeout=300,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    for db in ("PK", "KEK", "db"):
        listed = mdir(f"::loader/keys/auto/{db}.auth")
        assert listed.returncode == 0, f"ESP lacks {db}.auth:\n{listed.stdout}{listed.stderr}"
    for esp_bin in ("::EFI/BOOT/BOOTX64.EFI",
                    "::EFI/systemd/systemd-bootx64.efi"):
        copied = tmp_path / "boot.efi"
        got = subprocess.run(
            ["mcopy", "-n", "-i", f"{raw}@@{esp_offset()}", esp_bin,
             str(copied)],
            capture_output=True, text=True, env=CHILD_ENV, cwd=ROOT,
            timeout=60,
        )
        assert got.returncode == 0, got.stdout + got.stderr
        verified = subprocess.run(
            ["sbverify", "--list", str(copied)],
            capture_output=True, text=True, env=CHILD_ENV, cwd=ROOT,
            timeout=60,
        )
        assert "signature 1" in verified.stdout, verified.stdout
    assert list(out.glob("*verity-sig*.raw"))
