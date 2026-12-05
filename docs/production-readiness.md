# Production Readiness

## P0: Must-have before any deployment


### TPM PCR policy (P0 open: see known-issues.md)

- LUKS root and swap are tpm2-encrypted at install; on first boot
  `operator-pcrlock-enroll.service` adds a token bound to a systemd-pcrlock
  policy built from the `systemd-pcrlock-*` components.
- Measured in the swtpm VM on 2026-12-05: the policy covers the firmware
  (PCRs 0, 2, 3), the Secure Boot policy (PCR 7) and sysext/shim
  measurements (PCRs 13, 14). PCR 11 (kernel boot) is missing on a devel
  image, because `systemd-pcrlock lock-uki` cannot hash its UKI. A desktop
  UKI from the same commit is described without error, but the update path
  has not been measured on a desktop image.
- The token that actually unlocks is the value-based token systemd-repart
  creates with `Encrypt=tpm2`. It carries an empty PCR policy, it is created
  first, and it therefore always wins; the pcrlock token is never consulted
  while it exists.
- Consequently the volumes are bound to the TPM, not to the boot state: any
  kernel that boots on the machine can unseal them, and an OTA never asks
  for the recovery key for that reason, not because the new UKI was
  authorised.
- The sysupdate notify hook cannot rewrite the pcrlock policy's NV index at
  runtime (`PolicyAuthorizeNV` is refused), so a pending UKI is not
  authorised before the reboot even where the description works.
- The smoke assertions for PCR 11 coverage and for no failed units fail on a
  devel image; the failures are this defect, not environment noise.
- systemd 262 also measures disk/verity state into NvPCRs, but the
  definitions are not embedded in the UKI yet, so runtime extension fails
  (allowlisted in the smoke test); unlocking is unaffected.
- A recovery key is enrolled by the first-boot wizard.
- The initrd's systemd-cryptenroll first-boot wizard is disabled with
  `systemd.firstboot=no`; Operator's wizard owns recovery-key enrollment.

### Boot counting (configured; see docs/boot-counting.md)
- /etc/kernel/tries = 3, +@l-@d in UKI format, **no** `default` line in
  loader.conf (deliberate: `default @saved` would break OTA activation)
- systemd-boot-check-no-failures.service enabled via preset
- Sysupdate transfers already had TriesLeft=3 — OTA path was already covered
- The shipped UKI carries the literal +@l-@d placeholder (not boot-counted);
  counting engages on the first sysupdate-installed entry (+3-0)
- NOT verifiable end-to-end in the test VM (entry is never counted there);
  needs real hardware or a VM booted through systemd-boot with a counted
  entry

### Testing (partially done)
- Image-level pytest smoke suite exists: `tests/`, run via `make test`
  (journalctl allowlist, admin-user creation, failed units, extctl flows).
  Run by hand — it is not in any pipeline.
- See docs/testing-strategy.md for the full catalog and remaining gaps
- Still missing: tests for the greeter wrapper and the build-time postinst
  assertions; the terminal wizard and the shared engine are unit-tested.

### Releases (manual; not scheduled)
- Build **unsigned** (`OPERATOR_UNSIGNED=1 make build`), sign the image on
  the signing host (`make sign`), then sign the manifest and publish
  (`make release`) — see docs/releases.md.
- Image smoke tests are manual: an unsigned image can't boot under
  `usr=signed`.
- The live installer's signing order is enforced now: `make live`
  refuses an unsigned production payload and accepts `--payload` so a signed
  build is staged without a rebuild (see docs/releases.md).
- Remaining: the production signing keys (Secure Boot + update) and the
  promotion/rollback story await the key ceremony below.

## P1: Needed for confident operation

### OTA updates over HTTP (mostly done; prod pieces remain)
- The baked-in transfers are already OTA-capable: components/operator-
  sysupdate ships four `Type=url-file` transfers pointing at
  `https://updates.operatorlinux.com/`; the `devel` profile overlays dev
  URLs (`http://10.0.2.2:8081`) for testing against `make serve`
- GPG manifest verification is implemented end-to-end via
  `/usr/lib/systemd/import-pubring.pgp` (see docs/ota-updates.md)
- Remaining: the production signing key/key ceremony and PKCS7-signed
  verity (P2 below). Storage is provider-agnostic and CDN-terminated TLS
  (`docs/update-server.md`), so there is no server to secure.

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

### PKCS7 for image downloads (TODO: later)
- Currently GPG for image verification
- PKCS7 is the modern signed-PE / signed-verity standard
- Required for proper HTTPS boot + OTA trust chain

### HTTPS boot (TODO: later)
- UEFI HTTPS boot for network-based provisioning
- Requires PKCS7-signed images

### Live mode hardening (TODO: later)

## P3: Operational maturity

### Monitoring and debugging
- No crash collection: systemd-coredump not configured, no remote upload
- No health endpoints: systemd-journal-gatewayd not enabled
- No metrics: no node_exporter or equivalent
- Minimal: enable coredump + journal-gatewayd, ship basic health-check unit
- Future: remote journal upload, crash reporting (abrt is installed but not
  fully wired)

### Hostname identification (TODO: posted)
- "hostnamectl should show image id" — at minimum, `hostnamectl` should
  expose which build version is running
- Helps with fleet management and "is this device on the latest update?"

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
- `.python-version` still pins 3.14 while Fedora 45 ships 3.15; the host
  tooling is independent of the image, but keep them aligned to avoid
  surprises when host-side scripts start depending on image behavior

### Secure Boot key management
- Current: dev keys generated with `make keys` (mkosi.key, mkosi.crt);
  mkosi fails without them, so every build host must be given them (the keys
  are gitignored, so a fresh checkout lacks them)
- Production: Operator signs with project key, shipped to users as a
  pre-enrolled MOK or Microsoft-signed shim
- Need: key ceremony docs, off-HSM key storage, revocation plan
