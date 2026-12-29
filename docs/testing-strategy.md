# Testing Strategy

## Principle

A test is only worth writing when the assertion is **simpler than the code**
under test. Tests that duplicate the complexity (e.g., a 70-line copy of
etc.conf) produce toil, not signal. The best tests are **outcome-based**:
one assertion catches multiple classes of bug.

## Implementation approach

Wizard user-management code should be testable behind a small backend
trait/process-mock layer so the pure logic (user-exists checks, sudo
invocation) can be unit-tested without the real filesystem or `sudo`.
The highest-value tests are the image-level smoke tests, which assert on a
real first boot and catch whole classes of failure at once.

## Test catalog

### Terminal wizard (`operator-firstboot`)

Unit tests (in the crate) cover: the NSS real-user check (uid range,
`nobody` and systemd dynamic users excluded, getent failure, homed users
visible via nss-systemd), credential-driven non-interactive user creation
from `firstboot.username` / `passwd.*`, SSH-key installation, settings
credentials applying without prompting, the fullscreen TUI behaviour (no
way to abort, case-insensitive filters, single account form with password
policy and gated submit), username/password validation rules, skip-when-user-
exists, and factory-symlink-aware settings writes.

### System presets — service enablement

The preset files drive enablement on each profile. Key invariants worth
verifying per profile: `systemd-homed` enabled with a `home` partition on
desktop-family builds; `operator-firstboot` present and enabled; `greetd`
enabled on the shell profile; `systemd-coredumpd` enabled everywhere
(operator-core). The smoke test boots one profile, so these are
mostly build-level assertions, except coredump which also crashes a
throwaway process in the guest.

#### Masking a unit for a negative build test

This is a manual recipe, not an automated test: no suite step masks a
unit and asserts the resulting failure. To check that the suite is
sensitive to a dead unit, mask it in the image and rebuild. Four
placements behave very differently here, all verified against
`operator-pcrlock-lock-uki.service`:

- **Selected profile, `/usr/lib` mask (works).** A throwaway profile under
  `mkosi.profiles/<name>/` whose `mkosi.extra` carries
  `usr/lib/systemd/system/<unit> -> /dev/null`, selected for the build
  (`make build PROFILES=<name>`), masks the unit: the symlink lands in
  `/usr`, build-time `preset-all` ignores the unit, and no enablement link
  is generated. An unselected profile is simply absent, tracked or not.
- **Component `mkosi.extra`, unit file in a later component (loud).**
  Extra trees copy in `Include=` order (`operator-core`,
  `operator-firstboot`, `operator-security`, `operator-sysupdate`, then
  profiles). A mask in an earlier component is overwritten when the owning
  component copies its real unit over the symlink; mkosi's copy fails
  (`cp: preserving permissions ... Operation not permitted`) and the build
  stops. Put the mask in the owning component or a later one.
- **`/etc` mask (does not mask).** `etc/systemd/system/<unit> -> /dev/null`
  in the owning component lands in the factory snapshot and suppresses the
  build-time preset link, but the unit still runs at boot: nothing copies
  a factory unit file into the runtime `/etc`, and first-boot preset
  enablement runs from the `/usr` presets. Use the `/usr/lib` mask, or
  flip the tracked preset line to `disable` (the known-good control: no
  factory enablement link is generated).
- **Tracked vs untracked is irrelevant.** Untracked files under
  `mkosi.extra` copy exactly like tracked ones (a probe marker landed in
  every case), and so do symlinks; git status never enters the build.

Two traps made all of this look like inert overlays. `make summary` used to
run a bare `mkosi summary` with no profile selection, so it described a
base build even for `make build PROFILES=<name>`; it now passes the same
profiles as the build (`make summary PROFILES=<name>`).
And mkosi 28 removed the `run` verb, so `make run` died before booting
anything; it now uses `shell -- <cmd>`. The incremental cache is not a
factor either way: it saves the tree before extra trees are copied, so
extras re-copy on every build, cache hit or miss.

### Image-level smoke test (highest-RoI single test)

Boot the image, run `journalctl --boot --priority=err`, assert zero
failures. Catches: missing etc.conf entries, broken PAM, wrong sudoers, bad
service enablement, broken tmpfiles rules — all simultaneously.

Implemented in `tests/` as pytest integration tests (`make test`, or
`uv run pytest`; `--skip-image` runs only the pure tests). The
`machine` fixture boots the built image once per pytest session
(ephemeral first boot, driven non-interactively via firstboot
credentials) and exposes one `ssh()` call shape over two backends:

- `vm` (default): a QEMU VM via `mkosi vm`; guest commands run over
  a direct multiplexed ssh connection built from mkosi's recorded
  VM state, falling back to `mkosi ssh`. This backend exercises
  the real boot chain (UEFI/systemd-boot, dm-verity, LUKS/TPM
  enrolment).
- `nspawn` (`OPERATOR_TEST_BACKEND=nspawn`; `make test
  BACKEND=nspawn` or `make test-image BACKEND=nspawn`): a
  systemd-nspawn PID 1 container dissected from the same disk
  image with an unprotected dissection policy (no verity keys,
  encrypted volumes absent), reached with `systemd-run
  --machine`. No KVM is needed. The guest kernel cmdline is the
  host's, block-device partition labels are absent, and units
  with `ConditionVirtualization=!container` never activate, so
  tests that need any of that are marked `vm_only` and skip
  under nspawn instead of failing or passing vacuously.

GitHub CI runs the nspawn backend on hosted runners with
`make test`; the VM-only suites stay local coverage. Run them
with the default backend (`make test`, `make test-update`,
`make test-bootcount`, `make test-no-tpm`).

- `test_no_unexpected_error_priority_entries` — `journalctl -p err`
  filtered through an explicit allowlist of known-benign guest
  noise (VM and nspawn container chatter)
- `test_admin_user_created` — the wizard created a usable admin: uid, home,
  `wheel` membership and a sudo rule that actually applies
- `test_hostname_from_credential` — the firstboot hostname credential wins
  over the baked-in default
- `test_hostnamectl_shows_image_version` — `hostnamectl`'s OS Image,
  OS Image Version and CPE OS Name lines match the os-release
  `IMAGE_ID` / `IMAGE_VERSION` / `CPE_NAME` fields of the running build
- `test_no_failed_units` — `systemctl --failed` is empty
- `test_image_policy_is_signed_usr` — the cmdline still enforces
  `usr=signed` and encrypted root/swap (VM-only: an nspawn guest
  sees the host kernel cmdline, not the image's)
- `test_factory_etc_whitelist` — whitelisted `/etc` entries are symlinks
  into the immutable factory, not mutable copies or missing files
- `test_firstboot_settings_applied` — locale, keymap and timezone
  credentials were all applied, not only the hostname
- `test_sysupdate_transfers_configured` — the four transfers share one
  source origin (HTTPS, or the devel gateway for a devel build), write to
  read-only partitions, and boot-count the UKI with two instances
- `test_sysupdate_definitions_parse` — systemd-sysupdate itself loads the
  shipped transfers (`list --offline`) and resolves the running version and
  its three partition targets; any parse diagnostic fails the run.
  VM-only in full: the partition resolution matches labels that
  nspawn does not expose
- `test_sysupdate_reports_malformed_transfer` — the negative control: a copy
  of the transfers with one broken file is reported, so the clean run above
  means something
- `test_shipped_update_manifest_trust_chain` — a manifest signed by
  `updates/sign.py` verifies with gpgv against the image's keyring, and one
  altered digest behind the same signature is rejected
- `test_boot_counting_configuration` — `/etc/kernel/tries` is 3 and
  `loader.conf` carries no `default` line; a missing `bootctl` fails
- `test_sysupdate_timer_enabled` — the OTA poll timer
  (`systemd-sysupdate-update.timer`) is enabled; the active half
  is VM-only (the timer is `!container`-conditioned)
- `test_coredump_captures_crash` — the coredump manager and register
  units are enabled/active, `kernel.core_pattern` points at the
  manager, the effective config carries the operator caps, and a
  deliberate SIGSEGV in a throwaway shell shows up in `coredumpctl`.
  Crash capture is VM-only (coredumpd is `!container`-conditioned
  and the host `core_pattern` is shared); the config asserts run
  under both backends
- `test_homed_and_home_partition` — on desktop-family images (detected from
  the desktop preset) asserts an active homed; the home-partition
  device assert is VM-only (nspawn dissects with home absent); base
  images skip
- `test_homed_verifier_is_yescrypt` — the stored homed verifier is yescrypt
  and verifies the password the suite provisioned
- `test_extctl_*` — extctl present, `init` scaffolds against host
  os-release, and `build` packages run under both backends; the
  keygen→sign→install→ls→remove path is VM-only (`systemd-dissect`
  cannot allocate a user namespace inside the nspawn guest)
- `test_pcrlock_policy_bound` — VM-only: green means enrolment really
  happened on this boot. Root and swap must have no value-based token
  left (it masks the pcrlock token and carries the boot regardless of
  PCR 11), a pcrlock token carrying an NV policy with a non-empty
  non-zero policy hash, and a recovery token; the enrol marker must be
  present. `systemd-pcrlock predict` must list PCR 11 in the protection
  mask (which only happens when the installed UKI was described), and
  every PCR 11 value in the policy must be one the installed
  descriptions predict. `systemd-cryptsetup` does not log which token
  unlocked a volume, so the suite does not pretend to trace it: the
  proof is the token inventory above, plus the OTA controlled boot
  after value-token removal in `test_update.py`

The image tests run by default. The suite is the only automated
evidence that an image is sound, so a run that skips all of it is
worse than no run: a missing image, a guest that never boots, or a
command that hangs is a failure with the console log attached.
`--skip-image` opts out explicitly. Direct `pytest` agrees with
`make test`: the image fixture refuses an image older than the
build inputs (`require_fresh_image`). Under nspawn, `vm_only`
tests and the `update`/`bootcount`/`notpm` suites skip cleanly —
they are not covered by a hosted run. `make check` is the
pre-merge ritual: lint plus the full suite.

**Strict mode**: `make test` sets `OPERATOR_TEST_STRICT=1` by default.
Runtime capability skips (missing devel keyring, non-desktop image,
missing host tools) then fail instead of skipping. Backend skips still
skip: `--skip-image`, nspawn `vm_only`, and the no-TPM gate. A local
production-image run may set `STRICT=0` when the missing devel keyring
is expected. `make test` also prints the slowest tests
(`--durations=10`); that report is advisory, not a gate.

**Stale VM guard**: machine names are deterministic per worktree. If a
VM leaked by a dead session still owns this worktree's name, collection
aborts with the recorded pid and how to stop it, instead of cascading
into one fixture error per guest test.

**Shared-boot hygiene**: the guest boots once per session, so tests
that mutate system state must clean up after *and* defend against
earlier tests. The
extctl signing tests demonstrate the pattern: one trust store is generated
per boot (`extctl keygen` refuses to clobber a key, and regenerating it
invalidates installed extensions), and each signing test removes both stale
installs before it begins.

### OTA upgrade (in `make test`; `make test-update` alone)

`tests/test_update.py` is the only test that upgrades a machine. It
runs as part of `make test` (VM backend) and alone via
`make test-update`; it mutates the guest and costs two builds and
four boots. It is VM-only and skips under nspawn: sysupdate needs
real A/B partitions, the qemu-gateway dev server, and activation
by rebooting through the bootloader.

- It boots the newest built image and records its version. The image must
  be a devel build, whose transfers point at the host's dev update server
  through qemu's user-mode networking gateway (`10.0.2.2`).
- It builds the next version from the same tree and serves its artifacts
  with `updates/serve.py`, which signs `SHA256SUMS` with the dev key.
  That build starts in the background as soon as mkosi has written the
  shared session VM's state file during its boot, so it overlaps the
  boot and the image tests instead of blocking the upgrade fixture;
  the build log is kept at `.state/update-build.log`.
- It tampers with the served manifest. systemd-sysupdate must refuse the
  update and leave the running system and its partitions untouched.
- It restores the manifest and upgrades for real: the new version's boot
  entry must carry a fresh three-try counter, the inactive A/B partitions
  must be rewritten, and `systemd-sysupdate pending` must report it.
- It reboots twice. The new version must run, the boot counter must
  decrement on each boot (`+3-0` to `+2-1` to `+1-2`), and nothing may
  roll back.

After a run, the second build and an `upgrade-evidence.txt` transcript of what
the guest reported stay in `.state/update-output` (gitignored). The version
pointer is restored and the partial build history is dropped, so `make vm`
keeps booting the image the tree was built with.

Either way, build v1 first with a devel profile (`PROFILES=devel` or
`Profiles=devel` in `mkosi.local.conf`). The dev server must listen on the
worktree's update port (`make doctor` prints it), and the dev update key must
be the one the image shipped, so run `make update-key` before building v1.

### Pure helper tests

`tests/test_publish.py` covers the update tooling's pure helpers and the
publish contract: content types, key prefixes, artifact selection, manifest
digests, atomic manifest replacement, upload order (artifacts, then the
signatures, then `SHA256SUMS` last), skip-existing, `--unsigned`, and refusal
of missing or invalid GPG and PKCS#7 signatures (the PKCS#7 roundtrip uses
real openssl CMS sign/verify on the host; the guest still verifies GPG
only). The network path is still manual (see
[update-server.md](update-server.md)).

`tests/test_lib_sh.py` pins the shared-cache helper in `tools/lib.sh`: a
directory target exists before the link (a dangling tools-tree symlink makes
mkosi build a private tree), a populated local tree is adopted into an empty
shared one, and differing files are an error.

### Live installer (end-to-end)

`make live` + `make install-test` exercise the full install
path in a two-disk VM: the live image boots on `vda` (autologin as `live`),
`operator-install /dev/vdb` flashes the baked production image to the empty
`vdb`, and after reboot the VM boots the installed system into its own
first boot (repart creates root/swap/home; the recovery-key prompt in a VM
is the expected TPM behavior, not an install failure). See
[docs/live-install.md](live-install.md).

### Boot counting (end-to-end in the VM)

`tests/test_boot_counting.py` (`make test-bootcount`) boots the built
image through systemd-boot repeatedly in one VM lifetime: the factory
entry boots uncounted, a `+3-0` counted entry is blessed on a clean
boot, three boots with a failing unit decrement to `+0-3`, and
scaffolding (tries=3, no `default` line) is also asserted by
`test_boot_counting_configuration` in the image smoke suite. The image
is staged under the worktree `.state/` tree (not quota-capped `/tmp`),
reached through a short runtime-dir symlink so swtpm's socket path
stays short. See docs/boot-counting.md.

### No TPM (end-to-end in the VM)

`tests/test_no_tpm.py` (`make test-no-tpm`) boots the built image with
no TPM device and drives the passphrase first-boot flow over the serial
console: creation prompts (including past the root-device timeout and
a mismatched pair), recovery-key enrolment, passphrase and
recovery-key unlocks on reboot, the factory-reset return to the
prompt, and a fully credentialed boot with no prompt. `make vm-no-tpm`
boots the same fallback interactively. Both are opt-in: the suite skips
the VM-backed tests unless `make test-no-tpm` sets the gate.

On desktop-family images the admin is a systemd-homed user, and its
area is inactive after creation and after every reboot until a local
password login activates it. SSH key auth cannot read an inactive
area, so the harness performs that first console login (the same
activation a real first local login does) before asserting key SSH;
the SSH check itself is unchanged.

### Postinst chroot — planned, not automated

Build-time assertions on the produced tree (no obsolete PAM modules in any
PAM file, the de-branded os-release fields, the userdb ssh drop-in) are
described but not implemented as tests yet.

### Sudoers — planned, not automated

The wheel sudoers rules (wheel may call the time/hostname/locale D-Bus
APIs) are not asserted by a test yet.

## Linting

`make lint` runs rustfmt + clippy on the Rust crates and shellcheck on
the shell scripts (mkosi scripts, live setup/install scripts).