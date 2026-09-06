# Testing Strategy

## Principle

A test is only worth writing when the assertion is **simpler than the code**
under test. Tests that duplicate the complexity (e.g., a 70-line copy of
etc.conf) produce toil, not signal. The best tests are **outcome-based**:
one assertion catches multiple classes of bug.

## Implementation approach

users.rs needs a trait/process mock layer to become testable. Currently it
calls `std::fs::read_dir` and `std::process::Command` directly. Extract
these behind traits:

```rust
trait UserBackend {
    fn home_dirs(&self) -> Result<Vec<String>>;
    fn create_user(&self, username: &str, password: &str) -> Result<()>;
}
```

Then write tests against mock implementations. Runtime just uses real
filesystem and `sudo /usr/lib/operator/operator-provision create-user`.

## Test catalog

### users.rs — classic user management

- `users_exist` returns true when a real (uid in `[1000, 60000)`, non-wizard)
  account exists via NSS — `nobody` and systemd dynamic users do not count
- `users_exist` returns false when only wizard / system accounts exist
- `users_exist` returns false on getent failure
- `create_user` calls sudo with correct args and returns Ok on success
- `create_user` returns error on non-zero exit

### app.rs — wizard state machine

- Welcome + Exit -> Step::Account
- Account + Exit (valid form) -> Step::Creating + spawns task
- Account + Exit (password mismatch) -> error set, stays Account
- Account + Exit (empty fields) -> error set, stays Account
- AccountCreated -> Step::Done
- CreateError -> Step::Account with error message
- Done + Exit -> process exit (refactor into callback for testability)
- can_proceed is true only when all three fields non-empty
- UsernameChanged/PasswordChanged/ConfirmChanged mutate state

### fl!() key coverage

- Every `fl!("...")` call in app.rs has a matching key in
  i18n/en/operator_first_setup.ftl
- No orphan keys in .ftl that are never referenced
- .ftl file parses without Fluent syntax errors

### operator-firstboot — terminal first-boot wizard

- With no user in /home and `firstboot.username` credential present, a
  user is created non-interactively from
  `passwd.hashed-password.<user>` / `passwd.plaintext-password.<user>`
- SSH keys from `ssh.authorized_keys.<user>` are installed to
  `/home/<user>/.ssh/authorized_keys`, and `ssh.authorized_keys.root` to
  `/root/.ssh/authorized_keys`
- Locale/keymap/timezone/hostname credentials apply without prompting;
  invalid values are ignored so the wizard prompts for them
- With no user in /home and **no** credentials, shows the fullscreen TUI:
  orange/black theme with solid orange bars top and bottom, centered
  menu, no way to abort (Esc/Ctrl+C ignored); list filters are
  case-insensitive; the admin user is a single form screen (username /
  password / confirm) with live zxcvbn feedback and a submit button that
  stays grayed out until everything validates
- Username rules: format `^[a-z_][a-z0-9_-]*$`, must not be reserved
  (`root`, `operator`), already in /etc/passwd, or an existing
  /home directory
- Password rules: at least 8 characters and zxcvbn score >= 3
- Skips (exits 0) when a real user already exists
- Setting /etc/locale.conf replaces the factory symlink into read-only
  /usr rather than writing through it
- `operator-firstboot.service` is enabled by the base preset and disabled
  by `00-operator-cosmic.preset` / `00-operator-gnome.preset`; the whole
  component is excluded from cosmic and gnome builds via
  `[Match] Profile=!cosmic` `Profile=!gnome`

### operator-greeter-wrapper — first-boot routing

- /home has non-wizard dirs -> exec cosmic-greeter-start
- /home has only wizard dir -> exec cosmic-comp + first-setup wizard
- /home is empty -> exec wizard

### System presets — service enablement

- `systemd-homed.service` is disabled everywhere by `10-operator-core.preset`
  (operator-core) and re-enabled only on desktop-family profiles by
  `05-operator-desktop.preset` (operator-desktop). Verify a server build
  has homed disabled and no home partition, and desktop/cosmic/gnome builds
  have it active with a `home` partition.
- `operator-firstboot.service` is enabled by
  `20-operator-firstboot.preset` (firstboot component) and disabled by
  `00-operator-cosmic.preset` / `00-operator-gnome.preset`
  (lexicographically-earliest file wins, so the DE `disable` overrides
  that `enable`)

### Image-level smoke test (highest-RoI single test)

- Boot the image, run `journalctl --boot --priority=err`, assert zero
  failures
- Catches: missing etc.conf entries, broken PAM, wrong sudoers, bad
  service enablement, broken tmpfiles rules — all simultaneously

Implemented in `tests/` as pytest integration tests (`scripts/test`, or
`uv run pytest --run-image`). The `machine` fixture boots the built image
once (ephemeral first boot, driven non-interactively via firstboot
credentials) and the whole suite shares that single boot:

- `test_no_unexpected_error_priority_entries` — `journalctl -p err`
  filtered through an explicit allowlist of known-benign VM noise
  (`tests/test_image.py::ALLOWLIST`)
- `test_admin_user_created` — the wizard provisioned the `smoke` user
  (`getent passwd smoke`)
- `test_no_failed_units` — `systemctl --failed` is empty
- `test_sysupdate_timer_enabled` — `systemd-sysupdate.timer` is enabled and
  active (OTA poll side wired up; activation-on-reboot stays manual)

The tests skip unless an image exists (`scripts/build` first) and unless
`--run-image` is passed, so plain `pytest` stays fast during development.

**Shared-boot hygiene**: the session boots once, so tests that mutate
system state must clean up after *and* defend against earlier tests. The
extctl signing tests demonstrate the pattern: `extctl keygen` refuses to
clobber `/etc/extctl`, and a stale signed extension in
`/var/lib/extensions` fails verification against a regenerated trust
store, blocking all later merges — so both signing tests remove stale
installs (`extctl remove ...`) and old keys before regenerating.

### Live installer (end-to-end)

`scripts/build-live` + `scripts/install-test` exercise the full install
path in a two-disk VM: the live image boots on `vda` (autologin as `live`),
`operator-install /dev/vdb` flashes the baked production `.raw` to the empty
`vdb` (bootindex 0), and after reboot the VM boots the installed system into
its own first boot (repart creates root/swap/home; the recovery-key prompt
in a VM is the expected TPM behavior, not an install failure). See
[docs/live-install.md](live-install.md).

### Boot counting

- Verify UKI filename contains `+3-0` suffix after build
- Verify `systemd-boot-check-no-failures.service` is enabled and active
  after boot

### Postinst chroot

- PAM: no `pam_shells.so` or `pam_securetty.so` in any PAM file
- os-release: contains NAME="Operator", ID="operator", ID_LIKE="fedora"
- userdb ssh drop-in exists on Fedora

### Sudoers

- cosmic-greeter can run `operator-provision` without password
- wheel group can call timedate1/hostname1/locale1 without re-auth

## Linting

- shellcheck on all shell scripts (mkosi.finalize, mkosi.postinst.chroot,
  operator-greeter-wrapper)
- clippy + rustfmt on components/operator-core/provisioner/,
  components/operator-cosmic/app/ and components/operator-firstboot/app/
- Run all of the above with `scripts/lint` (rustfmt `--check`, clippy with
  `-D warnings`, shellcheck via the `shellcheck-py` dev dependency).
