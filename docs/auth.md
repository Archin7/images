# Authentication

## User setup

User creation, system settings, and SSH key installation share one
implementation: the `operator-provision` engine
(`components/operator-core/provisioner/`, installed as
`/usr/lib/operator/operator-provision`). The engine picks the account
backend at runtime — **systemd-homed when it is running, classic passwd
otherwise** — so the same `create-user` call serves every profile. All
first-boot consumers wrap it:

- `operator-first-setup` (cosmic graphical wizard,
  `components/operator-cosmic/app/`) calls
  `sudo /usr/lib/operator/operator-provision create-user`. A sudoers rule
  (shipped in the cosmic component tree at
  `/etc/sudoers.d/operator-first-setup`) allows the `cosmic-greeter` user
  to run the engine without a password.
- `operator-gnome-first-setup` (GNOME graphical wizard,
  `components/operator-gnome/app/`) does the same as the `gnome-initial-setup`
  user via `/etc/sudoers.d/operator-gnome-first-setup` — see docs/gnome.md.
- `operator-firstboot` (terminal wizard, non-DE profiles: base desktop/server)
  collects values in its TUI and delegates every mutation to the engine's
  `apply-settings` / `create-user` / `install-ssh-keys` subcommands.
- `operator-provision.service` (cosmic and gnome profiles) runs
  `operator-provision run` during sysinit: when the machine was provisioned
  via systemd credentials, the admin user is created before the display
  manager starts.

## systemd-homed users (desktop-family profiles)

`desktop`, `cosmic` and `gnome` all include the `operator-desktop`
component, which enables `systemd-homed.service` and
`systemd-homed-activate.service` (see `05-operator-desktop.preset`; the core
`10-operator-core.preset` disables homed everywhere first, so **server** never runs
it).

- **Storage**: per-user LUKS loopback image `/home/<user>.home` on the
  dedicated home partition (`Type=home`, see `50-home.conf` in
  `components/operator-desktop`). The partition itself is unencrypted; the
  per-user LUKS volumes are the encryption layer.
- **Creation**: the engine calls `org.freedesktop.home1.Manager.CreateHome`
  with a JSON user record (uid/gid auto-assigned in the homed range,
  `memberOf: [sudo, wheel, systemd-journal]`, plaintext `secret.password` +
  sha512 `privileged.hashedPassword` via `openssl passwd -6`). The record is
  built with `jq` (so passwords can't break escaping) and the D-Bus call goes
  through `busctl` — both are present in the image, keeping the engine
  dependency-free beyond libc.
- **Activation**: `CreateHome` activates then deactivates the home to store
  the LUKS key token. The engine re-activates with the plaintext password
  right after (when the caller passed plaintext) so SSH keys can be written
  into the mounted home; `install-ssh-keys` tries an empty-secret
  `ActivateHome` on re-runs if the home went back to sleep.
- **AccountsService**: homed users are not in `/etc/passwd`, so
  accountsservice does not auto-cache them and GDM's `wants_initial_setup`
  would keep firing (re-launching the initial-setup session even after a
  real admin user exists). The engine therefore calls
  `Accounts.CacheUser` right after `CreateHome` (and on the already-exists
  path), which persists the user in `/var/lib/AccountsService/users/` and
  lets GDM boot straight to the login screen.
- **Authentication**: `pam_systemd_home.so` (via the authselect
  `with-systemd-homed` feature) unlocks the home at login. GDM handles homed
  users natively, including secure locking (home re-encrypted, key evicted)
  on suspend.

Homed users are visible through NSS via nss-systemd even while inactive, so
`getent passwd`, `getpwnam` and the wizards' "is there a real user?" checks
all keep working — an inactive homed user reports the fallback home `/` and
`systemd-home-fallback-shell` until activated.

## Classic passwd users (server profile)

- **Storage**: `/etc/passwd` + `/etc/shadow`, standard Linux user accounts
- **Authentication**: `pam_unix.so` verifies the password
- **Groups**: new users get `wheel` and `systemd-journal`

There is no fallback/bootstrap account anywhere anymore. The old `wizard`
bootstrap account (cosmic) was removed: the greeter runs under the
`cosmic-greeter` user, which is separate and unaffected. A first boot with no
users always leads to a wizard (terminal, cosmic GUI, or GNOME GUI) that
creates the primary admin account.

## PAM stack

Authselect profile: `local` with the `with-systemd-homed` feature enabled
(set in `mkosi.postinst.chroot`). The feature adds `pam_systemd_home.so`
(`sufficient` in auth/account/password, `optional` in session) to both
`system-auth` and `password-auth`. On server the module is present but homed
is disabled, so it is inert and `pam_unix` authenticates classic users.

The generated `system-auth`:
```
auth       required     pam_env.so
auth       required     pam_faildelay.so delay=2000000
auth       sufficient   pam_unix.so nullok
auth       sufficient   pam_systemd_home.so
auth       required     pam_deny.so

account    sufficient   pam_systemd_home.so
account    required     pam_unix.so

password   sufficient   pam_systemd_home.so
password   sufficient   pam_unix.so nullok sha512

session    optional     pam_keyinit.so revoke
session    required     pam_limits.so
session    optional     pam_systemd_home.so
-session   optional     pam_systemd.so
session    [success=1 default=ignore] pam_succeed_if.so service in crond quiet use_uid
session    required     pam_unix.so
```

### PAM file location

During build, `mkosi.postinst.chroot` moves all `/etc/pam.d/` files to
`/usr/lib/pam.d/` and removes the directory. At runtime, PAM falls back
from `/etc/pam.d/` to `/usr/lib/pam.d/`. Our custom PAM config reaches
`/usr/lib/pam.d/cosmic-greeter` (via the cosmic component overlay at
`components/operator-cosmic/mkosi.extra/etc/pam.d/cosmic-greeter`).

The standard Fedora `greetd` PAM also exists at `/usr/lib/pam.d/greetd`
(ships with the `greetd` package, not our custom file).

## The COSMIC greeter PAM config

Located at `components/operator-cosmic/mkosi.extra/etc/pam.d/cosmic-greeter`:

```
auth       [default=ignore] pam_systemd_home.so
auth       substack    system-auth
auth       include     postlogin

account    required    pam_permit.so

password   include     system-auth

session    required    pam_selinux.so close
session    required    pam_loginuid.so
session    required    pam_selinux.so open
session    optional    pam_keyinit.so force revoke
session    required    pam_namespace.so
session    include     system-auth
session    include     postlogin
```

This differs from a stock greetd config in two homed-driven ways:

1. **Sacrificial auth call** (`[default=ignore] pam_systemd_home.so`):
   Absorbs systemd#20619 (first PAM prompt drops the password). The corrupted
   password is ignored; the real auth happens inside `system-auth`. This also
   sets `PAM_AUTHTOK` to the empty string, which triggers stored-key
   activation in the session phase — avoiding the fallback shell.
2. **Account phase bypass** (`pam_permit.so` instead of `include system-auth`):
   Without this, `pam_systemd_home.so` in `system-auth`'s account phase would
   prompt for a password during account management. greetd's IPC-based PAM
   conversation function fails to handle password prompts at this stage.

## greetd config requirement

greetd reads `[general] service = "cosmic-greeter"` (from
`components/operator-cosmic/mkosi.extra/etc/greetd/cosmic-greeter.toml`) to
determine which PAM service name to use for user authentication. Without
this key, greetd defaults to `greetd`.

## greetd session-before-auth architecture

greetd opens the PAM session (calling `pam_open_session`) **before** the user
has authenticated. This runs the session-phase PAM modules — including
`pam_systemd_home.so` — before any password is available. With the sacrificial
auth call setting `PAM_AUTHTOK` to the empty string, the session-phase
`pam_systemd_home.so` passes `""` as the password to `home_activate()`, which
triggers stored-key activation (the LUKS key token saved during `CreateHome`)
so the home is mounted before the user session starts.

## greeter-greetd IPC flow

1. User enters credentials in the COSMIC greeter UI
2. Cosmic-greeter sends credentials to greetd via `GREETD_SOCK`
3. greetd creates a PAM session (`cosmic-greeter` PAM service)
4. greetd calls `pam_authenticate()`, forwarding PAM conversation prompts
   to the greeter UI over IPC
5. On success, greetd starts the user session (home already active)

The PAM conversation function in this IPC path handles auth-phase prompts
correctly when `service = "cosmic-greeter"` is set in greetd config.