# OTA Updates (systemd-sysupdate)

Operator updates itself over the network with `systemd-sysupdate`: a newer
whole image (boot loader entry + `/usr` + dm-verity hash + signature) is
downloaded, verified, and installed into the inactive A/B slot, then activated
on reboot. This file covers the dev server, the guest-side configuration, and
how to test the whole flow.

## Layout

```
updates/                          # dev update-server tooling (host side)
  genkey.sh                       # one-time dev GPG keypair + pubring
  sign.py                         # sign SHA256SUMS for a dir of artifacts
  serve.py                        # threaded HTTP server (default port 8081)
  gnupg/                          # dev keyring (gitignored, private!)
components/operator-sysupdate/    # ALWAYS baked: prod OTA config
  mkosi.extra/usr/lib/sysupdate.d/*.transfer   # -> updates.operatorlinux.com
mkosi.profiles/devel/             # dev build profile (not in prod builds)
  mkosi.extra/usr/lib/sysupdate.d/*.transfer   # -> http://10.0.2.2:8081
  mkosi.extra/usr/lib/systemd/import-pubring.pgp  # dev public key (genkey)
```

Both always-on and devel configs are four transfer files, one per artifact
that must stay in lockstep (see `vendor/mkosi/docs/root-verity.md`):

| Transfer | Artifact |
|----------|----------|
| `10-usr-verity-sig` | verity signature partition |
| `11-usr-verity` | verity hash partition |
| `12-usr` | the `/usr` partition itself |
| `20-uki` | the unified kernel image on the ESP (`+3-0` boot counter) |

For a `url-file` source, systemd-sysupdate fetches `Path/SHA256SUMS` and
`Path/SHA256SUMS.gpg`, verifies the detached GPG signature against
`/usr/lib/systemd/import-pubring.pgp`, enumerates versions from the file
names, downloads each artifact, and writes it in place. The partition UUID
(`@u`) comes from the source file name (see `sysupdate.d(5)`
"PartitionUUID=").

## Dev profile (devel)

`mkosi.profiles/devel/mkosi.extra/` overlays the same-named transfer files,
changing only `[Source] Path=` from `https://updates.operatorlinux.com/` to
`http://10.0.2.2:8081/`. Profile extra trees are installed after always-on
components, so a `devel` build has dev URLs and a plain build is pure prod —
dev config never ships in prod images. Enable it with:

```conf
# mkosi.local.conf
[Config]
Profiles=desktop,devel
```

`10.0.2.2` is the host as seen by the VM under `mkosi vm` (qemu user-mode
networking / SLIRP).

## Dev workflow

```sh
scripts/gen-update-key     # once: creates updates/gnupg/ + stages the pubring
scripts/build --profile=devel
scripts/vm --profile=devel # (or add `devel` to mkosi.local.conf Profiles=)
# ... first boot completes, VM is up ...
scripts/build --profile=devel   # build with a NEWER mkosi.version -> target
scripts/serve-updates           # signs manifest + serves on :8081 (background ok)
scripts/ssh 'systemd-sysupdate update'  # = mkosi ssh systemd-sysupdate update
scripts/ssh 'systemd-sysupdate update pending'  # sanity: should say "reboot recommended"
# reboot the guest to activate (systemctl reboot)
```

In the VM itself:

```
systemd-sysupdate list     # shows current + candidate versions
/usr/lib/systemd/systemd-sysupdate update   # (not in $PATH on Fedora)
systemd-sysupdate pending  # exit 0 when an update is installed but not booted
```

## Verification (what was tested)

End to end against a real VM (devel profile, host server):

- `serve.py` signs `SHA256SUMS` with the dev key and serves it over HTTP;
  gpgv validates the signature against the staged pubring.
- In the guest, `systemd-sysupdate list` discovered the newer build
  (`↻ candidate` / `● current`).
- `systemd-sysupdate update` downloaded usr/verity/verity-sig into the B-slot
  partitions and installed the UKI as
  `Operator_<new>_x86-64+3-0.efi` (boot-counted, `TriesLeft=3`).
- `systemd-sysupdate pending`: "Newest installed version '<new>' is newer
  than booted version '<old>'. Reboot recommended."
- After `systemctl reboot`, systemd-boot selected the **new** entry
  (`Operator (20260815200925)` highlighted in the menu) and the system
  booted `IMAGE_VERSION="20260815200925"`.

### Activation: do NOT use `default @saved`

`loader.conf` deliberately has **no** `default` line. `default @saved`
would keep booting the previously booted (old) entry after an update is
installed — systemd-boot matches the saved entry unconditionally
(`config_find_entry()` in `config_select_default_entry()`), so an OTA
install would never become active. With no default, systemd-boot falls
back to "first suitable entry", which its version-ordering puts
newest-first: the freshly installed update is selected on the next reboot,
and boot counting still provides rollback (a counted entry at 0 tries left
sorts last, so the previous good version is chosen). See
`docs/boot-counting.md`.

## Signing keys

- **Dev**: a keyring in `updates/gnupg/` (gitignored — never commit the
  private key). The dev public key *is* committed at
  `mkosi.profiles/devel/mkosi.extra/usr/lib/systemd/import-pubring.pgp`.
- **Prod**: not set up yet (P1 in `production-readiness.md`). The always-on
  transfers point at `updates.operatorlinux.com` but no production key/public
  key exists yet, so prod OTA cannot run until the key ceremony is done. Note
  the GPG detached-signature mechanism (`import-pubring.pgp` + `gpgv`);
  `production-readiness.md` lists PKCS7 as the eventual replacement.

## Known gaps / TODO

- **Guest reboot in `mkosi vm`.** An OTA install followed by `systemctl
  reboot` works (verified above); in some earlier runs the guest hung in
  systemd-shutdown ("Unable to finalize remaining DM devices", swtpm
  teardown). That appears to be harness/state-dependent (stale TPM state,
  killed background processes) rather than part of the update flow — the
  same cycle succeeded cleanly repeatedly with a fresh VM.
- ~~**`systemd-sysupdate.timer`** is not enabled~~ — done: enabled via
  `40-operator-sysupdate.preset` (operator-sysupdate component). Checks run
  on the upstream timer schedule; installs activate on next reboot. There
  is still no auto-reboot logic, so machines that never reboot keep
  running an old (but healthy) userspace until restarted.
- **Prod bits**: TLS + `https://updates.operatorlinux.com`, production
  signing key, and `Checksum=yes`/`Sign=yes`/`Key=` in the build config
  (mkosi writes `SHA256SUMS`/`SHA256SUMS.gpg` natively) replace the dev
  `updates/` scripts.
- **`glibc-locale-source`** was added to `mkosi.conf` so the first-boot
  wizard's `valid_locale()` can validate `en_US.UTF-8`; without it the wizard
  always prompts for a locale and blocks credentialed first boot.