# SPDX-License-Identifier: GPL-3.0-or-later

"""Unit tests for the update-publisher/fetcher helpers.

The network path is exercised manually against MinIO (scripts/minio,
docs/update-server.md); these cover the pure helpers only.
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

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
