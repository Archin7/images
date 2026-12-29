# Operator

Operator is a pragmatic, high-stability Linux® based operating system.

Operator is a desktop operating system. The default desktop is a **Hyprland**
session running the **Noctalia** desktop shell (see the section below). It is
designed to be infinitely hackable while retaining all security and stability
guarantees.

Like systems such as MacOS or Android, there is a meaningful difference between
system software and application software due to the system being distributed as
an image, rather than as individual packages.

To install software, users can go through one of three main methods:
1. Installing it via Flatpak (preferred)
2. Installing it within a `systemd-nspawn` container
3. Extending the system directly using `systemd-sysext`

Desktop profiles ship **GNOME Web (Epiphany)** as the default browser. It is
baked into the signed system image as an offline flatpak bundle and activated
into `/var/lib/flatpak` on first boot (no network needed), so it is present
from the first login. It remains a normal, removable system Flatpak
(`flatpak uninstall org.gnome.Epiphany`) that updates via `flatpak update`.

## Principles

1. Forgiving. If a competent administrator accidentally bricks their Operator
   installation, it's the system's fault.
2. Same everywhere. Every Operator machine on the same release runs the same set
   of core packages and system software.
3. Low maintenance. A well-configured (or default) Operator machine should
   require little intervention to continue running.
4. Freedom. Operator is Free Software, and as such, an operator may use it as
   they please.

## Repository

This repository hosts the mkosi configurations for Operator.

## Building

The Operator image is built using [mkosi](https://github.com/systemd/mkosi).
The distribution and release are fixed in `mkosi.conf` (`Distribution=fedora`,
`Release=45`).

The following command builds the final bootable disk image:

make build

The generated image is at
`mkosi.output/Operator_<version>_<arch>.raw`.

### Booting

make vm             # serial console
make vnc            # VNC with virtio GPU
make spice          # SPICE with virtio GPU
make ssh            # SSH into the running VM via vsock (mkosi ssh)

The build is configured in `mkosi.conf`. Profile-specific configs are in
`mkosi.profiles/`.

### Local overrides

Local overrides go in `mkosi.local.conf` (not tracked by git). Start from
[`mkosi.local.conf.example`](mkosi.local.conf.example):

```sh
cp mkosi.local.conf.example mkosi.local.conf
```

### Secure Boot

Operator images are pre-signed for UEFI Secure Boot with the Operator signing
key. PK/KEK/db `.auth` enrollment files are placed on the ESP under
`\loader\keys\auto` at build time (via mkosi's `SecureBootAutoEnroll=`), so
when your firmware is in **setup mode**, systemd-boot enrolls them
automatically on first boot. If your firmware is not in setup mode, enroll the
certificate manually (`mokutil --import`, or your firmware's key-management
UI).

### Hyprland + Noctalia (default desktop)

> Hyprland with Noctalia is Operator's default desktop and the profile new
> desktop work lands on. See `docs/shell.md`.

The `shell` profile (enable `desktop,shell`) provides greetd + tuigreet and a
Hyprland session with Noctalia as the desktop shell. Noctalia comes from
Fedora's repositories. Hyprland is not packaged by Fedora 44/45, so it is
pulled from a third-party COPR at build time. Read `docs/shell.md` before
building.

All desktop-family profiles (desktop, shell) create **systemd-homed** users
with per-user LUKS-encrypted homes on a dedicated home partition. First boot
runs the terminal `operator-firstboot` wizard. See `docs/install-flow.md` for
the full first-boot flow.

If you get stuck at "authenticating...", see `docs/known-issues.md`.

See `docs/` for more: [architecture](docs/architecture.md),
[branding & services](docs/branding-and-services.md), [auth](docs/auth.md),
[first-boot](docs/install-flow.md),
[live installer](docs/live-install.md),
[boot counting](docs/boot-counting.md),
[OTA updates](docs/ota-updates.md), [update server](docs/update-server.md),
[testing](docs/testing-strategy.md),
[development](docs/development.md),
[Hyprland/Noctalia shell](docs/shell.md),
[release pinning](docs/rawhide.md), [releases](docs/releases.md).

## Dependencies

- [mkosi](https://github.com/systemd/mkosi) — current main branch
- Python ≥ 3.13 (via `uv`)

### Python dependencies

Install with `make init && uv sync`. `make init` drops a stale
`vendor/mkosi/build`: uv builds the vendored mkosi from that tree, and a
build directory left behind by an older checkout is packaged into the
installed module as a mixed install. `make setup` runs the same guard and
also builds the Rust helpers.

## Targets

Every operation goes through the root `Makefile`. `make help` lists the
full set; `make doctor` prints the resolved paths, ports and keys. The
tooling is worktree-aware, so several checkouts can run at once; see the
Worktrees section in `AGENTS.md`.

| Command | Description |
|---------|-------------|
| `make build` | Build the image (`uv run mkosi -B -f`); `PROFILES=a,b` overrides `mkosi.local.conf` |
| `make live` | Build the production image and the live installer (`Operator-Live`) |
| `make iso` | Build the live installer as a CD/DVD ISO 9660 medium |
| `make sign KIND=live` | Sign a built `unsigned` image on the signing host (see `docs/releases.md`) |
| `make install-test` | Boot the live image in a two-disk VM to test `operator-install` |
| `make iso-test` | Boot the live ISO from a virtual CD-ROM drive (OVMF) |
| `make distclean` | Clean everything; `SHARED=yes` also drops the shared package cache |
| `make vm` | Boot via serial console |
| `make vm-no-tpm` | Boot with no TPM (passphrase first boot) |
| `make test-no-tpm` | End-to-end no-TPM passphrase test (needs build) |
| `make vnc` | Boot with VNC on this worktree's port (`-vga virtio`) |
| `make spice` | Boot with SPICE on this worktree's port |
| `make ssh` | SSH into the running VM via vsock (mkosi ssh) |
| `make update` | Update the installed system via `mkosi sysupdate` (host-side) |
| `make serve` | Serve update artifacts over HTTP for dev OTA |
| `make publish` | Publish a signed update set to any S3-compatible store (see `docs/update-server.md`) |
| `make prerelease` | Stage unsigned artifacts in the prerelease store for local signing |
| `make release` | Fetch a staged build, sign it locally, publish to the release store |
| `make sign-updates` | Sign the update manifest (SHA256SUMS + .gpg) |
| `make update-key` | Create/stage the dev update-signing key |

## License

This project is based on [ParticleOS](https://github.com/systemd/particleos),
which is originally licensed under the GNU Lesser General Public License 2.1.
The Operator Project invokes LGPL§3 to relicense the Library under the terms of
the GNU General Public License 3.0 in order to ensure the work is as copylefted
as possible under law.

**The ISO images, configurations and all other code works under the Operator
project are licensed under the [GNU General Public License 3.0](./LICENSE-V3).**
This means that you have a non-revocable, non-exclusive right to use the system,
read and modify the code, share copies and share your modified copies.

To the extent possible under law, [the copyrights and related or neighboring
rights to the documentation and art assets are fully waived](https://creativecommons.org/publicdomain/zero/1.0/).

Software used inside Operator which is not a part of the Operator Project are
licensed under their own licenses.

