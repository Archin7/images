# Releases

How Operator images are built, signed, and published. The CI workflow
lints, builds and tests on pushes to `main` and pull requests; the
release workflow is dispatched manually. The manual steps below remain
for local testing and the live installer.

## Building

`make build` builds the image and signs it at build time with
`mkosi.key`/`mkosi.crt` (gitignored; make them once with `make keys`).
PCR policies are instead signed with a separate RSA-2048 key
(`mkosi.pcr.key`/`mkosi.pcr.crt`, also from `make keys`): systemd
verifies NvPCR policies with a hardcoded RSASSA signature in a
256-byte buffer, so only RSA-2048 fits (EC fails the scheme check,
RSA-4096 overflows).
That is fine for local development and boot testing.

For a *release*, build the image **unsigned** so no private signing key
is needed at build time (the public RSA-2048 PCR certificate is still
embedded as the UKI `.pcrpkey`):

```sh
OPERATOR_UNSIGNED=1 make build
```

This enables `mkosi.profiles/unsigned` (`SecureBoot=no`, `Verity=defer`): the
UKI is left unsigned and the verity-signature partition is reserved but left
empty. The split artifacts (`*.efi`, `*.usr-*.raw`, `*.roothash`,
`*.repart.d`, `*.osrelease`) land in `mkosi.output/`.

An unsigned image will **not** boot under the shipped
`systemd.image_policy` (`usr=signed`) until it is signed, so don't build this
way for local boot testing.

## Signing

On the signing host — which holds the keys and never shares them — sign the
built image:

```sh
make sign KIND=prod              # newest build in mkosi.output
make sign KIND=live VERSION=...  # the live installer
```

The underlying tool takes the full flag set (`--key`, `--cert`, `--dir`,
`--pcr-key`, `--pcr-cert`, `--check`, `--verify`); run
`tools/sign-image --help`. PCR policies are signed with the matching
RSA-2048 key (`mkosi.pcr.key`/`mkosi.pcr.crt` by default), never the
RSA-4096 Secure Boot key; the tool refuses a non-RSA-2048 PCR cert.

It:

1. attaches the signed PCR policies (RSA-2048) to the UKI when the
   unsigned build emitted its policy digests as a sidecar, and signs
   the UKI (`sbsign`);
2. builds the verity root-hash signature and fills the deferred verity-sig
   partition (`systemd-repart --join-signature`, with the root-hash signature
   assembled by `systemd-keyutil`);
3. rewrites the UKI inside the image's ESP with the signed one, signs
   the ESP copies of systemd-boot, and writes the Secure Boot
   auto-enrollment authvars (`::loader/keys/auto/*.auth`) so fresh
   firmware enrolls the signing key (without them dm-verity fails
   with `-ENOKEY`);
4. emits the signed `…usr-<arch>-verity-sig.<uuid>.raw` artifact.

It refuses to sign an image twice, so a re-run cannot paper over a partial
result. `--verify` re-checks the artifact after signing. `--check` signs
nothing and needs no key: it reports whether an artifact already has a
signed UKI and a verity-sig artifact, which is how the live-image build
refuses to bake an unsigned production image. `--kind live` selects the
`Operator-Live` artifact instead of the production one.

This is the same offline flow systemd's own OBS pipeline uses
(`vendor/mkosi/mkosi/resources/mkosi-obs/`): the build is unsigned, and
signing is a separate step that needs the key. The key never enters a build
machine.

## Publishing

`make release` signs the update manifest and publishes the signed set.
The manifest is signed twice: GPG (what the guest verifies) and a
detached PKCS#7 signature alongside it. The publisher verifies and
uploads the PKCS#7 form when present; systemd 262 sysupdate in the
guest is GPG-only, so PKCS#7 is host-side only for now (see
docs/update-server.md).
Publishing is a two-step, two-store flow (an unsigned build is staged first,
then signed and published) so the signing key and bucket-write authority stay
apart; see docs/update-server.md for the store configuration.

## GitHub Actions

`.github/workflows/ci.yml` runs `make lint`, `make build`, and
`make test` on every push to `main` and every pull request,
including forks, on a GitHub-hosted `ubuntu-24.04` runner. mkosi
builds the Fedora image from its pinned Fedora tools tree, so the
host needs only `dnf` to bootstrap it; the job installs
`systemd-container` (nspawn), `rpm`, `dnf`, and a current Rust,
relaxes Ubuntu's AppArmor unprivileged-userns restriction for
mkosi's sandbox, then runs the smoke suite on the nspawn backend
(`BACKEND=nspawn`), which needs no KVM. The image is built
signed with the generated test identity (kept in a per-job temp
directory), not unsigned, because an unsigned image cannot boot
under `usr=signed`; the nspawn backend dissects the image without
verity keys and does not depend on the signature, but the same
signed image stays bootable under the local VM backend.
`make update-key` runs first so the devel trust-chain test's
keyring matches the baked-in dev key. Suites that need the real
boot chain (OTA upgrade, boot counting, the no-TPM flow, and the
tests marked `vm_only`) skip under nspawn; see
docs/testing-strategy.md.

`.github/workflows/release.yml` builds, signs and publishes the
production image when the workflow is dispatched manually.
It runs on a GitHub-hosted `ubuntu-24.04` runner: mkosi builds the
Fedora image from its pinned Fedora tools tree, so the host needs
only `dnf` to bootstrap it. The job installs the signing host tools
(`sbsigntools`, `mtools`, `jq`, `rpm`, `dnf`) and a current Rust,
builds unsigned for the
`desktop,shell` profiles (override with the `OPERATOR_PROFILES`
repository variable), signs the UKI and verity root hash, signs the
update manifest, and publishes the signed artifacts to the R2 update
store configured by the `UPDATE_S3_*` repository variables.
Signing prefers the tools tree's systemd 262 tools when present
(see `tools/sign-image`).

The image identities (`MKOSI_KEY`, `MKOSI_CERT` for Secure Boot/verity
and `MKOSI_PCR_KEY`, `MKOSI_PCR_CERT` for PCR policies), manifest key
from repository secrets. The manual two-host flow below remains
available when signing must stay off the build host.

The uv download cache, the mkosi package cache and the Cargo registry
and build trees are cached across runs in both workflows. The mkosi
tools tree and `mkosi.output` are not cached: the tools tree is
per-worktree by design and each run needs fresh outputs.

## The live installer

The live image bakes a *whole* production image as its payload, so that image
is already signed by the time it is staged. Because signing happens after the
build on a key-holding host, a release spans two hosts:

```sh
# build host (no keys)
OPERATOR_UNSIGNED=1 make build
# signing host
make sign
# build host — stage the signed production image, no rebuild
make live PAYLOAD=mkosi.output/Operator_<version>_x86-64.raw
# signing host
make sign KIND=live
```

`make live` checks the payload with `tools/sign-image --check` and refuses
one that is unsigned, so the old footgun — a live medium whose installed
system never boots under `usr=signed` — is now a hard build error rather than
a silent shipping bug. `--payload` is what lets the build host reuse the
signed artifact instead of overwriting it with a fresh unsigned build.

`make iso` publishes the same live image as an ISO 9660/El Torito medium:
`mkosi.output/Operator-Live_<version>_x86-64.iso`, a hardlink to the live
`.raw` where the filesystem allows, so `make sign KIND=live` signs both.
Where the filesystem had to copy, run `tools/build-iso --from <the signed
live .raw>` after signing. See
[live-install.md](live-install.md#cddvd-medium-iso-9660).

## What is still not wired up

- **Live installer end-to-end.** `make live`, `make iso`, and the
  two-disk `make install-test` are still run by hand; CI covers the
  production image build and smoke suite only.
