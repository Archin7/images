# Install Flow

## Thesis

Operator follows the image-based model from
["Fitting Everything Together"](https://0pointer.net/blog/fitting-everything-together.html)
and ParticleOS: there is no installer. "Installing" an Operator machine
means flashing a disk image and booting it once. Everything the system
needs to become a usable machine happens on first boot, on the machine
itself, with keys generated locally.

    install  = flash image + first boot
    reinstall = factory reset + first boot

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
- `mkosi.extra/usr/lib/repart.d/` — configs that ship **inside** `/usr`
  and are consumed by `systemd-repart` at first boot on the target.

## First boot: crypto init on the target

On the target's first boot, `systemd-repart` runs from the initrd and
creates the state partitions from `/usr/lib/repart.d/`:

| Partition              | Type    | Format | Encrypted | FactoryReset |
|------------------------|---------|--------|-----------|--------------|
| root                   | `root`  | btrfs  | tpm2      | yes          |
| swap                   | `swap`  | swap   | tpm2      | yes          |
| home                   | `home`  | btrfs  | no        | yes          |
| `/usr` (version B)     | `usr`   | erofs  | (verity)  | —            |

The B-slot repart configs (`Label=_empty`, `NoAuto=1`) pre-allocate the
A/B update slot; `systemd-sysupdate` fills them on the first update.

Keys are generated **on the target**, never pre-provisioned: the LUKS
tokens are enrolled to the target TPM2 by repart itself. This is what
makes `dd`-ing the image to arbitrary hardware safe — nothing in the
image is bound to the build machine.

Root carries `/var` as a subvolume, so `/etc`, `/var` and `/home` all
live on the writable, encrypted filesystem while `/usr` stays read-only
and verity-protected.

## First-boot services

Three services run on first boot (`ConditionFirstBoot=yes`) to finish
the job:

| Service | Purpose |
|---------|---------|
| `systemd-pcrlock-make-policy.service` | Predict PCR state and store an access policy in a TPM2 NV index |
| `operator-pcrlock-enroll.service`     | Re-enroll root/swap LUKS tokens against that policy (PCRs 0+7+11) |
| `operator-luks-recovery-enroll.service` | Enroll a human recovery key for root/swap, print it on the tty |
| `operator-create-oper.service`        | Create the `oper` bootstrap account (cosmic profile only) |

See [pcrlock](#pcrlock) below for what the first two actually do.

## Provisioning

### The problem

The desktop (cosmic) profile gets a graphical first-boot wizard
(`operator-first-setup-cosmic`), routed by `operator-greeter-wrapper`:
no real user in `/home` -> start the wizard; users exist -> start the
greeter.

The non-cosmic profiles (desktop, server) run `systemd-firstboot` on the
console (it ships enabled via Fedora's
`/usr/lib/systemd/system/sysinit.target.wants/systemd-firstboot.service`
symlink, no preset needed). That gives a plain terminal prompt flow — no
wizard, and no way to provision non-interactively.

### Goal

First boot should be **pretty when a human is present** and
**provisionable when they are not**. Both paths should read the same
source of truth, and the graphical path should be able to take over from
the terminal path (and vice versa) without a rebuild.

### Terminal firstboot wizard

The console path is split in two:

1. `systemd-firstboot`, which Fedora ships already enabled (a static
   `sysinit.target.wants/` symlink; it has no `[Install]` section and
   needs no preset). It prompts for locale, keymap, timezone and root
   password on the console, and its LUKS recovery-key step is delegated
   to `operator-luks-recovery-enroll`.
2. `operator-firstboot.service`, a custom terminal wizard that creates
   the first **user account** — the one thing `systemd-firstboot` cannot
   do (it only sets the root password).

`operator-firstboot.service`:

```
[Unit]
Description=Operator first boot (create admin user)
ConditionFirstBoot=yes
After=systemd-firstboot.service            # systemd config first
After=operator-luks-recovery-enroll.service
# ^ that service runs with TTYVHangup=yes, which SIGHUPs any other
#   process holding the console; wait for it to release the tty.
After=local-fs.target                      # /home is a separate partition
Before=systemd-user-sessions.service       # block login until user exists

[Service]
Type=oneshot
RemainAfterExit=yes
StandardInput=tty
StandardOutput=tty
StandardError=tty
TTYReset=yes
ExecStart=/usr/lib/operator/operator-firstboot
ImportCredential=firstboot.username
ImportCredential=passwd.hashed-password.*
ImportCredential=passwd.plaintext-password.*
ImportCredential=ssh.authorized_keys.*

[Install]
WantedBy=sysinit.target
```

`/usr/lib/operator/operator-firstboot` (a script, mirroring the
`operator-greeter-wrapper` pattern):

1. Read the `firstboot.username` credential; if present, create the user
   non-interactively from `passwd.*.<username>` and
   `ssh.authorized_keys.<username>` — the provisionable path.
2. No credential -> prompt on the console tty for username, password and
   confirmation.
3. In both cases it calls `operator-create-user` (the same
   `useradd -U -G wheel,systemd-journal` path the graphical wizard uses),
   so sudoers/wheel semantics stay identical.
4. Skip silently if a real user already exists in `/home` — the same
   "has a real user been created?" check that
   `operator-greeter-wrapper` uses, so the two wizards never fight.

So systemd keeps doing what it is good at (locale/keymap/timezone/root
password, fully credential-aware), and Operator owns user creation,
which is genuinely out of systemd's purview.

### Provisionable first boot

`systemd-firstboot` reads these credentials before prompting, and skips
any step for which a credential is present. `operator-firstboot` reads
its own for user creation. Recognised credentials:

| Credential | Step it satisfies |
|------------|-------------------|
| `firstboot.locale` | locale |
| `firstboot.keymap` | keyboard layout |
| `firstboot.timezone` | timezone |
| `firstboot.hostname` | hostname |
| `passwd.hashed-password.root` | root password |
| `ssh.authorized_keys.root` | SSH access for root |
| `firstboot.username` | admin username (terminal wizard) |
| `passwd.hashed-password.<user>` | admin user password |
| `ssh.authorized_keys.<user>` | SSH access for the admin user |
| `network.*` | networkd/udev network config |

When `firstboot.username` is present, `operator-firstboot` creates that
user non-interactively using the matching `passwd.*` and
`ssh.authorized_keys.*` credentials, so a fully-credentialed machine
never prompts.

Credentials can arrive on the ESP
(`/loader/credentials/*.cred`, measured into PCR 12), per-UKI
(`*.efi.extra.d/*.cred`), on the kernel command line
(`systemd.set_credential=`), or TPM-sealed via `systemd-creds` for
secrets in transit. When every step is covered, first boot runs
non-interactively and the machine boots straight to a provisioned state
— a fully automated install from a flashed image (or PXE boot later).

Note: `just vm` boots through `mkosi vm`, which auto-injects credentials
(`firstboot.locale`, `firstboot.timezone`, `passwd.plaintext-password.root`
from `[Runtime] Credentials=`, and `ssh.authorized_keys.root`) via SMBIOS
table `type=11` to make the test boot reproducible. Every
`systemd-firstboot` prompt is therefore satisfied in the VM and the wizard
never appears interactively. That is expected; the terminal wizard only
shows on real flashed hardware or in a VM booted without those credentials.

### Graceful handoff

The decision lives where `operator-greeter-wrapper` already puts it:
**"has a real user been created in `/home`?"**

1. Boot; wrapper checks for a real user in `/home`.
2. No user -> start the first-boot path:
   - cosmic profile: graphical wizard (`operator-first-setup-cosmic`)
   - otherwise: `systemd-firstboot` + `operator-firstboot` on the console
3. User created -> skip first boot; start the greeter/login.

The two wizards never fight because they are mutually exclusive by
profile. A machine provisioned by credentials still ends up with a real
user and boots to the normal login screen on subsequent boots.

### The `oper` bootstrap account

`oper` (uid 1000, wheel + systemd-journal, password `oper`) is created at
first boot by `operator-create-oper.service`. It exists **only in the
cosmic profile**, where the graphical wizard is the primary provisioning
path and the fallback account keeps a headless/couldn't-reach-the-wizard
machine usable.

The base desktop/server profiles have no `oper` account at all — they use
`systemd-firstboot` plus `operator-firstboot` instead — so they never
expose a well-known-password login. See
`mkosi.profiles/cosmic/mkosi.extra/usr/lib/systemd/system/` for the
service and
`mkosi.profiles/cosmic/mkosi.extra/usr/lib/systemd/system-preset/` for
its enablement.

Wherever it exists, `oper` must **not** survive first boot as a viable
login once a real admin user exists — it is a bootstrap credential with
a well-known password. Operator implements option 1 below: the shared
`/usr/lib/operator/operator-create-user` script (called by both the
graphical wizard and the terminal `operator-firstboot`) locks `oper`
(`passwd -l oper`) at user-creation time, so a fully-provisioned machine
never exposes a known password login.

1. Lock `oper` once a real user is created (keep the account, revoke the
   password). — **implemented**
2. Delete `oper` when the first real user is created.

The wizard/credential path should handle this at user-creation time, so
a fully-provisioned machine never exposes a known password login.

## Factory reset = install

`FactoryReset=yes` is set on root, swap and home in
`/usr/lib/repart.d/`. The `factory-reset` UKI profile boots with
`systemd.factory_reset=1`; on the next boot `systemd-repart` wipes
those partitions and the machine runs first boot again, exactly like a
fresh flash.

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

- [x] Implement `operator-firstboot` (script + service + presets:
      enable in base, disable in cosmic)
- [x] Credential recognition + skip-step logic
- [x] `oper` bootstrap account locking on first real user (in
      `operator-create-user`, shared by wizard and terminal path)
- [ ] Handoff test between terminal and graphical wizards
- [ ] Decide recovery-key UX (wizard prompt vs. tty prompt)
- [ ] Adopt v256 ESP policy-credential for initrd unlock (removes
      first-boot chicken-and-egg)
