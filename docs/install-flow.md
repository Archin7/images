# Install Flow

## Thesis

Operator follows the image-based model from
["Fitting Everything Together"](https://0pointer.net/blog/fitting-everything-together.html)
and ParticleOS: there is no installer. "Installing" an Operator machine
means flashing a disk image and booting it once. Everything the system
needs to become a usable machine happens on first boot, on the machine
itself, with keys generated locally.

    install  = flash image + first boot
    reinstall = flash image again + first boot

Both are the same operation. The "install flow" is really the "first
boot flow".

A convenience live installer exists on top of this: `make live`
produces an `Operator-Live` image that boots a live session and runs
`operator-install`, which flashes the baked production image to a target
disk (so the installed system is byte-identical to a normal flash). See
[live-install.md](live-install.md).

## What ships in the image

The shipped image contains only the boot and verity infrastructure: an ESP
(systemd-boot + UKIs), the signed `/usr` partition, and its dm-verity hash
and signature partitions. There is **no root, no swap, no home, no B slot**
in the shipped image — those are created on first boot.

Note the split between build-time and runtime partitioning:

- `mkosi.repart/` — what mkosi writes into the **shipped** image.
- `components/operator-core/mkosi.extra/usr/lib/repart.d/` — configs that
  ship **inside** `/usr` and are consumed by `systemd-repart` at first boot
  on the target.

## First boot: crypto init on the target

On the target's first boot, `systemd-repart` runs from the initrd and
creates the state partitions from the runtime repart configs:

| Partition | Format | Encrypted | Profiles |
|-----------|--------|-----------|----------|
| root | btrfs | tpm2 (TPM present) or passphrase (no TPM) | all |
| swap | swap | tpm2 (TPM present) or passphrase (no TPM) | all |
| home | btrfs | per-user LUKS | desktop-family (ships via
   `operator-desktop`) |

**No TPM2 device.** When no TPM2 device is present, repart cannot seal
the volumes and the stock flow would drop to emergency mode. An initrd
service (`operator-disk-passphrase.service`) therefore runs before
repart: the user chooses one disk encryption passphrase (minimum 8
characters, entered twice), and root and swap are created with that
passphrase as a plain password keyslot instead. The passphrase lives
only in `/run` for that boot — the LUKS headers carry the keyslot — and
it unlocks both volumes on every boot (systemd's cryptsetup password
cache makes the initrd prompt appear once). A provisioning credential
(`operator.disk-passphrase`) skips the prompt entirely, on creation and
on later boots alike. Because the prompt can legitimately take as long
as the user needs, the root device unit's job timeout is lifted for
this case; on TPM machines the partition exists at boot and the timeout
never engages. Rebooting during the prompt is safe: nothing has been
created yet, and the next boot asks again. During a factory reset the
prompt returns and the volumes are recreated with the newly chosen
passphrase. The first-boot wizard then enrolls recovery keys unlocked
with the passphrase (from the credential, or by asking), so a forgotten
passphrase still has a way in. The pcrlock enrolment and UKI description
skip quietly with no TPM — no marker is written, so a machine that later
gains a TPM enrolls normally — and the usual value-token removal never
applies, since there is no value token. Verified in the VM with
`--tpm=no`: prompt repeat/mismatch handling, reboot during the prompt,
passphrase and recovery-key unlocks of root and swap, the factory
reset returning to the prompt, and a fully credentialed boot with no
passphrase prompt on creation or on reboot. `make test-no-tpm` drives
that flow end to end; `make vm-no-tpm` boots the same fallback
interactively for manual probing.

The `/usr` update slot (version B) is pre-declared in the same repart tree
but left empty; `systemd-sysupdate` fills it on the first update.

Keys are generated **on the target**, never pre-provisioned: the LUKS
tokens are enrolled to the target TPM2 by repart itself, or, without a
TPM, the volumes are created with the user-chosen passphrase. This is
what makes `dd`-ing the image to arbitrary hardware safe — nothing in
the image is bound to the build machine.

Root carries `/var` as a subvolume. The `home` partition exists on every
desktop-family profile (desktop, shell — it rides on the `operator-desktop`
component) and is auto-mounted at `/home` by systemd-gpt-auto-generator.
`/usr` stays read-only and verity-protected.

## First-boot services

These services run around first boot to finish the job (the Operator units
gate themselves with `ConditionFirstBoot=yes`; the pcrlock units — the UKI
description and the policy generator — re-run on every measured boot):

| Service | Purpose |
|---------|---------|
| `operator-pcrlock-lock-uki.service`  | Describe installed UKIs (PCR 11) |
| `systemd-pcrlock-make-policy.service` | Predict PCR state and store an access policy in a TPM2 NV index |
| `operator-pcrlock-enroll.service`     | Re-enroll root/swap LUKS tokens against that policy (firmware + secure-boot + cmdline PCRs) |
| `operator-firstboot.service`          | Terminal wizard — settings, admin user, **and LUKS recovery-key enrollment** |
| `systemd-homed.service`               | systemd-homed daemon (desktop-family profiles only) |

See [pcrlock](#pcrlock) below for what the first two actually do.

## Provisioning

### Goal

First boot should be **pretty when a human is present** and
**provisionable when they are not**. Both paths read the same source of
truth and go through the same provisioning engine.

### Terminal firstboot wizard

Every profile gets the single Rust wizard `operator-firstboot`, which
replaces both `systemd-firstboot` and the old user-creation shell script.
It does everything systemd-firstboot did on the console — locale, keymap,
timezone, hostname — **except** setting a root password (root stays locked;
admins log in via the wheel group), and adds admin-user creation. The UI is
a crossterm-based fullscreen dialog in the Operator orange-and-black theme;
the crate lives in `components/operator-firstboot/app` and `make setup`
stages the binary into the component tree.

The stock `systemd-firstboot.service` is removed from every image (in the
always-on operator-core component) so it cannot block first boot at an
interactive root-password prompt before the wizard runs.

systemd 262 adds `systemd-cryptenroll-firstboot.service`, which runs from
the initrd and offers to enroll a recovery key/passphrase/FIDO2 credential.
Operator enrolls the recovery key in its own wizard instead, so the kernel
command line carries `systemd.firstboot=no` to keep the initrd prompt from
blocking an unattended boot.

The wizard runs as a oneshot before the login gate, with the credentials it
understands imported. Its behaviour:

1. Skips silently if a real user already exists. The check asks the system
   via NSS
   (`getent passwd`) and counts any account with a uid in the real-user
   range (excluding `nobody` and systemd dynamic users, which would
   otherwise always match); because `nsswitch.conf` includes the `systemd`
   module, a user bound in via `systemd-nspawn --bind-user=` is detected
   too, so the wizard skips in containers whose user comes from the host.
   Homed users are visible via nss-systemd the same way.
2. Applies any step whose credential is present (locale, keymap, timezone,
   hostname, username+password) — the provisionable path, no prompts.
3. Anything not provisioned is collected by the fullscreen TUI: a centered
   menu of locale/keymap/timezone/hostname/admin-user/recovery-key with
   solid orange bars top and bottom, case-insensitive filtered selection
   lists, and a single admin-user form (username/password/confirm) with
   live strength feedback and a submit button that stays grayed out until
   the username is available and the password clears the policy.
4. Recovery-key enrollment is folded into the wizard: if the LUKS root
   volume has no recovery key yet, the wizard **always** enrolls one on
   boot and shows it (as a scannable QR code and as text) on two fullscreen
   steps that must be acknowledged before finishing. Enrollment runs before
   the menu the moment a key is needed, and is not optional: if it ever
   fails the dialog retries, since a missing recovery key means the data is
   unrecoverable — if the TPM fails, or, on a machine without a TPM, if the
   disk passphrase is forgotten. The menu's "Recovery key" item can be
   opened again at any time to re-view the key before finishing.
5. Settings are written factory-symlink-aware: `/etc/locale.conf` is a
   symlink into the read-only `/usr` and must be replaced, not written
   through.
6. User creation is delegated to the shared `operator-provision` engine
   (`create-user`), which creates
   a systemd-homed user on desktop-family profiles.
7. `ssh.authorized_keys.root` installs keys for root (root stays
   passwordless), and `ssh.authorized_keys.<user>` for the admin user.

### Provisionable first boot

`operator-firstboot` reads credentials before prompting and skips any
step for which one is present. Recognised credentials:

| Credential | Step it satisfies |
|------------|-------------------|
| `firstboot.locale` | locale |
| `firstboot.keymap` | keyboard layout |
| `firstboot.timezone` | timezone |
| `firstboot.hostname` | hostname |
| `ssh.authorized_keys.root` | SSH access for root |
| `firstboot.username` | admin username (terminal wizard) |
| `passwd.hashed-password.<user>` | admin user password (hashed) |
| `passwd.plaintext-password.<user>` | admin user password (plaintext) |
| `ssh.authorized_keys.<user>` | SSH access for the admin user |
| `network.*` | networkd config (consumed natively by systemd-networkd) |
| `operator.disk-passphrase` | no-TPM disk passphrase |

The root password is deliberately **not** settable — root is locked and
stays locked; admin access is via the wheel group.

When `firstboot.username` is present, `operator-firstboot` creates that
user non-interactively using the matching `passwd.*` and
`ssh.authorized_keys.*` credentials, so a fully-credentialed machine never
prompts.

Credentials can arrive on the ESP, per-UKI, on the kernel command line, or
TPM-sealed via `systemd-creds` for secrets in transit. When every step is
covered, first boot runs non-interactively and the machine boots straight
to a provisioned state — a fully automated install from a flashed image
(or PXE boot later).

Note: whether a VM boot shows any wizard depends on the `Credentials=`
block in `mkosi.local.conf` (mkosi injects credentials via SMBIOS). With
the example block enabled, every wizard step is satisfied and the machine
boots straight to the login screen; comment it out to exercise the
interactive paths.

### Graceful handoff

First boot always answers the same question: **"has a real user been
created?"** `operator-firstboot` skips itself silently when a real user
already exists.

The check picks up users from `/etc/passwd` and, via nss-systemd, any user
bound in with `systemd-nspawn --bind-user=`, so a container with a host
user bound into it boots straight past first boot. Homed users are likewise
visible via nss-systemd:

1. Boot; `operator-firstboot` applies any provisioning credentials.
2. If a real user exists, skip first boot and start the greeter/login.
3. Otherwise the wizard collects the remaining settings on the console.

A machine provisioned by credentials still ends up with a real user and
boots to the normal login screen on subsequent boots.

### No fallback account

There is **no bootstrap/fallback login account** on any profile. A machine
with no users always boots into the terminal wizard, and the first real
admin user is created there or from provisioning credentials. This removes
every well-known-password login from the image.

## Factory reset

`FactoryReset=yes` is set on root and swap in the runtime repart configs,
and on the home partition in `operator-desktop`. With
`systemd.factory_reset=1` on the kernel cmdline, the next boot's
`systemd-repart` wipes those partitions and the machine runs first boot
again from the pristine image.

The dedicated factory-reset UKI boot entries were removed — only an
admin passing the flag manually (or re-flashing) triggers it, so it can
never fire by accident.

This gives two useful properties:

- A hacked or worn-out install returns its OS partitions to a known-good
  state.
- Wiping sensitive data is done by the crypto layer itself (the old keys
  are gone), not by `shred`.

It is a *data* reset, not a platform reset: the ESP (including boot
entries and credentials), firmware boot variables and TPM state are not
reset. Clear those separately, or re-flash the whole disk, if a reset must
also evict boot-chain persistence.

## pcrlock

Classic TPM2 disk encryption binds the LUKS key to fixed PCR values: the
secret only unseals if the PCRs hold exactly the hashes they held at
enrollment time. That breaks on the first update — a new kernel changes
PCR 11/12, a firmware update changes PCR 0-7, and the disk won't unlock
until the token is re-enrolled.

`systemd-pcrlock` fixes this with **policy-based unlocking** instead of
value-based unlocking:

1. `systemd-pcrlock` reads the TPM event log (firmware + userspace
   measurements), the current PCR values, and `.pcrlock` component files
   that define which measurements are expected.
2. It *predicts* the valid PCR states for future boots, enumerating the
   permitted variants (multiple kernels, etc.).
3. That prediction becomes a policy stored in a TPM2 **NV index**.
4. LUKS tokens are bound with `PolicyAuthorizeNV`: the disk unlocks if the
   current PCR state is one the NV-indexed policy authorises — not only the
   exact state at enrollment.

The policy lives in `/var` and is re-predicted each boot by
`systemd-pcrlock-make-policy.service`. Because the policy is a set of
authorised states rather than one fixed value, updates and kernel changes
no longer brick the disk.

On Operator this appears twice:

- **Build time**: no per-volume pcrlock policy is embedded in the UKI; the
  policy is generated on the target at first boot instead.
- **First boot**: the component units (`systemd-pcrlock-firmware-code`,
  `-secureboot-*`, `-file-system`, `-machine-id`) describe the measurements
  they expect, `systemd-pcrlock-make-policy` combines them into the policy,
  and `operator-pcrlock-enroll.service` re-binds root/swap to it. All of
  these are gated on a measured Secure Boot boot. The enrol unit retries
  until it has verified a pcrlock-bound token on every LUKS volume, so a
  transient TPM or policy failure cannot silently leave the volumes on the
  weaker value-based token.

The chicken-and-egg this creates: repart creates the LUKS volume before the
policy exists (the policy lives in `/var`, which is only mounted *after*
root unlocks). repart therefore leaves a plain TPM2-bound token with no PCR
policy; the first boot generates the policy and re-binds the volumes to it.
On later boots systemd v256+ copies the policy to the ESP as a credential,
so the initrd can unlock root before `/var` is available.

The policy covers the firmware (PCRs 0-3), Secure Boot policy (PCR 7),
system-extension/shim measurements (PCRs 13-14) and the kernel (PCR 11).

PCR 11 is a boot-loader measurement, so the policy can only cover it by
describing the UKI that is actually installed: mkosi does not embed that
description in the image, and one baked at build time would be wrong the
moment a kernel lands on the ESP. `operator-pcrlock-lock-uki` therefore runs
on every measured boot, ahead of `make-policy`. It reads every unified kernel
image on the ESP, asks `systemd-pcrlock lock-uki` which sections each one
measures, and writes the result to `/var/lib/pcrlock.d` as the variants of a
single component. A sysupdate-installed image is described the same way by the
notify hook before the reboot, so an update never leaves the policy behind the
kernel it is about to boot.

## Status / TODOs

The status of individual items (handoff tests, the v256 ESP policy
credential) is tracked in the top-level `TODO`; see also
`docs/testing-strategy.md` for what is covered by tests.