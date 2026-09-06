# Architecture

## Overview

Operator is a Fedora 44 image built with
[mkosi](https://github.com/systemd/mkosi). It produces a bootable disk
image with dm-verity signed `/usr`, LUKS-encrypted swap, a dedicated
systemd-homed home partition on desktop-family profiles, and an optional
COSMIC or GNOME desktop.

## Build system

```
scripts/build      → uv run mkosi -B -f          (full build)
scripts/distclean  → uv run mkosi -f clean && rm -rf mkosi.cache/
scripts/vm         → uv run mkosi vm              (serial console)
scripts/vnc        → uv run mkosi vm --qemu-args='-vnc :0 -vga virtio'
scripts/ssh        → uv run mkosi ssh             (vsock SSH)
```

Profiles are selected in `mkosi.local.conf`:
```
[Config]
Profiles=desktop,cosmic
```

## Profiles

| Profile | Location | Purpose |
|---------|----------|---------|
| `desktop` | `mkosi.profiles/desktop/` | Base desktop packages (pipewire, bluez, xdg-desktop-portal, NetworkManager, Flathub remote) |
| `cosmic` | `mkosi.profiles/cosmic/` | COSMIC DE packages (experimental); includes `components/operator-cosmic` |
| `gnome` | `mkosi.profiles/gnome/` | GNOME DE packages (the supported desktop); includes `components/operator-gnome` |
| `devel` | `mkosi.profiles/devel/` | Dev build profile: points OTA updates at the local dev server |
| `server` | `mkosi.profiles/server/` | Server variant marker: no DE extras beyond the base image |
| `live` | `mkosi.profiles/live/` | Live installer image (`Operator-Live`): boots a live session (autologin `live` user) that flashes the baked production `.raw` to a disk via `operator-install`. Never enabled in production builds — see docs/live-install.md |

The `desktop` profile is required by `cosmic` and `gnome` (inherited).

## Components

Operator's own image content lives in self-contained **components** under
`components/`, each a directory whose `mkosi.extra/` overlay is applied
onto the image root by mkosi. The root `mkosi.conf` pulls in the
always-on components via `Include=`; profile components are included by
the profile's `mkosi.conf`.

```
components/
  operator-core/       # base plumbing: repart.d, tmpfiles, network, presets,
                       #   bootloader, provisioning engine, the shared
                       #   credential-provisioning + console LUKS recovery-key
                       #   units, the ungated systemd-firstboot removal, and
                       #   the systemd-homed-disable preset (10-operator-core.preset)
                       #   — homed is a desktop-family feature, see
                       #   operator-desktop
  operator-firstboot/  # terminal first-boot wizard (Rust, desktop/server)
                       #   replaces systemd-firstboot + LUKS recovery-key
                       #   enrollment; excluded from cosmic and gnome via
                       #   [Match] Profile=!cosmic,!gnome
  operator-security/   # pcrlock + part-hiding udev rule
  operator-desktop/    # desktop profile extras: the dedicated home partition
                       #   (50-home.conf), systemd-homed enablement
                       #   (05-operator-desktop.preset), NetworkManager,
                       #   network-online-mask, and the first-boot activation
                       #   of the default flatpak apps (operator-default-flatpaks
                       #   — installs the Epiphany browser offline from bundles
                       #   baked into the image by the postinst)
  operator-cosmic/     # COSMIC DE first-setup wizard (app/ crate + greetd/pam/
                       #   sudoers tree)
  operator-gnome/      # GNOME DE integration: GDM + a GTK4/libadwaita
                       #   first-setup wizard replacing gnome-initial-setup
                       #   (creates systemd-homed users), the initial-setup
                       #   session scaffolding GDM launches it through
  operator-sysupdate/  # OTA: prod sysupdate.d transfers
```

A component is enabled simply by including its directory; mkosi
auto-detects the `mkosi.extra` overlay. Profile-gated components use a
`[Match]` section in their `mkosi.conf` (e.g. `Profile=!cosmic` +
`Profile=!gnome` to exclude a component from the DE profiles).
`components/*/app` holds the Rust crates; `scripts/setup` builds them and
stages the binaries into the component's `mkosi.extra/usr/lib/operator/`.
The shared provisioning engine `operator-provision`
(`components/operator-core/provisioner/`) lives in operator-core so both
wizards and the DE-profile credential-provisioning unit wrap one
implementation. It replaces the old `operator-create-user` shell helper;
see `docs/auth.md` for how the first-boot consumers call it.

`components/extctl` is **not** an overlay component — it is a git submodule
pointing at the standalone [extctl](https://github.com/OperatorProject/extctl)
repo. Rather than a `mkosi.extra` overlay, it ships as an RPM built by
`scripts/build-rpm` (which delegates to the submodule's own build) and
staged into `mkosi.packages/`, then installed into the image via
`Packages=extctl` before dnf/rpm are stripped. Its `app/` is still linted
by `scripts/lint`. Like all submodules, it must be checked out with
`git submodule update --init --recursive`.

## Image layout

- `/usr` — read-only, dm-verity signed (`usr=signed` in image policy)
- `/etc` — populated via `mkosi.finalize` and `systemd-tmpfiles` factory mechanism
- `/home` — dedicated `home` partition (btrfs, created by first-boot repart)
  on desktop-family profiles; managed by systemd-homed (per-user LUKS homes)
- `/boot` — ESP with systemd-boot
- `swap` — LUKS-encrypted

## /etc handling (factory + tmpfiles)

The build flow for `/etc`:

1. **Package installation** — RPMs install config files into `/etc/`
2. **`mkosi.postinst.chroot`** — moves PAM configs to `/usr/lib/pam.d/`, runs authselect
3. **`mkosi.finalize`** — copies `/etc` → `/usr/share/factory/etc/`, creates `/usr/share/factory/usr` symlink
4. **Boot** — `systemd-tmpfiles` reads `/usr/lib/tmpfiles.d/etc.conf` and symlinks listed entries from factory into `/etc/`

The whitelist is at `components/operator-core/mkosi.extra/usr/lib/tmpfiles.d/etc.conf`. Every service that needs config in `/etc` must have an entry here. Directories are NOT symlinked as a whole — only individual files and subdirectories — so dirs remain writable for runtime state (e.g. `/etc/ssh/` for host keys).

## Key files

See also [Branding, package manager, and firewall](branding-and-services.md)
for how the image is de-branded and why dnf/rpm are removed.

| File | Purpose |
|------|---------|
| `mkosi.conf` | Main build config (distro, packages, credentials, kernel cmdline, `Include=` components) |
| `mkosi.local.conf` | Local overrides (profiles) |
| `mkosi.finalize` | Post-build script — captures /etc into factory |
| `mkosi.postinst.chroot` | In-chroot post-install — authselect (with-systemd-homed), PAM moves, branding |
| `components/operator-core/mkosi.extra/usr/lib/tmpfiles.d/etc.conf` | Factory→/etc symlink whitelist |
| `components/operator-core/mkosi.extra/usr/lib/systemd/system-preset/10-operator-core.preset` | Disables systemd-homed everywhere (server stays classic passwd) |
| `components/operator-desktop/mkosi.extra/usr/lib/repart.d/50-home.conf` | Dedicated home partition (desktop-family only) |
| `components/operator-desktop/mkosi.extra/usr/lib/systemd/system-preset/05-operator-desktop.preset` | Enables systemd-homed on desktop-family profiles |
| `components/operator-cosmic/mkosi.extra/etc/greetd/cosmic-greeter.toml` | Greetd config for COSMIC greeter |
| `components/operator-cosmic/mkosi.extra/etc/pam.d/cosmic-greeter` | PAM config for COSMIC greeter login (homed-aware) |
| `components/operator-gnome/mkosi.extra/usr/lib/systemd/user/gnome-initial-setup.service` | User unit running the GTK first-setup wizard in GDM's initial-setup session |
| `components/operator-gnome/mkosi.extra/usr/share/gnome-session/sessions/gnome-initial-setup.session` | GDM's trigger for the initial-setup session (must keep this name) |
| `components/operator-gnome/mkosi.extra/usr/lib/systemd/system-preset/00-operator-gnome.preset` | GNOME profile service enablement (gdm, operator-provision, recovery-enroll) |
| `components/operator-security/mkosi.extra/usr/lib/systemd/system/operator-pcrlock-enroll.service` | First-boot TPM PCR policy binding |
| `components/operator-core/mkosi.extra/usr/lib/systemd/system/operator-provision.service` | Sysinit credential-provisioning (cosmic + gnome DE profiles) |
| `components/operator-core/mkosi.extra/usr/bin/operator-luks-recovery-enroll` + `operator-luks-recovery-enroll.service` | Console LUKS recovery-key enrollment (cosmic + gnome; the terminal wizard folds this in on base profiles) |
| `components/operator-firstboot/app/src/recovery.rs` | Recovery key enrollment shown in the terminal wizard (non-DE profiles) |
