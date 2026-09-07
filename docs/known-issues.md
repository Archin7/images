# Known issues & their causes

## `operator-install` result demands a recovery key on first boot

**Symptom**: After `operator-install`, the target boots into emergency mode
asking "Please enter recovery key for disk Operator-root".

**Root cause**: The payload `.raw` was a **used/grown** image — it had been
booted before (e.g. in a VM), so its root/swap partitions already exist with
LUKS tokens bound to *that* machine's (or that VM's swtpm's) TPM. When that
image is flashed elsewhere, the target's TPM cannot unseal the pre-existing
tokens, and there is no recovery key yet (the first boot that would have
generated one already happened on the original machine).

**Fix**: Always flash a **pristine** production `.raw` (ESP + /usr + verity
only — no root/swap/home). `scripts/build` produces pristine images;
`scripts/build-live` now verifies the staged payload and refuses a grown
image. See docs/live-install.md.

**Discriminator**: check the payload's partition table —
`sfdisk -l <payload>.raw` showing `Linux root`/`swap`/`home` partitions means
it is used. A pristine image shows only ESP + /usr + verity (+ B-slot
placeholders).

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

## `systemctl suspend` hangs the VM and won't wake

**Symptom**: After running `systemctl suspend` in the VM, the guest stops
responding to input, and QEMU's `system_wakeup` reports `guest is not in
suspended state`. The VM must be rebooted (Ctrl-A x).

**Root cause**: mkosi launches QEMU with `-global ICH9-LPC.disable_s3=1`
when secure-boot firmware is in use (vendor/mkosi/mkosi/qemu.py). The X64
build of OVMF cannot do S3 suspend/resume and SMM (required by secure boot)
at the same time — it has to choose between the two — so QEMU reports no S3
support. The guest wedges in the suspend path instead of sleeping.

**Fix**: None — suspend-to-RAM is intentionally unavailable with secure
boot. It's not a wake problem, the VM can't suspend at all. Booting without
secure-boot firmware would allow S3 but defeats testing the real boot path.

## Password auth in COSMIC greeter

First-boot COSMIC greeter login goes through `pam_systemd_home.so` (homed
users). The sacrificial auth call in the `cosmic-greeter` PAM absorbs
systemd#20619 (first PAM prompt dropping the password) and the account phase
uses `pam_permit.so` because greetd's IPC conversation can't handle a
password prompt there. See docs/auth.md for the full stack.
