# COSMIC desktop integration

> **Status: experimental.** COSMIC builds and boots but is not yet fully
> supported. Operator's default desktop is Hyprland (see `docs/shell.md`),
> with GNOME as the other alternative (see `docs/gnome.md`); COSMIC work
> happens here but lags behind and may be rough around the edges.

## Greeter (login screen)

COSMIC uses **greetd** as the greeter daemon, not GDM or SDDM.

### Config

The greetd config lives in the cosmic component tree
(`etc/greetd/cosmic-greeter.toml`):

- Runs on VT 1
- Uses the `cosmic-greeter` PAM service name (see docs/auth.md for why)
- Runs the greeter as the `cosmic-greeter` system user, which is created by
  the cosmic-greeter/greetd packages (not by Operator)
- Its default session is `/usr/lib/operator/operator-greeter-wrapper`, which
  routes between the first-setup wizard and the greeter (see below)

### PAM config

The `cosmic-greeter` PAM service is shipped in the cosmic component tree
(`etc/pam.d/cosmic-greeter`). It is homed-aware: a sacrificial
`pam_systemd_home.so` auth call absorbs systemd#20619 and pre-sets
`PAM_AUTHTOK` for stored-key activation, and the account phase uses
`pam_permit.so` because greetd's IPC conversation can't handle homed's
account-phase password prompt. `pam_gnome_keyring` and `pam_kwallet` are
absent — those are for user sessions, not the login screen. See
`docs/auth.md` for the full rationale.

### Overlay note

The `cosmic-greeter` RPM ships its own PAM config and greetd TOML, but
mkosi's `/etc` factory mechanism (see `docs/architecture.md`) and the PAM
move mean those packaged versions are not usable as-is. Both are provided
via the cosmic component's overlay tree instead.

## First boot

The greeter wrapper counts real (uid in `[1000, 60000)`) accounts via NSS:
none → run the graphical wizard (`operator-first-setup`) inside
cosmic-comp; users exist → start the greeter launcher. Homed users are
visible via nss-systemd, so a homed admin user created by
`operator-provision` counts.

Before greetd, `operator-provision.service` runs the provisioning engine
(`ConditionFirstBoot=yes`). If provisioning credentials were supplied, it
creates the admin user (a **systemd-homed** user on this profile) from
them, so the wrapper finds a home and the machine boots straight into the
greeter. Without credentials nothing is created and the graphical wizard
handles first setup.

The wizard (`operator-first-setup`, in the cosmic component's `app/`)
collects a username + password and delegates user creation to the shared
provisioning engine via sudo, which creates a homed user. There is no
`wizard` fallback account anymore.

## Missing packages

The `@cosmic-desktop-environment` package group is included in the cosmic
profile, with extra fonts (Inter) added. Heavyweight apps pulled in by the
group (`firefox`, `thunderbird`, `libreoffice`, `rhythmbox`, `okular`,
`nheko`) are explicitly removed via `RemovePackages=`.

The COSMIC session consists of many separate processes (compositor, panel,
launcher, applets, session manager). If any of these fail to start, the
desktop appears as just the compositor with no UI elements. Check
`systemctl --user --failed`.

## VNC / display

`scripts/vnc` uses `-vga virtio` which provides a basic virtio-gpu
framebuffer. COSMIC is a Wayland compositor and needs a DRM/KMS-capable GPU.
It works with `-vga virtio` because virtio-gpu exposes a DRM device.

For 3D acceleration, use `-device virtio-gpu-gl-pci` instead.