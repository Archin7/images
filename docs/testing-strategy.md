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
enabled on the shell profile. The smoke test boots one profile, so these are
mostly build-level assertions.

### Image-level smoke test (highest-RoI single test)

Boot the image, run `journalctl --boot --priority=err`, assert zero
failures. Catches: missing etc.conf entries, broken PAM, wrong sudoers, bad
service enablement, broken tmpfiles rules — all simultaneously.

Implemented in `tests/` as pytest integration tests (`make test`, or
`uv run pytest`; `--skip-image` runs only the pure tests). The `machine`
fixture boots the built image
once (ephemeral first boot, driven non-interactively via firstboot
credentials) and the whole suite shares that single boot:

- `test_no_unexpected_error_priority_entries` — `journalctl -p err`
  filtered through an explicit allowlist of known-benign VM noise
- `test_admin_user_created` — the wizard created a usable admin: uid, home,
  `wheel` membership and a sudo rule that actually applies
- `test_hostname_from_credential` — the firstboot hostname credential wins
  over the baked-in default
- `test_no_failed_units` — `systemctl --failed` is empty
- `test_image_policy_is_signed_usr` — the cmdline still enforces
  `usr=signed` and encrypted root/swap
- `test_factory_etc_whitelist` — whitelisted `/etc` entries are symlinks
  into the immutable factory, not mutable copies or missing files
- `test_firstboot_settings_applied` — locale, keymap and timezone
  credentials were all applied, not only the hostname
- `test_sysupdate_transfers_configured` — each of the four transfers is
  parsed: HTTPS source, target path and match pattern
- `test_boot_counting_configuration` — `/etc/kernel/tries` is 3 and
  `loader.conf` carries no `default` line; a missing `bootctl` fails
- `test_sysupdate_timer_enabled` — the OTA poll timer
  (`systemd-sysupdate-update.timer`) is enabled and active
- `test_homed_and_home_partition` — on desktop-family images (detected from
  the desktop preset) asserts the home partition and an active homed; base
  images skip
- `test_homed_verifier_is_yescrypt` — the stored homed verifier is yescrypt
  and verifies the password the suite provisioned
- `test_extctl_*` — extctl present, `init` scaffolds against host
  os-release, `build` packages, and the keygen→sign→install→ls→remove happy
  path works
- `test_pcrlock_policy_bound` — first boot leaves pcrlock-bound root and
  swap tokens; `systemd-pcrlock predict` lists PCR 11 in the protection
  mask (which only happens when the installed UKI was described), and every
  PCR 11 value in the policy is one the installed descriptions predict
- `test_pcrlock_describes_installed_uki` — every UKI on the ESP has a
  description under `/var/lib/pcrlock.d`, and each description equals a
  fresh one generated from the ESP file (catches a stale description left by
  a hand-copied or replaced UKI)

The image tests run by default. The suite is the only automated evidence
that an image is sound, so a run that skips all of it is worse than no
run: a missing image, a VM that never boots, or an ssh command that hangs
is a failure with the console log attached. `--skip-image` opts out
explicitly. `make test` also refuses an image older than the build inputs
(`require_fresh_image`), and `make check` is the pre-merge ritual: lint
plus the full suite.

**Shared-boot hygiene**: the session boots once, so tests that mutate
system state must clean up after *and* defend against earlier tests. The
extctl signing tests demonstrate the pattern: one trust store is generated
per session (`extctl keygen` refuses to clobber a key, and regenerating it
invalidates installed extensions), and each signing test removes both stale
installs before it begins.

### Pure helper tests

`tests/test_publish.py` covers the update tooling's pure helpers and the
publish contract: content types, key prefixes, artifact selection, manifest
digests, atomic manifest replacement, upload order (artifacts, then the
signature, then `SHA256SUMS` last), skip-existing, `--unsigned`, and refusal
of a missing or invalid signature. The network path is still manual (see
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

### Boot counting — configuration asserted, activation manual

`test_boot_counting_configuration` asserts the static scaffolding (tries=3,
no `default` line). The counter incrementing on a real sysupdate-installed
entry is still verified by hand: the VM never counts the baked entry. See
docs/boot-counting.md.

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