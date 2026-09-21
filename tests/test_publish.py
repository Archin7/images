# SPDX-License-Identifier: GPL-3.0-or-later

"""Unit tests for the update-publisher helpers (updates/publish.py).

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
    ],
)
def test_channel_prefix(prefix: str, channel: str, expected: str) -> None:
    assert publish.channel_prefix(prefix, channel) == expected


def test_artifact_selection(tmp_path: Path) -> None:
    (tmp_path / "Operator_1_x86-64.efi").write_bytes(b"x")
    (tmp_path / "Operator_1_x86-64.usr-x86-64.raw").write_bytes(b"x")
    (tmp_path / "Operator_1_x86-64.raw").write_bytes(b"x")
    (tmp_path / "SHA256SUMS").write_text("not an artifact")
    names = [p.name for p in publish.artifact_files(tmp_path)]
    assert names == [
        "Operator_1_x86-64.efi",
        "Operator_1_x86-64.usr-x86-64.raw",
    ]
