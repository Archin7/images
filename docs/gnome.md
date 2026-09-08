# GNOME desktop integration

The `gnome` profile is Operator's second desktop environment, alongside
`cosmic`. It installs GNOME's packages directly (no Fedora comps group) and
uses **GDM** as the display manager and Operator's own **GTK4/libadwaita
first-setup wizard** as the first-boot experience.

## Packages

`mkosi.profiles/gnome/mkosi.conf` installs the GNOME desktop as an explicit
package list instead of Fedora's `@gnome-desktop` comps group: `gdm`,
`gnome-shell`, `gnome-session-wayland-session`, `gnome-settings-daemon`,
`gnome-control-center`, `gnome-software`, `nautilus`, `ptyxis`, `yelp`,
`gnome-text-editor`, plus `dconf`, `gnome-backgrounds`, `gnome-bluetooth`,
`gnome-keyring`, `xdg-desktop-portal-gnome` and `adwaita-icon-theme`. Hard
deps (mutter, gjs, gnome-online-accounts, tracker/tinysparql) resolve
automatically.

Skipping the comps group keeps the desktop straight-up upstream: the Fedora
default app pile (calculator, calendar, maps, weather, …), the Fedora shell
extensions and `fedora-logos` branding are never installed. Extra apps come
from Flathub, following the same lean-defaults policy as cosmic.

**`gnome-initial-setup` is deliberately not installed.** GIS on GNOME 48
cannot create systemd-homed users (that landed in GIS 51 / Fedora 45), so it
is replaced by Operator's own wizard.

The `PackageKit` / dnf5 daemon stack is removed along with dnf5/rpm by
`mkosi.postinst.chroot` (see docs/branding-and-services.md), but
`gnome-software` is kept: without the dnf5 daemon backend it runs
Flatpak-only, which is exactly Operator's app model — the Flathub remote
set up by the desktop profile is the only software source.

## Display manager: GDM

GDM (the standard GNOME display manager) replaces greetd on this profile.

- **Enablement**: `enable gdm.service` in
  `components/operator-gnome/mkosi.extra/usr/lib/systemd/system-preset/00-operator-gnome.preset`.
  systemd applies preset policy automatically at first boot (PID1 runs
  `preset-all` when `/etc` is empty), so no factory/`/etc` dance is needed.
- **`/etc` handling**: `L? /etc/gdm` is already whitelisted in
  `components/operator-core/mkosi.extra/usr/lib/tmpfiles.d/etc.conf`, so the
  packaged `/etc/gdm/custom.conf` (and the whole directory) is factory-symlinked.
- GDM runs on VT1 and is Wayland-only on GNOME 50, matching the virtio-gpu
  setup used by `scripts/vnc`.
- **Login-screen branding**: Fedora's `gdm` package hard-requires
  `fedora-logos` and ships a gsettings override pointing the login screen at
  `/usr/share/pixmaps/fedora-gdm-logo.png`. operator-gnome replaces that
  override (`usr/share/glib-2.0/schemas/org.gnome.login-screen.gschema.override`)
  with the logo unset, and `mkosi.postinst.chroot` erases `fedora-logos`
  everywhere. The component overlays land before the postinst reruns
  `glib-compile-schemas`, so the override takes effect.

## Default wallpaper

The default desktop background is set via
`usr/share/glib-2.0/schemas/org.gnome.desktop.background.gschema.override`,
which replaces GNOME's default `adwaita-l`/`adwaita-d` `picture-uri` values
with Operator's own artwork:

- `picture-uri` → `operator-bg-1-light-mode.png` (used in the light theme)
- `picture-uri-dark` → `operator-bg-1-dark-mode.png` (used in the dark theme)
- `picture-options='zoom'` (unchanged from the upstream default), so a single
  2560×1440 image is scaled/cropped to fit any display — no per-resolution
  selection needed. GNOME's background schema has no resolution-based key; a
  single high-res image with zoom is the supported model.

The images live in `usr/share/backgrounds/operator/` (read-only `/usr`, so
no factory/`/etc` entry is needed). GDM's greeter reuses
`org.gnome.desktop.background` for its own default wallpaper, so the login
screen inherits the same artwork automatically; the `org.gnome.login-screen`
schema itself has no `picture-uri` key.

## First boot: the Operator GTK first-setup wizard

GDM itself decides whether to show initial setup or the login screen, via
`wants_initial_setup` in GDM's display code:

- no user accounts exist, **and**
- `/usr/share/gnome-session/sessions/gnome-initial-setup.session` exists
  (this exact filename is what GDM probes), **and**
- `gnome.initial-setup=` isn't forced off on the kernel command line.

When those hold, GDM runs the **initial-setup session**: a kiosk gnome-session
(`gnome-initial-setup.session` in the operator-gnome component) that starts
gnome-shell as the compositor (`--mode=initial-setup`) and the wizard as a
systemd user service (`gnome-initial-setup.service`). The session runs as
GDM's dynamically-allocated `gnome-initial-setup` user (a member of the
`gnome-initial-setup` group, created by the shipped sysusers.d snippet).

The wizard itself is `operator-gnome-first-setup`
(`components/operator-gnome/app/`, GTK4 + libadwaita, staged by
`scripts/setup` to `/usr/libexec/operator-gnome-first-setup`). It walks
Welcome → Account (username / password / confirm) → Creating → Done, then
exits. User creation delegates to the shared engine:

```
sudo /usr/lib/operator/operator-provision create-user <user> <password>
```

allowed by `/etc/sudoers.d/operator-gnome-first-setup` for the
`gnome-initial-setup` user, which creates a **systemd-homed** user (and
registers it with AccountsService via `Accounts.CacheUser`, so GDM stops
running initial-setup and boots to the login screen). When the
wizard exits, the unit tells the whole user session to exit at once
(`systemctl --user exit` in `ExecStopPost`), so GDM re-evaluates: a user now
exists, and it boots to the login screen. (gnome-session's graceful logout
would otherwise hang waiting on the compositor it just lost, stranding a
blank screen for the 45s `TimeoutStopSec`; the session manager's stop timeout
is bounded to 2s as a backstop — see its `.service.d` drop-in.)

All the scaffolding lives in `components/operator-gnome/mkosi.extra`:

| File | Purpose |
|------|---------|
| `usr/share/gnome-session/sessions/gnome-initial-setup.session` | Kiosk session definition; also GDM's trigger |
| `usr/lib/systemd/user/gnome-session@gnome-initial-setup.target.d/gnome-initial-setup.conf` | Session-target drop-in: requires the shell-initial-setup + wizard services (mirrors the one Fedora's gnome-initial-setup ships) |
| `usr/lib/systemd/user/gnome-initial-setup.service` | Runs the wizard; `ExecStopPost=systemctl --user exit` (tear the session down at once) |
| `usr/lib/systemd/user/gnome-session-manager@gnome-initial-setup.service.d/stop-timeout.conf` | Bounds the session manager's stop to 2s (its graceful logout can hang on the lost compositor) |
| `usr/share/gnome-shell/modes/initial-setup.json` | gnome-shell session-mode config |
| `usr/lib/sysusers.d/gnome-initial-setup.conf` | `gnome-initial-setup` group |
| `etc/sudoers.d/operator-gnome-first-setup` | NOPASSWD engine access for the wizard |
| `usr/libexec/operator-gnome-first-setup` | The wizard binary (staged by `scripts/setup`) |
| `usr/share/glib-2.0/schemas/org.gnome.login-screen.gschema.override` | Drops the Fedora GDM login-screen logo (replaces the one Fedora's gdm ships) |
| `usr/share/glib-2.0/schemas/org.gnome.software-fedora.gschema.override` | Points gnome-software at Flathub instead of Fedora's repos (replaces Fedora's override) |
| `usr/share/glib-2.0/schemas/org.gnome.desktop.background.gschema.override` | Sets the default wallpaper to the Operator background (replaces GNOME's default adwaita) |
| `usr/share/backgrounds/operator/` | Operator default wallpapers (light + dark 2560×1440 PNGs) |

## Credential-driven provisioning

System credentials stay the source of truth for unattended first boot. The
shared `operator-provision.service` (now shipped from `operator-core`, also
used by cosmic) runs `operator-provision run` at sysinit
(`ConditionFirstBoot=yes`) before GDM starts:

- If the `firstboot.*` / `passwd.*` / `ssh.authorized_keys.*` credentials are
  present, settings are applied and the admin user (a homed user) is created
  before GDM starts. GDM then sees existing accounts and boots straight to the
  login screen — the initial-setup wizard is never shown.
- Without credentials nothing is created, GDM sees no accounts and the
  initial-setup session (our wizard) takes over.

This is the same split as cosmic: *pretty when a human is present,
provisionable when they are not*, with both paths reading the same
credentials. See docs/install-flow.md and docs/auth.md.

## Recovery key

The GNOME profile has no terminal wizard, so LUKS recovery-key enrollment is
done on the console by the standalone `operator-luks-recovery-enroll.service`
(also moved to `operator-core`, shared with cosmic). It runs at sysinit before
GDM, enrolls a recovery key if the root volume has none, and shows it on the
console.

## Building and testing

```conf
# mkosi.local.conf
[Config]
Profiles=desktop,gnome
```

- `scripts/build` builds the image; `scripts/vnc` boots it with a virtio GPU
  so GDM/GNOME can start.
- First boot without credentials in `mkosi.local.conf` exercises the
  initial-setup session (our GTK wizard under mutter).
- With the example `Credentials=` block enabled, `operator-provision` creates
  the homed user before GDM and the machine boots straight to the login screen.
- Force toggles: `gnome.initial-setup=1|0` on the kernel command line forces
  the initial-setup session on or off.
- GDM's homed login + secure locking (home re-encrypted on suspend) come from
  GNOME 47+ natively.