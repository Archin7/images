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

## `make vnc` shows the first-boot TUI but ignores the keyboard

**Symptom**: `make vnc` prints the `operator-firstboot` TUI on the serial
console, but typing does nothing, so the wizard cannot be completed.

**Root cause**: `run_recorded` starts the VM as `setsid "$@" &`. In a
non-interactive shell (every make recipe) bash redirects stdin of an
asynchronous command from `/dev/null`. QEMU's stdio chardev then gets EOF
for input; its output still reaches the terminal and VNC keeps showing
Plymouth.

**Fix**: `run_recorded` now passes the caller's stdin through explicitly
with `0<&0`. The TUI accepts keyboard input again; VNC is unchanged.

## SPICE fails with "no option group 'spice'" on `make spice`

**Symptom**: QEMU exits before boot with that error in mkosi's
sandbox command, while the same `-spice` args work with the host
`qemu-system-x86_64`.

**Root cause**: `mkosi vm` runs QEMU from the default tools tree,
not the host binary. Its gui profile ships SDL/OpenGL modules
only; the SPICE UI/char/audio modules are separate Fedora
packages and were absent, so QEMU had no `spice` option group.

**Fix**: `ToolsTreePackages=` in `mkosi.conf` adds the SPICE
modules to the tools tree. Rebuild once (`make build`) so mkosi
rebuilds the stale tree, then `make spice`. The guest also ships
`spice-vdagent` (desktop profile) for clipboard and resize;
display itself needs only virtio-gpu (`-device virtio-vga`).
The vdagent channel needs `-device virtio-serial-pci` first,
or QEMU exits with "No 'virtio-serial-bus' bus found".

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
no pcrlock-bound token after enrollment" right after enrolling one, even
though `cryptsetup token export` shows `tpm2_pcrlock: true`.

**Root cause**: cryptsetup 2.8 splits `luksDump` between two streams: the
header and the token id list go to stdout, the per-token detail lines to
stderr. Merging them with `2>&1` interleaves the streams (stdout is
block-buffered), so the Tokens block ended after the first token and the
re-enumeration saw no pcrlock token. The earlier "capture stderr too" fix
was wrong for the same reason.

**Fix**: capture stdout and stderr separately and concatenate them in that
order before parsing, so the Tokens block stays contiguous. Measured on a
desktop image: `2>&1` found token 0 only; stdout+stderr found all three.

## The token that unlocks root carries no PCR policy (fixed)

**Symptom**: the first boot of an updated system unlocks root without a
prompt, and a debug re-attach shows libcryptsetup choosing the first token
and unsealing with an empty policy:

    Trying to open keyslot 0 with token 0 (type systemd-tpm2)
    Session policy digest: 00000000000000000000000000000000

**Root cause**: the root and swap definitions in `repart.d` use
`Encrypt=tpm2` without a PCR mask, so systemd-repart seals the volume key to
the TPM's storage root key with an empty policy; the exported token carries
`"tpm2-pcrs": []` and an all-zero policy hash. That token is created first,
so it is tried first. The pcrlock token added later was never consulted
while it existed.

**Fix**: the enrol now removes the value-based token by id (leaving its
keyslot in place) on root and swap, after checking that the pcrlock token
carries the NV policy and a real policy hash and that a recovery token
exists. Measured on desktop `20261205194302` and devel `20261205195617`:
both volumes carry only `systemd-tpm2` (pcrlock) and `systemd-recovery`, and
a reboot with no value token unlocks root in the initrd and swap at runtime
with no prompt.

The runtime `cryptsetup open --test-passphrase --token-only` check cannot be
the proof: at multi-user the policy no longer matches the current PCR state,
so `PolicyAuthorizeNV` refuses with `EREMCHG` even for a correct token. The
boot is the proof.

## Pcrlock enrol never ran (ordering cycle, fixed)

**Symptom**: the marker was never written, the unit was inactive with
`ConditionResult=no`, and both volumes kept their value-based token.

**Root cause**: the unit was ordered after `operator-firstboot.service`
(the recovery keys must exist first) while still `Before=sysinit.target`.
The wizard itself only completes late in sysinit, so systemd found an
ordering cycle and deleted the job:

    sysinit.target: Job operator-pcrlock-enroll.service/start deleted to
    break ordering cycle starting with sysinit.target/start

**Fix**: run the unit at multi-user (`After=operator-firstboot.service`,
`Before=multi-user.target`, `WantedBy=multi-user.target`). Dropping the
value token does not have to happen inside sysinit; it has to happen once
per boot, and the marker keeps it idempotent.

## Pcrlock enrol left an orphaned token (fixed)

**Symptom**: after removing root's value token the post-check fails with
"... still has a value-based token (keyslot no)".

**Root cause**: `cryptsetup luksKillSlot` deletes the keyslot but leaves its
token behind with `"keyslots":[]`. The row parser used a tab as the field
separator, and tab is IFS whitespace, so the empty keyslot field collapsed
and the following fields shifted by one.

**Fix**: remove the token itself (`cryptsetup token remove --token-id`),
parse rows with a non-whitespace separator (`|`), and skip rows without a
keyslot.

## Pcrlock enrol failed with `awk: command not found` (fixed)

**Symptom**: `operator-pcrlock-enroll.service` failed on every first
boot with `awk: command not found`, then `cannot enumerate the LUKS
tokens`; `/var/lib/.pcrlock-enrolled` was never written and
`test_no_failed_units` / `test_pcrlock_policy_bound` stayed red.

**Root cause**: `operator-pcrlock-enroll.sh` pipes `luksDump` through
`awk` to list token ids in the Tokens block, but the image shipped no
awk provider at all (`gawk`, `mawk` and an `awk` package were all
absent from the manifest). The script's other external commands
(`sed`, `grep`, `tr`, coreutils, `cryptsetup`,
`systemd-cryptenroll`) were already present.

**Fix**: ship `gawk` in the root `mkosi.conf` `Packages=`. In Fedora
45 `gawk 5.4.1-1.fc45` provides `/usr/bin/awk`, while `mawk`
provides no `awk` path, so mawk alone would not fix the call site;
gawk's libraries (`gmp`, `mpfr`, `readline`) were already in the
image. The audit also checked the other shipped component/live
scripts: `partprobe` in `operator-install` is absent but guarded
with `|| true`, and every other command they invoke is present.

## systemd-pcrlock cannot describe the devel profile's UKI (fixed)

**Symptom**: with `Profiles=devel`, `operator-pcrlock-lock-uki.service`
failed on every measured boot:

    systemd-pcrlock[…]: Failed to UKI hash PE binary: Bad message

PCR 11 was dropped and the policy covered PCRs 0, 2, 3, 7, 13 and 14 only.

**Root cause**: the devel profile added a second UKI profile
(`mkosi.uki-profiles/99-debug.conf`), so the UKI carried two `.profile`
sections, which systemd's UKI hashing path rejects.

**Fix**: the debug UKI profile moved to its own `debug` profile
(`mkosi.profiles/debug`). A devel UKI now carries one `.profile` and is
described; measured on devel `20261205195617`, the policy's PCR 11 has four
values and `make test` is green (the four failing smoke assertions are
gone).

## Pcrlock policy cannot be recomputed at runtime (fixed by the location override)

**Symptom**: a runtime `systemd-pcrlock make-policy --location=770` and the
sysupdate notify hook failed with "Failed to submit AuthorizeNV policy:
Remote address changed" (`EREMCHG`) as soon as the prediction changed; a
runtime `cryptsetup open --token-only` failed the same way.

**Root cause**: `--location` is not an NV index or a phase selector. It is a
component-name cutoff for the prediction, and Fedora's units pass `770`,
which stops just after `750-enter-initrd`. The policy therefore held only
the initrd PCR 11 value. By the time swap is activated (after switch-root)
PCR 11 has advanced, `PolicyAuthorizeNV` cannot match the stored policy, and
the rewrite or unseal is refused. The NV index itself is fine.

**Fix**: override Fedora's cutoff with upstream's default range,
`--location=760-:940-`, on the boot make-policy unit, the pcrlock phase
service and the sysupdate notify hook. Measured: the policy's PCR 11 went
from one value to four (enter-initrd through the main runtime), root still
unlocks in the initrd, and swap unlocks at runtime through the pcrlock
token with no prompt.
## "Could not extend NvPCR" at boot (fixed)

**Symptom**: `journalctl -p err` shows `systemd-cryptsetup[…]: Could not
extend NvPCR: Invalid request descriptor`.

**Root cause**: systemd 262 measures disk/verity state into NvPCRs.
The signed PCR policies were produced with the RSA-4096 Secure Boot
key, but systemd 262.2 verifies NvPCR policies with a hardcoded
RSASSA signature in a 256-byte `TPM2B_PUBLIC_KEY_RSA` buffer: an
RSA-4096 signature (512 bytes) overflows it and an EC signature
fails the scheme check. Only RSA-2048 fits both checks.

**Fix**: PCR policies are signed with a dedicated RSA-2048 identity
(`mkosi.pcr.key`/`mkosi.pcr.crt`, generated by `make keys`), separate
from the RSA-4096 Secure Boot key. `mkosi.conf` sets
`SignExpectedPcrKey` / `SignExpectedPcrCertificate` for build-time
signing; the unsigned profile embeds only the RSA-2048 public key as
`.pcrpkey`, and `tools/sign-image` signs the `.pcrs` sidecar policies
with the matching private key on the signing host, refusing any
non-RSA-2048 PCR certificate. `SignInitrdPCRs` adds the initrd-only
policy, and the `.nvpcr` definitions ship in the initrd via the
systemd package.

Verified 2026-12-23 on a fresh-TPM swtpm boot of image
`20261223153811`: its `.pcrpkey` is the 451-byte RSA-2048 public key
matching `mkosi.pcr.crt`, and the forwarded guest journal shows
`systemd-tpm2-setup[242]: 4 NvPCRs initialized.` plus
`Extended NvPCR index 'verity'` and `'cryptsetup'`, with no
`Could not extend NvPCR` and no `State not recoverable` entries.
The smoke-test allowlist for the message has been removed, so a
regression now fails `make test`.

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

## `mkosi vm` dies with "AF_UNIX path too long" in long worktrees

**Symptom**: `mkosi vm` (and with it the smoke suite) dies before the
guest boots:

```
File ".../mkosi/qemu.py", line 300, in start_swtpm
    sock.bind(os.fspath(path))
OSError: AF_UNIX path too long
```

The VM never registers, so every `mkosi ssh` reports the machine state
file missing. The three downstream test failures look like TPM
regressions but are not.

**Root cause**: mkosi binds the swtpm control socket at
`<output-dir>/<output>.tpmstate/sock`. AF_UNIX paths are capped at 108
characters, and this worktree's path alone is 132. The output directory
is the default `mkosi.output` under the worktree, so any sufficiently
long checkout path trips it; shorter checkouts (the main tree, CI) are
unaffected.

**Workaround**: run the suite from a short bind-mount of the worktree:

```
mkdir -p /tmp/ow-mnt
unshare -rm sh -c 'mount --bind "$PWD" /tmp/ow-mnt && cd /tmp/ow-mnt \
  && uv run pytest <tests>'
```

The mount namespace keeps the real path, the process starts under
`/tmp/ow-mnt`, and the socket path drops under the limit. The fix in
the right place is mkosi binding the socket under a short runtime dir
(such as `$XDG_RUNTIME_DIR`) instead of the output dir — the vendored
fork's `start_swtpm`.