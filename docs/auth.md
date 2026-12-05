# Authentication

## User setup

User creation, system settings, and SSH key installation share one
implementation: the `operator-provision` engine (the `provisioner/` crate
in `operator-core`, installed as `/usr/lib/operator/operator-provision`).
The engine picks the account backend at runtime — **systemd-homed when it
is running, classic passwd otherwise** — so the same `create-user` call is
backend-agnostic. The classic path is a defensive fallback; every shipped
profile runs homed. The only consumer is `operator-firstboot` (the terminal wizard): it
collects values in its TUI and delegates every mutation to the engine's
settings / user / ssh-key subcommands, and handles credential-driven
provisioning without prompting.

## systemd-homed users (desktop-family profiles)

`desktop` and `shell` include the `operator-desktop` component, which
enables systemd-homed; the core preset disables it everywhere first, and the
desktop-family preset re-enables it.

- **Storage**: per-user LUKS loopback image (`/home/<user>.home`) on the
  dedicated home partition. The partition itself is unencrypted; the
  per-user LUKS volumes are the encryption layer.
- **Creation**: the engine calls homed's D-Bus `CreateHome` with a JSON
  user record — admin groups (`sudo`, `wheel` and `systemd-journal`), the
  plaintext password plus a yescrypt verifier from libxcrypt's
  `crypt_gensalt`/`crypt` (the scheme Fedora's own account tooling uses). The
  record is built with `serde_json` and the call is made directly over D-Bus
  with `zbus` (no `busctl`/`jq` subprocesses), and the verifier is computed
  in-process, so the password never appears in an argument list or on another
  process's stdin.
- **Activation**: `CreateHome` activates then deactivates the home to store
  the LUKS key token. The engine re-activates with the plaintext password
  right after (when the caller passed plaintext) so SSH keys can be written
  into the mounted home; on re-runs it falls back to an empty-secret
  activation for homes that went back to sleep.
- **AccountsService**: homed users are not in `/etc/passwd`, so
  accountsservice does not auto-cache them. The engine therefore calls
  `Accounts.CacheUser` after `CreateHome` (and on the already-exists path),
  which persists the user in AccountsService for account UIs and greeters.
- **Authentication**: `pam_systemd_home.so` (via the authselect
  `with-systemd-homed` feature) unlocks the home at login, and greetd's
  PAM stack handles the greetd session (see below).

Homed users are visible through NSS via nss-systemd even while inactive, so
`getent passwd` and the wizards' "is there a real user?" checks all keep
working — an inactive homed user reports the fallback home `/` and
`systemd-home-fallback-shell` until activated.

**One-shot provisioning.** The engine never modifies an account that
already exists: re-running with a credential (or a stale one) leaves the
existing password untouched. A `passwd.hashed-password.*` credential is
refused for systemd-homed users — there is no plaintext to derive the
per-user LUKS key from — so use `passwd.plaintext-password.*`.

## No fallback account

There is no fallback/bootstrap account anywhere. A first boot with no users
always leads to the terminal wizard, which creates the primary admin
account.

## PAM stack

Authselect profile: `local` with the `with-systemd-homed` feature enabled
(set in `mkosi.postinst.chroot`). The feature adds `pam_systemd_home.so`
(sufficient in auth/account/password, optional in session) to both
`system-auth` and `password-auth`. Because every shipped profile enables
homed, `pam_systemd_home.so` handles logins.

### PAM file location

During build, `mkosi.postinst.chroot` moves the whole `/etc/pam.d/` tree to
`/usr/lib/pam.d/`. At runtime PAM falls back from `/etc/pam.d/` to
`/usr/lib/pam.d/`, so PAM is immutable. Our custom PAM config for the shell
profile reaches `/usr/lib/pam.d/operator-shell` this way (it is shipped in
the shell component's `etc/pam.d/` overlay, which the postinst picks up).
The stock greetd PAM service ships with the `greetd` package as usual.

## The shell greeter PAM config

Located in the shell component tree as `etc/pam.d/operator-shell`. It
differs from a stock greetd config in two homed-driven ways:

1. **Sacrificial auth call** (`pam_systemd_home.so` with a default-ignore
   rule): absorbs systemd#20619 (first PAM prompt drops the password). The
   corrupted password is ignored; the real auth happens inside
   `system-auth`. This also sets `PAM_AUTHTOK` to the empty string, which
   triggers stored-key activation in the session phase — avoiding the
   fallback shell.
2. **Account phase bypass** (`pam_permit.so` instead of `system-auth`):
   without this, `pam_systemd_home.so` in the account phase would prompt
   for a password during account management, and greetd's IPC-based PAM
   conversation cannot handle password prompts at that stage.

The `pam_gnome_keyring` and `pam_kwallet` modules are absent from both the
auth and session stacks — those belong in user sessions, not the login
screen.

## greetd config requirement

greetd reads the PAM service name to use for authentication from its config
(`[general] service` in the shell component's greetd TOML: `operator-shell`).
Without it, greetd defaults to `greetd`.

## greetd session-before-auth architecture

greetd opens the PAM session (calling `pam_open_session`) **before** the
user has authenticated. This runs the session-phase PAM modules — including
`pam_systemd_home.so` — before any password is available. With the
sacrificial auth call setting `PAM_AUTHTOK` to the empty string, the
session-phase `pam_systemd_home.so` passes `""` as the password to
`home_activate()`, which triggers stored-key activation (the LUKS key token
saved during `CreateHome`) so the home is mounted before the user session
starts.

## Greeter IPC flow

1. User enters credentials in the tuigreet UI
2. tuigreet sends them to greetd over its socket
3. greetd creates a PAM session using the `operator-shell` service
4. greetd calls `pam_authenticate()`, forwarding PAM conversation prompts
   to the greeter UI over IPC
5. On success, greetd starts the user session (home already active)

The IPC conversation handles auth-phase prompts correctly when greetd is
configured with the `operator-shell` PAM service, per above.