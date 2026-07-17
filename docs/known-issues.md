# Known issues & their causes

## COSMIC greeter auth hang (fixed)

**Symptom**: COSMIC greeter stays on "authenticating..." forever on first boot. TTY login works.

**Root causes** (multiple):

1. **systemd#20619**: First `pam_authenticate()` call drops the password. COSMIC greeter doesn't re-prompt.
   → Fix: sacrificial `[default=ignore] pam_systemd_home.so` in the `cosmic-greeter` PAM absorbs the failure;
   the real auth inside `substack system-auth` gets a fresh prompt that succeeds.

2. **Missing `service` key in greetd config**: greetd uses `[general] service = "cosmic-greeter"`
   to pick the PAM service name. Without it, greetd defaults to `greetd`, whose IPC conversation
   path corrupts the password.
   → Fix: `service = "cosmic-greeter"` in `cosmic-greeter.toml`.

3. **Account phase re-prompt**: `pam_systemd_home.so` in `system-auth`'s account phase prompts
   for password again. greetd's IPC conversation function fails at this stage.
   → Fix: `account required pam_permit.so` in the `cosmic-greeter` PAM bypasses the account check.

See `docs/auth.md` for the full PAM architecture.

## systemd-home-fallback-shell (fixed)

**Symptom**: After authenticating in the greeter, a terminal prompt appears:
"Please enter password for user <user>" instead of the desktop loading immediately.

**Root cause**: greetd opens the PAM session before auth. `pam_systemd_home.so` in the
session phase needs to activate the LUKS home but has no password → falls back to
incomplete mode → `systemd-home-fallback-shell` runs as the user's shell.

**Fix**: The sacrificial auth call (`[default=ignore] pam_systemd_home.so`) sets
`PAM_AUTHTOK` to the empty string. In the session phase, `pam_systemd_home.so` passes
the empty string to `home_activate()`, which triggers stored-key activation — homed
uses the LUKS key token saved during `CreateHome` to unlock the volume without
prompting for a password.

See `docs/auth.md` for details on the PAM mechanism.

## Password hash algorithm (MD5 broken on Fedora 44)

**Symptom**: Every login attempt fails with "Password is incorrect" even though it's right.

**Root cause**: The `mkosi.credentials/home.create.oper` file used MD5 crypt (`$1$` prefix).
Fedora 44's libxcrypt drops support for MD5 hashes — `crypt()` returns NULL, so systemd-homed
can never verify the password.

**Fix**: Changed to SHA512 (`$6$` prefix). Generate with `openssl passwd -6 oper`.

## Missing /etc config files (services failing at boot)

**Symptom**: Multiple services fail at boot — `chronyd`, `avahi-daemon`, `abrtd`, `rsyslog`, `sudo`, `shutdown`.

**Root cause**: The `/usr/lib/tmpfiles.d/etc.conf` is a **whitelist** of what gets symlinked from
`/usr/share/factory/etc` into `/etc` at boot. The original list only covered the GNOME profile.
Adding COSMIC and additional packages introduced config files not in the list.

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

## VNC black screen on `just vnc`

**Root cause**: `-vga virtio` provides a basic framebuffer. COSMIC needs DRM/KMS with a GPU
device at `/dev/dri/card*`. It works because virtio-gpu exposes a DRM device (`card1`, `renderD128`).
If it doesn't, check kernel modules and QEMU GPU args.

## `just distclean` was broken

**Root cause**: The justfile had `mkosi -f clean --all` but `--all` is not a valid flag for `mkosi clean`.

**Fix**: Changed to `mkosi -f clean && rm -rf mkosi.cache/`.

## SSH host key generation fails on first boot

**Root cause**: If `/etc/ssh/` is symlinked as a whole directory (via `L /etc/ssh` in etc.conf),
sshd can't write host keys because the dir points to read-only `/usr`.

**Fix**: The etc.conf whitelist only symlinks individual files (`L /etc/ssh/ssh_config` etc.),
leaving `/etc/ssh/` as a writable directory for host key generation.

## LUKS root partition not discovered at boot

**Symptom**: After `operator-install` with `Encrypt=tpm2` on the root partition,
booting from the installed disk times out waiting for
`/dev/disk/by-designator/root`.

**Root cause**: `systemd-cryptsetup-generator` (the initrd generator that creates
unlock services for LUKS volumes) does **not** auto-discover LUKS partitions by
GPT type. It only processes `rd.luks.uuid=` from the kernel cmdline or entries
from `/etc/crypttab`. Without either, no `systemd-cryptsetup@.service` is created,
the LUKS volume is never unlocked, and `by-designator/root` never appears.

The straightforward fix — injecting `rd.luks.name=<uuid>=root rd.luks.uuid=<uuid>`
via a boot entry's `options` key — is blocked by systemd-stub's
`settle_command_line()` at `src/boot/stub.c:1139`: when Secure Boot is enabled
AND the UKI has an embedded `.cmdline` section (both true for us), systemd-stub
drops `options` from Type #1 entries and uses only the embedded `.cmdline`.

An attempted fix wrote `options rd.luks.uuid=…` to `loader.conf`, but
`loader.conf` does not support the `options` key (that belongs in per-entry
`.conf` files), and even if it did, Secure Boot cmdline suppression would
drop it.

**Current mitigation**: Root is left unencrypted. Only swap has
`Encrypt=tpm2:pcrs=0+7`. The immutable root is protected by dm-verity; user data
lives in systemd-homed LUKS homes.

**Proper fix** (planned): Embed `/etc/crypttab` in the initrd via
`mkosi.initrd.conf/` with a PARTLABEL-based entry:

    root  /dev/disk/by-partlabel/Operator-root  -

This avoids all the constraints — PARTLABEL is deterministic (no UUID needed at
build time), runs in the initrd filesystem (not on the kernel cmdline), survives
Secure Boot suppression, and requires no UKI modification. Needs `tpm2-tss` in
the initrd for TPM2 unlock.

**Key files**:
- `sysfs/boot/stub.c:1139` — `settle_command_line()` suppresses `options` with
  Secure Boot + embedded `.cmdline`
- `/usr/lib/systemd/system-generators/systemd-cryptsetup-generator` — only
  creates unlock services from `rd.luks.*` or `/etc/crypttab`
- `mkosi.extra/usr/lib/repart.d/40-root.conf` — `Encrypt=tpm2:pcrs=0+7`
  removed (pending proper fix)

## Broken workarounds

Attempted workarounds that were tried and discarded:
- `homed-prewarm.service` with `GetUserRecordJSON` — ran before firstboot, no user existed yet
- `homed-prewarm.service` with `ActivateHome` via busctl — wrong argument format (plaintext
  instead of JSON secret), always silently failed
- `homed-prewarm.service` as root with correct JSON — pre-activation doesn't fix the
  session-phase issue because greetd opens the session BEFORE any pre-warming can run
- `su oper` as root — uses `pam_rootok.so`, bypasses password auth and never calls homed
- `login` from a systemd service — requires a real TTY
- Pre-warming via `GetUserRecordByName` in the greeter wrapper — loads the user record
  into homed's cache but doesn't store a LUKS key token, so session-phase still prompts

## Installed boot regression after Secure Boot auto-enrollment

**Symptom**: After installing to a target disk with `operator-install`, booting
from that disk times out waiting for `dev-disk-by\x2ddesignator-root.device`.

**Bisect result**: `62c754e` works — installed boot succeeds. `29d9cbe` is the
first broken commit. It made two changes:

1. Added explicit PCR binding: `Encrypt=tpm2` → `Encrypt=tpm2:pcrs=0+7`
2. Added Secure Boot key auto-enrollment (generating PK/KEK/db.auth at build
   time, copying them to the target ESP during install)

**Hypothesis**: Secure Boot auto-enrollment activates the full signing chain,
triggering systemd-stub's `settle_command_line()` to suppress `options` from
boot entries. Since systemd-dissect in the initrd discovers the LUKS root
partition via GPT type and attempts TPM2 unlock internally (no `rd.luks.*`
cmdline parameters needed), the PCR binding change may also affect whether
the TPM2 unlock succeeds.

**Key observation**: The working commit has `Encrypt=tpm2` (no explicit PCRs)
and no SB key auto-enrollment on the target ESP. Both Secure Boot itself and
TPM2 LUKS encryption were already enabled — the regression is specifically in
the PCR specification and/or the auto-enrollment of SB keys.

**Next step**: Test `29d9cbe` with just one of its two changes to isolate the
actual cause.
