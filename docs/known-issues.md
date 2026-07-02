# Known issues & their causes

## First-boot login hang (fixed)

**Symptom**: COSMIC greeter stays on "authenticating..." forever on first boot after image build. TTY login works. Reboot fixes it.

**Root cause**: systemd-homed bug #20619 — the first `pam_authenticate()` call drops the password before reaching `systemd-homework`. COSMIC greeter doesn't re-prompt on PAM failure (unlike `login` or GDM).

**Fix**: Retry `pam_systemd_home.so` in `cosmic-greeter` PAM config — sacrificial first call absorbs failure, second call succeeds. See `docs/auth.md`.

## Missing /etc config files (services failing at boot)

**Symptom**: Multiple services fail at boot — `chronyd`, `avahi-daemon`, `abrtd`, `rsyslog`, `sudo`, `shutdown`.

**Root cause**: The `/usr/lib/tmpfiles.d/etc.conf` is a **whitelist** of what gets symlinked from `/usr/share/factory/etc` into `/etc` at boot. The original list only covered the GNOME profile. Adding COSMIC and additional packages introduced config files not in the list.

**Fix**: Added missing entries to `mkosi.extra/usr/lib/tmpfiles.d/etc.conf`:
- `sudoers`, `sudo.conf`, `sudoers.d` — sudo and shutdown
- `polkit-1` — privileged operations
- `chrony.conf`, `chrony.d` — NTP
- `avahi` — mDNS
- `greetd` — COSMIC greeter
- `abrt`, `libreport` — crash reporting
- `rsyslog.conf`, `rsyslog.d` — syslog
- `gssproxy` — Kerberos
- `at.deny`, `sysconfig` — at scheduler

## Password hash algorithm (MD5 broken on Fedora 44)

**Symptom**: Every login attempt fails with "Password is incorrect" even though it's right.

**Root cause**: The `mkosi.credentials/home.create.particleos` file used MD5 crypt (`$1$` prefix). Fedora 44's libxcrypt drops support for MD5 hashes — `crypt()` returns NULL, so systemd-homed can never verify the password.

**Fix**: Changed to SHA512 (`$6$` prefix). Generate with `openssl passwd -6 particleos`.

## VNC black screen on `just vnc`

**Root cause**: `-vga virtio` provides a basic framebuffer. COSMIC needs DRM/KMS with a GPU device at `/dev/dri/card*`. It works because virtio-gpu exposes a DRM device (`card1`, `renderD128`). If it doesn't, check kernel modules and QEMU GPU args.

## `just distclean` was broken

**Root cause**: The justfile had `mkosi -f clean --all` but `--all` is not a valid flag for `mkosi clean`.

**Fix**: Changed to `mkosi -f clean && rm -rf mkosi.cache/`.

## SSH host key generation fails on first boot

**Root cause**: If `/etc/ssh/` is symlinked as a whole directory (via `L /etc/ssh` in etc.conf), sshd can't write host keys because the dir points to read-only `/usr`.

**Fix**: The etc.conf whitelist only symlinks individual files (`L /etc/ssh/ssh_config` etc.), leaving `/etc/ssh/` as a writable directory for host key generation.

## nohup / broken login causes

Attempted workarounds that were tried and discarded:
- `homed-prewarm.service` with `GetUserRecordJSON` — ran before firstboot, no user existed yet
- `homed-prewarm.service` with `ActivateHome` via busctl — busctl can't parse the response, activation silently fails
- `su particleos` as root — uses `pam_rootok.so`, bypasses password auth and never calls homed
- `login` from a systemd service — requires a real TTY
