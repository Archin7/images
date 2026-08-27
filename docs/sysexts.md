# System Extensions (sysexts)

System extensions are the supported way to add **system-level software** to an
immutable Operator image at runtime. They are `.raw` disk images containing a
`usr/` tree that `systemd-sysext` overlays on top of the signed `/usr` — the
files appear "as if" shipped in the image, without touching `/usr`.

This pairs cleanly with the rest of the stack:

| Need                | Mechanism                                        |
|---------------------|--------------------------------------------------|
| GUI apps            | Flatpak (already shipped)                        |
| System software     | Sysexts (this document)                          |
| Dev / toolchains    | Containers (`container-tools` sysext)            |
| OS base             | Built into the image, delivered via sysupdate    |

`systemd-sysext` and `systemd-sysext.service` ship in the base image and the
service is already enabled (`90-systemd.preset`), so the mechanism works out
of the box.

## What fits, what does not

- Extensions are merged **before `basic.target`**, but are only suitable for
  resources consumed after that. They are **not** for early-boot services,
  sysusers, or anything the initrd needs. Ship those in the image instead.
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
(see [docs/extctl.md](extctl.md)), which ships in the image at
`/usr/bin/extctl`. The manual recipes below document the underlying
mechanism.

### The in-repo sysexts

Operator ships its own package-based sysexts under `sysexts/`
(`cockpit` — web console; `container-tools` — podman, docker,
and distrobox), built with `scripts/build-sysext`:

1. **mkosi** builds each sysext as a *directory* tree (`Format=directory`)
   against a minimal `base` tree — packages installed, extension manifest
   already placed under `usr/lib/extension-release.d/`.
2. **`usr/lib/os-release` is stripped** from each tree (see the warning
   above — systemd refuses sysexts that ship it).
3. **extctl build** packages each tree into a raw (unpartitioned) erofs
   image named `<name>.raw` — the name matching `extension-release.<name>`
   that `systemd-dissect`/`extctl verify` require.
4. **extctl sign** attaches the dm-verity sidecars (`<name>.verity`,
   `<name>.roothash`, `<name>.roothash.p7s`).

The resulting `.raw` files land in `sysexts/mkosi.output/` and are installed
on a running system with `sudo extctl install <name>.raw`.

Why a raw (unpartitioned) image instead of mkosi's native `Format=sysext`
(GPT-partitioned)? The directory+extctl path gives full control over the
manifest and image name, which the partitioned path gets wrong (it generates
its own `ID=_any` manifest and ignores the in-tree one). Both merge fine once
`os-release` is absent.

An extension image is an erofs (or squashfs, ext4) filesystem with a `usr/`
tree and an `os-release`-style file at
`usr/lib/extension-release.d/extension-release.NAME`, where `NAME` must match
the image filename. `ID=` must match the host (or be `ID=_any`); if
`SYSEXT_LEVEL=` is unset, `VERSION_ID=` must match as well.

> **Warning: a sysext must NOT ship `usr/lib/os-release`.** systemd refuses
> any extension that contains it (it would shadow the host's), and reports
> the refusal with the misleading error `Failed to mount image: No medium
> found` (`ENOMEDIUM`). This trips up package-based builds, because package
> managers install `os-release` as part of `systemd`/`base-files` — strip it
> from the extension tree before packaging.

> **Important:** Operator's os-release is **de-branded** — the host reports
> `ID=operator`, `ID_LIKE=fedora` (rewritten by `mkosi.postinst.chroot`),
> **not** `ID=fedora`. Any sysext whose manifest does not match the host's
> `ID` is silently refused at merge time. So a sysext for Operator must set
> `ID=operator` (or `ID=_any`), and the same goes for `VERSION_ID` unless
> `SYSEXT_LEVEL=` is set. Building against a plain `fedora` base without
> overriding the manifest produces `ID=fedora`, which the host rejects.

Manual build (host needs `erofs-utils`):

```
mkdir -p mytool/usr/bin mytool/usr/lib/extension-release.d
cp /path/to/some-tool mytool/usr/bin/
cat > mytool/usr/lib/extension-release.d/extension-release.mytool <<'EOF'
EXTENSION=mytool
ID=operator
VERSION_ID=44
EOF
mkfs.erofs -L mytool mytool.raw mytool/
```

Or with mkosi (ships in this repo):

```
mkdir -p sysext-project && cd sysext-project
# mkosi.conf:
#   [Distribution]
#   Distribution=fedora
#   [Output]
#   Format=sysext
#   # add packages via Packages=, and --verity=sign
#   # --verity-key/--verity-certificate to sign
mkosi build
```

## Installing and activating

Extensions are auto-activated at boot by `systemd-sysext.service`; search
directories are `/etc/extensions/`, `/run/extensions/`,
`/var/lib/extensions/`, `/usr/lib/extensions/`. The first two are handy for
symlinks; the primary install location is `/var/lib/extensions/`.

```
sudo install -Dm0644 mytool.raw /var/lib/extensions/
sudo systemd-sysext refresh      # merge now, no reboot needed
systemd-sysext status            # show merged/unmerged state
```

Managing:

```
systemd-sysext unmerge           # pull extensions off
systemd-sysext refresh           # re-merge after add/remove
sudo mkdir /etc/extensions/mytool   # "mask" mytool.raw
sudo rm /var/lib/extensions/mytool.raw && systemd-sysext refresh
```

## How merging works

`systemd-sysext.service` runs `systemd-sysext merge` before `basic.target`.
The whole merge is **mounts, never file copies**:

1. Merge runs in a **forked child with its own mount namespace**, so
   temporary mounts are auto-cleaned when it exits.
2. Extensions are discovered, validated, and **version-sorted**
   (`strverscmp`); later in the sort = higher priority.
3. Each `.raw` is attached: loop device → dissection → optional dm-verity
   (signature checked in userspace against the trust store) → mounted
   read-only, with its `usr/` bound into
   `/run/systemd/sysext/sysexts/<name>/usr`.
4. One **read-only overlayfs per hierarchy** (`/usr`, `/opt`) is built with
   `lowerdir=`, top to bottom: metadata (`/usr/.sysext`, records what is
   merged) → extension trees → the real host `/usr`. Conflicts resolve to
   the topmost layer.
5. The overlay is **bind-mounted over the real `/usr`**; because `/` is a
   shared mount it propagates into the host namespace and survives the child
   exiting. The child's `/run` scaffolding (tmpfs, loop devices, image
   mounts) vanishes with its namespace.
6. `unmerge` reverses this and restores submounts; `refresh` is
   unmerge-then-merge. Unmerged `/usr` is byte-identical to the base image.

## Signing and verification

Extension images can be **signed**, and Operator already ships everything
needed to trust them.

### The trust store

On activation, systemd verifies a signed extension's PKCS#7 signature in
userspace against **every** `.crt` certificate found in the `verity.d`
search path:

- `/etc/verity.d/`
- `/run/verity.d/`
- `/usr/local/lib/verity.d/`
- `/usr/lib/verity.d/`

The image ships the Operator Secure Boot signing certificate at
`/usr/lib/operator/mkosi.crt`, but **not** in any `verity.d/` directory —
out of the box, only extensions you signed yourself (after
`extctl keygen`, below) verify against a trusted cert. Signing is **not**
limited to one key: any certificate placed in the store is equally
trusted. This is how developers bring their own signing keys:

- Drop a cert into `/etc/verity.d/` for a persistent trust anchor (wiped on
  factory reset, since `/etc` lives on the root partition).
- Drop it into `/run/verity.d/` for a per-boot trust anchor.
- Image builders bake certs into `/usr/lib/verity.d/` to ship them
  permanently (survives factory reset).

No signature file means the extension is accepted **without authenticity
verification**; a present-but-invalid signature causes the merge to be
refused. Verification is on by default (it only turns off if the
`systemd.allow_userspace_verity` kernel command-line flag is set to false).

### How to sign

Signing is dm-verity based. Compute the extension's verity root hash, write
it as hex to `<name>.roothash`, and place a detached DER PKCS#7 signature
over that hex at `<name>.roothash.p7s` (plus the verity data at
`<name>.verity`):

```
veritysetup format mytool.raw mytool.verity   # prints VERITY ROOT HASH: <hex>
printf '%s' '<hex>' > mytool.roothash          # no trailing newline
openssl smime -sign -binary \
    -in mytool.roothash -signer operator.crt -inkey operator.key \
    -outform DER -noattr -out mytool.roothash.p7s
sudo cp mytool.raw mytool.verity mytool.roothash mytool.roothash.p7s \
    /var/lib/extensions/
```

The signature covers the exact hex bytes (no newline), matching what systemd
reads from the sidecar file. `mkosi -t sysext` produces signed extension
images directly with `--verity=sign --verity-key=... --verity-certificate=...`.

Alternately, extension images may embed verity + signature as partitions
(like the base image); `systemd-sysext` reads the signature from the
partition in that case.
