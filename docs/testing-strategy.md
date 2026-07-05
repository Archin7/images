# Testing Strategy

## Principle

A test is only worth writing when the assertion is **simpler than the code**
under test. Tests that duplicate the complexity (e.g., a 70-line copy of
etc.conf) produce toil, not signal. The best tests are **outcome-based**: one
assertion catches multiple classes of bug.

## Implementation approach

homed.rs needs a trait/D-Bus mock layer to become testable. Currently it calls
`zbus::blocking::Connection::system()` and `std::process::Command` directly.
Extract these behind traits:

```rust
trait HomedBus {
    fn list_homes(&self) -> Result<Vec<...>>;
    fn create_home(&self, json: &str) -> Result<()>;
}

trait PasswordHasher {
    fn hash(&self, password: &str) -> Result<String>;
}
```

Then write tests against mock implementations. Runtime just uses real D-Bus
and openssl.

## Test catalog

### homed.rs — D-Bus user management

- `users_exist` returns true when ListHomes response is non-empty
- `users_exist` returns false on D-Bus connection failure
- `users_exist` returns false on deserialization failure
- `create_user` constructs correct JSON (userName, disposition=regular,
  memberOf=[sudo, wheel, systemd-journal], enforcePasswordPolicy=false,
  secret, privileged)
- `create_user` propagates D-Bus errors
- `hash_password` returns SHA-512 hash on success
- `hash_password` returns error when openssl binary is missing
- `hash_password` returns error on non-zero exit
- TODO: switch from CLI arg to stdin for password to avoid /proc leakage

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

### operator-greeter-wrapper — first-boot routing

- ListHomes returns users -> exec cosmic-greeter-start
- ListHomes returns empty -> exec cosmic-comp + first-setup wizard
- ListHomes D-Bus call fails -> exec wizard (error text won't contain quotes)

### 10-operator.preset — service enablement

- Boot the image, run `systemctl is-enabled <service>` for every enable/disable
  directive
- avahi.* glob disables all avahi units

### Image-level smoke test (highest-RoI single test)

- Boot the image, run `journalctl --boot --priority=err`, assert zero failures
- Catches: missing etc.conf entries, broken PAM, wrong polkit, bad service
  enablement, broken tmpfiles rules — all simultaneously

### Boot counting

- Verify UKI filename contains `+3-0` suffix after build
- Verify `systemd-boot-check-no-failures.service` is enabled and active after boot

### Postinst chroot

- PAM: no `pam_shells.so` or `pam_securetty.so` in any PAM file
- os-release: contains NAME="Operator", ID_LIKE="operator"
- userdb ssh drop-in exists on Fedora

### Polkit

- cosmic-greeter can call org.freedesktop.home1.create-home
- wheel group can call timedate1/hostname1/locale1 without re-auth

## Linting

- shellcheck on all shell scripts (mkosi.finalize, mkosi.postinst.chroot,
  operator-greeter-wrapper)
- clippy + rustfmt on software/operator-first-setup/
