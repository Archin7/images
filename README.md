# ⸭ Operator

Operator is a fully customizable immutable distribution implementing the
concepts described in
[Fitting Everything Together](https://0pointer.net/blog/fitting-everything-together.html).

Note that Operator is still in development, and we don't provide any backwards
compatibility guarantees at all.

The crucial difference that makes Operator unique compared to other immutable
distributions is that users build the Operator image themselves and sign it
with their own keys instead of installing vendor signed images. This allows
configuring the image to your liking by having full control over which
distribution is used as the base and which packages are installed into the
image.

The Operator image is built using [mkosi](https://github.com/systemd/mkosi).
You will need to install the current main branch of mkosi to build current
Operator images.

First, configure the distribution and release in `mkosi.local.conf`:

```conf
[Distribution]
Distribution=fedora
Release=44
```

Third, make sure a recent enough systemd is available. For that, clone the
systemd repository and build the latest version:

```sh
git clone https://github.com/systemd/systemd
cd systemd
mkosi sandbox -- meson setup build
mkosi sandbox -- meson compile -C build
```

Then configure the build in `mkosi.local.conf`:

```conf
[Build]
ExtraSearchPaths=../systemd/build
```

Make sure the distribution and release in `mkosi.local.conf` are identical in the
systemd checkout and the Operator checkout.

To build a newer systemd, run `git pull` in the systemd repository followed by
 `mkosi -f sandbox -- meson compile -C build` and `mkosi -t none`.

## Signing keys

Operator images are signed for Secure Boot with the user's keys. To generate a new key,
run `mkosi genkey`. The key must be stored safely, it will be required to sign updates.

The key can be stored in a smartcard. Then you have to set the key in `mkosi.local.conf`:

```
[Validation]
SecureBootKey=pkcs11:object=Private key 1;type=private
SecureBootKeySource=provider:pkcs11
SignExpectedPcrKey=pkcs11:object=Private key 1;type=private
SignExpectedPcrKeySource=provider:pkcs11
VerityKey=pkcs11:object=Private key 1;type=private
VerityKeySource=provider:pkcs11
```

With a YubiKey you can generate a key and certificate in PIV:

## Dracut

Operator supports multiple initrds, which allows tailoring the
initramfs to the deployment. The `live` UKI profile (`ID=live`) uses the
`mkosi-initrd` initrd which only includes the minimal kernel modules needed for
live boots. The `install` UKI profile uses the `mkosi-initrd` initrd as well.

The default initrd is built by dracut as part of the Operator image build and
includes all kernel modules from the kernel package plus `systemd-timedated`,
`dbus`, and `nss-systemd`. It's used for the install target system and for VMs
via `mkosi.vm`.

## License

The build scripts and configurations are LGPL-2.1-or-later (same as mkosi).
The resulting image contains packages under various licenses (GPL, MIT, etc.).

## COSMIC desktop

To build with the COSMIC desktop, enable the `desktop` and `cosmic` profiles in
`mkosi.local.conf`:

```
[Config]
Profiles=desktop,cosmic
```

You also need to the COSMIC user environment packages from the `copr` repository
`@ryanabx/cosmic-epoch`. Enable the repository in `mkosi.local.conf`:

```
[Distribution]
Repositories=cosmic-epoch
```

The repository is defined in `mkosi.repos/cosmic/mkosi-simple.d/` and is already
available as a source.

The first boot sets up `oper` as the default user.

If you get stuck at "authenticating...", see `docs/known-issues.md`.

## Building

The build uses [mkosi](https://github.com/systemd/mkosi) extensively. The
following command builds the final bootable disk image:

```sh
just build
```

The generated image is at `mkosi.output/Operator-<version>.raw`.

To boot the image:

```sh
just vm          # serial console
just vnc         # VNC with virtio GPU
```

To SSH into the running VM (the user's SSH key is automatically forwarded
into the image so the user can log in with their SSH key):

```sh
just ssh
```

The build is configured in `mkosi.conf`. Profile-specific configs are in
`mkosi.profiles/`. The `live` and `install` UKI profiles are in
`mkosi.uki-profiles/`.

### Local overrides

Local overrides go in `mkosi.local.conf` (not tracked by git). Common overrides:

```conf
[Config]
Profiles=cosmic
```

## Dependencies

- [mkosi](https://github.com/systemd/mkosi) — current main branch
- Python ≥ 3.13 (via `uv`)
- [just](https://github.com/casey/just) — command runner
- systemd source build (for homed, etc.)

``mkosi bootstrap`` is used to build the base image, then mkosi applies UKI
profiles to produce the final image.

### Python dependencies

Install with `uv sync`.

## Justfile commands

From the justfile:

| Command | Description |
|---------|-------------|
| `just build` | Build the image (`uv run mkosi -B -f`) |
| `just distclean` | Clean everything (`uv run mkosi -f clean && rm -rf mkosi.cache/`) |
| `just vm` | Boot via serial console |
| `just vnc` | Boot with VNC on `:0` (`-vga virtio`) |
| `just ssh` | SSH into running VM |
