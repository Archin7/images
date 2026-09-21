#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
#
# Sign the update-artifact manifest (SHA256SUMS + SHA256SUMS.gpg) for a
# directory of artifacts, using the dev update-signing key from
# updates/gnupg/. Run `scripts/gen-update-key` first.

import argparse
import fnmatch
import hashlib
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
GNUPGHOME = ROOT / "updates" / "gnupg"
KEYRING = ROOT / "mkosi.profiles/devel/mkosi.extra/usr/lib/systemd/import-pubring.pgp"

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
    raise RuntimeError("no secret key found in updates/gnupg/ — run `scripts/gen-update-key`")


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
    with open(manifest, "w") as f:
        for p in entries:
            f.write(f"{sha256sum(p)} *{p.name}\n")
    return manifest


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
        sys.exit(f"error: {d} is not a directory (build the image first with `scripts/build`)")

    if not (GNUPGHOME / "pubring.kbx").exists():
        sys.exit("error: no dev update-signing key found — run `scripts/gen-update-key` first")
    if not KEYRING.exists():
        sys.exit(f"error: {KEYRING} missing — run `scripts/gen-update-key` first")

    entries = artifact_files(d)
    if not entries:
        sys.exit(f"error: no artifacts matching {ARTIFACT_PATTERNS} found in {d}")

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

    subprocess.run(
        ["gpgv", "--keyring", str(KEYRING), str(d / "SHA256SUMS.gpg"), str(manifest)],
        check=True,
    )
    print("Verified SHA256SUMS signature against the staged dev public key")

    return 0


if __name__ == "__main__":
    sys.exit(main())
