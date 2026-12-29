# SPDX-License-Identifier: GPL-3.0-or-later

"""Unit tests for the update-publisher/fetcher helpers.

The network path is exercised manually against an S3 endpoint (see
docs/update-server.md); these cover the pure helpers only.
"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest
from smokeenv import capability_skip

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "updates"))

import publish  # noqa: E402
import s3util  # noqa: E402
import sign  # noqa: E402


@pytest.mark.parametrize(
    ("name", "expected"),
    [
        ("SHA256SUMS", "text/plain; charset=utf-8"),
        ("SHA256SUMS.gpg", "application/pgp-signature"),
        ("SHA256SUMS.p7s", "application/pkcs7-signature"),
        ("Operator_1_x86-64.efi", "application/efi"),
        ("Operator_1_x86-64.usr-x86-64.raw", "application/octet-stream"),
        ("mystery.bin", "application/octet-stream"),
    ],
)

def test_content_type(name: str, expected: str) -> None:
    assert publish.content_type(name) == expected

@pytest.mark.parametrize(
    ("prefix", "channel", "expected"),
    [
        ("", "edge", "edge/"),
        ("updates", "edge", "updates/edge/"),
        ("/updates/", "edge", "updates/edge/"),
        ("", "", ""),
        ("updates", "", "updates/"),
    ],
)
def test_join_prefix(prefix: str, channel: str, expected: str) -> None:
    assert s3util.join_prefix(prefix, channel) == expected


def _make_artifacts(directory: Path) -> None:
    (directory / "Operator_1_x86-64.efi").write_bytes(b"x")
    (directory / "Operator_1_x86-64.usr-x86-64.raw").write_bytes(b"x")
    (directory / "Operator_2_x86-64.efi").write_bytes(b"y")
    (directory / "Operator_1_x86-64.raw").write_bytes(b"x")
    (directory / "SHA256SUMS").write_text("not an artifact")


def test_artifact_selection(tmp_path: Path) -> None:
    _make_artifacts(tmp_path)
    names = [p.name for p in sign.artifact_files(tmp_path)]
    assert names == [
        "Operator_1_x86-64.efi",
        "Operator_1_x86-64.usr-x86-64.raw",
        "Operator_2_x86-64.efi",
    ]


def test_artifact_selection_by_version(tmp_path: Path) -> None:
    _make_artifacts(tmp_path)
    names = [p.name for p in sign.artifact_files(tmp_path, version="1")]
    assert names == [
        "Operator_1_x86-64.efi",
        "Operator_1_x86-64.usr-x86-64.raw",
    ]


def test_write_manifest(tmp_path: Path) -> None:
    _make_artifacts(tmp_path)
    entries = sign.artifact_files(tmp_path, version="1")
    manifest = sign.write_manifest(tmp_path, entries)
    lines = manifest.read_text().splitlines()
    assert len(lines) == 2
    assert lines[0].endswith("*Operator_1_x86-64.efi")
    assert len(lines[0].split()[0]) == 64
    # The atomic write must not leave a temp file behind.
    assert not (tmp_path / "SHA256SUMS.tmp").exists()


def test_write_manifest_digests_are_real(tmp_path: Path) -> None:
    _make_artifacts(tmp_path)
    entries = sign.artifact_files(tmp_path, version="1")
    manifest = sign.write_manifest(tmp_path, entries)
    for line, entry in zip(manifest.read_text().splitlines(), entries):
        digest, name = line.split(" *", 1)
        assert digest == sign.sha256sum(entry)
        assert name == entry.name


def test_write_manifest_replaces_the_path_atomically(tmp_path: Path) -> None:
    """The manifest must be replaced, not written through.

    A crash mid-write must not leave a truncated SHA256SUMS, and a manifest
    path that is a symlink must not cause the write to follow it. An
    implementation that opens the final path directly passes a "no temp file
    left behind" check while breaking both properties.
    """
    _make_artifacts(tmp_path)
    entries = sign.artifact_files(tmp_path, version="1")
    decoy = tmp_path / "decoy"
    decoy.write_text("untouched")
    manifest = tmp_path / "SHA256SUMS"
    manifest.unlink()  # _make_artifacts already wrote one
    manifest.symlink_to(decoy)

    written = sign.write_manifest(tmp_path, entries)

    assert written == manifest
    assert decoy.read_text() == "untouched", "manifest was written through a symlink"
    assert not manifest.is_symlink()
    assert len(manifest.read_text().splitlines()) == 2


class FakeS3:
    """The slice of the boto3 client publish.py uses, recording uploads."""

    def __init__(self) -> None:
        self.uploaded: list[tuple[str, str, str]] = []
        self.objects: dict[str, int] = {}

    def upload_file(self, filename, bucket, key, ExtraArgs=None):
        data = Path(filename).read_bytes()
        self.objects[key] = len(data)
        self.uploaded.append(
            (key, ExtraArgs["ContentType"], ExtraArgs["CacheControl"])
        )

    def head_object(self, Bucket, Key):
        if Key not in self.objects:
            raise AssertionError(f"unexpected head_object({Key})")
        return {"ContentLength": self.objects[Key]}

    @property
    def keys(self) -> list[str]:
        return [key for key, _, _ in self.uploaded]


def _signed_artifacts(tmp_path: Path) -> Path:
    _make_artifacts(tmp_path)
    (tmp_path / "SHA256SUMS").write_text("manifest")
    (tmp_path / "SHA256SUMS.gpg").write_text("signature")
    keyring = tmp_path / "import-pubring.pgp"
    keyring.write_bytes(b"keyring")
    return keyring


def _wire_publish(monkeypatch, fake) -> list[Path]:
    verified: list[Path] = []
    monkeypatch.setattr(publish, "make_client", lambda *a, **k: fake)
    monkeypatch.setattr(
        publish, "object_exists", lambda client, bucket, key: key in client.objects
    )
    monkeypatch.setattr(
        publish, "verify_manifest", lambda directory, keyring: verified.append(directory)
    )
    return verified


def test_publish_uploads_artifacts_then_signature_then_manifest(tmp_path, monkeypatch):
    """Clients enumerate a channel from SHA256SUMS, so it must go up last."""
    keyring = _signed_artifacts(tmp_path)
    fake = FakeS3()
    verified = _wire_publish(monkeypatch, fake)

    rc = publish.main(
        [
            "--dir", str(tmp_path),
            "--bucket", "bucket",
            "--prefix", "updates",
            "--channel", "edge",
            "--keyring", str(keyring),
        ]
    )

    assert rc == 0
    assert verified == [tmp_path], "the manifest signature was not verified"
    assert fake.keys[-1] == "updates/edge/SHA256SUMS", fake.keys
    assert fake.keys[-2] == "updates/edge/SHA256SUMS.gpg", fake.keys
    assert set(fake.keys[:-2]) == {
        "updates/edge/Operator_1_x86-64.efi",
        "updates/edge/Operator_1_x86-64.usr-x86-64.raw",
        "updates/edge/Operator_2_x86-64.efi",
    }
    by_key = {key: (content_type, cache) for key, content_type, cache in fake.uploaded}
    assert by_key["updates/edge/SHA256SUMS"] == ("text/plain; charset=utf-8", "no-cache")
    assert by_key["updates/edge/SHA256SUMS.gpg"] == (
        "application/pgp-signature",
        "no-cache",
    )
    assert by_key["updates/edge/Operator_1_x86-64.efi"] == (
        "application/efi",
        publish.CACHE_IMMUTABLE,
    )


def test_publish_skips_artifacts_already_present(tmp_path, monkeypatch):
    """Re-publishing is cheap: immutable artifacts that exist are not re-sent,
    but the manifest is always refreshed."""
    keyring = _signed_artifacts(tmp_path)
    fake = FakeS3()
    fake.objects["updates/edge/Operator_1_x86-64.efi"] = 1
    _wire_publish(monkeypatch, fake)

    rc = publish.main(
        [
            "--dir", str(tmp_path),
            "--bucket", "bucket",
            "--prefix", "updates",
            "--channel", "edge",
            "--keyring", str(keyring),
        ]
    )

    assert rc == 0
    assert "updates/edge/Operator_1_x86-64.efi" not in fake.keys
    assert fake.keys[-1] == "updates/edge/SHA256SUMS"


def test_publish_unsigned_regenerates_manifest_without_signature(
    tmp_path, monkeypatch
):
    _make_artifacts(tmp_path)  # deliberately no SHA256SUMS(.gpg)
    fake = FakeS3()
    _wire_publish(monkeypatch, fake)

    rc = publish.main(
        [
            "--dir", str(tmp_path),
            "--bucket", "bucket",
            "--channel", "edge",
            "--unsigned",
        ]
    )

    assert rc == 0
    assert "edge/SHA256SUMS" in fake.keys
    assert not any(key.endswith(".gpg") for key in fake.keys)
    assert (tmp_path / "SHA256SUMS").read_text().count("\n") == 3


def test_publish_refuses_a_missing_signature(tmp_path: Path) -> None:
    _make_artifacts(tmp_path)
    with pytest.raises(SystemExit) as exc:
        publish.main(["--dir", str(tmp_path), "--bucket", "bucket"])
    assert "SHA256SUMS" in str(exc.value)


def test_publish_refuses_a_bad_signature(tmp_path, monkeypatch) -> None:
    keyring = _signed_artifacts(tmp_path)
    fake = FakeS3()
    _wire_publish(monkeypatch, fake)

    def reject(directory, keyring):
        raise subprocess.CalledProcessError(1, "gpgv")

    monkeypatch.setattr(publish, "verify_manifest", reject)

    with pytest.raises(SystemExit) as exc:
        publish.main(
            [
                "--dir", str(tmp_path),
                "--bucket", "bucket",
                "--keyring", str(keyring),
            ]
        )
    assert "does not verify" in str(exc.value)
    assert fake.keys == []


def _add_pkcs7(tmp_path: Path) -> Path:
    (tmp_path / "SHA256SUMS.p7s").write_bytes(b"pkcs7-signature")
    cert = tmp_path / "pkcs7.crt"
    cert.write_bytes(b"cert")
    return cert


def test_publish_uploads_pkcs7_between_gpg_and_manifest(tmp_path, monkeypatch):
    """A present .p7s is verified and uploaded after the GPG signature,
    before SHA256SUMS (the manifest clients enumerate must go up last)."""
    keyring = _signed_artifacts(tmp_path)
    cert = _add_pkcs7(tmp_path)
    fake = FakeS3()
    _wire_publish(monkeypatch, fake)
    seen: list[tuple[Path, Path]] = []
    monkeypatch.setattr(
        publish, "verify_pkcs7", lambda directory, crt: seen.append((directory, crt))
    )

    rc = publish.main(
        [
            "--dir", str(tmp_path),
            "--bucket", "bucket",
            "--prefix", "updates",
            "--channel", "edge",
            "--keyring", str(keyring),
            "--pkcs7-cert", str(cert),
        ]
    )

    assert rc == 0
    assert seen == [(tmp_path, cert)], "the PKCS#7 signature was not verified"
    assert fake.keys[-1] == "updates/edge/SHA256SUMS", fake.keys
    assert fake.keys[-2] == "updates/edge/SHA256SUMS.p7s", fake.keys
    assert fake.keys[-3] == "updates/edge/SHA256SUMS.gpg", fake.keys
    by_key = {key: (content_type, cache) for key, content_type, cache in fake.uploaded}
    assert by_key["updates/edge/SHA256SUMS.p7s"] == (
        "application/pkcs7-signature",
        "no-cache",
    )


def test_publish_refuses_a_bad_pkcs7_signature(tmp_path, monkeypatch) -> None:
    keyring = _signed_artifacts(tmp_path)
    cert = _add_pkcs7(tmp_path)
    fake = FakeS3()
    _wire_publish(monkeypatch, fake)

    def reject(directory, crt):
        raise subprocess.CalledProcessError(1, "openssl")

    monkeypatch.setattr(publish, "verify_pkcs7", reject)
    with pytest.raises(SystemExit) as exc:
        publish.main(
            [
                "--dir", str(tmp_path),
                "--bucket", "bucket",
                "--keyring", str(keyring),
                "--pkcs7-cert", str(cert),
            ]
        )
    assert "SHA256SUMS.p7s does not verify" in str(exc.value)
    assert fake.keys == []


def test_publish_refuses_pkcs7_without_a_certificate(tmp_path, monkeypatch) -> None:
    keyring = _signed_artifacts(tmp_path)
    _add_pkcs7(tmp_path)
    fake = FakeS3()
    _wire_publish(monkeypatch, fake)
    with pytest.raises(SystemExit) as exc:
        publish.main(
            [
                "--dir", str(tmp_path),
                "--bucket", "bucket",
                "--keyring", str(keyring),
                "--pkcs7-cert", str(tmp_path / "missing.crt"),
            ]
        )
    assert "PKCS#7 certificate" in str(exc.value)
    assert fake.keys == []


def test_pkcs7_roundtrip_and_tamper_detection(tmp_path: Path, monkeypatch) -> None:
    """Real openssl CMS sign/verify: good passes, tampered/missing refused.

    This proves the host tooling only; systemd-sysupdate 262 in the guest
    verifies the GPG signature and has no PKCS#7 mode yet.
    """
    import shutil

    if shutil.which("openssl") is None:
        capability_skip("openssl not available")
    key = tmp_path / "pkcs7.key"
    cert = tmp_path / "pkcs7.crt"
    subprocess.run(
        [
            "openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes",
            "-days", "1", "-subj", "/CN=Operator Test PKCS7/",
            "-addext", "basicConstraints=critical,CA:true",
            "-addext", "keyUsage=critical,digitalSignature,keyCertSign",
            "-addext", "extendedKeyUsage=emailProtection,codeSigning",
            "-keyout", str(key), "-out", str(cert),
        ],
        check=True,
        capture_output=True,
    )
    monkeypatch.setattr(sign, "PKCS7_KEY", key)
    monkeypatch.setattr(sign, "PKCS7_CRT", cert)
    manifest = tmp_path / "SHA256SUMS"
    manifest.write_text("manifest\n")

    signature = sign.sign_pkcs7(tmp_path, manifest)
    assert signature == tmp_path / "SHA256SUMS.p7s"
    assert signature.stat().st_size > 0
    sign.verify_pkcs7(tmp_path, cert)  # good signature passes

    manifest.write_text("tampered\n")
    with pytest.raises(subprocess.CalledProcessError):
        sign.verify_pkcs7(tmp_path, cert)

    manifest.write_text("manifest\n")
    signature.unlink()
    with pytest.raises(subprocess.CalledProcessError):
        sign.verify_pkcs7(tmp_path, cert)
