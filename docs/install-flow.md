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

## What ships in the image

The shipped image contains only four partitions (see `mkosi.repart/`):

| Partition | Type | Notes |
|-----------|------|-------|
| ESP | `esp` | systemd-boot, UKIs |
| `/usr` (A) | `usr` | erofs, verity, read-only |
| verity hash | `usr-verity` | |
| verity sig | `usr-verity-sig` | Secure Boot + PKCS#7 |

There is **no root, no swap, no home, no B slot** in the shipped image.
Those are created on first boot.

Note the split between build-time and runtime partitioning:

- `mkosi.repart/` — what mkosi writes into the **shipped** image.
- `components/operator-core/mkosi.extra/usr/lib/repart.d/` — configs that
  ship **inside** `/usr` and are consumed by `systemd-repart` at first boot
  on the target.

## First boot: crypto init on the target

On the target's first boot, `systemd-repart` runs from the initrd and
creates the state partitions from `/usr/lib/repart.d/`:

| Partition              | Type    | Format | Encrypted | FactoryReset |
|------------------------|---------|--------|-----------|--------------|
| root                   | `root`  | btrfs  | tpm2      | yes          |
| swap                   | `swap`  | swap   | tpm2      | yes          |
| `/usr` (version B)     | `usr`   | erofs  | (verity)  | —            |

The B-slot repart configs (`Label=_empty`, `NoAuto=1`) pre-allocate the
A/B update slot; `systemd-sysupdate` fills them on the first update.

Keys are generated **on the target**, never pre-provisioned: the LUKS
tokens are enrolled to the target TPM2 by repart itself. This is what
makes `dd`-ing the image to arbitrary hardware safe — nothing in the
image is bound to the build machine.

Root carries `/var` and `/home` as subvolumes, so `/etc`, `/var` and
`/home` all live on the writable, encrypted root filesystem while
`/usr` stays read-only and verity-protected.

## First-boot services

These services run around first boot to finish the job (the Operator
units gate themselves with `ConditionFirstBoot=yes`;
`systemd-pcrlock-make-policy` re-runs on every measured boot):

| Service | Purpose |
|---------|---------|
| `systemd-pcrlock-make-policy.service` | Predict PCR state and store an access policy in a TPM2 NV index |
| `operator-pcrlock-enroll.service`     | Re-enroll root/swap LUKS tokens against that policy (PCRs 0+7+11) |
| `operator-firstboot.service`          | Terminal wizard — settings, admin user, **and LUKS recovery-key enrollment** (non-DE profiles) |
| `operator-provision.service`          | Apply provisioned credentials: settings, admin user, SSH keys (cosmic + gnome profiles) |
| `operator-luks-recovery-enroll.service` | Console recovery-key enrollment (cosmic + gnome — no terminal wizard there) |
| `operator-create-wizard.service`      | Create the `wizard` bootstrap account (cosmic profile only) |

See [pcrlock](#pcrlock) below for what the first two actually do.

## Provisioning

### The problem

The desktop (cosmic and gnome) profiles get a graphical first-boot wizard:
cosmic routes `operator-greeter-wrapper` to its own wizard when no real user
exists in `/home`; gnome lets GDM launch gnome-initial-setup (new-user mode)
when no accounts exist.

The non-DE profiles (desktop, server) run `operator-firstboot` on the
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

Non-DE profiles (desktop/server) get a single Rust wizard,
`operator-firstboot`, which replaces both `systemd-firstboot` and the old
user-creation shell script.
It does everything systemd-firstboot did on the console — locale, keymap,
timezone, hostname — **except** setting a root password (root stays
locked; admins log in via the wheel group), and adds admin-user creation.
The UI is a crossterm-based fullscreen dialog in the Operator
orange-and-black theme; the crate lives in `components/operator-firstboot/app`
and `scripts/setup` stages the binary into the component tree.

The stock `systemd-firstboot.service` is removed from every image
(`RemoveFiles=` in `components/operator-core/mkosi.conf` — it must apply
on the DE profiles too, see that file), and the terminal wizard component is
excluded from cosmic and gnome builds with `[Match] Profile=!cosmic`
`Profile=!gnome` — both DE profiles have their own graphical first boot.

`operator-firstboot.service`:

```
[Unit]
Description=Operator first boot (system configuration and admin user)
ConditionFirstBoot=yes
After=local-fs.target                      # /home is a subvolume on root
After=systemd-tmpfiles-setup.service       # /var/spool/mail for useradd
Before=systemd-user-sessions.service       # block login until user exists

[Service]
Type=oneshot
RemainAfterExit=yes
StandardInput=tty
StandardOutput=tty
StandardError=tty
TTYReset=yes
ExecStart=/usr/lib/operator/operator-firstboot
ImportCredential=firstboot.locale
ImportCredential=firstboot.keymap
ImportCredential=firstboot.timezone
ImportCredential=firstboot.hostname
ImportCredential=firstboot.username
ImportCredential=passwd.hashed-password.*
ImportCredential=passwd.plaintext-password.*
ImportCredential=ssh.authorized_keys.*

[Install]
WantedBy=sysinit.target
```

`operator-firstboot` (Rust, `components/operator-firstboot/app`):

1. Skips silently if a real user already exists — the same
   "has a real user been created?" check `operator-greeter-wrapper` uses,
   so the two wizards never fight. The check asks the system via NSS
   (`getent passwd`) and counts any account with a uid in the real-user
   range `[1000, 60000)` that isn't `wizard` (excluding `nobody` and
   systemd dynamic users, which would otherwise always match); because
   `nsswitch.conf` includes the `systemd` module, a user
   bound in via `systemd-nspawn --bind-user=` (served as a userdb record
   from `/run/host/userdb/`) is detected too, so the wizard skips in
   containers whose user comes from the host.
2. Applies any step whose credential is present (locale, keymap, timezone,
   hostname, username+password) — the provisionable path, no prompts.
3. Anything not provisioned is collected by the fullscreen TUI: a centered
   menu of locale/keymap/timezone/hostname/admin-user/recovery-key with solid
   orange bars top and bottom, case-insensitive filtered selection lists, and a
   single admin-user form (username/password/confirm) with live zxcvbn
   strength feedback and a submit button that stays grayed out until the
   username is available and the password clears the policy (>= 8 chars,
   zxcvbn >= 3).
4. Recovery-key enrollment is folded into the wizard: if the LUKS root
   volume has no recovery key yet, the wizard **always** enrolls one on
   boot — it runs `systemd-cryptenroll --recovery-key`, captures the
   generated key from the tool's stdout, and shows it (as a scannable QR
   code and as text) on two fullscreen steps that must be acknowledged
   before finishing. Enrollment runs before the menu the moment a key is
    needed, and is not optional: if it ever fails the dialog retries, since
    a missing recovery key means the data is unrecoverable when the TPM
    fails. The menu's "Recovery key" item can be opened again at any time
    to re-view the key (QR + text) before finishing.
5. Settings are written factory-symlink-aware: `/etc/locale.conf` is a
   symlink into the read-only `/usr` and must be replaced, not written
   through.
6. User creation is delegated to the shared `operator-provision` engine
   (`create-user`; the same path the graphical wizard uses), which also
   locks the `wizard` bootstrap account.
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
| `network.*` | networkd config (consumed natively by systemd-networkd, not by the wizards) |

The root password is deliberately **not** settable — root is locked and
stays locked; admin access is via the wheel group.

When `firstboot.username` is present, `operator-firstboot` creates that
user non-interactively using the matching `passwd.*` and
`ssh.authorized_keys.*` credentials, so a fully-credentialed machine
never prompts.

On the cosmic and gnome profiles the same credential set is consumed by
`operator-provision.service`, which runs `operator-provision run` in
sysinit — before the display manager. A fully-credentialed machine
therefore never shows the graphical wizard either: the admin user exists
by the time the greeter/GDM looks, and the boot lands on the login screen
(cosmic-greeter via the greeter wrapper, or GDM on gnome).

Credentials can arrive on the ESP
(`/loader/credentials/*.cred`, measured into PCR 12), per-UKI
(`*.efi.extra.d/*.cred`), on the kernel command line
(`systemd.set_credential=`), or TPM-sealed via `systemd-creds` for
secrets in transit. When every step is covered, first boot runs
non-interactively and the machine boots straight to a provisioned state
— a fully automated install from a flashed image (or PXE boot later).

Note: whether a VM boot shows any wizard depends on the `Credentials=`
block in `mkosi.local.conf` (mkosi injects credentials via SMBIOS table
`type=11`). With the example block enabled, every wizard step is
satisfied and the DE profiles boot straight to the login screen; comment
it out to exercise the interactive paths.

### Graceful handoff

The decision differs per profile but always answers the same question:
**"has a real user been created?"**

- **cosmic**: `operator-greeter-wrapper` counts real (non-wizard) home
  dirs under `/home` — none -> run the graphical wizard; users exist ->
  start cosmic-greeter.
- **gnome**: GDM's `wants_initial_setup` asks AccountsService whether any
  accounts exist — none -> launch gnome-initial-setup (new-user mode);
  users exist -> show the login screen.
- **desktop/server**: `operator-firstboot` skips itself silently when a
  real user already exists.

Both DE paths pick up users from `/etc/passwd` and, via nss-systemd, any
user bound in with `systemd-nspawn --bind-user=` (userdb records from
`/run/host/userdb/`), so a container with a host user bound into it boots
straight past first boot:

1. Boot; on cosmic/gnome `operator-provision.service` applies any
   provisioning credentials before the display manager starts.
2. The greeter wrapper (cosmic) or GDM (gnome) checks for a real user.
3. No user -> start the first-boot path:
   - cosmic profile: graphical wizard (`components/operator-cosmic`)
   - gnome profile: gnome-initial-setup new-user mode (launched by GDM)
   - otherwise: `operator-firstboot` on the console
4. User created -> skip first boot; start the greeter/login.

The wizards never fight because they are mutually exclusive by profile. A
machine provisioned by credentials still ends up with a real user and
boots to the normal login screen on subsequent boots.

### The `wizard` bootstrap account

`wizard` (uid 1000, wheel + systemd-journal, password `wizard`) is created at
first boot by `operator-create-wizard.service`. It exists **only in the
cosmic profile**, where the graphical wizard is the primary provisioning
path and the fallback account keeps a headless/couldn't-reach-the-wizard
machine usable.

The base desktop/server profiles have no `wizard` account at all — they use
`operator-firstboot` instead — so they never
expose a well-known-password login. See
`components/operator-cosmic/mkosi.extra/usr/lib/systemd/system/` for the
service and
`components/operator-cosmic/mkosi.extra/usr/lib/systemd/system-preset/` for
its enablement.

The gnome profile has no `wizard` account either: GDM launches
gnome-initial-setup itself when there are no accounts, so a
well-known-password bootstrap account would both be unnecessary and block
that path (GDM counts it as an existing user and shows the login screen
instead of initial setup).

Wherever it exists, `wizard` must **not** survive first boot as a viable
login once a real admin user exists — it is a bootstrap credential with
a well-known password. Operator implements option 1 below: the shared
`operator-provision` engine (called by both wizards and by the DE-profile
credential-provisioning unit) locks `wizard` (`passwd -l wizard`) at
user-creation time, so a fully-provisioned machine never exposes a known
password login.

1. Lock `wizard` once a real user is created (keep the account, revoke the
   password). — **implemented**
2. Delete `wizard` when the first real user is created.

The wizard/credential path should handle this at user-creation time, so
a fully-provisioned machine never exposes a known password login.

## Factory reset

`FactoryReset=yes` is set on root and swap in
`/usr/lib/repart.d/`. With `systemd.factory_reset=1` on the kernel
cmdline, the next boot's `systemd-repart` wipes those partitions and the
machine runs first boot again, exactly like a fresh flash.

The dedicated factory-reset UKI boot entries were removed — only an
admin passing the flag manually (or re-flashing) triggers it, so it can
never fire by accident.

This gives two useful properties:

- A hacked or worn-out install returns to a known-good state.
- Wiping sensitive data is done by the crypto layer itself (the old
  keys are gone), not by `shred`.

## pcrlock

Classic TPM2 disk encryption binds the LUKS key to fixed PCR values
(`--tpm2-pcrs=0+7+11`): the secret only unseals if the PCRs hold
exactly the hashes they held at enrollment time. That breaks on the
first update — a new kernel changes PCR 11/12, a firmware update
changes PCR 0-7, and the disk won't unlock until the token is
re-enrolled.

`systemd-pcrlock` fixes this with **policy-based unlocking** instead of
value-based unlocking:

1. `systemd-pcrlock` reads the TPM event log (firmware + userspace
   measurements), the current PCR values, and `.pcrlock` component
   files that define which measurements are expected.
2. It *predicts* the valid PCR states for future boots, enumerating the
   permitted variants (multiple kernels, etc.).
3. That prediction becomes a policy stored in a TPM2 **NV index**.
4. LUKS tokens are bound with `PolicyAuthorizeNV`: the disk unlocks if
   the current PCR state is one the NV-indexed policy authorises — not
   only the exact state at enrollment.

The policy lives at `/var/lib/systemd/pcrlock.json` and is re-predicted
each boot by `systemd-pcrlock-make-policy.service`. Because the policy
is a set of authorised states rather than one fixed value, updates and
kernel changes no longer brick the disk.

On Operator this appears twice:

- **Build time**: `SignExpectedPcr=no` in `mkosi.conf` — no per-volume
  pcrlock policy is embedded in the UKI; the policy is generated on the
  target at first boot instead.
- **First boot**: `operator-pcrlock-enroll.service` copies the policy,
  then re-enrolls root/swap with `--tpm2-pcrs=0+7+11` (firmware,
  Secure Boot, kernel cmdline) plus the policy. `ConditionSecurity=
  measured-uki` ensures it only runs when the system actually
  measured the boot.

The chicken-and-egg this creates: repart creates the LUKS volume with a
pcrlock-bound token, but the policy is only generated *after* the root
filesystem is mounted (it lives in `/var`). On the very first boot there
is no policy yet to unlock against. The workaround today is to run the
policy maker and re-enroll at first boot (`Wants=` in the enroll
service). Note that systemd v256+ also copies the policy to the ESP as a
credential so the initrd can unlock root *before* `/var` is available —
that is the cleaner long-term fix.

## Status / TODOs

- [x] Implement `operator-firstboot` (Rust wizard + service + presets:
      enable in base, disable in cosmic; replaces systemd-firstboot)
- [x] Credential recognition + skip-step logic
- [x] `wizard` bootstrap account locking on first real user (in
      `operator-provision`, shared by wizard and terminal path)
- [x] Recovery-key UX decided: wizard prompt with QR + key text in the
      terminal wizard; cosmic keeps the console tty fallback
- [ ] Handoff test between terminal and graphical wizards
- [ ] Adopt v256 ESP policy-credential for initrd unlock (removes
      first-boot chicken-and-egg)
