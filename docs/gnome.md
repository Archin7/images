# GNOME desktop integration

The `gnome` profile is an alternative desktop environment — Operator's
default desktop is Hyprland (see docs/shell.md), with COSMIC as the other
alternative (see docs/cosmic.md). It installs GNOME's packages directly (no
Fedora comps group) and
uses **GDM** as the display manager and Operator's own **GTK4/libadwaita
first-setup wizard** as the first-boot experience.

## Packages

The gnome profile lists the GNOME desktop as an explicit package set
instead of Fedora's `@gnome-desktop` comps group: `gdm`, gnome-shell,
gnome-session, gnome-settings-daemon, gnome-control-center, gnome-software,
nautilus, ptyxis, yelp, gnome-text-editor, plus dconf, gnome-backgrounds,
gnome-bluetooth, gnome-keyring, xdg-desktop-portal-gnome and
adwaita-icon-theme. Hard deps (mutter, gjs, gnome-online-accounts,
tracker/tinysparql) resolve automatically. `adwaita-mono-fonts` is also
added so the default monospace font renders correctly.

Skipping the comps group keeps the desktop straight-up upstream: the Fedora
default app pile (calculator, calendar, maps, weather, …), the Fedora shell
extensions and `fedora-logos` branding are never installed. Extra apps come
from Flathub, following the same lean-defaults policy as cosmic.

**`gnome-initial-setup` is deliberately not installed.** GIS on the GNOME
version Fedora 44 ships cannot create systemd-homed users, so it is
replaced by Operator's own wizard.

The `PackageKit` / dnf5 daemon stack is removed along with dnf5/rpm by
`mkosi.postinst.chroot` (see docs/branding-and-services.md), but
`gnome-software` is kept: without the dnf5 daemon backend it runs
Flatpak-only, which is exactly Operator's app model — the Flathub remote
set up by the desktop profile is the only software source.

## Display manager: GDM

GDM (the standard GNOME display manager) replaces greetd on this profile.

- **Enablement**: via the operator-gnome component's preset. systemd
  applies preset policy automatically at first boot (PID1 runs `preset-all`
  when `/etc` is empty), so no factory/`/etc` dance is needed.
- **`/etc` handling**: `/etc/gdm` is whitelisted in the tmpfiles
  factory mechanism, so the packaged `/etc/gdm/custom.conf` (and the whole
  directory) is factory-symlinked.
- GDM runs on VT1 and is Wayland-only on the shipped GNOME, matching the
  virtio-gpu setup used by `scripts/vnc`.
- **Login-screen branding**: Fedora's `gdm` package hard-requires
  `fedora-logos` and ships a gsettings override pointing the login screen
  at Fedora's logo. operator-gnome replaces that override with one that
  drops the logo, and the postinst erases `fedora-logos` everywhere. The
  component overlays land before the postinst reruns
  `glib-compile-schemas`, so the override takes effect.

## Default wallpaper

The default desktop background is set via a gsettings override in the
operator-gnome component, which replaces GNOME's default `adwaita`
`picture-uri` values with Operator's own artwork: a light-mode image for
the light theme, a dark-mode image for the dark theme, and
`picture-options='zoom'` (unchanged from the upstream default) so a single
2560×1440 image is scaled/cropped to fit any display — no per-resolution
selection needed.

The images live in `usr/share/backgrounds/operator/` (read-only `/usr`, so
no factory/`/etc` entry is needed). GDM's greeter reuses
`org.gnome.desktop.background` for its own default wallpaper, so the login
screen inherits the same artwork automatically; the
`org.gnome.login-screen` schema itself has no `picture-uri` key.

## First boot: the Operator GTK first-setup wizard

GDM itself decides whether to show initial setup or the login screen via
`wants_initial_setup` in GDM's display code:

- no user accounts exist, **and**
- the initial-setup session file that GDM probes is present (that exact
  filename is GDM's trigger), **and**
- `gnome.initial-setup=` isn't forced off on the kernel command line.

When those hold, GDM runs the **initial-setup session**: a kiosk
gnome-session (defined in the operator-gnome component) that starts
gnome-shell as the compositor in initial-setup mode and the wizard as a
systemd user service. The session runs as GDM's dynamically-allocated
`gnome-initial-setup` user, a member of the `gnome-initial-setup` group
created by the shipped sysusers snippet.

The wizard itself is `operator-gnome-first-setup` (GTK4 + libadwaita, in
the operator-gnome component's `app/`, staged by `scripts/setup` to
`/usr/libexec/operator-gnome-first-setup`). It walks Welcome → Account
(username / password / confirm) → Creating → Done, then exits. User
creation delegates to the shared provisioning engine via a sudoers rule
that lets the `gnome-initial-setup` user run it without a password, which
creates a **systemd-homed** user and registers it with AccountsService via
`Accounts.CacheUser`, so GDM stops running initial-setup and boots to the
login screen. When the wizard exits, the unit tells the whole user session
to exit at once, so GDM re-evaluates: a user now exists, and it boots to
the login screen. (gnome-session's graceful logout would otherwise hang
waiting on the compositor it just lost, stranding a blank screen for the
default stop timeout; the session manager's stop timeout is bounded as a
backstop.)

All the scaffolding lives in the operator-gnome component tree: the kiosk
session definition, the session-target drop-in requiring the
shell-initial-setup + wizard services, the wizard user unit (with the
immediate-exit stop), the bounded stop-timeout drop-in, the gnome-shell
session-mode config, the sysusers group, the sudoers rule, the wizard
binary, the three gschema overrides (login-screen logo, gnome-software
Flathub, wallpaper), and the wallpaper PNGs.

## Credential-driven provisioning

System credentials stay the source of truth for unattended first boot. The
shared `operator-provision.service` (shipped from `operator-core`, also
used by cosmic) runs the provisioning engine at sysinit
(`ConditionFirstBoot=yes`) before GDM starts:

- If the firstboot/passwd/ssh credential set is present, settings are
  applied and the admin user (a homed user) is created before GDM starts.
  GDM then sees existing accounts and boots straight to the login screen —
  the initial-setup wizard is never shown.
- Without credentials nothing is created, GDM sees no accounts and the
  initial-setup session (our wizard) takes over.

This is the same split as cosmic: *pretty when a human is present,
provisionable when they are not*, with both paths reading the same
credentials. See docs/install-flow.md and docs/auth.md.

## Recovery key

The GNOME profile has no terminal wizard, so LUKS recovery-key enrollment
is done on the console by the standalone
`operator-luks-recovery-enroll.service` (shared with cosmic). It runs at
sysinit before GDM, enrolls a recovery key if the root volume has none, and
shows it on the console.

## Building and testing

- `scripts/build` builds the image; `scripts/vnc` boots it with a virtio GPU
  so GDM/GNOME can start.
- First boot without credentials exercises the initial-setup session (our
  GTK wizard under mutter).
- With the example `Credentials=` block enabled, `operator-provision`
  creates the homed user before GDM and the machine boots straight to the
  login screen.
- Force toggles: `gnome.initial-setup=1|0` on the kernel command line
  forces the initial-setup session on or off.
- GDM's homed login + secure locking (home re-encrypted on suspend) come
  from the shipped GNOME natively.