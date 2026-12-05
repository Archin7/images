# Live installer

Operator can be installed from a **live image** — a bootable medium that
loads Operator itself, then flashes a pristine production image to a target
disk. This matches the "install = flash image + first boot" thesis from
[install-flow.md](install-flow.md): the target receives the production `.raw`
byte-for-byte, and everything else (root/swap/home, provisioning) happens on
the target's own first boot.

## Why a separate image

The production image must never contain a live mode. mkosi UKI profiles are
joined into the single main UKI, so a `live` profile in the production build
would add a "Live System" boot entry to every installed system. The old
installer (removed in commit `9b99ac5`) did exactly this and leaked a live
boot entry + installer tooling into installed disks.

Instead, `live` is a **separate build profile**:
`mkosi.profiles/live/mkosi.conf`. It is only active when building with
`Profiles=...,live`, so production builds (`make build`) never include it.
The live image is a distinct artifact (`Operator-Live_*.raw`).

## The live image

- Same signed `/usr` as any Operator image, mounted **read-only**
  (`mount.usr=dissect`).
- **Root on tmpfs** (`root=tmpfs`), so the live medium itself is never
  written or re-partitioned — the USB stays pristine.
- Boots to a tty **autologin as `live`** (password `live`, sudo NOPASSWD)
  thanks to `operator-live-setup.service` (gated on the `operator.live`
  cmdline marker; never runs on an installed system).
- `systemd-repart`, the first-boot wizard, provisioning, pcrlock and
  sysupdate are masked — none of the normal first-boot machinery runs.
- Network SSH (the TCP listener `sshd.socket`) is masked, so the `live`
  account — autologin on the tty with NOPASSWD sudo — is not reachable over
  the LAN. The host-only vsock socket (`sshd-vsock.socket`) stays, which is
  what `mkosi ssh` uses to reach the live VM (see "Testing in a VM").
  Console/serial access (including a BMC serial console) is still
  passwordless by design.
- Ships the production image as the payload at
  `/usr/install/operator.raw`.

## CD/DVD medium (ISO 9660)

`make iso` builds the live installer and publishes it as
`mkosi.output/Operator-Live_<version>_<arch>.iso`, an ISO 9660 medium with
an El Torito EFI boot entry. It is the same image as the USB `.raw` (a
hardlink where the filesystem allows), so the two media are never out of
sync and `make sign KIND=live` signs both.

The live profile sets `ElTorito=yes`, so systemd-repart (from the Fedora 45
tools tree, >= 261) writes an ISO 9660 volume descriptor and an El Torito
boot catalog whose EFI entry points at the image's ESP. The ISO 9660
filesystem itself is only a small descriptor stub: the installer content
lives in the GPT partitions, so do not expect to mount the medium and copy
files out of it.
The base configuration pins `ElTorito=no`, so the live medium is the only
CD-bootable artifact Operator produces; a production `.raw` stays a plain
disk image.

Booting from an optical device takes a different path from USB. The kernel
exposes no partition nodes for `sr0`, so systemd's `mount.usr=dissect`
attaches the medium to a loop device through `systemd-loop@<dev>.service`,
which runs `systemd-dissect`. That binary lives in `systemd-container` and
is not part of mkosi's initrd by default, so the live profile adds
`InitrdPackages=systemd-container`. Without it the unit fails ("Unable to
locate executable /usr/bin/systemd-dissect"), the by-designator `usr`
device times out after 45 s and the boot drops to emergency mode.

`make iso` checks the artifact with `file`, `blkid` and `xorriso` (ISO
9660, El Torito boot record, EFI boot image) and publishes it.
`PAYLOAD=<signed production .raw>` skips the production build, exactly like
`make live`.

Verified in QEMU: `make iso-test` boots it from a virtual CD-ROM with OVMF,
and the initrd dissects `/usr` off the medium and starts the live root. The
serial console stops at switch-root, so an interactive login prompt is not
part of the recorded evidence. Real optical drives and burners are not tested.

`make iso-test` boots the newest ISO from QEMU's CD-ROM drive with OVMF
(the medium is EFI-only, so SeaBIOS has nothing to run) and fails unless the
firmware reports the DVD-ROM drive and the live root comes up from the
medium. A failing run prints the by-designator `usr` wait when the log has
it, plus the last serial lines, so the stall is visible without a
screenshot:

```sh
qemu-system-x86_64 -machine q35 -m 4096 -smp 4 \
    -drive if=pflash,format=raw,readonly=on,file=$OVMF_CODE \
    -drive if=pflash,format=raw,file=.state/iso-test-vars.fd \
    -cdrom mkosi.output/Operator-Live_<version>_<arch>.iso \
    -boot order=d,menu=off -display none \
    -serial file:.state/iso-test-serial.log -monitor none -no-reboot
```

The serial log stays in `.state/iso-test-serial.log`. `OVMF_CODE` and
`OVMF_VARS` default to the system firmware under `/usr/share/edk2/ovmf/`.

## Installing

1. Build the live image:
   ```sh
   make live
   ```
   This builds the production image (your `mkosi.local.conf` profiles),
   stages it as the payload, then builds the live image. For a release, pass
   `PAYLOAD=<signed production .raw>` instead of rebuilding: the payload
   must be signed, because the target boots it under `usr=signed`, and
   `build-live` refuses to stage an unsigned image. See
   [releases.md](releases.md) for the two-host signing order.

2. Burn the live image to a USB drive:
   ```sh
   make burn /dev/sdX    # with the Operator-Live .raw selected
   ```

3. Boot the machine from the USB. It loads Operator's live session and
   drops you into an autologin shell as `live`.

4. Run the installer on the target disk (e.g. `/dev/sda`):
   ```sh
   operator-install /dev/sda
   ```
   It escalates via sudo itself (the live user has NOPASSWD sudo), verifies
   the payload against the sha256 recorded at build time, confirms, optionally
   clears the TPM, then dd's `/usr/install/operator.raw` to the disk and
   reboots.

5. Remove the USB. The disk boots normally through systemd-boot into the
   first-boot wizard — a stock Operator install with no live content.

## Testing in a VM

`make install-test` boots the live image in a two-disk VM:
`vda` = the live image, `vdb` = an empty 40G target. `vdb` has
`bootindex=0`, so after `operator-install /dev/vdb` and a reboot, the VM
boots the installed system.

```sh
make live
make install-test    # then, in the VM: operator-install /dev/vdb
```

The installer is driven interactively on the serial console (or via
`mkosi ssh`). After the flash, `systemctl reboot` (or the installer's
prompt) boots the installed disk.

## Caveats

- **The payload is a whole image, not a shared `/usr`.** `operator-install`
  promises the target a byte-for-byte pristine image, so the live medium
  carries the complete production `.raw`. A single-pass image sharing the
  production `/usr` (CopyBlocks) was considered but would weaken that
  contract and leave nowhere for the live-only tooling to live.
- **The pristine `.raw` is never mutated by VM boots.** `mkosi vm` / `mkosi
  boot` boot a persistent `.mutable` sibling of the build output (the fork's
  `mutable_image` mechanism): it is re-created from the pristine image when
  missing or after a rebuild, and otherwise accumulates runtime state. So a
  shipped image can't become "used" by being booted. `mkosi burn` and
  `operator-install` always flash the pristine `.raw`.
- **Never stage a "used" production `.raw` as the payload.** Defense in
  depth: a `.raw` that predates the `.mutable` mechanism (or was booted with
  an older mkosi) may carry root/swap/home partitions with LUKS tokens bound
  to a gone TPM; flashing it would demand a recovery key on first boot.
  `make live` verifies the payload is pristine (no root/swap/home
  partitions) and refuses to stage a grown image. `make build` always
  produces a pristine `.raw`.
- **mkosi build history**: `mkosi summary` / `mkosi vm` recover the *last
  built* config from `.mkosi-private/history/latest.json`. After
  `make live`, `make vm` boots the live image. Running
  `make build` again restores production history. `make build` itself
  never reads history, so production images are always clean.
- **TPM in VMs**: swtpm *can* unseal a freshly-created LUKS volume, and it
  implements the `PolicyAuthorizeNV` command systemd-pcrlock needs, so the
  VM exercises the full pcrlock bind-and-unlock path (see
  install-flow.md#pcrlock). The smoke tests prove a pristine first boot
  unlocks root and boots to the wizard. A recovery-key prompt indicates a
  pre-provisioned (used) image was flashed, not that VM TPMs are
  fundamentally broken. The normal first boot generates and shows its own
  recovery key in the `operator-firstboot` wizard.