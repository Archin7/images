# Update server and publishing

Operator ships OTA updates as whole signed artifacts (the guest side is in
`docs/ota-updates.md`). This file describes where those artifacts live and
how a build gets published to them.

## Storage model

The store is any S3-compatible object store: Cloudflare R2, MinIO, AWS S3,
Backblaze B2, Wasabi, ... The guest never touches a provider API — it only
does plain HTTPS GETs of fixed object names — so nothing in the image is
provider-specific.

Objects are laid out as `<prefix>/<channel>/<artifact>`:

- **Channels** are optional: a channel is nothing but an extra path prefix,
  off by default. They exist only for staged rollout (putting a build at a
  URL before it becomes the production one) and carry no security weight —
  the same key signs whatever is in the bucket either way.
- **Artifacts** for a version are immutable: the `usr` partition, its verity
  hash, its verity signature, and the UKI. Keys embed the version, so a
  release never overwrites a previous one.
- The **manifest** (`SHA256SUMS`) and its detached signature
  (`SHA256SUMS.gpg`) sit at the channel root. systemd-sysupdate enumerates
  the channel from these: it fetches the manifest, verifies the signature
  against a key baked into the image, then downloads the named artifacts.

Because clients verify the manifest signature and the artifacts carry
dm-verity / Secure Boot signatures, the store is untrusted. Anonymous read is
therefore safe and is the normal configuration.

## Security model

Reaching a device requires two independent things: a manifest signed by the
key the image trusts, and a way to serve it. Neither alone is enough, so the
two authorities should be kept apart:

- a compromised bucket (or a DNS/TLS interception of the fetch) cannot forge
  a signature, so it cannot produce an update the image accepts;
- a stolen signing key alone delivers nothing unless the attacker can also
  write the object the device fetches.

On a machine with physical access the same split appears as the signing key
*and* the ability to write the disk — which is exactly what dm-verity and
Secure Boot make fail without a signed image. The corollary is that a CI job
holding both the key and bucket-write collapses the two into one authority;
keep the signing key out of the publish path.

## Publish contract

Publishing is ordered and cached so a client never observes a half-published
release:

1. upload the immutable artifacts (cached for a long time, never
   revalidated);
2. upload the detached signature;
3. upload the manifest **last**, with caching disabled.

`scripts/publish-updates` (backed by `updates/publish.py`) implements this.
It is idempotent: artifacts already present are left untouched, so re-running
a publish is cheap and only refreshes the manifest.

## Configuration

Everything is environment-driven, so moving to another provider is a config
change and never a code change:

- `UPDATE_S3_BUCKET` — required.
- `UPDATE_S3_ENDPOINT` — provider endpoint (omit for AWS proper).
- `UPDATE_S3_REGION` — signing region (default `auto`, which suits R2).
- `UPDATE_S3_PREFIX`, `UPDATE_S3_CHANNEL` — key prefix and optional channel
  (no channel by default).
- `UPDATE_S3_ADDRESSING_STYLE` — `auto`, `path` or `virtual`.
- `AWS_ACCESS_KEY_ID` / `AWS_SECRET_ACCESS_KEY` — credentials.

Credentials must be scoped to writing the update bucket only. The tool can
create the bucket and, for simple setups, apply a public-read policy; on a
CDN-fronted bucket those are configured at the provider instead.

## Cloudflare R2

R2 is the intended production provider. Point the endpoint at the account's
R2 endpoint (a `*.r2.cloudflarestorage.com` host) and leave the region
`auto`; serve the bucket publicly through a custom domain in front of it.
Cache rules must mirror the publish contract: cache artifacts aggressively,
never cache the manifest or its signature. Cloudflare terminating TLS is what
closes the "TLS on the update domain" gap — there is no server to run.

## Local testing

`scripts/minio` runs a throwaway MinIO container, and `scripts/publish-updates`
publishes to it exactly as it would to R2. The check is: build and sign
artifacts, publish, then fetch the manifest and signature back and verify
them with the key ring that ships in the `devel` image.

## Signing

The publisher is deliberately key-agnostic: it uploads whatever
`SHA256SUMS.gpg` already exists and never sees a private key. Signing is a
separate step (`scripts/sign-updates`, dev key today). The production signing
key is the fleet's root of trust and must not live in CI. Until there is a
hardware-backed signing path, only `edge` should be published automatically
and `stable` should stay manual. See `docs/production-readiness.md`.

## Known gaps

- No CDN configuration is committed; R2/Cloudflare rules are set at the
  provider.
- No progressive rollout: sysupdate's `url-file` source has no cohort logic,
  so staged rollout means separate channels, not per-machine percentages.
- No delta updates: every release re-downloads the changed `usr` + verity.
- Scheduled publishing (and any channel promotion) is not wired up yet.
