#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
#
# Fetch staged artifacts from an S3-compatible object store. Used by the
# local release step to pull an unsigned build out of the staging store so it
# can be signed locally (the signing key never enters CI).
#
#   --list            print the versions available in the store
#   --latest          print just the newest version
#   --channel <ver>   download that version into --dir
#
# Store config comes from the environment under --env-prefix (default
# UPDATE_S3_, use PRERELEASE_S3_ for the staging store); see updates/s3util.py.

from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from s3util import env_config, join_prefix, make_client


def list_channels(client, bucket: str, prefix: str) -> list[str]:
    base = join_prefix(prefix, "")
    channels: list[str] = []
    token = None
    while True:
        kwargs = {"Bucket": bucket, "Prefix": base, "Delimiter": "/"}
        if token:
            kwargs["ContinuationToken"] = token
        response = client.list_objects_v2(**kwargs)
        for common in response.get("CommonPrefixes", []):
            name = common["Prefix"][len(base) :].strip("/")
            if name:
                channels.append(name)
        # Guard against a malformed response (truncated but no token) so the
        # loop cannot spin forever.
        token = response.get("NextContinuationToken") if response.get("IsTruncated") else None
        if not token:
            break
    return sorted(channels)


def download_channel(client, bucket: str, base: str, directory: Path) -> int:
    keys: list[str] = []
    token = None
    while True:
        kwargs = {"Bucket": bucket, "Prefix": base}
        if token:
            kwargs["ContinuationToken"] = token
        response = client.list_objects_v2(**kwargs)
        keys += [o["Key"] for o in response.get("Contents", []) if not o["Key"].endswith("/")]
        token = response.get("NextContinuationToken") if response.get("IsTruncated") else None
        if not token:
            break

    count = 0
    for key in keys:
        name = key[len(base) :]
        if not name or "/" in name:
            continue
        destination = directory / name
        # Download to a temporary name and rename, so a failed/partial
        # download never leaves a truncated artifact in place.
        tmp = destination.with_name(destination.name + ".part")
        client.download_file(bucket, key, str(tmp))
        os.replace(tmp, destination)
        print(f"  fetched {name} ({destination.stat().st_size} bytes)")
        count += 1
    return count


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--dir", type=Path)
    ap.add_argument(
        "--env-prefix",
        default=os.environ.get("UPDATE_ENV_PREFIX", "UPDATE_S3_"),
        help="environment prefix for store config (default: UPDATE_S3_)",
    )
    ap.add_argument("--bucket")
    ap.add_argument("--endpoint")
    ap.add_argument("--region")
    ap.add_argument("--prefix")
    ap.add_argument("--addressing-style", choices=("auto", "path", "virtual"))
    ap.add_argument("--channel")
    ap.add_argument("--list", action="store_true", help="print available versions")
    ap.add_argument("--latest", action="store_true", help="print the newest version")
    args = ap.parse_args(argv)

    config = env_config(args.env_prefix)
    bucket = args.bucket or config["bucket"]
    endpoint = args.endpoint or config["endpoint"]
    region = args.region or config["region"]
    prefix = args.prefix if args.prefix is not None else config["prefix"]
    addressing_style = args.addressing_style or config["addressing_style"]

    if not bucket:
        sys.exit(f"error: no bucket set ({args.env_prefix}BUCKET or --bucket)")

    client = make_client(endpoint, region, addressing_style)

    if args.list or args.latest:
        channels = list_channels(client, bucket, prefix)
        if args.latest:
            if not channels:
                sys.exit(f"error: no versions in s3://{bucket}/{join_prefix(prefix, '')}")
            print(channels[-1])
        else:
            for channel in channels:
                print(channel)
        return 0

    if not args.dir or not args.channel:
        sys.exit("error: --dir and --channel are required to download a version")

    args.dir.mkdir(parents=True, exist_ok=True)
    base = join_prefix(prefix, args.channel)
    count = download_channel(client, bucket, base, args.dir)
    if count == 0:
        sys.exit(f"error: nothing under s3://{bucket}/{base}")
    print(f"Fetched {count} object(s) to {args.dir}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
