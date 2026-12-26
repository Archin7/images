# System Extensions (sysexts)

System extensions are the supported way to add **system-level software** to
an immutable Operator image at runtime. They are `.raw` disk images
containing a `usr/` tree that `systemd-sysext` overlays on top of the
signed `/usr` — the files appear "as if" shipped in the image, without
touching `/usr`.

This pairs cleanly with the rest of the stack:

| Need                | Mechanism                                        |
|---------------------|--------------------------------------------------|
| GUI apps            | Flatpak (already shipped)                        |
| System software     | Sysexts (this document)                          |
| Dev / toolchains    | Containers (`container-tools` sysext)            |
| OS base             | Built into the image, delivered via sysupdate    |

`systemd-sysext` ships in the base image and its service is enabled by
systemd's default preset, so the mechanism works out of the box.

## What fits, what does not

- Extensions are merged **before `basic.target`**, but are only suitable
  for resources consumed after that. They are **not** for early-boot
  services, sysusers, or anything the initrd needs. Ship those in the image
  instead.
- There is **no dependency scheme**: an extension must carry everything it
  needs except what the base image already provides.
- Extensions may override base OS files (useful for dropping in a locally
  built tool).

## Factory reset

Extension images live in `/var/lib/extensions/`, on the `/var` btrfs
subvolume of the `FactoryReset=yes` root partition. **A factory reset wipes
them** — the drop-in directory survives only as an empty directory, so a
reset always returns to the pristine image. If extensions should be
re-provisioned, deliver them over OTA via sysupdate rather than relying on
them persisting.

## Building an extension

The recommended way to build, sign, and install extensions is **`extctl`**
(see [docs/extctl.md](extctl.md)), which ships in the image. The manual
recipe below documents the underlying mechanism.

An extension image is an erofs (or squashfs, ext4) filesystem with a `usr/`
tree and an os-release-style file at
`usr/lib/extension-release.d/extension-release.NAME`, where `NAME` must
match the image filename. `ID=` must match the host (or be `ID=_any`); if
`SYSEXT_LEVEL=` is unset, `VERSION_ID=` must match as well.

> **Warning: a sysext must NOT ship `usr/lib/os-release`.** systemd
> refuses any extension that contains it (it would shadow the host's), and
> reports the refusal with the misleading error `Failed to mount image: No
> medium found` (`ENOMEDIUM`). This trips up package-based builds, because
> package managers install `os-release` as part of `systemd`/`base-files` —
> strip it from the extension tree before packaging.

> **Important:** Operator's os-release is **de-branded** — the host reports
> `ID=operator`, `ID_LIKE=fedora` (rewritten by `mkosi.postinst.chroot`),
> **not** `ID=fedora`. Any sysext whose manifest does not match the host's
> `ID` is silently refused at merge time. So a sysext for Operator must set
> `ID=operator` (or `ID=_any`), and the same goes for `VERSION_ID` unless
> `SYSEXT_LEVEL=` is set. Building against a plain `fedora` base without
> overriding the manifest produces `ID=fedora`, which the host rejects.

### The in-repo sysexts

Operator ships its own package-based sysexts under `sysexts/` (`cockpit` —
web console; `container-tools` — podman, docker, and distrobox), built with
`make sysext`:

1. **mkosi** builds each sysext as a *directory* tree against a minimal
   `base` tree — packages installed, extension manifest already placed
   under `usr/lib/extension-release.d/`.
2. **`usr/lib/os-release` is stripped** from each tree (see the warning
   above).
3. **extctl build** packages each tree into a raw (unpartitioned) erofs
   image named `<name>.raw` — the name matching `extension-release.<name>`
   that `systemd-dissect`/`extctl verify` require.
4. **extctl sign** attaches the dm-verity sidecars.

The resulting `.raw` files land in `sysexts/mkosi.output/` and are
installed on a running system with `sudo extctl install <name>.raw`.

Why a raw (unpartitioned) image instead of mkosi's native
`Format=sysext` (GPT-partitioned)? The directory+extctl path gives full
control over the manifest and image name, which the partitioned path gets
wrong (it generates its own `ID=_any` manifest and ignores the in-tree
one). Both merge fine once `os-release` is absent.

Manual build (host needs `erofs-utils`): create the `usr/` tree and
manifest, then package it with `mkfs.erofs`. Or with mkosi, using
`Format=sysext` in a `mkosi.conf` and `mkosi build`.

## Installing and activating

Extensions are auto-activated at boot by `systemd-sysext.service`; search
directories are `/etc/extensions/`, `/run/extensions/`,
`/var/lib/extensions/`, `/usr/lib/extensions/`. The first two are handy
for symlinks; the primary install location is `/var/lib/extensions/`.

Copy the raw into `/var/lib/extensions/` and run `systemd-sysext refresh`
to merge immediately (or reboot). `systemd-sysext status` shows
merged/unmerged state; `unmerge` pulls extensions off.

## How merging works

`systemd-sysext.service` runs `systemd-sysext merge` before
`basic.target`. The whole merge is **mounts, never file copies**:

1. Merge runs in a **forked child with its own mount namespace**, so
   temporary mounts are auto-cleaned when it exits.
2. Extensions are discovered, validated, and **version-sorted**
   (`strverscmp`); later in the sort = higher priority.
3. Each `.raw` is attached: loop device → dissection → optional dm-verity
   (signature checked in userspace against the trust store) → mounted
   read-only, with its `usr/` bound into the sysext runtime tree.
4. One **read-only overlayfs per hierarchy** (`/usr`, `/opt`) is built with
   the extension trees above the real host `/usr`. Conflicts resolve to
   the topmost layer.
5. The overlay is **bind-mounted over the real `/usr`**; because `/` is a
   shared mount it propagates into the host namespace and survives the
   child exiting. The child's runtime scaffolding vanishes with its
   namespace.
6. `unmerge` reverses this and restores submounts; `refresh` is
   unmerge-then-merge. Unmerged `/usr` is byte-identical to the base image.

## Signing and verification

Extension images can be **signed**, but production images ship no trust
anchor with them: a signed extension verifies only against a certificate
placed in the trust store below.

### The trust store

On activation, systemd verifies a signed extension's PKCS#7 signature in
userspace against **every** `.crt` certificate found in the `verity.d`
search path: `/etc/verity.d/`, `/run/verity.d/`,
`/usr/local/lib/verity.d/`, `/usr/lib/verity.d/`.

The production image ships no signing certificate. A `devel` build stages
the build's Secure Boot signing cert at `/usr/lib/operator/mkosi.crt`, but
**not** in any `verity.d/` directory — so it is not trusted automatically.
Out of the box, only extensions you signed yourself (after `extctl keygen`,
below) verify against a trusted cert. Signing is **not** limited to one
key: any certificate placed in the store is equally trusted. This is how
developers bring their own signing keys:

- Drop a cert into `/etc/verity.d/` for a persistent trust anchor (wiped
  on factory reset, since `/etc` lives on the root partition).
- Drop it into `/run/verity.d/` for a per-boot trust anchor.
- Image builders bake certs into `/usr/lib/verity.d/` to ship them
  permanently (survives factory reset).

No signature file means the extension is accepted **without authenticity
verification**; a present-but-invalid signature causes the merge to be
refused. Verification is on by default (it only turns off if the
`systemd.allow_userspace_verity` kernel command-line flag is set to
false).

### How to sign

Signing is dm-verity based: compute the extension's verity root hash, write
it as hex to `<name>.roothash`, and place a detached DER PKCS#7 signature
over that hex at `<name>.roothash.p7s` (plus the verity data at
`<name>.verity`). The signature covers the exact hex bytes (no newline),
matching what systemd reads from the sidecar file. `extctl sign` does all
of this; `mkosi -t sysext` produces signed extension images directly with
`--verity=sign`.

Alternately, extension images may embed verity + signature as partitions
(like the base image); `systemd-sysext` reads the signature from the
partition in that case.