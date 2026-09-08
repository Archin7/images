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

- `ID="operator"`, `NAME="Operator"`, `PRETTY_NAME="Operator"`
- `ID_LIKE="fedora"` is kept so tools matching on the Fedora heritage
  still work
- `VERSION` and `VERSION_ID` set to the image version (`IMAGE_VERSION`,
  e.g. `20260824022600`), plus `SYSEXT_LEVEL=1`
- `DEFAULT_HOSTNAME="operator-????-????"`
- `FANCY_NAME`/`ANSI_COLOR` use the Operator orange

The initrd has its own os-release (the initrd is a separate mkosi build).
There the polarity is reversed: `mkosi.postinst.initrd.chroot` keeps
`ID=fedora` (initrd tooling expects the distro id) and sets
`ID_LIKE="operator"`, with `VERSION`/`VERSION_ID` at the numeric Fedora
release (e.g. `44`). It is wired in via `mkosi.initrd.conf`. The UKI's
`.osrel` section — what systemd-boot displays — comes from the root
os-release, so the boot menu already shows "Operator".

### Legacy release files

`/etc/os-release` symlinks to `/usr/lib/os-release`, but the release
package also ships these, which are rewritten too:

| File | Contents |
|------|----------|
| `/usr/lib/fedora-release` | `Operator release <version>` |
| `/usr/lib/system-release-cpe` | `cpe:/o:operator:operator-linux:<version>` |
| `/usr/lib/issue` | Operator banner + kernel line |

(`<version>` is `IMAGE_VERSION`, the build timestamp.)

`/etc/fedora-release`, `/etc/redhat-release` and `/etc/system-release`
are symlinks to `/usr/lib/fedora-release`, so they follow automatically.

### Boot splash

`Splash=` in the desktop profile points at
`/usr/share/pixmaps/operator-wordmark.bmp`. systemd-stub (which renders
the splash inside the UKI before the kernel starts) only supports **BMP**,
so the wordmark PNG must be converted. `scripts/setup` runs
`scripts/gen-splash-bmp.py` to produce `operator-wordmark.bmp` from
`operator-wordmark.png` and stages both into
`components/operator-core/mkosi.extra/usr/share/pixmaps/`. The generated
BMP is gitignored.

The wordmark PNG is a wide banner (634×88). The splash is drawn centered
at native resolution with no scaling, so keep it wide (roughly 3:1 to 4:1
aspect). The square `operator-logo.png` (220×220) is staged for a future
`LOGO=` os-release field / hicolor icon; it is not currently referenced.

### Shell prompt

The default interactive bash prompt color comes from Fedora's
`bash-color-prompt` package (`/etc/profile.d/bash-color-prompt.sh`), which
colors `user@host` green. Operator overrides it to its orange brand color
(`#FF6200`, same as `ANSI_COLOR` in os-release) via
`components/operator-core/mkosi.extra/etc/profile.d/00-operator-prompt.sh`.
The `00-` prefix makes it sort before `bash-color-prompt.sh`, so the
preset `PROMPT_COLOR` it sets is honored instead of the default green.
The prompt format (`user@host:cwd$`) is left untouched.

### Desktop (GDM / GNOME)

Fedora's desktop packages carry branding that the base de-branding above does
not touch:

- **`fedora-logos`**: `gdm` hard-requires it, so Fedora's logo pixmaps
  (`/usr/share/pixmaps/fedora-*`) land in every desktop image. The postinst
  erases `fedora-logos` and `fedora-logos-httpd` with `rpm -e --nodeps`
  (same pattern as the dnf5/rpm removal); the dangling `Requires` on gdm is
  harmless.
- **GDM login-screen logo**: Fedora's `gdm` ships a gsettings override
  (`org.gnome.login-screen.gschema.override`) setting
  `logo='/usr/share/pixmaps/fedora-gdm-logo.png'`. operator-gnome replaces it
  with the logo unset.
- **gnome-software**: Fedora's package ships
  `org.gnome.software-fedora.gschema.override`, which lists Fedora's RPM and
  Flatpak repos as official. operator-gnome replaces it with Flathub only,
  matching the image's Flatpak-only app model.
- **Default wallpaper**: GNOME's `org.gnome.desktop.background` schema
  defaults `picture-uri` to Fedora's `adwaita` image. operator-gnome ships an
  `org.gnome.desktop.background.gschema.override` pointing the light/dark
  `picture-uri` at Operator's own 2560×1440 PNGs in
  `usr/share/backgrounds/operator/`, keeping `picture-options='zoom'` so one
  image fits any resolution. The GDM greeter reuses this schema, so the login
  screen inherits the same wallpaper (the `org.gnome.login-screen` schema has
  no `picture-uri` key).

These override files live in the operator-gnome component tree, so they are
in place before the postinst reruns `glib-compile-schemas` (the packages' own
`%post` compile step runs before mkosi applies the component overlays).

### What is deliberately kept Fedora

- `ID_LIKE="fedora"` in the root os-release, and `ID="fedora"` in the
  initrd's os-release (compatibility)
- Documentation URLs and comments inside shipped config files (e.g.
  fedoraproject.org links in `sshd.service`, presets, sysctl)
- `org.fedoraproject.FirewallD1` D-Bus policy — this is firewalld's API
  name, not branding (see below)
- Crypto policy module names (`FEDORA43.pol`) in the initrd — file names
  from the crypto-policies package

## Package manager removal

`dnf5` and `rpm` are needed to build the image but removed from the final
image. See `mkosi.postinst.chroot`.

This removal is done with `rpm -e --nodeps` over the whole dnf5/rpm stack
rather than `dnf5 remove`: dnf5's dependency solver would cascade into
removing the desktop stack it no longer wants to keep around (on the gnome
profile, `rpm -> color-filesystem -> colord -> gnome-settings-daemon ->
gnome-shell -> gdm`, plus gnome-software's hard dependency on the dnf5
daemon). Erasing the stack explicitly leaves the desktop and `gnome-software`
(which then runs Flatpak-only) intact. The dangling `Requires` left on
remaining packages are harmless because mkosi strips the rpm database
afterwards.

dnf5 marks some of its files as `%config`, so rpm preserves them on
removal. These are cleaned up explicitly:

```bash
rm -rf /etc/dnf /usr/share/dnf5
find /usr/share/fish/completions -maxdepth 1 -name 'dnf*.fish' -delete
rm -rf /etc/yum.repos.d
rm -f /usr/lib/systemd/system/flatpak-add-fedora-repos.service
sed --in-place '/flatpak-add-fedora-repos.service/d' \
    /usr/lib/systemd/system-preset/90-default.preset
```

`flatpak-add-fedora-repos.service` adds Fedora's OCI flatpak registry on
first boot and is enabled in Fedora's default preset; removing both the
unit and its preset line stops that.

### Why this works with mkosi

The removal runs in `mkosi.postinst.chroot`, before mkosi's
`clean_package_manager_metadata` step. That step (default `auto`) wipes
`/var/lib/rpm`, `/usr/lib/sysimage/rpm` and the libdnf5 state once the
package manager binaries are no longer present, so the image ships without
the rpm database or any repo metadata.

### Alternative that did not work

`RemovePackages=dnf5 rpm` in `mkosi.conf` fails: dnf5 lists itself in its
built-in `protected_packages` and there is no way to pass
`--setopt=protected_packages=` through mkosi's `RemovePackages`. Doing the
removal from inside the postinst script (with `rpm -e --nodeps`, which also
skips dnf5's dependency cascade into the desktop) is the supported path.

## Firewall

`firewalld` is installed but **not enabled by default**. It is the
Fedora-native firewall (zone-based, nftables backend, D-Bus API at
`org.fedoraproject.FirewallD1`) and is what GNOME Settings and similar DE
panels talk to.

- Package: `firewalld` in `mkosi.conf` (`Packages=`), which pulls in
  `python3-firewall`, `nftables` and `libnftnl`
- **Not enabled at boot**: `disable firewalld.service` in
  `10-operator-core.preset`. This file sorts lexicographically before
  Fedora's `90-default.preset` (which has `enable firewalld.service`), and
  systemd applies the entry from the earliest-named preset file, so the
  disable wins.
- `/etc/firewalld` is factory-symlinked via `etc.conf` (already present),
  so admin state under `/etc/firewalld` is writable while the packaged
  defaults stay in `/usr/lib/firewalld`.

To enable it, either remove the `disable` line from the preset or run
`systemctl enable --now firewalld.service` on a live system.
