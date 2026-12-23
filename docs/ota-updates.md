# OTA Updates (systemd-sysupdate)

Operator updates itself over the network with `systemd-sysupdate`: a newer
whole image (boot loader entry + `/usr` + dm-verity hash + signature) is
downloaded, verified, and installed into the inactive A/B slot, then
activated on reboot. This file covers the dev server, the guest-side
configuration, and how to test the whole flow.

## Layout

- `updates/` — host-side update tooling: one-time dev key generation,
  manifest signing, a threaded HTTP dev server, and the provider-agnostic
  publisher. The dev keyring is gitignored (private).
- `components/operator-sysupdate/` — ALWAYS baked: the production OTA
  config (sysupdate transfers pointing at the production update server).
- `mkosi.profiles/devel/` — the dev build profile (not in prod builds):
  overlays the same transfers pointing at the local dev server, and ships
  the dev public key.

Both always-on and devel configs are four transfer files, one per artifact
that must stay in lockstep (see `vendor/mkosi/docs/root-verity.md`): the
verity signature partition, the verity hash partition, the `/usr`
partition itself, and the unified kernel image on the ESP (with its `3`-try
boot counter).

For a `url-file` source, systemd-sysupdate fetches the artifact manifest
and its detached GPG signature, verifies the signature against the staged
public keyring, enumerates versions from the file names, downloads each
artifact, and writes it in place.

## Dev profile (devel)

The `devel` profile overlays the same-named transfer files, changing only
the source URL from the production server to the local dev server
(`http://10.0.2.2:8081/`). Profile extra trees are installed after
always-on components, so a `devel` build has dev URLs and a plain build is
pure prod — dev config never ships in prod images. Enable it by adding
`devel` to the `Profiles=` list in `mkosi.local.conf`.

`10.0.2.2` is the host as seen by the VM under `mkosi vm` (qemu user-mode
networking / SLIRP).

## Dev workflow

Generate the dev key once, then let `make test` (or `make test-update` alone)
drive the whole cycle or run the steps by hand.

`make test-update PROFILES=devel` boots the built image, builds the next
version, serves it with `updates/serve.py`, and asserts a real upgrade:
a tampered manifest is refused, the new version lands in the inactive A/B
slot with a fresh boot counter, and two reboots keep it running (see
[testing-strategy.md](testing-strategy.md)). It needs the devel profile on
both builds, the dev key the image shipped, and the worktree's update port
free. The upgrade test also runs as part of `make test`; it costs two image
builds and four guest boots.

By hand:

- `make update-key` — once: create the dev keyring and stage the
  public key into the devel profile
- `make build PROFILES=devel` (or add `devel` to `mkosi.local.conf`)
- `make serve` — sign the manifest + serve on the dev port
- alternatively `make publish` signs and uploads the same
  artifacts to an S3-compatible object store (`docs/update-server.md`)
- inside the guest: `systemd-sysupdate list`, then `systemd-sysupdate
  update`, then reboot to activate

## Verification (what was tested)

End to end, automatically, by `make test` (or `make test-update` alone)
(devel profile, host server reached through qemu user-mode networking at
`10.0.2.2`):

- The server signs the manifest with the dev key and serves it over HTTP;
  systemd-sysupdate verifies it against the keyring baked into the image.
  A manifest whose bytes no longer match the signature is refused, and the
  system stays on the old version with its inactive partitions empty.
- `update` downloads usr/verity/verity-sig into the inactive A/B
  partitions and installs the UKI with a fresh `3`-try counter; `pending`
  reports the new version.
- After the reboot the new version keeps running and there is no rollback.
  A clean boot is marked good by `systemd-bless-boot`, which drops the boot
  counter (the entry becomes the plain, always-bootable one); a boot with a
  failed unit instead leaves the counter decrementing, and zero tries falls
  back to the previous entry. The full decrement-to-exhaustion sequence is
  verified end-to-end by `make test-bootcount` (see `docs/boot-counting.md`).

### Activation: do NOT use `default @saved`

`loader.conf` deliberately has **no** `default` line. `default @saved`
would keep booting the previously booted (old) entry after an update is
installed — an OTA install would never become active. With no default,
systemd-boot falls back to "first suitable entry", which its version
ordering puts newest-first: the freshly installed update is selected on
the next reboot, and boot counting still provides rollback. See
`docs/boot-counting.md`.

## Kernel PCR after an update

PCR 11 (kernel boot) can only be covered by describing the installed UKI, so
an update has to refresh that description and the policy before the reboot
that activates it. `systemd-sysupdate-notify-pcrlock.socket` is enabled for
exactly that: when sysupdate finishes, the notify service runs the UKI
description first (`ExecStartPre`) and recomputes the policy afterwards,
with the same component range as the boot-time policy (`760-:940-`, see
`known-issues.md`).

Measured by `make test-update` on the real upgrade (devel image, swtpm,
v1 -> v2, 2026-12-05):

- The notify hook describes the new UKI and rewrites the policy. After the
  update the policy's PCR 11 carries eight phase values instead of the
  single initrd value Fedora's `770` cutoff produced.
- The first boot of v2 unlocks root in the initrd through the pcrlock token
  with no prompt, and swap comes up at runtime without one. Root and swap
  carry only the pcrlock and recovery tokens: the first boot's enrol
  removed the value-based repart tokens.
- With every value-based token already gone before the controlled reboot,
  v2 still unlocks unattended, so the pcrlock token (not the repart token)
  carries the updated UKI.
- A UKI the policy does not describe does not unlock. A copy of the v2 UKI
  with one changed kernel argument, re-signed with the image key so Secure
  Boot loads it, still boots, but its PCR 11 values are not in the policy:
  the next boot stops at "Please enter passphrase or recovery key for disk
  Operator-root" instead of opening root. The boot is scripted; the recovery
  key is the only way in.

An OTA therefore never asks for the recovery key because the new UKI was
described and authorised, not because an empty-policy token carried it.

## Signing keys

- **Dev**: keys in `updates/gnupg/` (gitignored — never commit the
  private keys): the GPG keyring and a dedicated X.509 pair for the
  detached PKCS#7 manifest signature. Only the GPG public key is
  committed (in the devel profile); systemd 262 sysupdate verifies
  GPG only, so the PKCS#7 form is not consumed in the guest yet.
- **Prod**: not set up yet (P1 in `production-readiness.md`). The always-on
  transfers point at the production update server but no production
  key/public key exists yet, so prod OTA cannot run until the key ceremony
  is done.

## Known gaps / TODO

- **Guest reboot in `mkosi vm`.** An OTA install followed by reboot works
  (verified above); in some earlier runs the guest hung in
  systemd-shutdown ("Unable to finalize remaining DM devices", swtpm
  teardown). That appears to be harness/state-dependent (stale TPM state,
  killed background processes) rather than part of the update flow — the
  same cycle succeeded cleanly repeatedly with a fresh VM.
- **`systemd-sysupdate-update.timer` is enabled** (operator-sysupdate
  preset): checks run on the upstream timer schedule; installs activate on
  next reboot. systemd 262 also ships `systemd-sysupdate-reboot.timer` for
  automatic reboots, but it is deliberately left disabled — machines that
  never reboot keep running an old (but healthy) userspace until restarted.
- **Prod bits**: the provider's TLS (there is no server to run), the
  production signing key, and a scheduled publish path replace the dev
  flow. The storage side is provider-agnostic (`docs/update-server.md`);
  the open piece is the production key.
- **`glibc-locale-source`** was added to `mkosi.conf` so the first-boot
  wizard's locale validation can succeed; without it the wizard always
  prompts for a locale and blocks credentialed first boot.