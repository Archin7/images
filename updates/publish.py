#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
#
# Publish signed OTA artifacts to any S3-compatible object store.
#
# Provider-agnostic: Cloudflare R2, MinIO, AWS S3, Backblaze B2, Wasabi and
# anything else speaking the S3 API work through the same environment
# variables. Nothing below is provider-specific.
#
#   UPDATE_S3_BUCKET           required
#   UPDATE_S3_ENDPOINT         S3 endpoint URL (omit for AWS proper)
#   UPDATE_S3_REGION           signing region (default: auto)
#   UPDATE_S3_PREFIX           key prefix placed before the channel
#   UPDATE_S3_CHANNEL          optional channel (files sit at the root by
#                              default; a channel is only a path prefix)
#   UPDATE_S3_ADDRESSING_STYLE auto | path | virtual (default: auto)
#   AWS_ACCESS_KEY_ID / AWS_SECRET_ACCESS_KEY   credentials
#
# Publish contract (see docs/update-server.md): artifacts are immutable and
# go up first, then the detached signature, then SHA256SUMS *last* — clients
# enumerate the channel from SHA256SUMS, so it must never appear before the
# objects it describes. Artifacts already present are left untouched, so
# re-running a publish is cheap and only refreshes the manifest.

from __future__ import annotations

import argparse
import json
import os
import posixpath
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from sign import ARTIFACT_PATTERNS, artifact_files

try:
    import boto3
    from botocore.config import Config
    from botocore.exceptions import ClientError
except ImportError:
    boto3 = None

ROOT = Path(__file__).resolve().parent.parent

# Artifacts never change for a given version, so they can be cached forever;
# the manifest and its signature must always be revalidated.
CACHE_IMMUTABLE = "public, max-age=31536000, immutable"
CACHE_MANIFEST = "no-cache"

CONTENT_TYPES = {
    ".efi": "application/efi",
    ".raw": "application/octet-stream",
    ".gpg": "application/pgp-signature",
}


def content_type(name: str) -> str:
    if name == "SHA256SUMS":
        return "text/plain; charset=utf-8"
    return CONTENT_TYPES.get(Path(name).suffix, "application/octet-stream")


def channel_prefix(prefix: str, channel: str) -> str:
    base = posixpath.join(prefix, channel).strip("/")
    return f"{base}/" if base else ""


def make_client(endpoint: str | None, region: str, addressing_style: str):
    if boto3 is None:
        sys.exit("error: boto3 missing — run via scripts/publish-updates (uv run --group publish)")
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


def object_exists(client, bucket: str, key: str) -> bool:
    try:
        client.head_object(Bucket=bucket, Key=key)
        return True
    except ClientError as exc:
        if exc.response["Error"]["Code"] in ("404", "NoSuchKey", "NotFound"):
            return False
        raise


def ensure_bucket(client, bucket: str, region: str) -> None:
    try:
        client.head_bucket(Bucket=bucket)
        return
    except ClientError as exc:
        code = exc.response["Error"]["Code"]
        if code not in ("404", "NoSuchBucket", "NotFound"):
            raise
    kwargs = {"Bucket": bucket}
    # AWS wants an explicit location outside us-east-1; S3-compatible stores
    # (R2, MinIO, ...) generally reject the parameter, so only send it there.
    if region not in ("auto", "us-east-1"):
        kwargs["CreateBucketConfiguration"] = {"LocationConstraint": region}
    client.create_bucket(**kwargs)
    print(f"Created bucket {bucket}")


def set_public_read(client, bucket: str) -> None:
    # Safe by design: clients verify the manifest's GPG signature (and the
    # artifacts' dm-verity / Secure Boot signatures), so the origin is
    # untrusted and anonymous read leaks nothing. Some S3-compatible stores
    # (or a CDN-fronted bucket) do not accept bucket policies; warn and move
    # on rather than failing the publish.
    policy = {
        "Version": "2012-10-17",
        "Statement": [
            {
                "Effect": "Allow",
                "Principal": {"AWS": ["*"]},
                "Action": ["s3:GetObject"],
                "Resource": [f"arn:aws:s3:::{bucket}/*"],
            }
        ],
    }
    try:
        client.put_bucket_policy(Bucket=bucket, Policy=json.dumps(policy))
        print(f"Set public-read policy on {bucket}")
    except ClientError as exc:
        print(f"warning: could not set public-read policy: {exc}", file=sys.stderr)


def put(client, path: Path, bucket: str, key: str, cache_control: str) -> None:
    client.upload_file(
        str(path),
        bucket,
        key,
        ExtraArgs={
            "ContentType": content_type(path.name),
            "CacheControl": cache_control,
        },
    )
    head = client.head_object(Bucket=bucket, Key=key)
    size = path.stat().st_size
    if head["ContentLength"] != size:
        sys.exit(f"error: {key} uploaded as {head['ContentLength']} bytes, expected {size}")
    print(f"  uploaded {key} ({size} bytes, {cache_control})")


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--dir", type=Path, default=ROOT / "mkosi.output")
    ap.add_argument("--bucket", default=os.environ.get("UPDATE_S3_BUCKET"))
    ap.add_argument("--endpoint", default=os.environ.get("UPDATE_S3_ENDPOINT"))
    ap.add_argument("--region", default=os.environ.get("UPDATE_S3_REGION", "auto"))
    ap.add_argument("--prefix", default=os.environ.get("UPDATE_S3_PREFIX", ""))
    ap.add_argument("--channel", default=os.environ.get("UPDATE_S3_CHANNEL", ""))
    ap.add_argument(
        "--addressing-style",
        default=os.environ.get("UPDATE_S3_ADDRESSING_STYLE", "auto"),
        choices=("auto", "path", "virtual"),
    )
    ap.add_argument("--create-bucket", action="store_true", help="create the bucket if absent")
    ap.add_argument(
        "--public-read",
        action="store_true",
        help="set a bucket policy allowing anonymous GetObject (for simple/CDN-less setups)",
    )
    ap.add_argument("--force", action="store_true", help="re-upload artifacts that exist")
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args(argv)

    if not args.bucket:
        sys.exit("error: no bucket set (UPDATE_S3_BUCKET or --bucket)")

    directory = args.dir.resolve()
    if not directory.is_dir():
        sys.exit(f"error: {directory} is not a directory")

    manifest = directory / "SHA256SUMS"
    signature = directory / "SHA256SUMS.gpg"
    if not manifest.exists() or not signature.exists():
        sys.exit("error: SHA256SUMS(.gpg) missing — run scripts/sign-updates first")

    artifacts = artifact_files(directory)
    if not artifacts:
        sys.exit(f"error: no artifacts matching {ARTIFACT_PATTERNS} in {directory}")

    base = channel_prefix(args.prefix, args.channel)

    if args.dry_run:
        for path in [*artifacts, signature, manifest]:
            print(f"would upload {path.name} -> s3://{args.bucket}/{base}{path.name}")
        return 0

    client = make_client(args.endpoint, args.region, args.addressing_style)
    if args.create_bucket:
        ensure_bucket(client, args.bucket, args.region)
    if args.public_read:
        set_public_read(client, args.bucket)

    uploaded = skipped = 0
    for path in artifacts:
        key = f"{base}{path.name}"
        if not args.force and object_exists(client, args.bucket, key):
            skipped += 1
            print(f"  present  {key}")
            continue
        put(client, path, args.bucket, key, CACHE_IMMUTABLE)
        uploaded += 1

    put(client, signature, args.bucket, f"{base}{signature.name}", CACHE_MANIFEST)
    put(client, manifest, args.bucket, f"{base}{manifest.name}", CACHE_MANIFEST)

    print(
        f"Published to s3://{args.bucket}/{base} "
        f"({uploaded} uploaded, {skipped} already present)"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
