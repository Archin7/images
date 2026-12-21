# SPDX-License-Identifier: GPL-3.0-or-later
"""The shared test signing identity and the check that guards its size.

mkosi's own `genkey` hardcodes RSA-2048. The shared test identity is generated
at RSA-4096 instead, and `signing_key_ok` keeps a weaker key from sneaking
back in. The check is exercised against a deliberately weak key, so these
tests fail if it ever accepts one.
"""

from __future__ import annotations

import stat
import subprocess
from pathlib import Path

from smokeenv import CHILD_ENV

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


def test_sign_image_refuses_a_uri_without_a_provider_source(tmp_path: Path) -> None:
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
