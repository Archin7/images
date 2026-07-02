# COSMIC desktop integration

## Greeter (login screen)

COSMIC uses **greetd** as the greeter daemon, not GDM or SDDM.

### Config

`mkosi.profiles/cosmic/mkosi.extra/etc/greetd/cosmic-greeter.toml`:
```toml
[terminal]
vt = "1"

[general]
service = "cosmic-greeter"

[default_session]
command = "cosmic-greeter-start"
user = "cosmic-greeter"
```

- Runs on VT 1
- PAM service name: `cosmic-greeter`
- Greeter runs as `cosmic-greeter` user (UID 992)
- Session command: `cosmic-greeter-start` (launches cosmic-comp as the greeter UI)

### PAM config

`mkosi.profiles/cosmic/mkosi.extra/etc/pam.d/cosmic-greeter`:
```
auth [default=ignore] pam_systemd_home.so   ← absorbs systemd#20619 failure
auth substack system-auth                    ← real authentication
auth include postlogin

account required pam_sepermit.so
account required pam_nologin.so
account include system-auth

password include system-auth

session required pam_selinux.so close
session required pam_loginuid.so
session required pam_selinux.so open
session optional pam_keyinit.so force revoke
session required pam_namespace.so
session include system-auth
session include postlogin
```

Key details:
- `pam_gnome_keyring.so` and `pam_kwallet*` modules have been **removed** from both auth and session stacks — these are for user sessions, not the login screen
- The sacrificial `pam_systemd_home.so` call before `system-auth` subsstack is the systemd#20619 workaround (see `docs/auth.md`)

### RPM issue

The `cosmic-greeter` RPM ships its own PAM config and greetd TOML, but mkosi's `/etc` factory mechanism (see `docs/architecture.md`) requires these files to be explicitly whitelisted in `etc.conf` or placed in `mkosi.extra/`. The RPM-installed versions get moved by `mkosi.postinst.chroot` (PAM files) or are inaccessible (greetd TOML). Both are provided via the cosmic profile's `mkosi.extra/` tree instead.

## Missing packages

The `@cosmic-desktop-environment` package group is included in `mkosi.profiles/cosmic/mkosi.conf`. Additional packages (`firefox`, fonts) are added there too.

The COSMIC session consists of many separate processes:
- `cosmic-comp` — Wayland compositor
- `cosmic-panel` — top bar / dock
- `cosmic-launcher` — app launcher
- `cosmic-applets` — system tray applets
- `cosmic-session` — session manager (systemd user target)

If any of these fail to start, the desktop appears as just the compositor with no UI elements. Check `systemctl --user --failed`.

## VNC / display

`just vnc` uses `-vga virtio` which provides a basic virtio-gpu framebuffer. COSMIC is a Wayland compositor and needs a DRM/KMS-capable GPU. It works with `-vga virtio` because virtio-gpu exposes `/dev/dri/card1` and `/dev/dri/renderD128`.

For 3D acceleration, use `-device virtio-gpu-gl-pci` instead.
