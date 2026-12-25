# Shell profile (Hyprland + Noctalia)

> **Operator's default desktop.** The `shell` profile is the desktop new work
> lands on. It builds a Hyprland Wayland session with Noctalia as the desktop
> shell (greetd + tuigreet login, no full desktop environment). It is the
> default, not an experiment, but Hyprland still comes from a third-party
> COPR (see below).

## What it is

The `shell` profile is the desktop-family profile that ships a UI (enable
`desktop,shell` in `mkosi.local.conf`). It layers on top of `desktop` and
adds a bare Wayland session. **greetd** + **tuigreet** is the login screen,
**Hyprland** is the compositor and **Noctalia** is the desktop shell.
Noctalia supplies the bar, launcher, notifications, control center, wallpaper,
lock screen, idle handling, on-screen display, screenshots and clipboard
history. There is no full desktop environment involved.

First boot uses the terminal `operator-firstboot` wizard, so a fresh machine
collects its settings and admin account on the console and then hands off to
the greeter.

The admin user is a systemd-homed user on the dedicated home partition, as on
every desktop-family profile.

Naming: profile `shell`, component `operator-shell`, session `Hyprland`,
desktop shell `Noctalia`.

## Packages and the third-party COPR

Noctalia is available from Fedora 44/45's own repositories. The rest of the
session stack (greetd, tuigreet, the portal backend, audio and seat plumbing,
and the remaining default tools) also comes from Fedora proper.

Hyprland was dropped from Fedora after release 41 and is not shipped by
Fedora 44/45. The profile therefore pulls `hyprland` and
`xdg-desktop-portal-hyprland` from the third-party `ashbuk/Hyprland-Fedora`
COPR. That repository is wired into the mkosi **build sandbox** only (as a
sandbox tree under `mkosi.profiles/shell/`); it is not added to the installed
system's package configuration. The compositor is nevertheless baked into
the signed image like any other package, so the COPR's contents become part
of the trusted system. This supply-chain dependency is the main caveat of the
default desktop, and the first thing to revisit if Hyprland returns to
Fedora.

## Login and first boot

greetd is the display manager and tuigreet is its greeter, both running on
VT 1. The greetd config selects a profile-specific PAM service
(`operator-shell`) with `[general] service`. That PAM stack is homed-aware in
the same two ways: a sacrificial `pam_systemd_home` auth call absorbs
systemd#20619 and primes stored-key activation, and the account phase uses
`pam_permit` because greetd's IPC-based PAM conversation cannot answer
homed's account-phase prompts. See `docs/auth.md`.

Credential-driven provisioning is handled by `operator-firstboot`, before
greetd starts.

## Default session

New users receive a small set of defaults from `/etc/skel`, which
systemd-homed copies into each home at creation: a Hyprland configuration
(`hyprland.lua`, Lua since Hyprland 0.55 dropped hyprlang) that starts
Noctalia with its built-in defaults and wires the compositor settings,
window and layer rules and IPC keybinds Noctalia expects. It also starts
`lxpolkit`; Noctalia's own polkit agent is off by default.

Noctalia's user configuration lives under `~/.config/noctalia/`; Settings
writes GUI overrides to `~/.local/state/noctalia/settings.toml`. These are
user dotfiles like any other and users can replace or remove them freely.

Hyprland warns at startup when `hyprland-guiutils` is missing. That package
is upstream's optional GUI dialog helper (screen-share and permission
prompts); Fedora does not package it and adding it here would mean a second
third-party COPR whose system Hyprland libraries clash with the vendored ones
this profile already installs. The default config instead sets
`misc.disable_hyprland_guiutils_check`, and the dialogs it provides are not
part of this profile.

## Building and booting

Enable `desktop,shell` in `mkosi.local.conf` (see
`mkosi.local.conf.example`) and run `make build`. The build needs network
access to the COPR and to Fedora's repositories for Noctalia. Boot the result
with the usual `make vm` / `make vnc`.

## Not covered yet

- No automated job builds or boots this profile; builds and smoke tests are
  manual (see `docs/testing-strategy.md`).
- Only x86-64 is exercised; the COPR only publishes x86-64.
- XWayland apps, screen sharing, Noctalia's lock screen and idle actions,
  and suspend/locking behaviour are untested.
