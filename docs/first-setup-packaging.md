# First-setup wizard packaging

The first-setup wizard (`operator-firstboot`) is shipped into the image as
an **extra tree**, not an RPM. `scripts/setup` builds the Rust binary with
cargo and stages it into the `operator-firstboot` component's `mkosi.extra/`
overlay; mkosi copies the whole tree onto the image.

## Directory layout

The component has two halves:

- `app/` — the Rust crate (binary `operator-firstboot`): `Cargo.toml` and
  `src/`.
- `mkosi.extra/` — the overlay applied onto the image: the systemd unit,
  its preset, and the staged wizard binary.

Other components follow the same shape: a `mkosi.extra/` overlay, plus any
crate source under `app/` if the component builds a binary.

## Why overlays and not RPMs

Updates are whole-image A/B swaps (`systemd-sysupdate`); nothing updates
independently, so per-component RPM versioning buys nothing. Extra trees
are the mkosi-native "apply onto the tree" mechanism — one model for all
content, no `rpmbuild`/`PackageDirectories` plumbing. Files that must
override upstream Fedora packages also slot into the overlay, since mkosi
applies overlays after package installation.

## Build flow

`scripts/build` first runs `scripts/setup`, which `cargo build`s each crate
in release mode and `install`s the binaries into their component overlays,
then invokes mkosi. The always-on `operator-firstboot` component is pulled
in from the root `mkosi.conf`, and mkosi copies the overlay onto the image.

## The shared engine

The wizard does not touch the system directly. Every mutation — settings,
admin-user creation, SSH keys — goes through the `operator-provision` engine
in `operator-core` (see `docs/auth.md`). The same credential model drives
both the interactive TUI and an unattended first boot.
