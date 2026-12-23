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
- The **manifest** (`SHA256SUMS`) and its detached signatures
  (`SHA256SUMS.gpg`, and `SHA256SUMS.p7s` when present) sit at the
  channel root. systemd-sysupdate enumerates the channel from these:
  it fetches the manifest, verifies the GPG signature against a key
  baked into the image, then downloads the named artifacts. The
  PKCS#7 signature is verified by the publisher on the way in; the
  guest does not consume it yet (systemd 262 sysupdate is GPG-only).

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
Secure Boot make fail without a signed image. The corollary is that any one
party holding both the key and bucket-write collapses the two into one
authority; keep the signing key out of the publish path.

## Release flow

The GitHub Actions release workflow (`.github/workflows/release.yml`)
builds unsigned, signs the image and manifest with repository secrets,
and publishes to the R2 update store when the workflow is dispatched
manually; see `docs/releases.md`. The manual flow keeps the signing key
on a signing host, apart from whatever produces the build, in two steps:

1. **Build & stage.** Build the image unsigned and upload its artifacts to a
   *staging store* under a per-version channel (`<version>/`) — for example
   with `make prerelease`. The build host holds write access to
   the staging store only, never the signing key and never write access to
   the release store.
2. **Sign & publish (on the signing host).** `make release` pulls the
   newest staged version, verifies the downloaded hashes, signs the manifest
   with the local update key, and publishes the signed set to the *release
   store*, where the always-on channel lives.

The staging store cannot serve as an update source directly: its objects are
unsigned, so an image would reject them. It exists purely to move a build
from the build host to the signing host, and keeps the signing key in exactly
one place. `make release` takes an optional version argument; with none it
uses the newest staged version.

**Trust note.** The signing host signs whatever it downloads from the
staging store. The `sha256sum -c` check in `make release` verifies
transport integrity, not provenance: the manifest it checks against comes
from the same store. A staging-store writer can therefore get arbitrary
content signed, so the staging store must be trusted to the same degree as
the signing key — the split is preserved by keeping the two on *different
hosts*, not by the hash check.

## Publish contract

Publishing is ordered and cached so a client never observes a half-published
release:

1. upload the immutable artifacts (cached for a long time, never
   revalidated);
2. upload the detached signature;
3. upload the manifest **last**, with caching disabled.

`make publish` (backed by `updates/publish.py`) implements this.
It is idempotent: artifacts already present are left untouched, so re-running
a publish is cheap and only refreshes the manifest.

## Configuration

Each store is configured by environment variables under a prefix, so the
same tooling drives both stores and moving provider is a config change, not
a code change:

- `UPDATE_S3_*` — the release store (`make publish`,
  `make release`).
- `PRERELEASE_S3_*` — the staging store (`make prerelease`, and
  what `make release` fetches from).

Under each prefix the keys are the same: `BUCKET` (required), `ENDPOINT`
(omit for AWS proper), `REGION` (default `auto`, which suits R2), `PREFIX`,
`CHANNEL` and `ADDRESSING_STYLE` (`auto`, `path` or `virtual`). Credentials
use the standard `AWS_ACCESS_KEY_ID` / `AWS_SECRET_ACCESS_KEY` names; one
set is used for both stores, so scope each bucket's access at the provider.

The GitHub Actions release workflow maps these release-store variables
from repository variables and takes its R2 credentials from repository
secrets. Local runs set the same `UPDATE_S3_*` variables directly.

The tools can create the bucket and, for simple setups, apply a public-read
policy; on a CDN-fronted bucket those are configured at the provider instead.

## Cloudflare R2

R2 is the intended production provider. Point the endpoint at the account's
R2 endpoint (a `*.r2.cloudflarestorage.com` host) and leave the region
`auto`; serve the bucket publicly through a custom domain in front of it.
Cache rules must mirror the publish contract: cache artifacts aggressively,
never cache the manifest or its signature. Cloudflare terminating TLS is what
closes the "TLS on the update domain" gap — there is no server to run.

## Local testing

Any S3-compatible endpoint works: point `UPDATE_S3_*` and `PRERELEASE_S3_*`
at it and the whole flow runs locally. `make prerelease` stages a version,
then `make release` pulls it, signs it, and publishes to the release store.
For the day-to-day OTA loop no object store is needed at all: `make serve`
is a plain HTTP server over `mkosi.output`, which is what the `devel`
profile points at. The guest-side check is to fetch the manifest and
signature back and verify them with the key ring that ships in the `devel`
image.

## Signing

The publisher never sees a private key, but it does verify: before uploading
it checks `SHA256SUMS.gpg` against `SHA256SUMS` with `gpgv` (override the
trusted keyring with `--keyring`) and refuses to publish a mismatched pair.
When `SHA256SUMS.p7s` is present it likewise verifies the detached
PKCS#7 signature (override the trusted certificate with `--pkcs7-cert`)
and refuses a mismatched pair; the `.p7s` uploads after the GPG
signature and before the manifest.
The production signing key is the fleet's root of trust. The manual
release flow keeps it on the signing host; the GitHub Actions workflow
instead supplies the manifest key from a repository secret. Today that
is the dev key (`make update-key`); the production key awaits the
ceremony in `docs/production-readiness.md`.

This is separate from the *image* signature (Secure Boot / dm-verity): the
image is built unsigned, and `make sign` signs the UKI and the
verity root hash on the signing host before the manifest is signed. See
`docs/releases.md`.

## Known gaps

- Publishing is automatic on pushes to the release branch; there is no
  promotion or rollback automation, and no progressive rollout:
  sysupdate's `url-file` source has no cohort logic, so staged rollout
  means separate channels, not per-machine percentages.
- No delta updates: every release re-downloads the changed `usr` + verity.
