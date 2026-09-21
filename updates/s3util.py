#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
#
# Shared S3-compatible client helpers for the update tooling.
#
# Provider configuration comes entirely from environment variables under a
# configurable prefix, so the same code drives any provider and any store:
#
#   UPDATE_S3_*       the release store (scripts/publish-updates)
#   PRERELEASE_S3_*   the staging store (scripts/publish-prerelease)
#
# Under each prefix: BUCKET, ENDPOINT, REGION, PREFIX, CHANNEL,
# ADDRESSING_STYLE. Credentials use the standard AWS_ACCESS_KEY_ID /
# AWS_SECRET_ACCESS_KEY names. Nothing here is provider-specific.

from __future__ import annotations

import os

try:
    import boto3
    from botocore.config import Config
except ImportError:
    boto3 = None


def env_config(prefix: str) -> dict[str, str | None]:
    return {
        "bucket": os.environ.get(f"{prefix}BUCKET"),
        "endpoint": os.environ.get(f"{prefix}ENDPOINT"),
        "region": os.environ.get(f"{prefix}REGION", "auto"),
        "prefix": os.environ.get(f"{prefix}PREFIX", ""),
        "channel": os.environ.get(f"{prefix}CHANNEL", ""),
        "addressing_style": os.environ.get(f"{prefix}ADDRESSING_STYLE", "auto"),
    }


def make_client(endpoint: str | None, region: str, addressing_style: str):
    if boto3 is None:
        raise RuntimeError("boto3 is required — run via scripts/publish-* (uv run --group publish)")
    config = Config(
        retries={"max_attempts": 10, "mode": "standard"},
        s3={"addressing_style": addressing_style},
    )
    return boto3.session.Session().client(
        "s3",
        endpoint_url=endpoint or None,
        region_name=region,
        config=config,
    )


def join_prefix(prefix: str, channel: str) -> str:
    """The key prefix a channel lives under, with a trailing slash if any."""
    parts = "/".join(p.strip("/") for p in (prefix, channel) if p and p.strip("/"))
    return f"{parts}/" if parts else ""
