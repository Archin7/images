# Architecture

## Overview

Operator is a Fedora 45 image built with
[mkosi](https://github.com/systemd/mkosi). It produces a bootable disk
image with dm-verity signed `/usr`, LUKS-encrypted swap, a dedicated
systemd-homed home partition on desktop-family profiles, and a default
Hyprland desktop running Noctalia.

## Build system

The build is driven by the root `Makefile` — see `README.md` and
`AGENTS.md` for the target list. The two you reach for most are `make
build` (build the image) and `make vm` / `make vnc` (boot it). `make
distclean` wipes build caches and the Rust target dirs. Recipes are bash and
the longer-lived programs live in `tools/`.

Production disk images are plain GPT images with no ISO 9660 layer. mkosi
28 would otherwise add an ISO 9660 descriptor and an El Torito boot catalog
to every disk image (its `ElTorito=auto` default), which a medium that has
no live mode and cannot install from read-only media has no use for, so the
base configuration pins that off. The live installer overrides it and is
the only CD/DVD-bootable artifact (see docs/live-install.md).

Profiles are selected in the untracked `mkosi.local.conf`
(`Profiles=desktop,shell`, etc.); start from `mkosi.local.conf.example`.

### Shared caches across worktrees

The repo is built from several git worktrees at once. Each checkout's
`mkosi.cache` is a symlink into `$XDG_CACHE_HOME/operator`, so every worktree
reuses one package cache instead of downloading and extracting its own copy.
`make init` creates the shared directory and links it into the checkout,
repoints a link left over from another XDG root, and adopts a populated local
cache into an empty shared location instead of throwing it away. Adoption
restores the write bit mkosi leaves on its directories before moving anything.
A populated shared cache always wins over a stale local one; differing
`mkosi.key`/`mkosi.crt` files stay an error and are never overwritten.

The shared package cache is also mounted into the build scripts as a
source at `/work/src/mkosi-cache`. The chroot cannot follow the worktree's
`mkosi.cache` symlink to its absolute host target, so this mount lets the
post-install Flatpak cache persist installed OSTree refs and finished
bundles in the same shared cache.

The tools tree (`mkosi.tools`) is deliberately per-worktree. mkosi builds it
itself, validates it against `mkosi.tools.manifest` (a tree without
`/etc/resolv.conf` is refused outright) and rebuilds it when the manifest is
stale or `-f` is passed. A shared copy therefore breaks: a pre-created empty
directory fails validation, and concurrent mkosi runs (a pytest boot runs
`mkosi vm`, which may rebuild) empty it for each other.

The shared cache also holds the `flock` that serialises builds. Two
worktrees' builds queue behind it while VMs, tests and editing stay
parallel. Adoption takes its own lock beside the cache root, so two
worktrees initialised at the same moment cannot swap or discard the cache the
other one just adopted: the loser keeps the shared cache and only drops its
own copy.

`make doctor` reports where the package cache resolves and whether the tools
tree is mkosi's own, and exits non-zero when the cache is private, so the
sharing cannot regress silently; `make init` fails the same way. Set
`OPERATOR_ALLOW_PRIVATE_CACHE=1` to accept a private cache deliberately. A
failed adoption leaves the local tree intact and makes no link, rather than
leaving a half-moved directory with the link inside it.

## Profiles

| Profile | Purpose |
|---------|---------|
| `desktop` | The base desktop profile: kernel/plymouth setup, GPU userspace
  (mesa), pipewire/bluez/portal plumbing, NetworkManager, the Flathub
  remote, and the `operator-desktop` component (home partition +
  systemd-homed). The `shell` profile builds on top of this one. |
| `shell` | Hyprland session with Noctalia: **the default desktop** (greetd +
  tuigreet, no full DE), layered on `desktop`. Noctalia comes from Fedora;
  Hyprland comes from a third-party COPR wired into the build sandbox only,
  see docs/shell.md. |
| `devel` | Dev builds: points the baked-in OTA transfers at the local dev
  update server instead of the production one, and stages the build
  signing cert in the image at `/usr/lib/operator/mkosi.crt`
  (production images ship no signing cert). |
| `debug` | Boots with an extra debug UKI profile: debug log level, journal
  forwarded to the console, and the debug-shell knobs. It is deliberately a
  profile of its own: a second `.profile` section makes the UKI impossible
  for `systemd-pcrlock` to describe, which drops PCR 11 (kernel boot) from
  the policy. Enable it only to debug a build, never for OTA testing. |
| `live` | The live installer image (`Operator-Live`): boots a live session
  (autologin `live` user) that flashes the baked production image to a disk
  via `operator-install`. The same image is also an ISO 9660/El Torito
  medium (`make iso`) that boots from CD/DVD as well as USB. Never enabled
  in production builds — see docs/live-install.md |

Profiles are additive: enabling `desktop,shell` merges both config trees.
The `desktop` profile is a prerequisite for `shell`.

The base image (every profile) carries the full kernel module tree and the
common `linux-firmware` blobs, so bare-metal installs get NIC/storage/
firmware support out of the box. What the `desktop` profile adds on top is
*graphics userspace* (mesa) and the vendor GPU/audio/WiFi firmware
subpackages.

## Components

Operator's own image content lives in self-contained **components** under
`components/`, each a directory whose `mkosi.extra/` overlay is applied
onto the image root by mkosi. The root `mkosi.conf` pulls in the
always-on components; profile components are included by the profile's
`mkosi.conf`.

- `operator-core` — base plumbing present on every profile: repart,
  tmpfiles, networking presets, bootloader config, the shared
  provisioning engine, local crash collection (`systemd-coredumpd`
  with a capped `coredump.conf.d` drop-in), and removal of the stock
  `systemd-firstboot` (the wizard replaces it everywhere). Also
  disables systemd-homed by default — it is a desktop-family feature
  re-enabled by `operator-desktop`.
- `operator-firstboot` — the terminal first-boot wizard (Rust), the only
  first-boot frontend.
- `operator-security` — TPM pcrlock first-boot policy enrollment and the
  udev rule that hides the system partitions.
- `operator-desktop` — desktop-family extras: the dedicated home partition
  repart file, systemd-homed enablement, the NetworkManager hostname
  policy, and first-boot activation of the default Flatpak apps (the
  offline Epiphany bundles baked in by the postinst and cached on the
  build host by upstream commit, so an unchanged Flathub is cheap).
- `operator-shell`: the default Hyprland + Noctalia session. It ships the
  greetd/tuigreet config, the homed-aware PAM service, the greeter preset, and
  the `/etc/skel` Hyprland config that autostarts Noctalia. It carries no
  Rust crate; the session is entirely packaged.
- `operator-sysupdate` — the production OTA config (sysupdate transfers
  pointing at the production update server).

A component is enabled simply by including its directory. `components/*/app`
holds the Rust crates; `make setup` builds them and stages the binaries
into the component trees.

The shared provisioning engine `operator-provision` lives in
`operator-core` (as the `provisioner/` crate) so the terminal wizard wraps
one implementation. It replaced the old `operator-create-user` shell
helper; see `docs/auth.md`.

`components/extctl` is **not** an overlay component — it is a git submodule
pointing at the standalone [extctl](https://github.com/OperatorProject/extctl)
repo. It ships as an RPM built by `make rpm` (which delegates to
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
  (re-enabled by the desktop-family preset) |
| `components/operator-core/mkosi.extra/usr/lib/systemd/coredump.conf.d/10-operator.conf` | Local coredump caps: external compressed storage, `MaxUse=2G` |
| `components/operator-desktop/mkosi.extra/usr/lib/repart.d/50-home.conf` | Dedicated home partition (desktop-family only) |
| `components/operator-desktop/mkosi.extra/usr/lib/systemd/system-preset/05-operator-desktop.preset` | Enables systemd-homed + default-flatpaks on
  desktop-family profiles |
| `components/operator-shell/mkosi.extra/etc/greetd/config.toml` | Greetd config for the shell profile |
| `components/operator-shell/mkosi.extra/etc/pam.d/operator-shell` | PAM service for greetd login (homed-aware) |
| `components/operator-security/mkosi.extra/usr/lib/systemd/system/operator-pcrlock-enroll.service` | First-boot TPM PCR policy binding |
| `components/operator-security/mkosi.extra/usr/lib/operator/operator-pcrlock-lock-uki.sh` | Describes the installed UKIs for the kernel PCR, on every measured boot and before an OTA reboot |
| `components/operator-firstboot/app/src/recovery.rs` | Recovery key
   enrollment shown in the terminal wizard |
| `initrd-extra/` | Initrd overlay (via `mkosi.initrd.conf` `ExtraTrees=`): the
   no-TPM disk passphrase service, its script, the root-device timeout
   lift, the cryptsetup credential mapping, and the initrd preset |