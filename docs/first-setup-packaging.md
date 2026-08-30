# First-setup wizard packaging

The first-setup wizard lives in the `operator-cosmic` component and is
shipped into the image as an **extra tree**, not an RPM. `scripts/setup`
builds the Rust binary with cargo and stages it into the component's
`mkosi.extra/` overlay; mkosi copies the whole tree onto the image.

## Directory layout

```
components/operator-cosmic/
  app/                              # Rust crate (binary: operator-first-setup)
    Cargo.toml
    src/                            # Rust source
    resources/                      # Desktop, metainfo, icons
    i18n/                           # Fluent strings
    justfile                        # cargo build/install helpers (cosmic app's own, not the repo runner)
  mkosi.extra/                      # overlay applied onto the image
    etc/
      greetd/cosmic-greeter.toml    # greeter config
      pam.d/cosmic-greeter          # PAM service (homed-aware)
      sudoers.d/operator-first-setup  # sudoers rule for cosmic-greeter
    usr/lib/operator/
      operator-first-setup          # staged binary (gitignored)
      operator-greeter-wrapper      # greetd default_session script
    usr/share/...                   # desktop file, metainfo, icon
```

Other components follow the same shape: a `mkosi.extra/` overlay, plus
any crate source under `app/` if the component builds a binary.

## Why overlays and not RPMs

Updates are whole-image A/B swaps (`systemd-sysupdate`); nothing updates
independently, so per-component RPM versioning buys nothing. Extra trees
are the mkosi-native "apply onto the tree" mechanism — one model for all
content, no `rpmbuild`/`PackageDirectories` plumbing. Files that must
override upstream Fedora packages (greetd/PAM configs) also slot into the
overlay, since mkosi applies overlays after package installation.

## Build flow

```
scripts/build
  -> scripts/setup
     -> cd components/operator-cosmic/app
     -> cargo build --release --locked
     -> install -Dm0755 target/release/operator-first-setup \
          ../mkosi.extra/usr/lib/operator/operator-first-setup
  -> uv run mkosi -B -f
     -> Include=components/operator-cosmic (via cosmic profile)
     -> mkosi.extra overlays copied onto the image
```

## Profile integration

The DE profile's `mkosi.conf` pulls the component in:

```ini
[Include]
Include=
        ../../components/operator-cosmic
```

## Adding a new DE wizard

Two approaches exist depending on whether the DE ships its own setup flow:

- **Write a GTK/libadwaita wizard** (the gnome approach): `components/operator-gnome`
  ships a Rust GTK4 wizard that GDM runs in its initial-setup session. GDM
  probes for `/usr/share/gnome-session/sessions/gnome-initial-setup.session`
  (that exact filename) and launches it when no accounts exist; the component
  provides that session, the shell `initial-setup` mode json, the systemd user
  unit that runs the wizard, the `gnome-initial-setup` sysusers group, and a
  sudoers rule. See docs/gnome.md.
- **Write a Rust wizard** (the cosmic approach): copy the crate and wire the
  DE integration files into a new component:

1. Copy the crate: `cp -r components/operator-cosmic/app
   components/operator-<de>/app`
2. Write the DE-specific wizard binary (same name: `operator-first-setup`)
3. Move the DE integration files into the new component's `mkosi.extra/`
   (greeter wrapper, PAM, sudoers, preset)
4. `Include=` the component from the DE profile's `mkosi.conf`
5. Add the cargo `app` dir to `distclean` in `scripts/distclean`

Either way, keep the shared credential path (`operator-provision.service`)
enabled from the profile's preset so systemd credentials still provision the
machine unattended, and disable `operator-firstboot.service` (it must also be
excluded via `[Match]` in `components/operator-firstboot/mkosi.conf`).
