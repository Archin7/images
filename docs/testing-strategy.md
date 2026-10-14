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

### COSMIC wizard (`operator-first-setup`)

Planned/partial: the app state machine (welcome/account/creating/done),
`can_proceed` gating, and i18n key coverage (every `fl!()` call has a
matching Fluent key, no orphan keys, file parses). This is the "wizard
unit tests" gap tracked in docs/production-readiness.md.

### GNOME wizard (`operator-gnome-first-setup`)

Unit tests cover the user-exists/NSS logic and the engine invocation path
(the sudoers-gated `operator-provision create-user` call).

### Greeter wrapper (`operator-greeter-wrapper`) — not automated

First-boot routing is determined by the real-user NSS check: no real users
→ run the graphical wizard; users exist → start the greeter. The wrapper
itself is a short shell script; its NSS check mirrors the one unit-tested in
the wizards. There is no dedicated test yet; see docs/cosmic.md.

### System presets — service enablement

The preset files drive enablement on each profile. Key invariants worth
verifying per profile: `systemd-homed` disabled on server and enabled with
a `home` partition on desktop-family builds; `operator-firstboot` present
and enabled on non-DE profiles and absent on cosmic/gnome (the component is
gated off there); `gdm` / `operator-provision` /
`operator-luks-recovery-enroll` enabled on the DE profiles. On the server
profile: `firewalld` enabled and active with the public zone open for ssh/
http/https, `podman.socket` enabled, `newuidmap`/`newgidmap` setuid, rootless
podman runnable by the admin user, and `VARIANT_ID=server`. The smoke test
boots one profile, so these are mostly build-level assertions; a server
build is covered by `tests/test_server.py` (see below).

### Image-level smoke test (highest-RoI single test)

Boot the image, run `journalctl --boot --priority=err`, assert zero
failures. Catches: missing etc.conf entries, broken PAM, wrong sudoers, bad
service enablement, broken tmpfiles rules — all simultaneously.

Implemented in `tests/` as pytest integration tests (`scripts/test`, or
`uv run pytest --run-image`). The `machine` fixture boots the built image
once (ephemeral first boot, driven non-interactively via firstboot
credentials) and the whole suite shares that single boot:

- `test_no_unexpected_error_priority_entries` — `journalctl -p err`
  filtered through an explicit allowlist of known-benign VM noise
- `test_admin_user_created` — the wizard provisioned the `smoke` user
- `test_hostname_from_credential` — the firstboot hostname credential wins
  over the baked-in default
- `test_no_failed_units` — `systemctl --failed` is empty
- `test_sysupdate_timer_enabled` — the OTA poll timer is enabled and active
- `test_extctl_*` — extctl present, `init` scaffolds against host
  os-release, `build` packages, and the keygen→sign→install→ls→remove happy
  path works

The tests skip unless an image exists (`scripts/build` first) and unless
`--run-image` is passed, so plain `pytest` stays fast during development.

**Shared-boot hygiene**: the session boots once, so tests that mutate
system state must clean up after *and* defend against earlier tests. The
extctl signing tests demonstrate the pattern: `extctl keygen` refuses to
clobber an existing key, and a stale signed extension in `/var/lib/extensions`
fails verification against a regenerated trust store, blocking all later
merges — so both signing tests remove stale installs and old keys before
regenerating.

### Server profile smoke test

`tests/test_server.py` boots the image with the server profile and asserts
the container-host invariants: `VARIANT_ID=server`, `systemd-homed` disabled,
no home partition, `firewalld` active with ssh/http/https open in the public
zone, `podman.socket` enabled, `newuidmap`/`newgidmap` setuid, and a rootless
`podman run` succeeding for the admin user. It is skipped unless the built
image is a server build (checked via os-release) and `--run-image` is
passed. Run it manually with a `Profiles=server` build.

### Live installer (end-to-end)

`scripts/build-live` + `scripts/install-test` exercise the full install
path in a two-disk VM: the live image boots on `vda` (autologin as `live`),
`operator-install /dev/vdb` flashes the baked production image to the empty
`vdb`, and after reboot the VM boots the installed system into its own
first boot (repart creates root/swap/home; the recovery-key prompt in a VM
is the expected TPM behavior, not an install failure). See
[docs/live-install.md](live-install.md).

### Boot counting — planned, not automated

The boot-counter suffix and `systemd-boot-check-no-failures.service` are not
asserted by a test yet (the VM never counts the entry). Verify by hand as
described in docs/boot-counting.md.

### Postinst chroot — planned, not automated

Build-time assertions on the produced tree (no obsolete PAM modules in any
PAM file, the de-branded os-release fields, the userdb ssh drop-in) are
described but not implemented as tests yet.

### Sudoers — planned, not automated

The DE-profile sudoers rules (greeter/initial-setup may run
`operator-provision` without a password; wheel may call the
time/hostname/locale D-Bus APIs) are not asserted by a test yet.

## Linting

`scripts/lint` runs rustfmt + clippy on the Rust crates and shellcheck on
the shell scripts (mkosi scripts, wrapper, live setup/install scripts).
With `--no-gui`, clippy skips the desktop wizards (cosmic, gnome), which
need the Fedora GUI toolchain to compile — run the full lint on a Fedora
host that has it; `--no-gui` is for hosts that don't.