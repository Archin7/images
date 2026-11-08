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

A convenience live installer exists on top of this: `scripts/build-live`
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
| root | btrfs | tpm2 | all |
| swap | swap | tpm2 | all |
| home | btrfs | per-user LUKS | desktop-family (ships via
  `operator-desktop`) |

The `/usr` update slot (version B) is pre-declared in the same repart tree
but left empty; `systemd-sysupdate` fills it on the first update.

Keys are generated **on the target**, never pre-provisioned: the LUKS
tokens are enrolled to the target TPM2 by repart itself. This is what
makes `dd`-ing the image to arbitrary hardware safe — nothing in the
image is bound to the build machine.

Root carries `/var` as a subvolume. The `home` partition exists on every
desktop-family profile (desktop, shell, cosmic, gnome — it rides on the
`operator-desktop` component) and is auto-mounted at `/home` by
systemd-gpt-auto-generator. `/usr` stays read-only and verity-protected.

## First-boot services

These services run around first boot to finish the job (the Operator units
gate themselves with `ConditionFirstBoot=yes`;
`systemd-pcrlock-make-policy` re-runs on every measured boot):

| Service | Purpose |
|---------|---------|
| `systemd-pcrlock-make-policy.service` | Predict PCR state and store an access policy in a TPM2 NV index |
| `operator-pcrlock-enroll.service`     | Re-enroll root/swap LUKS tokens against that policy (firmware + secure-boot + cmdline PCRs) |
| `operator-firstboot.service`          | Terminal wizard — settings, admin user, **and LUKS recovery-key enrollment** (non-DE profiles) |
| `operator-provision.service`          | Apply provisioned credentials: settings, admin user, SSH keys (cosmic + gnome profiles) |
| `operator-luks-recovery-enroll.service` | Console recovery-key enrollment (cosmic + gnome — no terminal wizard there) |
| `systemd-homed.service`               | systemd-homed daemon (desktop-family profiles only) |

See [pcrlock](#pcrlock) below for what the first two actually do.

## Provisioning

### The problem

The desktop (cosmic and gnome) profiles get a graphical first-boot wizard:
cosmic routes its greeter wrapper to the wizard when no real user exists;
gnome lets GDM launch its initial-setup session (Operator's GTK wizard)
when no accounts exist.

The non-DE profiles (desktop, shell) run `operator-firstboot` on the
console — a fullscreen wizard in the Operator orange-and-black theme that
handles locale, keymap, timezone, hostname, recovery-key enrollment and
admin-user creation, and can be provisioned non-interactively. The wizard
cannot be aborted; it completes once the admin user is set.

### Goal

First boot should be **pretty when a human is present** and
**provisionable when they are not**. Both paths should read the same
source of truth, and the graphical path should be able to take over from
the terminal path (and vice versa) without a rebuild.

### Terminal firstboot wizard

Non-DE profiles (desktop, shell) get a single Rust wizard,
`operator-firstboot`, which replaces both `systemd-firstboot` and the old
user-creation shell script. It does everything systemd-firstboot did on the
console — locale, keymap, timezone, hostname — **except** setting a root
password (root stays locked; admins log in via the wheel group), and adds
admin-user creation. The UI is a crossterm-based fullscreen dialog in the
Operator orange-and-black theme; the crate lives in
`components/operator-firstboot/app` and `scripts/setup` stages the binary
into the component tree.

The stock `systemd-firstboot.service` is removed from every image (in the
always-on operator-core component — it must not block the DE profiles'
first boot at an interactive root-password prompt), and the terminal wizard
component itself is gated off from the cosmic and gnome builds — both DE
profiles have their own graphical first boot. As a belt-and-braces measure
the DE profiles also strip the wizard's files from the build.

The wizard runs as a oneshot before the login gate, with the credentials it
understands imported. Its behaviour:

1. Skips silently if a real user already exists — the same
   "has a real user been created?" check the cosmic greeter wrapper uses,
   so the two wizards never fight. The check asks the system via NSS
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
   unrecoverable when the TPM fails. The menu's "Recovery key" item can be
   opened again at any time to re-view the key before finishing.
5. Settings are written factory-symlink-aware: `/etc/locale.conf` is a
   symlink into the read-only `/usr` and must be replaced, not written
   through.
6. User creation is delegated to the shared `operator-provision` engine
   (`create-user`; the same path the graphical wizard uses), which creates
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

The root password is deliberately **not** settable — root is locked and
stays locked; admin access is via the wheel group.

When `firstboot.username` is present, `operator-firstboot` creates that
user non-interactively using the matching `passwd.*` and
`ssh.authorized_keys.*` credentials, so a fully-credentialed machine never
prompts.

On the cosmic and gnome profiles the same credential set is consumed by
`operator-provision.service`, which runs the engine during sysinit —
before the display manager. A fully-credentialed machine therefore never
shows the graphical wizard either: the admin user exists by the time the
greeter/GDM looks, and the boot lands on the login screen.

Credentials can arrive on the ESP, per-UKI, on the kernel command line, or
TPM-sealed via `systemd-creds` for secrets in transit. When every step is
covered, first boot runs non-interactively and the machine boots straight
to a provisioned state — a fully automated install from a flashed image
(or PXE boot later).

Note: whether a VM boot shows any wizard depends on the `Credentials=`
block in `mkosi.local.conf` (mkosi injects credentials via SMBIOS). With
the example block enabled, every wizard step is satisfied and the DE
profiles boot straight to the login screen; comment it out to exercise the
interactive paths.

### Graceful handoff

The decision differs per profile but always answers the same question:
**"has a real user been created?"**

- **cosmic**: the greeter wrapper counts real accounts via NSS — none ->
  run the graphical wizard; users exist -> start the greeter.
- **gnome**: GDM's `wants_initial_setup` asks AccountsService whether any
  accounts exist — none -> launch the initial-setup session (Operator's
  GTK wizard); users exist -> show the login screen.
- **desktop/shell**: `operator-firstboot` skips itself silently when
  a real user already exists.

Both DE paths pick up users from `/etc/passwd` and, via nss-systemd, any
user bound in with `systemd-nspawn --bind-user=`, so a container with a
host user bound into it boots straight past first boot. Homed users are
likewise visible via nss-systemd:

1. Boot; on cosmic/gnome `operator-provision.service` applies any
   provisioning credentials before the display manager starts.
2. The greeter wrapper (cosmic) or GDM (gnome) checks for a real user.
3. No user -> start the first-boot path:
   - cosmic profile: graphical wizard
   - gnome profile: GDM initial-setup session -> Operator GTK wizard
   - otherwise: `operator-firstboot` on the console
4. User created (a **systemd-homed** user on desktop-family profiles) ->
   skip first boot; start the greeter/login.

The wizards never fight because they are mutually exclusive by profile. A
machine provisioned by credentials still ends up with a real user and
boots to the normal login screen on subsequent boots.

### No fallback account

There is **no bootstrap/fallback login account** on any profile. The old
`wizard` account (cosmic) was removed: the greeter runs under the
`cosmic-greeter` system user, which is created by the cosmic-greeter/greetd
packages and is not a login account. A machine with no users always boots
into one of the wizards (terminal on base desktop/shell, cosmic GUI on
cosmic, GDM's initial-setup session on gnome), and the first real admin user
is created there or from provisioning credentials. This removes every
well-known-password login from the image.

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

The policy currently covers the firmware (PCRs 0-3), Secure Boot policy
(PCR 7) and system-extension/shim measurements (PCRs 13-14). It does *not*
cover the kernel measurement (PCR 11): the UKI carries no pcrlock
description, so Secure Boot's signature is what pins the kernel for now.

## Status / TODOs

The status of individual items (handoff tests, the v256 ESP policy
credential) is tracked in the top-level `TODO`; see also
`docs/testing-strategy.md` for what is covered by tests.