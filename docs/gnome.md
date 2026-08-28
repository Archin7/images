# GNOME desktop integration

The `gnome` profile is Operator's second desktop environment, alongside
`cosmic`. It is built from Fedora's `@gnome-desktop` package group and uses
**GDM** as the display manager and **GNOME Initial Setup** as the first-boot
wizard.

## Packages

`mkosi.profiles/gnome/mkosi.conf` installs `@gnome-desktop` (which pulls in
`gdm`, `gnome-initial-setup`, `gnome-shell`, `gnome-session-wayland-session`,
`gnome-control-center`, `gnome-settings-daemon`, `gnome-software`, `nautilus`,
`ptyxis`, `yelp` and the GNOME app set). The heavyweight apps from the group's
default set (`gnome-boxes`, `gnome-classic-session`, `gnome-maps`,
`gnome-remote-desktop`, `gnome-user-share`, `gnome-weather`, `rygel`) are
removed via `RemovePackages=`, following the same lean-defaults policy as
cosmic.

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

## First boot: GNOME Initial Setup (new-user mode)

GDM itself decides whether to show initial setup or the login screen. On a
local display with **no user accounts**, GDM launches
`gnome-initial-setup` in a special "initial-setup" GNOME Shell session that
runs before any login. In this new-user mode GIS is Operator's GNOME
first-setup wizard: it walks through Language, Keyboard, Network, Privacy,
Timezone, Account, Password and Summary, and **creates the admin user** via
AccountsService (Administrator type, so the user lands in `wheel`).

Page selection is controlled by `vendor.conf`
(`components/operator-gnome/mkosi.extra/usr/share/gnome-initial-setup/vendor.conf`),
which mirrors Fedora's shipping config (`existing_user_only=language;keyboard`).
The Software page auto-skips because the `fedora-third-party` helper is not
installed.

## Credential-driven provisioning

System credentials stay the source of truth for unattended first boot. The
shared `operator-provision.service` (now shipped from `operator-core`, also
used by cosmic) runs `operator-provision run` at sysinit
(`ConditionFirstBoot=yes`) before GDM starts:

- If the `firstboot.*` / `passwd.*` / `ssh.authorized_keys.*` credentials are
  present, settings are applied and the admin user is created before GDM
  starts. GDM then sees existing accounts and boots straight to the login
  screen — the initial-setup wizard is never shown.
- Without credentials nothing is created, GDM sees no accounts and new-user
  mode takes over.

This is the same split as cosmic: *pretty when a human is present,
provisionable when they are not*, with both paths reading the same
credentials. See docs/install-flow.md and docs/auth.md.

## Recovery key

The GNOME profile has no terminal wizard, so LUKS recovery-key enrollment is
done on the console by the standalone `operator-luks-recovery-enroll.service`
(also moved to `operator-core`, shared with cosmic). It runs at sysinit before
GDM, enrolls a recovery key if the root volume has none, and shows it on the
console.

## No `wizard` bootstrap account

Unlike cosmic, the GNOME profile has no `wizard` fallback account
(`operator-create-wizard` is disabled and its unit is not even shipped).
GDM launches initial setup itself when there are no accounts, so a
well-known-password bootstrap account is both unnecessary and actively
harmful: GDM would count it as an existing user and skip initial setup.

## Building and testing

```conf
# mkosi.local.conf
[Config]
Profiles=desktop,gnome
```

- `scripts/build` builds the image; `scripts/vnc` boots it with a virtio GPU
  so GDM/GNOME can start.
- First boot without credentials in `mkosi.local.conf` exercises new-user
  mode (GIS).
- With the example `Credentials=` block enabled, `operator-provision` creates
  the user before GDM and the machine boots straight to the login screen.