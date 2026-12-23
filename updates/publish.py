#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
#
# Publish OTA artifacts to any S3-compatible object store.
#
# Provider-agnostic: Cloudflare R2, MinIO, AWS S3, Backblaze B2, Wasabi and
# anything else speaking the S3 API work through the same environment
# variables (see updates/s3util.py). The store is selected with --env-prefix:
# the release store uses UPDATE_S3_* (the default), the staging store uses
# PRERELEASE_S3_*.
#
# Publish contract (see docs/update-server.md): artifacts are immutable and
# go up first, then the detached signature, then SHA256SUMS *last* — clients
# enumerate the channel from SHA256SUMS, so it must never appear before the
# objects it describes. Artifacts already present are left untouched, so
# re-running a publish is cheap and only refreshes the manifest.
#
# --unsigned is for the staging store: no signature is required and an
# unsigned SHA256SUMS is (re)generated from the artifacts, so the local
# signing step can verify what it downloaded.

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from s3util import env_config, join_prefix, make_client
from sign import (
    ARTIFACT_PATTERNS,
    KEYRING,
    PKCS7_CRT,
    artifact_files,
    verify_manifest,
    verify_pkcs7,
    write_manifest,
)

try:
    from botocore.exceptions import ClientError
except ImportError:
    ClientError = None

ROOT = Path(__file__).resolve().parent.parent

# Artifacts never change for a given version, so they can be cached forever;
# the manifest and its signature must always be revalidated.
CACHE_IMMUTABLE = "public, max-age=31536000, immutable"
CACHE_MANIFEST = "no-cache"

CONTENT_TYPES = {
    ".efi": "application/efi",
    ".raw": "application/octet-stream",
    ".gpg": "application/pgp-signature",
    ".p7s": "application/pkcs7-signature",
}


def content_type(name: str) -> str:
    if name == "SHA256SUMS":
        return "text/plain; charset=utf-8"
    return CONTENT_TYPES.get(Path(name).suffix, "application/octet-stream")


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
    ap.add_argument(
        "--env-prefix",
        default=os.environ.get("UPDATE_ENV_PREFIX", "UPDATE_S3_"),
        help="environment prefix for store config (default: UPDATE_S3_)",
    )
    ap.add_argument("--bucket")
    ap.add_argument("--endpoint")
    ap.add_argument("--region")
    ap.add_argument("--prefix")
    ap.add_argument("--channel")
    ap.add_argument("--addressing-style", choices=("auto", "path", "virtual"))
    ap.add_argument("--version", help="only publish artifacts for this version")
    ap.add_argument(
        "--unsigned",
        action="store_true",
        help="no signature required; (re)generate and upload an unsigned manifest",
    )
    ap.add_argument("--create-bucket", action="store_true", help="create the bucket if absent")
    ap.add_argument(
        "--public-read",
        action="store_true",
        help="set a bucket policy allowing anonymous GetObject (for simple/CDN-less setups)",
    )
    ap.add_argument("--force", action="store_true", help="re-upload artifacts that exist")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument(
        "--keyring",
        type=Path,
        default=KEYRING,
        help="public keyring used to verify SHA256SUMS.gpg before uploading",
    )
    ap.add_argument(
        "--pkcs7-cert",
        type=Path,
        default=PKCS7_CRT,
        help="certificate used to verify SHA256SUMS.p7s when present",
    )
    args = ap.parse_args(argv)

    config = env_config(args.env_prefix)
    bucket = args.bucket or config["bucket"]
    endpoint = args.endpoint or config["endpoint"]
    region = args.region or config["region"]
    prefix = args.prefix if args.prefix is not None else config["prefix"]
    channel = args.channel if args.channel is not None else config["channel"]
    addressing_style = args.addressing_style or config["addressing_style"]

    if not bucket:
        sys.exit(f"error: no bucket set ({args.env_prefix}BUCKET or --bucket)")

    directory = args.dir.resolve()
    if not directory.is_dir():
        sys.exit(f"error: {directory} is not a directory")

    artifacts = artifact_files(directory, args.version)
    if not artifacts:
        scope = f" matching {ARTIFACT_PATTERNS}" if not args.version else f" for version {args.version}"
        sys.exit(f"error: no artifacts{scope} in {directory}")

    signature = directory / "SHA256SUMS.gpg"
    pkcs7_signature = directory / "SHA256SUMS.p7s"
    if args.unsigned:
        manifest = write_manifest(directory, artifacts)
    else:
        manifest = directory / "SHA256SUMS"
        if not manifest.exists() or not signature.exists():
            sys.exit("error: SHA256SUMS(.gpg) missing — run make sign-updates first")

    base = join_prefix(prefix, channel)

    if args.dry_run:
        for path in [*artifacts, *([] if args.unsigned else [signature] + ([pkcs7_signature] if pkcs7_signature.exists() else [])), manifest]:
            print(f"would upload {path.name} -> s3://{bucket}/{base}{path.name}")
        return 0

    # Never publish a signature that does not match the manifest: a stale or
    # edited SHA256SUMS would otherwise poison the channel.
    if not args.unsigned:
        if not args.keyring.exists():
            sys.exit(f"error: keyring {args.keyring} not found (needed to verify the signature)")
        try:
            verify_manifest(directory, args.keyring)
        except subprocess.CalledProcessError:
            sys.exit("error: SHA256SUMS.gpg does not verify SHA256SUMS — refusing to publish")
        except FileNotFoundError:
            sys.exit("error: gpgv not found — install gnupg or pass --unsigned")
        if pkcs7_signature.exists():
            if not args.pkcs7_cert.exists():
                sys.exit(f"error: PKCS#7 certificate {args.pkcs7_cert} not found (needed to verify SHA256SUMS.p7s)")
            try:
                verify_pkcs7(directory, args.pkcs7_cert)
            except subprocess.CalledProcessError:
                sys.exit("error: SHA256SUMS.p7s does not verify SHA256SUMS — refusing to publish")
            except FileNotFoundError:
                sys.exit("error: openssl not found — install openssl or pass --unsigned")

    client = make_client(endpoint, region, addressing_style)
    if args.create_bucket:
        ensure_bucket(client, bucket, region)
    if args.public_read:
        set_public_read(client, bucket)

    uploaded = skipped = 0
    for path in artifacts:
        key = f"{base}{path.name}"
        if not args.force and object_exists(client, bucket, key):
            skipped += 1
            print(f"  present  {key}")
            continue
        put(client, path, bucket, key, CACHE_IMMUTABLE)
        uploaded += 1

    if not args.unsigned:
        put(client, signature, bucket, f"{base}{signature.name}", CACHE_MANIFEST)
        if pkcs7_signature.exists():
            put(client, pkcs7_signature, bucket, f"{base}{pkcs7_signature.name}", CACHE_MANIFEST)
    put(client, manifest, bucket, f"{base}{manifest.name}", CACHE_MANIFEST)

    print(
        f"Published to s3://{bucket}/{base} "
        f"({uploaded} uploaded, {skipped} already present)"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
