# Releases

How Operator images are built, signed, and published. There is deliberately
**no CI/CD** at the moment — builds and signing are manual steps you run
yourself.

## Building

`make build` builds the image and signs it at build time with
`mkosi.key`/`mkosi.crt` (gitignored; make them once with `make keys`).
That is fine for local development and boot testing.

For a *release*, build the image **unsigned** so no key is needed at build
time:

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
`--check`, `--verify`); run `tools/sign-image --help`.

It:

1. signs the UKI (`sbsign`);
2. builds the verity root-hash signature and fills the deferred verity-sig
   partition (`systemd-repart --join-signature`, with the root-hash signature
   assembled by `systemd-keyutil`);
3. rewrites the UKI inside the image's ESP with the signed one;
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
Publishing is a two-step, two-store flow (an unsigned build is staged first,
then signed and published) so the signing key and bucket-write authority stay
apart; see docs/update-server.md for the store configuration.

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

`make iso` builds the same live content as an ISO 9660/El Torito medium in
`mkosi.output/cd/` and publishes it as
`mkosi.output/Operator-Live_<version>_x86-64.iso`. It is a separate build
from the USB `.raw` (2048-byte sectors), so sign it on its own:
`make sign KIND=live DIR=mkosi.output/cd`. The optical path currently stops
inside the initrd before the live session starts; see
[live-install.md](live-install.md#cddvd-medium-iso-9660).

## What is still not wired up

- **Automation.** Nothing schedules builds or signing, and the smoke tests
  (`make build` + `make vm` + `make test`) are run by hand.
