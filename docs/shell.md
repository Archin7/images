# Shell profile (Hyprland)

> **Operator's default desktop.** The `shell` profile is the desktop new work
> lands on. It builds a Hyprland Wayland session (greetd + tuigreet, no full
> desktop environment). It is the profile most likely to have rough edges
> because it depends on a third-party COPR for Hyprland (see below), but it is
> the default, not an experiment. GNOME (see `docs/gnome.md`) and COSMIC (see
> `docs/cosmic.md`) are the alternatives.

## What it is

The `shell` profile is a third desktop-family profile (enable `desktop,shell`
in `mkosi.local.conf`). It layers on top of `desktop` and swaps the full
desktop environment for a bare Wayland compositor session: **greetd** +
**tuigreet** is the login screen and **Hyprland** is the session. There is no
GNOME or COSMIC stack involved.

First boot uses the terminal `operator-firstboot` wizard like the base
desktop and server images — not a graphical wizard — so a fresh machine
collects its admin account on the console and then hands off to the greeter.
The admin user is a systemd-homed user on the dedicated home partition, as on
every desktop-family profile.

Naming: profile `shell`, component `operator-shell`, session `Hyprland`.

## Packages and the third-party COPR

Hyprland was dropped from Fedora after release 41 and is not shipped by
Fedora 43/44. The profile therefore pulls `hyprland`, `hyprlock`, `hypridle`
and `xdg-desktop-portal-hyprland` from the third-party
`ashbuk/Hyprland-Fedora` COPR.

That repository is wired into the mkosi **build sandbox** only (as a sandbox
tree under `mkosi.profiles/shell/`); it is not added to the installed
system's package configuration. The compositor is nevertheless baked into the
signed image like any other package, so the COPR's contents become part of
the trusted system. This supply-chain dependency is the main caveat of the
default desktop, and the first thing to revisit if Hyprland returns to
Fedora.

Everything else — greetd, tuigreet, the XWayland server, the portal backend,
seat/audio plumbing, and the default bar/terminal/launcher tools — comes from
Fedora proper.

## Login and first boot

greetd is the display manager and tuigreet is its greeter, both running on
VT 1. The greetd config selects a profile-specific PAM service
(`operator-shell`) with `[general] service`, exactly as the COSMIC greeter
does. That PAM stack is homed-aware in the same two ways: a sacrificial
`pam_systemd_home` auth call absorbs systemd#20619 and primes stored-key
activation, and the account phase uses `pam_permit` because greetd's
IPC-based PAM conversation cannot answer homed's account-phase prompts. See
`docs/auth.md`.

Because this profile keeps the terminal first-boot wizard, credential-driven
provisioning is handled by `operator-firstboot`; `operator-provision.service`
is deliberately not enabled here.

## Default session

New users receive a small set of defaults from `/etc/skel`, which
systemd-homed copies into each home at creation: a Hyprland configuration
(`hyprland.lua` — Lua, since Hyprland 0.55 dropped hyprlang), with
keybindings plus autostart for the bar, notifications, idle daemon and
polkit agent, and a matching waybar layout. This is a starting point, not a
curated rice — users own their dotfiles and can replace or delete them
freely.

Hyprland warns at startup when `hyprland-guiutils` is missing. That package
is upstream's optional GUI dialog helper (screen-share and permission
prompts); Fedora does not package it and adding it here would mean a second
third-party COPR whose system Hyprland libraries clash with the vendored ones
this profile already installs. The default config instead sets
`misc.disable_hyprland_guiutils_check`, and the dialogs it provides are not
part of this profile.

## Building and booting

Enable `desktop,shell` in `mkosi.local.conf` (see
`mkosi.local.conf.example`) and run `scripts/build`. The build needs network
access to the COPR. Boot the result with the usual `scripts/vm` / `scripts/vnc`.

## Not covered yet

- No automated job builds or boots this profile — builds and smoke tests are
  manual (see `docs/testing-strategy.md`).
- Only x86-64 is exercised; the COPR only publishes x86-64.
- XWayland apps, screen sharing, and suspend/locking behaviour are untested.
