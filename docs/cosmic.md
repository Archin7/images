# COSMIC desktop integration

## Greeter (login screen)

COSMIC uses **greetd** as the greeter daemon, not GDM or SDDM.

### Config

`components/operator-cosmic/mkosi.extra/etc/greetd/cosmic-greeter.toml`:
```toml
[terminal]
vt = "1"

[general]
service = "cosmic-greeter"

[default_session]
command = "/usr/lib/operator/operator-greeter-wrapper"
user = "cosmic-greeter"
```

- Runs on VT 1
- PAM service name: `cosmic-greeter`
- Greeter runs as `cosmic-greeter` user (UID 992)
- Session command: `/usr/lib/operator/operator-greeter-wrapper`, which routes
  between the first-setup wizard and `cosmic-greeter` (see below)

### PAM config

`components/operator-cosmic/mkosi.extra/etc/pam.d/cosmic-greeter`:
```
auth       include     system-auth
auth       include     postlogin

account    include     system-auth

password   include     system-auth

session    required    pam_selinux.so close
session    required    pam_loginuid.so
session    required    pam_selinux.so open
session    optional    pam_keyinit.so force revoke
session    required    pam_namespace.so
session    include     system-auth
session    include     postlogin
```

Key details:
- `pam_gnome_keyring.so` and `pam_kwallet*` modules have been **removed**
  from both auth and session stacks — these are for user sessions, not the
  login screen
- Standard classic passwd authentication via `pam_unix.so` in
  `system-auth` (see `docs/auth.md`)

### Overlay note

The `cosmic-greeter` RPM ships its own PAM config and greetd TOML, but mkosi's `/etc` factory mechanism (see `docs/architecture.md`) requires these files to be explicitly whitelisted in `etc.conf` or placed in an overlay tree. The RPM-installed versions get moved by `mkosi.postinst.chroot` (PAM files) or are inaccessible (greetd TOML). Both are provided via the `components/operator-cosmic/mkosi.extra/` tree instead.

## First boot

greetd's default session command is
`/usr/lib/operator/operator-greeter-wrapper`, which counts real
(non-wizard, uid in `[1000, 60000)`) accounts via NSS: none -> run the
graphical wizard (`operator-first-setup`) inside cosmic-comp; users exist ->
start `cosmic-greeter`.

Before greetd, `operator-provision.service` runs
`operator-provision run` (ConditionFirstBoot=yes). If provisioning
credentials were supplied, it creates the admin user from them, so the
wrapper finds a home dir and the machine boots straight into the
greeter. Without credentials nothing is created and the graphical wizard
handles first setup.

## Missing packages

The `@cosmic-desktop-environment` package group is included in
`mkosi.profiles/cosmic/mkosi.conf`. Extra fonts (Inter) are added there,
while heavyweight apps pulled in by the group (`firefox`, `thunderbird`,
`libreoffice`, `rhythmbox`, `okular`, `nheko`) are explicitly removed via
`RemovePackages=`.

The COSMIC session consists of many separate processes:
- `cosmic-comp` — Wayland compositor
- `cosmic-panel` — top bar / dock
- `cosmic-launcher` — app launcher
- `cosmic-applets` — system tray applets
- `cosmic-session` — session manager (systemd user target)

If any of these fail to start, the desktop appears as just the compositor with no UI elements. Check `systemctl --user --failed`.

## VNC / display

`scripts/vnc` uses `-vga virtio` which provides a basic virtio-gpu framebuffer. COSMIC is a Wayland compositor and needs a DRM/KMS-capable GPU. It works with `-vga virtio` because virtio-gpu exposes `/dev/dri/card1` and `/dev/dri/renderD128`.

For 3D acceleration, use `-device virtio-gpu-gl-pci` instead.
