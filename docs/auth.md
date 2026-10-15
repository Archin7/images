# Authentication

## User setup

User creation, system settings, and SSH key installation share one
implementation: the `operator-provision` engine (the `provisioner/` crate
in `operator-core`, installed as `/usr/lib/operator/operator-provision`).
The engine picks the account backend at runtime — **systemd-homed when it
is running, classic passwd otherwise** — so the same `create-user` call
serves every profile. All first-boot consumers wrap it:

- `operator-first-setup` (the COSMIC graphical wizard) calls the engine as
  root; a sudoers rule shipped in the cosmic component lets the
  `cosmic-greeter` user do so without a password.
- `operator-gnome-first-setup` (the GNOME graphical wizard) does the same
  for the `gnome-initial-setup` user — see docs/gnome.md.
- `operator-firstboot` (the terminal wizard, non-DE profiles) collects
  values in its TUI and delegates every mutation to the engine's settings
  / user / ssh-key subcommands.
- `operator-provision.service` (cosmic and gnome) runs the engine during
  sysinit: when the machine was provisioned via systemd credentials, the
  admin user is created before the display manager starts. The shell
  profile (the default desktop) keeps the terminal wizard instead, so
  `operator-firstboot` handles its credential-driven provisioning.

## systemd-homed users (desktop-family profiles)

`desktop`, `cosmic`, `gnome` and `shell` all include the `operator-desktop`
component, which enables systemd-homed; the core preset disables it
everywhere first, so **server** never runs it.

- **Storage**: per-user LUKS loopback image (`/home/<user>.home`) on the
  dedicated home partition. The partition itself is unencrypted; the
  per-user LUKS volumes are the encryption layer.
- **Creation**: the engine calls homed's D-Bus `CreateHome` with a JSON
  user record — admin groups (`sudo`, `wheel` and `systemd-journal`), plaintext
  password plus a sha512 hash (via `openssl passwd -6`). The record is built
  with `jq` (so passwords can't break escaping) and the D-Bus call goes
  through `busctl` — both are present in the image, keeping the engine
  dependency-free beyond libc. The password is fed to `jq`/`openssl` on
  stdin, never as an argument.
- **Activation**: `CreateHome` activates then deactivates the home to store
  the LUKS key token. The engine re-activates with the plaintext password
  right after (when the caller passed plaintext) so SSH keys can be written
  into the mounted home; on re-runs it falls back to an empty-secret
  activation for homes that went back to sleep.
- **AccountsService**: homed users are not in `/etc/passwd`, so
  accountsservice does not auto-cache them and GDM's "should I run initial
  setup?" check would keep firing. The engine therefore calls
  `Accounts.CacheUser` after `CreateHome` (and on the already-exists
  path), which persists the user in AccountsService and lets GDM boot
  straight to the login screen.
- **Authentication**: `pam_systemd_home.so` (via the authselect
  `with-systemd-homed` feature) unlocks the home at login. GDM handles
  homed users natively, including secure locking (home re-encrypted, key
  evicted) on suspend.

Homed users are visible through NSS via nss-systemd even while inactive, so
`getent passwd` and the wizards' "is there a real user?" checks all keep
working — an inactive homed user reports the fallback home `/` and
`systemd-home-fallback-shell` until activated.

**One-shot provisioning.** The engine never modifies an account that
already exists: re-running with a credential (or a stale one) leaves the
existing password untouched, on both backends. A `passwd.hashed-password.*`
credential is refused for systemd-homed users — there is no plaintext to
derive the per-user LUKS key from — so desktop-family profiles must use
`passwd.plaintext-password.*`; hashed credentials remain valid on the
classic (server) backend.

## Classic passwd users (server profile)

- **Storage**: `/etc/passwd` + `/etc/shadow`, standard Linux accounts
- **Authentication**: `pam_unix.so` verifies the password
- **Groups**: new users get `wheel` and `systemd-journal`

There is no fallback/bootstrap account anywhere anymore. The old `wizard`
bootstrap account (cosmic) was removed: the greeter runs under the
`cosmic-greeter` user, which is separate and unaffected. A first boot with
no users always leads to a wizard (terminal, cosmic GUI, or GNOME GUI) that
creates the primary admin account.

## PAM stack

Authselect profile: `local` with the `with-systemd-homed` feature enabled
(set in `mkosi.postinst.chroot`). The feature adds `pam_systemd_home.so`
(sufficient in auth/account/password, optional in session) to both
`system-auth` and `password-auth`. On server the module is present but
homed is disabled, so it is inert and `pam_unix` authenticates classic
users.

### PAM file location

During build, `mkosi.postinst.chroot` moves the whole `/etc/pam.d/` tree to
`/usr/lib/pam.d/`. At runtime PAM falls back from `/etc/pam.d/` to
`/usr/lib/pam.d/`, so PAM is immutable. Our custom PAM config for the COSMIC
greeter reaches `/usr/lib/pam.d/cosmic-greeter` this way (it is shipped in
the cosmic component's `etc/pam.d/` overlay, which the postinst picks up);
the shell (default desktop) profile does the same with its
`/usr/lib/pam.d/operator-shell` service. The stock greetd PAM service ships
with the `greetd` package as usual.

## The COSMIC greeter PAM config

Located in the cosmic component tree as `etc/pam.d/cosmic-greeter` (the
shell profile ships an equivalent `operator-shell` service). It differs from
a stock greetd config in two homed-driven ways:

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

greetd reads the PAM service name to use for authentication from its
config (`[general] service` in the component's greetd TOML: `cosmic-greeter`
for COSMIC, `operator-shell` for the shell profile). Without it, greetd
defaults to `greetd`.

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

1. User enters credentials in the COSMIC greeter UI
2. Cosmic-greeter sends them to greetd over its socket
3. greetd creates a PAM session using the `cosmic-greeter` service
4. greetd calls `pam_authenticate()`, forwarding PAM conversation prompts
   to the greeter UI over IPC
5. On success, greetd starts the user session (home already active)

The IPC conversation handles auth-phase prompts correctly when greetd is
configured with the `cosmic-greeter` PAM service, per above.