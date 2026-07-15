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

**Symptom**: After `operator-install` with `Encrypt=tpm2` on the root partition, booting
from the installed disk times out waiting for `/dev/disk/by-designator/root`.

**Root cause**: When `systemd-repart` creates a partition with `Encrypt=tpm2`, it changes
the GPT partition type GUID from the plain root GUID (`4f68bce3-…`) to the LUKS root variant
(`772fab9f-…`). The udev rule in `90-image-dissect.rules` handles this:

- Non-LUKS partitions → `by-designator/root` (what `sysroot.mount` waits for)
- LUKS partitions → `by-designator/root-luks` (the `-luks` suffix)
- After cryptsetup unlock → DM device → `by-designator/root`

The initrd should bridge this via `systemd-cryptsetup-generator`, which scans for partitions
with the LUKS root type GUID and creates a `systemd-cryptsetup@.service` to unlock them.
The actual unlock fails because:

1. **`systemd-cryptsetup-generator`** may not recognize the LUKS variant type GUID, or
2. **`systemd-repart.service`** (runs `systemd-repart --dry-run=no` at boot) may not
   generate the crypttab drop-in for a pre-existing (install-time created) partition

**Current mitigation**: Root is left unencrypted. Only swap has `Encrypt=tpm2:pcrs=0+7`
since it's not needed for boot discovery. The immutable root is protected by dm-verity;
user data lives in encrypted `/var` and systemd-homed LUKS homes.

**Key files**:
- `/usr/lib/udev/rules.d/90-image-dissect.rules` — udev rules for `by-designator/*` symlinks
- `/usr/lib/systemd/systemd-gpt-auto-generator` — initrd generator for LUKS discovery
- `/usr/lib/systemd/system/systemd-repart.service` — boot-time repart + crypttab generation
- `mkosi.extra/usr/lib/repart.d/40-root.conf` — repart definition; removing `Encrypt=tpm2`
  keeps the plain root type GUID so discovery works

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
