# Branding, Package Manager, and Firewall

This document covers how Operator de-brands the Fedora base, why the
package manager is removed from the final image, and how the firewall is
handled. All three are implemented in `mkosi.postinst.chroot` and the
component trees.

## De-branding

Operator is built from Fedora 44 but presents itself as Operator. The
post-install script rewrites the release metadata so the running system
identifies as Operator while keeping `ID_LIKE=fedora` for compatibility
with Fedora-derived tooling.

### os-release

`mkosi.postinst.chroot` rewrites `/usr/lib/os-release`. Everything
user-visible becomes Operator:

- `ID`/`NAME` are Operator; `PRETTY_NAME` and `FANCY_NAME` read
  `Operator <label> <version>`, where the label names the variant
- `ID_LIKE=fedora` is kept so tools matching on the Fedora heritage still
  work
- `VERSION`/`VERSION_ID` are the build version (a timestamp from the
  build's `mkosi.bump`), plus `SYSEXT_LEVEL=1`
- `DEFAULT_HOSTNAME` uses the wildcard hostname pattern
- `FANCY_NAME`/`ANSI_COLOR` use the Operator orange
- `VARIANT` carries a human-readable label for the profiles the build
  enabled — `Server`, `Desktop Minimal`, `Desktop GNOME` or `Desktop
  COSMIC` — with the matching machine-readable `VARIANT_ID` (`server`,
  `desktop-minimal`, `gnome`, `cosmic`). A build with no desktop-family
  profile is `Server`; the live installer is a separate tool image and
  declares no variant at all.

The initrd has its own os-release (the initrd is a separate mkosi build).
There the polarity is reversed: `mkosi.postinst.initrd.chroot` keeps the
distro's `ID` (initrd tooling expects it) and sets `ID_LIKE=operator`, with
the version at the numeric Fedora release. It is wired in via
`mkosi.initrd.conf`. The UKI's `.osrel` section — what systemd-boot
displays — comes from the root os-release, so the boot menu already shows
"Operator".

### Legacy release files

`/etc/os-release` symlinks to `/usr/lib/os-release`, and the release
package's companion files (`/usr/lib/fedora-release`,
`/usr/lib/system-release-cpe`, `/usr/lib/issue`) are rewritten to Operator
too. `/etc/fedora-release`, `/etc/redhat-release` and `/etc/system-release`
are symlinks to `/usr/lib/fedora-release`, so they follow automatically.

### Boot splash

`Splash=` in the desktop profile points at
`/usr/share/pixmaps/operator-wordmark.bmp`. systemd-stub (which renders the
splash inside the UKI before the kernel starts) only supports **BMP**, so
`scripts/setup` runs `scripts/gen-splash-bmp.py` to convert the wordmark
PNG and stage both into the operator-core pixmaps directory. The generated
BMP is gitignored.

The splash is drawn centered at native resolution with no scaling, so the
wordmark must stay wide (roughly 3:1 to 4:1 aspect). A square
`operator-logo.png` is also staged for a future `LOGO=` os-release field /
hicolor icon; it is not currently referenced.

### Shell prompt

Fedora's `bash-color-prompt` package colors `user@host` green. Operator
overrides it to its orange brand color via a profile.d script with a `00-`
prefix (so it sorts before `bash-color-prompt.sh` and its `PROMPT_COLOR`
preset is honored instead of the default). The prompt format itself is left
untouched.

### Desktop (GDM / GNOME)

Fedora's desktop packages carry branding that the base de-branding above
does not touch:

- **`fedora-logos`**: `gdm` hard-requires it, so Fedora's logo pixmaps land
  in every desktop image. The postinst erases `fedora-logos` and
  `fedora-logos-httpd` (same pattern as the dnf5/rpm removal); the dangling
  `Requires` on gdm is harmless.
- **GDM login-screen logo**: Fedora's `gdm` ships a gsettings override
  pointing the login screen at Fedora's logo. operator-gnome replaces that
  override with one that drops the logo entirely (and the logos package
  itself is gone), so the login screen shows no Fedora branding.
- **gnome-software**: Fedora's package ships an override listing Fedora's
  RPM and Flatpak repos as official. operator-gnome replaces it with Flathub
  only, matching the image's Flatpak-only app model.
- **Default wallpaper**: operator-gnome ships a background override pointing
  the light/dark `picture-uri` at Operator's own 2560×1440 PNGs in
  `usr/share/backgrounds/operator/`, keeping `zoom` so one image fits any
  resolution. The GDM greeter reuses this schema, so the login screen
  inherits the same wallpaper.

These override files live in the operator-gnome component tree, so they are
in place before the postinst reruns `glib-compile-schemas` (the packages'
own `%post` compile step runs before mkosi applies the component overlays).

### What is deliberately kept Fedora

- `ID_LIKE=fedora` in the root os-release, and the distro's `ID` in the
  initrd's os-release (compatibility)
- Documentation URLs and comments inside shipped config files
- `org.fedoraproject.FirewallD1` D-Bus policy — this is firewalld's API
  name, not branding (see below)
- Crypto policy module names in the initrd — file names from the
  crypto-policies package

## Package manager removal

`dnf5` and `rpm` are needed to build the image but removed from the final
image. See `mkosi.postinst.chroot`.

This removal is done with `rpm -e --nodeps` over the whole dnf5/rpm stack
rather than `dnf5 remove`: dnf5's dependency solver would cascade into
removing the desktop stack it no longer wants to keep around (on the gnome
profile, `rpm -> color-filesystem -> colord -> gnome-settings-daemon ->
gnome-shell -> gdm`, plus gnome-software's hard dependency on the dnf5
daemon). Erasing the stack explicitly leaves the desktop and
`gnome-software` (which then runs Flatpak-only) intact. The dangling
`Requires` left on remaining packages are harmless because mkosi strips the
rpm database afterwards. Packages a profile does not install are simply
skipped.

`dnf5` marks some of its files as `%config`, so rpm preserves them on
removal; the postinst cleans up the leftover config/state and the
`flatpak-add-fedora-repos.service` unit that would add Fedora's OCI flatpak
registry on first boot (removing both the unit and its default-preset line).

### Why this works with mkosi

The removal runs in `mkosi.postinst.chroot`, before mkosi's
`clean_package_manager_metadata` step. That step (default `auto`) wipes the
rpm database and libdnf5 state once the package manager binaries are no
longer present, so the image ships without the rpm database or any repo
metadata.

### Alternative that did not work

`RemovePackages=dnf5 rpm` in `mkosi.conf` fails: dnf5 lists itself in its
built-in `protected_packages` and there is no way to pass
`--setopt=protected_packages=` through mkosi's `RemovePackages`. Doing the
removal from inside the postinst script (with `rpm -e --nodeps`, which also
skips dnf5's dependency cascade into the desktop) is the supported path.

## Firewall

`firewalld` is installed in the base image but **not enabled by default on
desktop-family profiles**. It is the Fedora-native firewall (zone-based,
nftables backend, D-Bus API at `org.fedoraproject.FirewallD1`) and is what
GNOME Settings and similar DE panels talk to.

- Installed via `mkosi.conf` `Packages=` (pulls in `python3-firewall`,
  `nftables` and `libnftnl`)
- **Not enabled at boot on desktop-family profiles**: the core preset
  disables it. This file sorts lexicographically before Fedora's default
  preset (which enables it), and systemd applies the entry from the
  earliest-named preset file, so the disable wins.
- **Enabled by default on the server profile**: `operator-server` ships a
  preset that sorts before the core one and turns firewalld on. The server's
  default (public) zone allows ssh, http and https.
- `/etc/firewalld` is factory-symlinked via the tmpfiles whitelist, so the
  packaged defaults stay in `/usr/lib/firewalld` while admin zone/rule
  changes go under `/etc/firewalld`. Because that path is a read-only
  symlink into `/usr`, firewall rules are effectively baked into the image
  on every profile — opening a port means a rebuild or a sysext, not a
  runtime edit.