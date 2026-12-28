# Production Readiness

## P0: Must-have before any deployment


### TPM PCR policy (done; see known-issues.md)

- LUKS root and swap are tpm2-encrypted at install. On first boot
  `operator-pcrlock-enroll` enrolls a pcrlock token on both volumes,
  verifies the binding, and removes the value-based repart token (the
  keyslot stays; the recovery key is the fallback).
- Measured in the swtpm VM on 2026-12-05 on a desktop image
  (`20261205194302`) and a devel image (`20261205195617`): the policy covers
  the firmware (PCRs 0, 2, 3), the Secure Boot policy (PCR 7), sysext/shim
  (PCRs 13, 14) and PCR 11 (kernel boot) with four phase values, from
  enter-initrd through the main runtime.
- A reboot with no value token left unlocks root in the initrd and swap at
  runtime through the pcrlock token, with no passphrase prompt. Root and
  swap carry only `systemd-tpm2` (pcrlock) and `systemd-recovery`.
- Operator overrides Fedora's `--location=770` (a component cutoff just
  after 750-enter-initrd) with upstream's default `760-:940-` on the boot
  make-policy unit, the pcrlock phase service and the sysupdate notify
  hook, so the policy covers the phases swap is activated in.
- The first-boot wizard enrolls the recovery key on root and swap; the
  initrd's systemd-cryptenroll wizard stays disabled
  (`systemd.firstboot=no`).
- Still P0 for deployment: a real TPM/firmware run. The VM uses swtpm, so
  firmware quirks and a real Secure Boot chain are not covered.
- systemd 262 measures disk/verity state into NvPCRs. PCR policies
  are signed with a dedicated RSA-2048 identity (systemd verifies
  them with RSASSA into a 256-byte buffer; the RSA-4096 Secure Boot
  key overflows it). Proven 2026-12-23 on a fresh-TPM boot
  (`20261223153811`): "4 NvPCRs initialized", verity/cryptsetup
  extensions present, no "Could not extend NvPCR".

### Boot counting (verified; see docs/boot-counting.md)
- /etc/kernel/tries = 3, +@l-@d in UKI format, **no** `default` line in
  loader.conf (deliberate: `default @saved` would break OTA activation)
- systemd-boot-check-no-failures.service enabled via preset
- Sysupdate transfers already had TriesLeft=3 — OTA path was already covered
- The shipped UKI carries the literal +@l-@d placeholder (not boot-counted);
  counting engages on the first sysupdate-installed entry (+3-0)
- Verified end-to-end in the VM (`make test-bootcount`): a counted
  `+3-0` entry is blessed on a clean boot, decrements `+2-1`/`+1-2`/
  `+0-3` on failing boots, then systemd-boot falls back to the
  previous plain entry

### Testing (partially done)
- Image-level pytest smoke suite exists: `tests/`, run via `make test`
  (journalctl allowlist, admin-user creation, failed units, extctl flows).
  Run in CI on pushes to `main` and pull requests (hosted
  runners, nspawn backend; `.github/workflows/ci.yml`), and by
  hand via `make test` locally (VM backend by default).
- See docs/testing-strategy.md for the full catalog and remaining gaps
- Still missing: tests for the greeter wrapper and the build-time postinst
  assertions; the terminal wizard and the shared engine are unit-tested.

### Releases (GitHub Actions; production keys pending)
- `.github/workflows/release.yml` builds the image unsigned, signs the
  image and update manifest from repository secrets, and publishes the
    signed artifacts to Cloudflare R2 when the workflow is dispatched
    manually; see docs/releases.md.
- The manual two-host signing flow remains available for local and
  offline releases.
- Image smoke tests run in CI on a signed test image: `ci.yml` builds
  with the generated test identity rather than unsigned, so the image
  stays bootable under `usr=signed` with the local VM backend. The
  hosted CI job tests on the nspawn backend, which dissects the
  image without verity keys; VM-only suites skip there. No
  production signing material is in CI.
- The live installer's signing order is enforced: `make live` refuses
  an unsigned production payload and accepts `--payload` so a signed
  build is staged without a rebuild.
- Remaining: the production signing keys (Secure Boot, RSA-2048 PCR
  policy, and update) and the promotion/rollback story await the key
  ceremony below.

## P1: Needed for confident operation

### OTA updates over HTTP (mostly done; prod pieces remain)
- The baked-in transfers are already OTA-capable: components/operator-
  sysupdate ships four `Type=url-file` transfers pointing at
  `https://updates.operatorlinux.com/`; the `devel` profile overlays dev
  URLs (`http://10.0.2.2:8081`) for testing against `make serve`
- GPG manifest verification is implemented end-to-end via
  `/usr/lib/systemd/import-pubring.pgp` (see docs/ota-updates.md)
- Remaining: the production signing key/key ceremony and guest-side
  consumption of the host-produced PKCS#7 manifest signature (P2 below;
  systemd 262 sysupdate is GPG-only). Storage is provider-agnostic and
  CDN-terminated TLS (`docs/update-server.md`), so there is no server to
  secure.

### Firstboot UX polish (mostly done)
- Keyboard layout: the selection preselects the console's configured keymap,
  falling back to `us` (the kernel/firmware default); it no longer opens on
  an arbitrary entry. UEFI does not expose the firmware layout to the OS, so
  the fallback is a proxy, not a true firmware query.
- Hostname: the input is prefilled with the machine's current hostname, which
  systemd derives by expanding `DEFAULT_HOSTNAME`'s `?` wildcards from the
  machine ID; the user edits it rather than inventing one.
- LUKS recovery key: `operator-firstboot` enrolls and shows the key + QR code
  inside the terminal wizard on first boot. The user sees the key and must
  save it.
- Firstboot UX: user creation happens through `operator-firstboot`. All
  desktop-family profiles create **systemd-homed** users; there is no
  fallback account.
- Terminal `operator-firstboot` covers keyboard, hostname and timezone.

### Secure Boot menu hardening
- Production images carry only the boot-counted default entry: the
  `99-debug` UKI profile lives in the `devel` build profile, so a debug boot
  entry is a development aid rather than something shipped. It used to be
  joined into the production UKI, which also made `systemd-pcrlock lock-uki`
  reject the image: a UKI may measure each section name only once.

### systemd-boot config hardening (done)
- Boot-menu cmdline editing is disabled (`editor no` in loader.conf) so
  kernel cmdline tampering at the boot menu is not possible; see
  docs/boot-counting.md

## P2: Security hardening

### PKCS7 for image downloads (host side done; guest pending)
- The update manifest is now also signed as a detached PKCS#7 (CMS)
  signature alongside the GPG signature, and the publisher verifies
  and uploads it when present; host tests cover good, tampered and
  missing cases.
- Guest consumption is still pending upstream: systemd 262
  sysupdate verifies only the GPG signature, so PKCS#7 does not yet
  replace it in the OTA trust chain.

### HTTPS boot (TODO: later)
- UEFI HTTPS boot for network-based provisioning
- Requires PKCS7-signed images

### Live mode hardening (TODO: later)

## P3: Operational maturity

### Monitoring and debugging
- Local crash collection (done): `systemd-coredumpd.service` is
  enabled by the operator-core preset and stores compressed dumps
  under `/var/lib/systemd/coredump` on the factory-reset root
  partition, capped in `coredump.conf.d/10-operator.conf`. No remote
  upload and no network service is involved.
- Kernel audit is on (`audit=1 audit_backlog_limit=8192` on the baked
  cmdline): systemd-journald is the collector (the mkosi preset disables
  `auditd` for that reason) and records land in the persistent journal.
  The raised backlog absorbs the early-boot burst before journald binds
  the audit netlink socket, which otherwise floods
  `kauditd hold queue overflow`. No `auditd` daemon, audit rules or audit
  userspace tools ship, so there is no rule-defined syscall/file watching
  and no separate `/var/log/audit` trail.
- No health endpoints: systemd-journal-gatewayd not enabled
  (deliberately not: it would expose the journal over the network)
- No metrics: no node_exporter or equivalent
- Future only: remote journal upload/crash reporting and a health
  check. The retired ABRT stack is not wired up and is out of scope
  for the desktop-local coredump setup.

### Hostname identification (done)
- `hostnamectl` shows the OS image id and version plus the CPE OS
  name, read by hostnamed from `IMAGE_ID` / `IMAGE_VERSION` /
  `CPE_NAME` in `/usr/lib/os-release`
- The image version is the per-build timestamp, so it changes on
  every build and sysupdate: fleet tooling can answer "is this device
  on the latest update?" from `hostnamectl` output alone

### i18n
- The terminal wizard is English-only; there is no translation
  infrastructure yet
- Need: at minimum provide the infrastructure for community translations;
  consider top-N languages based on target audience

### Cleanup cruft
- [x] ~~homed-prewarm.service shipped in an old desktop profile but
  documented as obsolete~~
- [x] ~~Multiple particleos-name leftovers in configs (10-particleos.preset,
  particleos-network-online-mask.conf, particleos-sway.conf)~~ (renamed to
  operator equivalents in the components refactor; particleos-sway.conf
  lived in the removed sway profile)

## Architecture notes (for discussion, not bugs)

### Python version pin
- `.python-version` pins 3.14 while Fedora 45 ships 3.15; the host
  tooling is independent of the image, but keep them aligned to avoid
  surprises when host-side scripts start depending on image behavior.
  The pin stays on 3.14 until a released 3.15 final is reliably
  available to uv: 3.15.0a7 breaks fresh venvs (the pinned
  `packaging` needs `builtins.sentinel` from 3.15 final, which the
  vendored mkosi build imports via setuptools).

### Secure Boot key management
- Current: dev keys generated by `make keys` (mkosi.key, mkosi.crt), RSA-4096
  and upgraded in place when an older 2048-bit key is found; mkosi fails
  without them, so every build host must be given them (the keys are
  gitignored, so a fresh checkout lacks them)
- PCR signing is a separate RSA-2048 identity (mkosi.pcr.key/mkosi.pcr.crt,
  also from `make keys`): systemd verifies NvPCR policies with RSASSA
  into a 256-byte buffer, so only RSA-2048 fits — never reuse the Secure
  Boot key for PCR policies
- Production: Operator signs with project key, shipped to users as a
  pre-enrolled MOK or Microsoft-signed shim
- Need: key ceremony docs, off-HSM key storage, revocation plan
