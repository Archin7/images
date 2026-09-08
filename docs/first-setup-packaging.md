# First-setup wizard packaging

The first-setup wizard lives in the `operator-cosmic` component and is
shipped into the image as an **extra tree**, not an RPM. `scripts/setup`
builds the Rust binary with cargo and stages it into the component's
`mkosi.extra/` overlay; mkosi copies the whole tree onto the image.

## Directory layout

The component has two halves:

- `app/` — the Rust crate (binary `operator-first-setup`): `Cargo.toml`,
  `src/`, `i18n/` (Fluent strings), a `justfile` with cargo build/install
  helpers. The desktop file, metainfo and icon live in the overlay's
  `usr/share/` instead.
- `mkosi.extra/` — the overlay applied onto the image: the greetd config,
  the homed-aware PAM service, the sudoers rule, the greeter wrapper
  script, the staged wizard binary, and the desktop-file/metainfo/icon.

Other components follow the same shape: a `mkosi.extra/` overlay, plus any
crate source under `app/` if the component builds a binary.

## Why overlays and not RPMs

Updates are whole-image A/B swaps (`systemd-sysupdate`); nothing updates
independently, so per-component RPM versioning buys nothing. Extra trees
are the mkosi-native "apply onto the tree" mechanism — one model for all
content, no `rpmbuild`/`PackageDirectories` plumbing. Files that must
override upstream Fedora packages (greetd/PAM configs) also slot into the
overlay, since mkosi applies overlays after package installation.

## Build flow

`scripts/build` first runs `scripts/setup`, which `cargo build`s each
crate in release mode and `install`s the binaries into their component
overlays, then invokes mkosi. The cosmic profile pulls in the component via
`Include=`, and mkosi copies the overlay onto the image.

## Profile integration

The DE profile's `mkosi.conf` pulls the component in via `Include=`
(the same mechanism the always-on components use).

## Adding a new DE wizard

Two approaches exist depending on whether the DE ships its own setup flow:

- **Write a GTK/libadwaita wizard** (the gnome approach): the
  `operator-gnome` component ships a Rust GTK4 wizard that GDM runs in its
  initial-setup session. GDM probes for the initial-setup session file
  (that exact filename) and launches it when no accounts exist; the
  component provides that session, the shell's initial-setup mode config,
  the systemd user unit that runs the wizard, a sysusers group, and a
  sudoers rule. See docs/gnome.md.
- **Write a Rust wizard** (the cosmic approach): copy the crate into a new
  component, wire the DE integration files (greeter wrapper, PAM, sudoers,
  preset) into its `mkosi.extra/`, `Include=` the component from the DE
  profile's `mkosi.conf`, and add the crate to `distclean`'s target-dir
  cleanup.

Either way, keep the shared credential path (`operator-provision.service`)
enabled from the profile's preset so systemd credentials still provision the
machine unattended, and make sure the terminal-wizard component is gated
off from the DE build (see docs/install-flow.md).