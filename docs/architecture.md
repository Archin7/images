# Architecture

## Overview

Operator is a Fedora 44 image built with
[mkosi](https://github.com/systemd/mkosi). It produces a bootable disk
image with dm-verity signed `/usr`, LUKS-encrypted swap, a dedicated
systemd-homed home partition on desktop-family profiles, a default Hyprland
desktop (with optional COSMIC or GNOME alternatives), and a server variant
that is a container host (see docs/server.md).

## Build system

The build is driven by the plain bash recipes in `scripts/` — see
`README.md` and `AGENTS.md` for the one-line description of each. The two
you reach for most are `scripts/build` (build the image) and `scripts/vm`
/ `scripts/vnc` (boot it). `scripts/distclean` wipes build caches and the
Rust target dirs. There is no task runner; recipes are plain scripts and
everything flows through `"$@"`.

Profiles are selected in the untracked `mkosi.local.conf`
(`Profiles=desktop,gnome`, etc.); start from `mkosi.local.conf.example`.

## Profiles

| Profile | Purpose |
|---------|---------|
| `desktop` | The base desktop profile: kernel/plymouth setup, GPU userspace
  (mesa), pipewire/bluez/portal plumbing, NetworkManager, the Flathub
  remote, and the `operator-desktop` component (home partition +
  systemd-homed). The DE profiles build on top of this one. |
| `cosmic` | COSMIC DE packages and the COSMIC first-setup wizard
  (experimental). |
| `gnome` | GNOME DE packages and the GNOME first-setup wizard (an
  alternative to the default desktop). |
| `shell` | Hyprland session — **the default desktop** (greetd + tuigreet,
  no full DE), layered on `desktop`. Hyprland comes from a third-party COPR
  wired into the build sandbox only — see docs/shell.md. |
| `devel` | Dev builds: points the baked-in OTA transfers at the local dev
  update server instead of the production one. |
| `server` | The server variant: an image-based container host. Adds podman
  (with docker-CLI compat), a firewall on by default (public zone: ssh, http,
  https), and the `operator-server` component. Classic passwd users, no home
  partition, systemd-networkd. See docs/server.md. |
| `live` | The live installer image (`Operator-Live`): boots a live session
  (autologin `live` user) that flashes the baked production image to a disk
  via `operator-install`. Never enabled in production builds — see
  docs/live-install.md |

Profiles are additive: enabling `desktop,gnome` merges both config trees.
The `desktop` profile is a prerequisite for `cosmic`, `gnome` and `shell`.

The base image (every profile, including `server`) carries the full kernel
module tree and the common `linux-firmware` blobs, so bare-metal installs
get NIC/storage/firmware support out of the box. What the `desktop` profile
adds on top is *graphics userspace* (mesa) and the vendor GPU/audio/WiFi
firmware subpackages, which a headless server does not need.

## Components

Operator's own image content lives in self-contained **components** under
`components/`, each a directory whose `mkosi.extra/` overlay is applied
onto the image root by mkosi. The root `mkosi.conf` pulls in the
always-on components; profile components are included by the profile's
`mkosi.conf`.

- `operator-core` — base plumbing present on every profile: repart,
  tmpfiles, networking presets, bootloader config, the shared
  provisioning engine and its units, console LUKS recovery-key
  enrollment, and removal of the stock `systemd-firstboot` (the wizards
  replace it everywhere). Also disables systemd-homed by default — it is a
  desktop-family feature re-enabled by `operator-desktop`.
- `operator-firstboot` — the terminal first-boot wizard (Rust). Used on
  non-DE profiles; gated off wholesale on the cosmic and gnome profiles,
  which have their own graphical first boot.
- `operator-security` — TPM pcrlock first-boot policy enrollment and the
  udev rule that hides the system partitions.
- `operator-desktop` — desktop-family extras: the dedicated home partition
  repart file, systemd-homed enablement, the NetworkManager hostname
  policy, and first-boot activation of the default Flatpak apps (the
  offline Epiphany bundles baked in by the postinst and cached on the
  build host by upstream commit, so an unchanged Flathub is cheap).
- `operator-server` — server extras: the preset that turns firewalld on and
  enables `podman.socket`, the firewalld default zone (opens http/https),
  and the tmpfiles that create the writable subuid/subgid and
  `/etc/containers` runtime state.
- `operator-cosmic` — COSMIC first-setup wizard and the greetd/PAM/sudoers
  integration tree.
- `operator-gnome` — GNOME integration: GDM plus a GTK4/libadwaita
  first-setup wizard that GDM launches through its initial-setup session
  (creates systemd-homed users).
- `operator-shell` — the default Hyprland session: the greetd/tuigreet
  config, the homed-aware PAM service, the greeter preset, and the
  `/etc/skel` Hyprland/waybar defaults. It carries no Rust crate — the
  session is entirely packaged.
- `operator-sysupdate` — the production OTA config (sysupdate transfers
  pointing at the production update server).

A component is enabled simply by including its directory. Profile-gated
components carry a `[Match]` gate in their own `mkosi.conf` (e.g. the
terminal wizard is excluded from the DE profiles). `components/*/app`
holds the Rust crates; `scripts/setup` builds them and stages the binaries
into the component trees.

The shared provisioning engine `operator-provision` lives in
`operator-core` (as the `provisioner/` crate) so every first-boot consumer
— both graphical wizards and the DE profiles' credential-provisioning unit
— wrap one implementation. It replaced the old `operator-create-user`
shell helper; see `docs/auth.md`.

`components/extctl` is **not** an overlay component — it is a git submodule
pointing at the standalone [extctl](https://github.com/OperatorProject/extctl)
repo. It ships as an RPM built by `scripts/build-rpm` (which delegates to
the submodule's own build), staged into `mkosi.packages/`, and installed
into the image via `Packages=extctl` before dnf/rpm are stripped. Like all
submodules, it must be checked out with
`git submodule update --init --recursive`.

## Image layout

- `/usr` — read-only, dm-verity signed
- `/etc` — populated via `mkosi.finalize` + the systemd-tmpfiles factory
  mechanism (see below)
- `/home` — dedicated home partition (btrfs, created by first-boot repart)
  on desktop-family profiles; managed by systemd-homed (per-user LUKS
  homes)
- `/boot` — ESP with systemd-boot
- `swap` — LUKS-encrypted

## /etc handling (factory + tmpfiles)

The build flow for `/etc`:

1. **Package installation** — RPMs install config files into `/etc/`
2. **Postinst** — moves the PAM tree to `/usr/lib/pam.d/`, runs
   authselect, strips the package manager and other build-time-only state
3. **Finalize** — captures `/etc` into `/usr/share/factory/etc/` (the
   factory) and symlinks `/usr/share/factory/usr` → `/usr`
4. **Boot** — systemd-tmpfiles reads
   `components/operator-core/mkosi.extra/usr/lib/tmpfiles.d/etc.conf` and
   symlinks each whitelisted path from the factory into `/etc/`

The whitelist is the source of truth for what reaches `/etc` at runtime.
Every service that needs config in `/etc` must have an entry here.
Directories are NOT symlinked as a whole — only individual files and
subdirectories — so dirs remain writable for runtime state (e.g.
`/etc/ssh/` for host keys).

## Key files

See also [Branding, package manager, and firewall](branding-and-services.md)
for how the image is de-branded and why dnf/rpm are removed.

| File | Purpose |
|------|---------|
| `mkosi.conf` | Main build config: distro/release, packages, kernel
  cmdline, credentials plumbing, always-on `Include=` components |
| `mkosi.local.conf` | Local overrides (profiles) |
| `mkosi.finalize` | Captures `/etc` into the factory |
| `mkosi.postinst.chroot` | In-chroot post-install: authselect
  (`with-systemd-homed`), PAM move, package-manager strip, branding,
  default-flatpak bundle packing (cached on the build host) |
| `components/operator-core/mkosi.extra/usr/lib/tmpfiles.d/etc.conf` | The
  factory→`/etc` symlink whitelist |
| `components/operator-core/mkosi.extra/usr/lib/systemd/system-preset/10-operator-core.preset` | Base service enablement; disables systemd-homed
  (server stays classic passwd) |
| `components/operator-desktop/mkosi.extra/usr/lib/repart.d/50-home.conf` | Dedicated home partition (desktop-family only) |
| `components/operator-desktop/mkosi.extra/usr/lib/systemd/system-preset/05-operator-desktop.preset` | Enables systemd-homed + default-flatpaks on
  desktop-family profiles |
| `components/operator-cosmic/mkosi.extra/etc/greetd/cosmic-greeter.toml` | Greetd config for the COSMIC greeter |
| `components/operator-cosmic/mkosi.extra/etc/pam.d/cosmic-greeter` | PAM service for COSMIC greeter login (homed-aware) |
| `components/operator-gnome/mkosi.extra/usr/share/gnome-session/sessions/gnome-initial-setup.session` | GDM's trigger for the initial-setup session
  (must keep this name) |
| `components/operator-gnome/mkosi.extra/usr/lib/systemd/system-preset/00-operator-gnome.preset` | GNOME profile service enablement (gdm,
  operator-provision, recovery-enroll) |
| `components/operator-security/mkosi.extra/usr/lib/systemd/system/operator-pcrlock-enroll.service` | First-boot TPM PCR policy binding |
| `components/operator-core/mkosi.extra/usr/lib/systemd/system/operator-provision.service` | Sysinit credential-provisioning (cosmic + gnome) |
| `components/operator-core/mkosi.extra/usr/bin/operator-luks-recovery-enroll` + its unit | Console LUKS recovery-key enrollment (cosmic + gnome; the
  terminal wizard folds this in on base profiles) |
| `components/operator-firstboot/app/src/recovery.rs` | Recovery key
  enrollment shown in the terminal wizard (non-DE profiles) |