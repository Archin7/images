# Production Readiness

## P0: Must-have before any deployment


### TPM PCR policy (DONE)
- LUKS root and swap volumes are encrypted with tpm2 and bound to PCR
  policy via `operator-pcrlock-enroll.service` on first boot
- PCRs 0+7+11 bound at minimum (firmware, secure boot state, kernel
  cmdline)
- `systemd-pcrlock-make-policy.service` and
  `operator-pcrlock-enroll.service` both enabled via preset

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
- Image-level pytest smoke suite exists: `tests/`, run via `scripts/test`
  (journalctl allowlist, admin-user creation, failed units, extctl flows)
- See docs/testing-strategy.md for the full catalog and remaining gaps
- Still missing: unit tests for the wizards (users.rs, app.rs state
  machine) and CI wiring

### CI/CD pipeline
- No CI/CD — no PR gating, no automated test runs
- Need: GitHub Actions (or Forgejo) with `scripts/build` + VM smoke test +
  users.rs unit tests on every PR
- Need: automated signing pipeline for releases (Secure Boot key management)

## P1: Needed for confident operation

### OTA updates over HTTP (mostly done; prod pieces remain)
- The baked-in transfers are already OTA-capable: components/operator-
  sysupdate ships four `Type=url-file` transfers pointing at
  `https://updates.operatorlinux.com/`; the `devel` profile overlays dev
  URLs (`http://10.0.2.2:8081`) for testing against `scripts/serve-updates`
- GPG manifest verification is implemented end-to-end via
  `/usr/lib/systemd/import-pubring.pgp` (see docs/ota-updates.md)
- Remaining: production signing key/key ceremony, TLS on the update
  domain, PKCS7-signed verity (P2 below)

### Factory reset UX (TODO)
- UKI profiles exist (90-factory-reset.conf, 91-factory-reset-with-tpm-clear)
  but there's no user-facing confirmation flow
- "ask for confirmation before factory reset" — needs a prompt before
  proceeding, either in systemd-boot menu or a minimal initrd dialog
- Reset/factory entries must be excluded from auto-selection ("never
  candidates for auto selection in menu")

### Firstboot UX polish (in progress)
- Keyboard layout: preselect UEFI firmware default, don't ask blindly
- Hostname: preselect default, allow user to change
- LUKS recovery key: `operator-firstboot` enrolls and shows the key + QR code
  inside the terminal wizard on first boot (non-cosmic); the cosmic profile
  still uses `operator-luks-recovery-enroll.service` on the console. Either
  way the user sees the key and must save it.
- Firstboot UX: `systemd-homed-firstboot.service` is disabled; base
  desktop/server profiles provision via `operator-firstboot`, and the
  cosmic profile uses the DE wizard (COSMIC) with a `wizard` fallback
  account (classic passwd, cosmic profile only)
- Terminal `operator-firstboot` already covers keyboard, hostname and
  timezone; the COSMIC DE wizard still only creates the user and could
  be extended to match

### Secure Boot menu hardening
- Emergency, debug, factory-reset, and factory-reset entries should not be
  auto-selected by systemd-boot
- "make sure reset and so on are never candidates for auto selection in menu"
- Can use boot counting (0 tries) or entry sort-key manipulation

### systemd-boot config hardening
- Consider: `editor no` to prevent kernel cmdline tampering at the boot menu
  (only relevant once secure boot + PCR binding are fully in place)

## P2: Security hardening

### IPE LSM (integrity policy enforcement)
- Profile exists (20-ipe.conf with ipe.enforce=1) but base cmdline has
  ipe.enforce=0
- No IPE policy file deployed — needs a policy that whitelists signed
  binaries only
- Enables: immutable /usr with dm-verity + code integrity enforcement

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
- Fluent framework is wired up (i18n.rs, .ftl file) but only English exists
- Need: at minimum provide the infrastructure for community translations;
  consider top-N languages based on target audience

### Cleanup cruft
- [x] ~~homed-prewarm.service shipped in cosmic profile but documented as obsolete~~
- [x] ~~systemd-homed removed — classic passwd users only~~
- [x] ~~Multiple particleos-name leftovers in configs (10-particleos.preset,
  particleos-network-online-mask.conf, particleos-sway.conf)~~ (renamed to
  operator equivalents in the components refactor; particleos-sway.conf
  lived in the removed sway profile)
- oss-fuzz or audit for dependency freshness (libcosmic pulled from git main,
  not a tag)

## Architecture notes (for discussion, not bugs)

### Cargo dependency pinning
- libcosmic is pulled from `git = "https://github.com/pop-os/libcosmic.git"`
  with no rev/tag — builds whatever HEAD is at checkout time
- Production images need a pinned revision for reproducibility

### Python version pin
- `.python-version` says 3.13 — fine for now but should track Fedora's
  default Python at build time to avoid mismatch between host (uv) and image

### Secure Boot key management
- Current: dev keys generated with `scripts/genkey` (mkosi.key, mkosi.crt)
- Production: Operator signs with project key, shipped to users as a
  pre-enrolled MOK or Microsoft-signed shim
- Need: key ceremony docs, off-HSM key storage, revocation plan
