# First-setup wizard packaging

The first-setup wizard is shipped as an RPM package built locally and
pulled into the image via mkosi's `PackageDirectories=`.

## Directory layout

```
software/operator-first-setup-cosmic/
  operator-first-setup-cosmic.spec  # RPM spec
  Cargo.toml                        # Rust crate (binary name:
                                    #   operator-first-setup)
  src/                              # Rust source
  resources/                        # Desktop, metainfo, icons
  i18n/                             # Fluent strings
  cosmic/                           # COSMIC integration files
    operator-greeter-wrapper        # greetd default_session script
    greetd/cosmic-greeter.toml      # Greeter config (in overlay,
                                    #   not RPM — see below)
    pam.d/cosmic-greeter            # PAM config (in overlay)
    polkit-1/rules.d/               # polkit rule (in RPM)
  rpms/                             # Build output (gitignored)
```

Each DE gets its own `software/operator-first-setup-<de>/` with the same
pattern.

## What goes in the RPM vs. the overlay

| Ship in RPM          | Ship in mkosi.extra overlay  |
|----------------------|------------------------------|
| Binary               | greetd config                |
| Greeter wrapper script | PAM config                 |
| Desktop file         |                              |
| Metainfo             |                              |
| Icons                |                              |
| polkit rule          |                              |

Config files that **override files from upstream Fedora packages**
(e.g. `cosmic-greeter.toml` and `pam.d/cosmic-greeter` already shipped
by `cosmic-greeter`) stay in the profile's `mkosi.extra/` tree. mkosi
applies overlays after RPM installation, so they silently replace the
upstream versions without RPM file conflicts.

Everything else (files unique to the wizard) goes in the RPM.

## RPM spec conventions

- Package name: `operator-first-setup-<de>`
- `BuildRequires: cargo rust gcc cmake`
- `Requires:` the DE runtime (e.g. `cosmic-comp greetd`)
- `Requires: systemd` for homed
- `Requires: openssl` (wizard calls `openssl passwd -6` at runtime)
- Disable debuginfo: `%define debug_package %{nil}`
- Build with `rpmbuild -bb --build-in-place --noprep` from the crate
  directory

## Build flow

```
just build
  -> just setup
     -> rpmbuild -bb --build-in-place --noprep operator-first-setup-cosmic.spec
     -> mv RPM to software/operator-first-setup-cosmic/rpms/
  -> uv run mkosi -B -f
     -> mkosi sees PackageDirectories=<rpms dir>
     -> dnf installs operator-first-setup-cosmic from local RPM
     -> mkosi.extra overlays override upstream greetd/PAM configs
```

## Profile integration

The DE profile's `mkosi.conf` needs:

```ini
[Content]
PackageDirectories=../../software/operator-first-setup-<de>/rpms
Packages=
        operator-first-setup-<de>
```

## Adding a new DE wizard

1. Copy the template: `cp -r software/operator-first-setup-cosmic
   software/operator-first-setup-<de>`
2. Write the DE-specific wizard binary (same name: `operator-first-setup`)
3. Adjust `operator-first-setup-<de>.spec` (name, requires, integration
   files)
4. Add `PackageDirectories=` and `Packages=` to the DE profile's
   `mkosi.conf`
5. Add `clean-setup` + `distclean` targets for the new crate in the
   top-level justfile
