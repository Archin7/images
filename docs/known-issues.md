# Known issues & their causes

## Missing /etc config files (services failing at boot)

**Symptom**: Multiple services fail at boot — `chronyd`, `avahi-daemon`,
`abrtd`, `rsyslog`, `sudo`, `shutdown`.

**Root cause**: The `/usr/lib/tmpfiles.d/etc.conf` is a **whitelist** of
what gets symlinked from `/usr/share/factory/etc` into `/etc` at boot.
The original list only covered the GNOME profile. Adding COSMIC and
additional packages introduced config files not in the list.

**Fix**: Added missing entries to
`components/operator-core/mkosi.extra/usr/lib/tmpfiles.d/etc.conf`:
- `sudoers`, `sudo.conf`, `sudoers.d` — sudo and shutdown
- `polkit-1` — privileged operations
- `chrony.conf`, `chrony.d` — NTP
- `avahi` — mDNS
- `greetd` — COSMIC greeter
- `abrt`, `libreport` — crash reporting
- `rsyslog.conf`, `rsyslog.d` — syslog
- `gssproxy` — Kerberos
- `at.deny`, `sysconfig` — at scheduler

## VNC black screen on `scripts/vnc`

**Root cause**: `-vga virtio` provides a basic framebuffer. COSMIC needs
DRM/KMS with a GPU device at `/dev/dri/card*`. It works because
virtio-gpu exposes a DRM device (`card1`, `renderD128`). If it doesn't,
check kernel modules and QEMU GPU args.

## `scripts/distclean` was broken

**Root cause**: The old justfile had `mkosi -f clean --all` but `--all` is
not a valid flag for `mkosi clean`.

**Fix**: Changed to `mkosi -f clean && rm -rf mkosi.cache/`.

## SSH host key generation fails on first boot

**Root cause**: If `/etc/ssh/` is symlinked as a whole directory (via `L
/etc/ssh` in etc.conf), sshd can't write host keys because the dir points
to read-only `/usr`.

**Fix**: The etc.conf whitelist only symlinks individual files (`L
/etc/ssh/ssh_config` etc.), leaving `/etc/ssh/` as a writable directory
for host key generation.

## Pcrlock boot chicken-and-egg (fixed)

`systemd-repart` with `Encrypt=tpm2` creates a LUKS token with
`tpm2-pcrlock: true` regardless of `SignExpectedPcr`. On the installed
system's first boot, `systemd-cryptsetup` requires a pcrlock policy to
unlock the volume, but `systemd-pcrlock-make-policy.service` is `preset:
disabled` and never runs. No policy -> no unlock -> emergency.

**Fix**:
1. `operator-pcrlock-enroll.service`: enabled
   `systemd-pcrlock-make-policy` via `Wants=` so the policy is generated
   on first boot. The service copies the policy, re-enrolls LUKS volumes
   with `systemd-cryptenroll --tpm2-public-key=`, then cleans up
   temporary policy files *after* enrollment (previously deleted them
   before, breaking TPM2 auth).
2. `SignExpectedPcr=no` in `mkosi.conf`: no per-volume pcrlock policy
   embedded in the UKI at build time. The policy is generated dynamically
   on first boot instead.
3. `systemd-cryptenroll` calls redirect stdin from `/dev/null` to avoid
   spurious passphrase prompts if TPM2 auth fails.

## Password auth in COSMIC greeter

First-boot COSMIC greeter login goes through `pam_systemd_home.so` (homed
users). The sacrificial auth call in the `cosmic-greeter` PAM absorbs
systemd#20619 (first PAM prompt dropping the password) and the account phase
uses `pam_permit.so` because greetd's IPC conversation can't handle a
password prompt there. See docs/auth.md for the full stack.
