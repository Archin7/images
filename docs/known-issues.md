# Known issues & their causes

## `operator-install` result demands a recovery key on first boot

**Symptom**: After `operator-install`, the target boots into emergency mode
asking "Please enter recovery key for disk Operator-root".

**Root cause**: The payload image was a **used/grown** image — it had been
booted before (e.g. in a VM), so its root/swap partitions already exist
with LUKS tokens bound to *that* machine's (or that VM's swtpm's) TPM.
When that image is flashed elsewhere, the target's TPM cannot unseal the
pre-existing tokens, and there is no recovery key yet (the first boot that
would have generated one already happened on the original machine).

**Fix**: Always flash a **pristine** production image (ESP + /usr + verity
only — no root/swap/home). `scripts/build` produces pristine images;
`scripts/build-live` now verifies the staged payload and refuses a grown
image. See docs/live-install.md.

**Discriminator**: check the payload's partition table — the presence of
root/swap/home partitions means it is used. A pristine image shows only
ESP + /usr + verity (+ B-slot placeholders).

## Missing /etc config files (services failing at boot)

**Symptom**: Multiple services fail at boot — `chronyd`, `avahi-daemon`,
`abrtd`, `rsyslog`, `sudo`, `shutdown`.

**Root cause**: The tmpfiles `/etc` whitelist is a **whitelist** of what
gets symlinked from the factory into `/etc` at boot. The original list only
covered the GNOME profile. Adding COSMIC and additional packages
introduced config files not in the list.

**Fix**: Added the missing entries (sudo, polkit, chrony, avahi, greetd,
abrt/libreport, rsyslog, gssproxy, at, sysconfig, firewalld, …) to
`components/operator-core/mkosi.extra/usr/lib/tmpfiles.d/etc.conf`. Any
new service needing config in `/etc` must be added there too (see
`AGENTS.md`).

## VNC black screen on `scripts/vnc`

**Root cause**: `-vga virtio` provides a basic framebuffer. COSMIC needs
DRM/KMS with a GPU device. It works because virtio-gpu exposes a DRM
device. If it doesn't, check kernel modules and QEMU GPU args.

## `scripts/distclean` was broken

**Root cause**: The old justfile had `mkosi -f clean --all` but `--all` is
not a valid flag for `mkosi clean`.

**Fix**: Changed to `mkosi -f clean && rm -rf mkosi.cache/`.

## SSH host key generation fails on first boot

**Root cause**: If `/etc/ssh/` is symlinked as a whole directory, sshd
can't write host keys because the dir points to read-only `/usr`.

**Fix**: The etc.conf whitelist only symlinks individual files
(`/etc/ssh/ssh_config` etc.), leaving `/etc/ssh/` as a writable directory
for host key generation.

## Pcrlock enrollment silently bound nothing (fixed)

**Symptom**: LUKS root/swap were only TPM-bound with an empty PCR mask
(systemd's default for `Encrypt=tpm2` now that pcrlock is expected to
supply the policy), so the disk would unlock on any boot with the same TPM
regardless of firmware/kernel state. `operator-pcrlock-enroll.service`
still reported success, so nothing flagged it.

**Root cause**: the enrol service passed the pcrlock policy JSON to
`systemd-cryptenroll --tpm2-public-key=`, which wants a PEM signed-PCR
public key, and copied it from a path that does not exist
(`/run/systemd/pcrlock/policy.json`; `systemd-pcrlock` writes
`/var/lib/systemd/pcrlock.json`). `systemd-cryptenroll` therefore failed
with `Failed to read TPM PCR public key`, but the script's trailing
`rm -f` returned 0 and masked the failure — while also deleting the policy
file. No token was ever bound to the policy.

**Fix**:
1. The service re-binds root/swap with
   `systemd-cryptenroll --tpm2-pcrlock=/var/lib/systemd/pcrlock.json`
   (the policy `systemd-pcrlock-make-policy` generates), and no longer
   masks failures.
2. The `systemd-pcrlock-firmware-code`, `-secureboot-authority`,
   `-secureboot-policy`, `-file-system` and `-machine-id` component units
   are enabled so the policy has measurements to predict; without them most
   event-log records are unrecognised and dropped from the policy.
3. `SignExpectedPcr=no` in `mkosi.conf` is unchanged: the policy is
   generated on first boot rather than embedded in the UKI.

## `systemctl suspend` hangs the VM and won't wake

**Symptom**: After running `systemctl suspend` in the VM, the guest stops
responding to input, and QEMU's `system_wakeup` reports `guest is not in
suspended state`. The VM must be rebooted.

**Root cause**: mkosi launches QEMU with `-global ICH9-LPC.disable_s3=1`
when secure-boot firmware is in use. The X64 build of OVMF cannot do S3
suspend/resume and SMM (required by secure boot) at the same time — it has
to choose between the two — so QEMU reports no S3 support. The guest wedges
in the suspend path instead of sleeping.

**Fix**: None — suspend-to-RAM is intentionally unavailable with secure
boot. It's not a wake problem, the VM can't suspend at all. Booting without
secure-boot firmware would allow S3 but defeats testing the real boot path.

## Transient "Device or resource busy" from systemd-homework on first boot

**Symptom**: On a desktop-family (systemd-homed) build, `journalctl -p err`
shows `systemd-homework[...]: device-mapper: remove ioctl on home-<user>
failed: Device or resource busy` during first boot.

**Root cause**: systemd-homed's `CreateHome` unmounts the freshly created
home and immediately asks the kernel to remove its device-mapper device.
The kernel transiently reports `EBUSY` because the unmount has not fully
settled; homed then removes the device successfully a moment later (the
journal shows `block device /dev/dm-N has been removed`). It is a race
inside systemd-homed, not Operator's provisioning code, and the home
activates normally afterwards.

**Fix**: None needed — it is cosmetic and self-recovering. The image smoke
test allowlists the message (`tests/test_image.py`). It only appears on
homed builds.

## Homed verifier uses the low default sha512-crypt rounds

**Symptom**: None at runtime. The homed user record's `hashedPassword` is a
`$6$` sha512-crypt hash produced with the libcrypto default round count,
which is low by modern offline-cracking standards.

**Root cause**: the provisioning engine hashes the plaintext with
`openssl passwd -6`. OpenSSL's `passwd` does not accept `-rounds`, so the
engine cannot raise the cost without a different hashing library
(libxcrypt/yescrypt). The plaintext still unlocks the home through homed's
key token, so this affects only the stored verifier, not normal login.

**Fix**: none yet. Switch to yescrypt (libxcrypt `crypt_gensalt`) or a
higher-round SHA-crypt implementation when the engine gains that
dependency. Tracked as hardening, not a regression.

## Password auth in COSMIC greeter

First-boot COSMIC greeter login goes through `pam_systemd_home.so` (homed
users). The sacrificial auth call in the `cosmic-greeter` PAM absorbs
systemd#20619 (first PAM prompt dropping the password) and the account phase
uses `pam_permit.so` because greetd's IPC conversation can't handle a
password prompt there. See docs/auth.md for the full stack.