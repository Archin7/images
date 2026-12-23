#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
#
# Sign the update-artifact manifest (SHA256SUMS + SHA256SUMS.gpg +
# SHA256SUMS.p7s) for a directory of artifacts, using the dev
# update-signing keys from updates/gnupg/. Run `make update-key` first.
#
# The GPG signature is what systemd-sysupdate 262 verifies in the guest
# (SHA256SUMS.gpg against /usr/lib/systemd/import-pubring.pgp). The
# PKCS#7 signature (SHA256SUMS.p7s, detached DER CMS) is produced
# alongside it with a dedicated X.509 key pair in the same directory:
# sysupdate has no PKCS#7 mode yet, so the guest still verifies GPG
# only, but the PKCS#7 form is ready for the OTA trust chain once
# upstream learns it (see docs/ota-updates.md).

import argparse
import fnmatch
import hashlib
import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
GNUPGHOME = ROOT / "updates" / "gnupg"
KEYRING = ROOT / "mkosi.profiles/devel/mkosi.extra/usr/lib/systemd/import-pubring.pgp"
PKCS7_KEY = GNUPGHOME / "pkcs7.key"
PKCS7_CRT = GNUPGHOME / "pkcs7.crt"

# Only files matching the sysupdate transfer sources become manifest entries;
# this skips the giant whole-disk .raw images in mkosi.output.
ARTIFACT_PATTERNS = ("*_*.efi", "*.usr-*.raw")


def sha256sum(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def secret_key_id() -> str:
    out = subprocess.run(
        ["gpg", "--homedir", str(GNUPGHOME), "--list-secret-keys", "--with-colons"],
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    for line in out.splitlines():
        if line.startswith("sec:"):
            return line.split(":")[4]
    raise RuntimeError("no secret key found in updates/gnupg/ — run `make update-key`")


def artifact_files(d: Path, version: str | None = None) -> list[Path]:
    def matches(p: Path) -> bool:
        if not p.is_file() or p.name.startswith("SHA256SUMS"):
            return False
        if not any(fnmatch.fnmatch(p.name, pat) for pat in ARTIFACT_PATTERNS):
            return False
        return version is None or f"_{version}_" in p.name

    return sorted(p for p in d.iterdir() if matches(p))


def write_manifest(directory: Path, entries: list[Path]) -> Path:
    manifest = directory / "SHA256SUMS"
    # Write atomically: a crash mid-write must not leave a truncated
    # manifest that could later be signed or published.
    tmp = manifest.with_name("SHA256SUMS.tmp")
    with open(tmp, "w") as f:
        for p in entries:
            f.write(f"{sha256sum(p)} *{p.name}\n")
    os.replace(tmp, manifest)
    return manifest


def verify_manifest(directory: Path, keyring: Path) -> None:
    """Verify SHA256SUMS.gpg against SHA256SUMS; raise on mismatch."""
    subprocess.run(
        [
            "gpgv",
            "--keyring",
            str(keyring),
            str(directory / "SHA256SUMS.gpg"),
            str(directory / "SHA256SUMS"),
        ],
        check=True,
    )


def sign_pkcs7(directory: Path, manifest: Path) -> Path:
    """Sign SHA256SUMS with the dev PKCS#7 key; returns the .p7s path."""
    signature = directory / "SHA256SUMS.p7s"
    tmp = signature.with_name("SHA256SUMS.p7s.tmp")
    subprocess.run(
        [
            "openssl", "cms", "-sign", "-binary",
            "-in", str(manifest),
            "-signer", str(PKCS7_CRT), "-inkey", str(PKCS7_KEY),
            "-outform", "DER", "-out", str(tmp),
        ],
        check=True,
    )
    os.replace(tmp, signature)
    return signature


def verify_pkcs7(directory: Path, cert: Path | None = None) -> None:
    """Verify SHA256SUMS.p7s against SHA256SUMS; raise on mismatch."""
    cert = PKCS7_CRT if cert is None else cert
    subprocess.run(
        [
            "openssl", "cms", "-verify", "-binary", "-inform", "DER",
            "-in", str(directory / "SHA256SUMS.p7s"),
            "-content", str(directory / "SHA256SUMS"),
            "-CAfile", str(cert), "-out", os.devnull,
        ],
        check=True,
        capture_output=True,
    )


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument(
        "--dir",
        type=Path,
        default=ROOT / "mkosi.output",
        help="directory of artifacts to sign (default: mkosi.output)",
    )
    args = ap.parse_args(argv)

    d = args.dir.resolve()
    if not d.is_dir():
        sys.exit(f"error: {d} is not a directory (build the image first with `make build`)")

    if not (GNUPGHOME / "pubring.kbx").exists():
        sys.exit("error: no dev update-signing key found — run `make update-key` first")
    if not KEYRING.exists():
        sys.exit(f"error: {KEYRING} missing — run `make update-key` first")

    entries = artifact_files(d)
    if not entries:
        sys.exit(f"error: no artifacts matching {ARTIFACT_PATTERNS} found in {d}")

    # Drop any stale signatures so a failed sign can never leave a mismatched
    # SHA256SUMS/signature pair on disk.
    (d / "SHA256SUMS.gpg").unlink(missing_ok=True)
    (d / "SHA256SUMS.p7s").unlink(missing_ok=True)

    manifest = write_manifest(d, entries)
    print(f"Wrote {manifest} for {len(entries)} artifacts")

    keyid = secret_key_id()
    subprocess.run(
        [
            "gpg", "--homedir", str(GNUPGHOME),
            "--batch", "--pinentry-mode", "loopback", "--passphrase", "",
            "--yes",
            "--detach-sign", "--default-key", keyid,
            "--output", str(d / "SHA256SUMS.gpg"),
            str(manifest),
        ],
        check=True,
    )
    print("Wrote SHA256SUMS.gpg")

    verify_manifest(d, KEYRING)
    print("Verified SHA256SUMS signature against the staged dev public key")

    if not PKCS7_KEY.exists() or not PKCS7_CRT.exists():
        print("warning: no dev PKCS#7 key found — skipping SHA256SUMS.p7s "
              "(run `make update-key` to create it)", file=sys.stderr)
        return 0
    sign_pkcs7(d, manifest)
    print("Wrote SHA256SUMS.p7s")
    verify_pkcs7(d)
    print("Verified SHA256SUMS PKCS#7 signature against the dev update certificate")
    return 0


if __name__ == "__main__":
    sys.exit(main())
