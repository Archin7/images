# Why the tools tree must match `Release=`

## Symptom

`mkosi.conf` pins `Distribution=fedora`, `Release=45`, and `mkosi summary`
correctly reports the main image as fedora 45 — yet every package resolved to
rawhide (`fcNN` packages, a rawhide `fedora-release`, a rawhide glibc), and
the built image reported itself as the rawhide release. The smoke tests still
passed, which is why it went unnoticed for so long.

## Root cause

Two facts combine:

1. **The default tools tree is built from rawhide.** mkosi builds the
   `ToolsTree=default` tools tree from Fedora's `default_release()` —
   rawhide — regardless of the image's `Release=`. Fedora's
   `default_tools_tree_distribution()` has no per-distro override here.
2. **mkosi runs dnf5 with `--use-host-config`.** With that flag, dnf5
   resolves `$releasever` from the *host* system (the tools tree) and ignores
   the explicit `--releasever=45` mkosi also passes. Since the tools tree is
   rawhide, `$releasever` is the rawhide release and every repo metalink
   resolves to that release.

Reproduced directly: running dnf5 with `--use-host-config --releasever=45`
from the rawhide tools tree installs rawhide packages; dropping
`--use-host-config` installs the Fedora 45 release packages.

## Fix

Pin both the tools-tree distribution and release to the image so
host-config and image agree:

```ini
[Build]
ToolsTreeDistribution=fedora
ToolsTreeRelease=45
```

Unpinned, mkosi follows the *host* distribution (Ubuntu hosts get a
Debian tools tree), so a Fedora image build on Ubuntu bootstraps the
wrong tree and demands host keyrings it never uses. The distribution
pin keeps the tools tree Fedora on any host; the release pin makes
dnf's `--use-host-config` resolve `$releasever` to 45, matching the
`--releasever` flag. Bootstrapping that Fedora tools tree still needs
a host `dnf` binary (CI installs apt's `dnf`); no other Fedora
toolchain is required. The whole image finally builds from real
Fedora 45 packages.

## Notes

- The tools tree directory (`mkosi.tools/`) is rebuilt from scratch when
  `ToolsTreeDistribution=` or `ToolsTreeRelease` changes; it is gitignored
  and not part of the repo.
- The initrd (`mkosi.initrd.conf`) has no release override either; it follows
  the main image's distribution config once the tools tree agrees.
- When bumping the base release, bump `ToolsTreeRelease=`, `Release=` and the
  sysext tree's `Release=` together (see `sysexts/mkosi.conf`).
