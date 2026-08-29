# Why builds were pulling rawhide despite `Release=44`

## Symptom

`mkosi.conf` pins `Distribution=fedora`, `Release=44`, and `mkosi summary`
correctly reports the main image as fedora 44 — yet every package resolved to
rawhide (`fc45`/`fc46`, `fedora-release-46`, glibc 2.44.9000), and the built
image reported itself as Fedora 46. The smoke tests still passed, which is
why it went unnoticed for so long.

## Root cause

Two facts combine:

1. **The default tools tree is built from rawhide.** mkosi builds the
   `ToolsTree=default` tools tree from Fedora's `default_release()` —
   rawhide — regardless of the image's `Release=`. Fedora's
   `default_tools_tree_distribution()` has no per-distro override here.
2. **mkosi runs dnf5 with `--use-host-config`.** With that flag, dnf5
   resolves `$releasever` from the *host* system (the tools tree) and ignores
   the explicit `--releasever=44` mkosi also passes. Since the tools tree is
   rawhide, `$releasever` = 46 and every repo metalink resolves to
   `repo=fedora-46`.

Reproduced directly: running dnf5 with `--use-host-config --releasever=44`
from the rawhide tools tree installs `fedora-release-46`; dropping
`--use-host-config` installs `fedora-release-44`.

## Fix

Pin the tools tree to the image release so host-config and image agree:

```ini
[Build]
ToolsTreeRelease=44
```

mkosi rebuilds the tools tree from Fedora 44, and `--use-host-config` then
resolves `$releasever` to 44, matching the `--releasever` flag. The whole
image finally builds from real Fedora 44 packages.

This also changes what the DE profiles resolve, but the postinst
package-manager strip (`rpm -e --nodeps`, see docs/branding-and-services.md)
is release-independent: both F44 and rawhide gnome-software require the
dnf5daemon stack, and the colord -> color-filesystem -> rpm cascade exists on
both.

## Notes

- The tools tree directory (`mkosi.tools/`) is rebuilt from scratch when
  `ToolsTreeRelease` changes; it is gitignored and not part of the repo.
- The initrd (`mkosi.initrd.conf`) has no release override either; it follows
  the main image's distribution config once the tools tree agrees.