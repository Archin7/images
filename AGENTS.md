# AGENTS.md

## Build
- `just build` — builds the image via `uv run mkosi -B -f`
- `just distclean` — cleans build artifacts and cache (`uv run mkosi -f clean && rm -rf mkosi.cache/`)
- `just vm` — boots via serial console
- `just vnc` — boots with VNC on `:0` using `-vga virtio`
- `just ssh` — SSH into running VM (mkosi ssh via vsock)

## Image config
- Base: Fedora 44, x86-64, with profiles `desktop` + `cosmic` (`mkosi.local.conf`)
- User: `particleos` with systemd-homed (LUKS-encrypted home)
  - Password: `particleos` (set via `passwd.plaintext-password.particleos` in `mkosi.conf`)
  - User record JSON: `mkosi.credentials/home.create.particleos` — MUST use SHA512 hash (MD5 not supported by Fedora 44 libxcrypt)
- Display manager: COSMIC greeter via greetd, config at `mkosi.profiles/cosmic/mkosi.extra/etc/greetd/cosmic-greeter.toml`
- COSMIC greeter PAM: `mkosi.profiles/cosmic/mkosi.extra/etc/pam.d/cosmic-greeter`

## /etc handling
- `mkosi.finalize` copies /etc to /usr/share/factory/etc at build time
- `mkosi.extra/usr/lib/tmpfiles.d/etc.conf` whitelists what gets symlinked from factory to /etc at boot
- Entries MUST be added here for any service that needs config in /etc (sudo, polkit, chrony, avahi, greetd, etc.)
- Directories ARE NOT symlinked (only individual files/dirs via `L` entries) — keeps dirs writable for runtime state

## Known issues

### First-boot login hangs ("authenticating..." forever)
- **Only affects COSMIC greeter on first boot**. TTY login works fine.
- Rebooting resolves it (user record cached in homed memory).
- Root cause: systemd#20619 — first PAM activation attempt via greetd fails; greeter hangs instead of re-prompting.
- The gnome-keyring PAM module in the greeter's PAM stack may be a factor.
- `homed-prewarm.service` attempts to work around this but hasn't been verified functional.

### Missing config files (/etc)
- RPM config files in /etc are not automatically available — must be added to `etc.conf` whitelist.
- Common missing entries: sudoers, polkit-1, chrony.conf, avahi, rsyslog.conf, gssproxy, atd.

### VNC black screen
- `just vnc` uses `-vga virtio` which gives basic framebuffer. COSMIC (Wayland) needs GPU with DRM/KMS.
- Use `-device virtio-gpu-gl-pci` for 3D acceleration if needed.

### just distclean was broken
- Original justfile used `--all` flag which doesn't exist for `mkosi clean`. Fixed.
