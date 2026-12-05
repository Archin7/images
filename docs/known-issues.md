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
only — no root/swap/home). `make build` produces pristine images;
`make live` now verifies the staged payload and refuses a grown
image. See docs/live-install.md.

**Discriminator**: check the payload's partition table — the presence of
root/swap/home partitions means it is used. A pristine image shows only
ESP + /usr + verity (+ B-slot placeholders).

## Missing /etc config files (services failing at boot)

**Symptom**: Multiple services fail at boot — `chronyd`, `avahi-daemon`,
`abrtd`, `rsyslog`, `sudo`, `shutdown`.

**Root cause**: The tmpfiles `/etc` whitelist is a **whitelist** of what
gets symlinked from the factory into `/etc` at boot. The original list was
incomplete, and later packages introduced config files not in the list.

**Fix**: Added the missing entries (sudo, polkit, chrony, avahi, greetd,
abrt/libreport, rsyslog, gssproxy, at, sysconfig, firewalld, …) to
`components/operator-core/mkosi.extra/usr/lib/tmpfiles.d/etc.conf`. Any
new service needing config in `/etc` must be added there too (see
`AGENTS.md`).

## VNC black screen on `make vnc`

**Root cause**: `-vga virtio` provides a basic framebuffer. Wayland
compositors need DRM/KMS with a GPU device; it works because virtio-gpu
exposes a DRM device. If it doesn't, check kernel modules and QEMU GPU args.

## `make distclean` was broken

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

## systemd 262's initrd cryptenroll wizard blocks first boot (fixed)

**Symptom**: On Fedora 45 the VM stops in the initrd before switching root,
showing "Interactive Disk Encryption Setup" and a menu ("Enroll a recovery
key", "Enroll a passphrase", …). SSH never becomes reachable.

**Root cause**: systemd 262 added `systemd-cryptenroll-firstboot.service`,
enabled in the initrd. It runs `systemd-cryptenroll --firstboot` on the
first boot of an uninitialised encrypted system.

**Fix**: Operator enrolls the recovery key later, in `operator-firstboot`,
so the baked kernel command line carries `systemd.firstboot=no`. That is the
supported switch the cryptenroll wizard honours; it turns off systemd's
first-boot machinery without affecting Operator's wizard.

## Pcrlock enrol falsely reports a missing token (fixed)

**Symptom**: `operator-pcrlock-enroll.service` fails with "Operator-root has
no pcrlock-bound token after enrollment", even though `cryptsetup luksDump`
shows `tpm2-pcrlock: true`.

**Root cause**: cryptsetup 2.8 (Fedora 45) writes `luksDump` output to
**stderr**, not stdout. The script captured stdout with a plain `$(...)`, so
its success grep saw an empty string.

**Fix**: capture stderr too (`cryptsetup luksDump "$dev" 2>&1`) before
grepping for the token.

## A UKI the policy does not describe needs the recovery key

**Symptom**: After a kernel change installed by something other than
sysupdate (a hand-copied UKI on the ESP, a `bootctl install`), the next boot
stops in the initrd asking for the recovery key even though the TPM works.

**Root cause**: PCR 11 is covered by describing the installed UKI with
`systemd-pcrlock lock-uki`; that description tells the policy which section
measurements to allow. A UKI that was never described is not in the policy,
so its PCR 11 value matches no authorised state and the pcrlock token cannot
unseal root. `operator-pcrlock-lock-uki` re-generates the descriptions from
the ESP on every measured boot, so a hand-copied UKI is described at its
first boot, but only for the boot after that.

**Fix**: boot a kernel the policy still authorises (the previous one), so
the description is picked up by a boot-time policy build, or unlock with the
recovery key once and rebuild the policy from that boot. The policy cannot
be rewritten from a boot whose PCR 11 is not already authorised (see the
next entry).

## Pcrlock policy cannot be recomputed at runtime (open)

**Symptom**: `systemd-sysupdate-notify-pcrlock@.service`, and a manual
`systemd-pcrlock make-policy --location=770`, fail with `Failed to submit
AuthorizeNV policy: Remote address changed` (`EREMCHG`) as soon as the
freshly described UKIs change the prediction, and
`/var/lib/systemd/pcrlock.json` is left untouched. The description directory
*is* refreshed first: the ExecStartPre drop-in does its job.

**Root cause**: the policy lives in a TPM2 NV index whose auth policy is the
PCR policy stored when the index was created. `PolicyAuthorizeNV` only
permits a rewrite when the current PCRs satisfy that stored policy. The
policy is built during boot, when PCR 11 holds the pre-initrd value that the
initrd later unseals with; by the time sysupdate runs, PCR 11 has been
extended by the boot phases and no longer matches, so the TPM refuses.
`EREMCHG` is systemd's mapping of "submitted policy does not match the NV
index stored policy" (see `src/shared/tpm2-util.c`).

**Impact**: the notify hook cannot authorise a pending UKI before the
reboot. A sysupdate that replaces the UKI describes it, but the new kernel's
first boot still needs the recovery key; the policy is only rebuilt by a
boot whose PCR 11 is still authorised (the previous kernel), after which the
new UKI is covered. Verified in the swtpm VM by adding a second UKI to the
ESP and calling the notify socket directly.

**Fix**: none yet. Recomputing the policy while the running PCR state is
still authorised is the open question (early boot, or before the pcrphase
units run); tracked in `TODO`.

## "Could not extend NvPCR" at boot (known, harmless)

**Symptom**: `journalctl -p err` shows `systemd-cryptsetup[…]: Could not
extend NvPCR: Invalid request descriptor`.

**Root cause**: systemd 262 measures disk/verity state into NvPCRs, whose
definitions must ship in the UKI (and the UKI must embed a signed initrd PCR
policy). Operator's UKI does not embed them yet.

**Fix**: none yet. The volumes still unlock through the pcrlock token; only
the extra NvPCR measurement is missing. Tracked as hardening in `TODO`. The
image smoke test allowlists the message.

## `systemd-sysupdate.timer` is only an alias in systemd 262 (fixed)

**Symptom**: `systemctl is-enabled systemd-sysupdate.timer` prints `alias`,
and the timer never becomes active.

**Root cause**: systemd 262 split sysupdate into `-update` and `-reboot`
timers and kept `systemd-sysupdate.timer` as a compatibility alias. Enabling
the alias does not enable the real unit.

**Fix**: the operator-sysupdate preset enables
`systemd-sysupdate-update.timer` directly; the reboot timer stays disabled
(see docs/ota-updates.md).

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

## Password auth in the shell greeter

greetd login goes through `pam_systemd_home.so` (homed users). The
sacrificial auth call in the `operator-shell` PAM service absorbs
systemd#20619 (first PAM prompt dropping the password) and the account phase
uses `pam_permit.so` because greetd's IPC conversation can't handle a
password prompt there. See docs/auth.md for the full stack.

## A rebuilt image boots with the previous image's TPM state

**Symptom**: an image rebuilt in place (same version) boots as if its TPM
already held state: the guest's pcrlock NV index and lock state describe
the previous build, so first-boot enrollment and unlock decisions are not
those of a fresh machine. Inconsistent results between two boots of what
looks like the same image.

**Root cause**: mkosi keeps the swtpm state in
`mkosi.output/<output>.tpmstate`, keyed to the output name and never reset
when the image is rebuilt. Only the `.mutable` boot copy is re-created
when the pristine image is newer (the fork's `mutable_image`). `make build`
bumps the version (`-B`) and so gets a fresh name, which hides the problem;
`make shell`, `make run` or a direct `mkosi -f build` rebuild in place and
do not.

**Fix**: `make vm`, `make vnc` and `make install-test` drop a `.tpmstate`
directory whose image is newer before booting (`reset_stale_tpmstate` in
`tools/lib.sh`), and `make clean` removes them all. The guard lives in the
Makefile because the vendored mkosi fork cannot be pushed; resetting the
state in `start_swtpm` when the pristine image is newer is the fix in the
right place if the fork is ever rebased upstream.