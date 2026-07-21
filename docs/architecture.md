# Architecture

## Overview

Operator is a Fedora 44 image built with [mkosi](https://github.com/systemd/mkosi). It produces a bootable disk image with dm-verity signed `/usr`, LUKS-encrypted swap, and a COSMIC desktop.

## Build system

```
just build       → uv run mkosi -B -f          (full build)
just distclean   → uv run mkosi -f clean && rm -rf mkosi.cache/
just vm          → uv run mkosi vm              (serial console)
just vnc         → uv run mkosi vm --qemu-args='-vnc :0 -vga virtio'
just ssh         → uv run mkosi ssh             (vsock SSH)
```

Profiles are selected in `mkosi.local.conf`:
```
[Config]
Profiles=desktop,cosmic
```

## Profiles

| Profile | Location | Purpose |
|---------|----------|---------|
| `desktop` | `mkosi.profiles/desktop/` | Base desktop packages (pipewire, bluez, xdg-desktop-portal, NetworkManager) |
| `cosmic` | `mkosi.profiles/cosmic/` | COSMIC DE packages, greetd config, PAM, pulls `operator-first-setup-cosmic` RPM |

The `desktop` profile is required by `cosmic` (inherited).

## Image layout

- `/usr` — read-only, dm-verity signed (`usr=signed` in image policy)
- `/etc` — populated via `mkosi.finalize` and `systemd-tmpfiles` factory mechanism
- `/home` — systemd-homed managed, LUKS-encrypted per-user
- `/boot` — ESP with systemd-boot
- `swap` — LUKS-encrypted

## /etc handling (factory + tmpfiles)

The build flow for `/etc`:

1. **Package installation** — RPMs install config files into `/etc/`
2. **`mkosi.postinst.chroot`** — moves PAM configs to `/usr/lib/pam.d/`, runs authselect
3. **`mkosi.finalize`** — copies `/etc` → `/usr/share/factory/etc/`, creates `/usr/share/factory/usr` symlink
4. **Boot** — `systemd-tmpfiles` reads `/usr/lib/tmpfiles.d/etc.conf` and symlinks listed entries from factory into `/etc/`

The whitelist is at `mkosi.extra/usr/lib/tmpfiles.d/etc.conf`. Every service that needs config in `/etc` must have an entry here. Directories are NOT symlinked as a whole — only individual files and subdirectories — so dirs remain writable for runtime state (e.g. `/etc/ssh/` for host keys).

## Key files

| File | Purpose |
|------|---------|
| `mkosi.conf` | Main build config (distro, packages, credentials, kernel cmdline) |
| `mkosi.local.conf` | Local overrides (profiles) |
| `mkosi.finalize` | Post-build script — captures /etc into factory |
| `mkosi.postinst.chroot` | In-chroot post-install — authselect, PAM moves, branding |
| `mkosi.credentials/home.create.oper` | Homed user record JSON for the `oper` user |
| `mkosi.extra/usr/lib/tmpfiles.d/etc.conf` | Factory→/etc symlink whitelist |
| `mkosi.profiles/cosmic/mkosi.extra/etc/greetd/cosmic-greeter.toml` | Greetd config for COSMIC greeter |
| `mkosi.profiles/cosmic/mkosi.extra/etc/pam.d/cosmic-greeter` | PAM config for COSMIC greeter login |
| `mkosi.extra/usr/lib/systemd/system/operator-pcrlock-enroll.service` | First-boot TPM PCR policy binding |
| `mkosi.extra/usr/lib/systemd/system/operator-luks-recovery-enroll.service` | First-boot LUKS recovery key enrollment |
