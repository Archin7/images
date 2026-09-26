# Server

## The model

The server profile is an **image-based container host**. There is no package
manager on the machine; the software delivery model is:

| Layer            | Delivered by                                      |
|------------------|---------------------------------------------------|
| OS / system      | the image itself, updated atomically via sysupdate |
| Applications     | containers (podman / quadlet)                     |
| Host-level tools | sysext images (signed, verity, OTA-able)          |
| Admin user tools | Nix (user-level, optional — see below)            |

This is a deliberate design: a mutable package manager (`dnf install` into
`/usr`) is incompatible with signed/verity `/usr`, atomic OTA updates, and
factory reset. If a workload genuinely needs host-level packages, it runs as
a sysext; everything else is a container. The server therefore ships the
container runtime baked into the image, a firewall on by default, and SSH.

## What the profile adds

Building with the `server` profile (`Profiles=server`) produces the server
variant. On top of the base image it adds:

- **podman** with the docker-CLI compatibility layer (`docker`/`docker
  compose` talk to the enabled `podman.socket`), podman-compose, and the
  rootless prerequisites (subuid/subgid allocation, fuse-overlayfs,
  slirp4netns, pasta).
- **firewalld enabled by default** — the public zone allows SSH, HTTP and
  HTTPS out of the box; anything else (e.g. a bare non-HTTP service) needs
  the port opened. Because `/etc/firewalld` is factory-symlinked to the
  read-only `/usr`, firewall rules are baked into the image: opening a port
  is a rebuild (or a sysext), not a runtime edit.
- **qemu-guest-agent** for server VMs.
- The `VARIANT_ID=server` os-release tag (with the matching `VARIANT="Server"`
  label). Building with *no* desktop-family profile also yields the server
  variant; the tag makes it explicit.

It keeps the base defaults: **classic passwd users** (no systemd-homed, no
home partition), **systemd-networkd** for networking (with the stock DHCP
ethernet config; desktop-family profiles switch to NetworkManager instead),
the **terminal first-boot wizard** (`operator-firstboot`) and full
provisioning/OTA/pcrlock/recovery-key machinery.

The base image carries the full kernel module tree and the common
`linux-firmware` blobs, so the server boots on bare metal with working NIC
and storage drivers. It deliberately carries **no graphics userspace**
(no mesa) — the server is headless.

## First boot

Identical to the base profile: `operator-firstboot` on the console (or
provisioned entirely by systemd credentials) sets locale/keymap/timezone/
hostname, enrolls the LUKS recovery key, and creates the admin user with a
classic `/etc/passwd` account in the `wheel` group. `useradd` auto-allocates
the subordinate ID ranges that rootless podman needs.

## Containers

### Rootful vs rootless

Both work. Rootful containers are the standard way to run system services
(quadlet units in `/etc/containers/systemd/`, started like any systemd
unit). Rootless containers run as the admin user, either in an interactive
SSH session or — for services that must survive logout — with linger enabled
(`loginctl enable-linger <user>`).

### Running a web app

The canonical pattern is a container-as-a-service via quadlet: write a
`*.container` unit, drop it in `/etc/containers/systemd/`, and
`systemctl daemon-reload && systemctl start myapp`. Published ports are
opened in firewalld automatically by the container networking stack. For
multiple apps, run a reverse-proxy container (caddy/traefik) that
fronts the others over the podman network. HTTP/HTTPS are already open in
the default firewall zone.

### Images and state

Container images and volumes live under `/var/lib/containers` on the root
partition, which is `FactoryReset=yes`: a factory reset returns the machine
to the pristine image and discards installed images and their data. Treat
containers as disposable; persist important data on volumes you can recreate,
or back it up.

## Host-level software (sysexts)

A daemon or tool that must exist on the host (rather than in a container) is
shipped as a system extension, exactly as on every other profile. See
[docs/sysexts.md](sysexts.md). The `cockpit` and `container-tools` sysexts in
this repo are the templates. Cockpit is *not* shipped in the server image by
default: it does not work as a sysext (it ships systemd units, a sysusers
definition, a PAM service and a setuid helper — precisely the resources
system extensions cannot provide), so it would have to be baked into the
image as packages; it is currently out of scope.

## Nix

Nix is a natural optional addition for user-level tooling (a CLI tool or a
language toolchain without spinning up a container). It is *not* shipped;
the intended mechanism is a signed `nix` sysext that overlays Nix itself
while its store lives on `/var` (so it is wiped by factory reset, consistent
with the rest of the model). Rootless single-user installs avoid a daemon.
This is future work.

## Networking

`systemd-networkd` manages interfaces. The default ethernet config provides
DHCP; static addressing is a networkd drop-in. DNS is `systemd-resolved`.
SSH is socket-activated (`sshd.socket`), so no daemon runs until someone
connects, and root stays locked — access is via the wheel group or a
provisioned SSH key.

## Known limitations

- File capabilities (`security.capability` xattrs) do not survive the erofs
  `/usr` image build, so any Fedora package that relies on them (notably
  `newuidmap`/`newgidmap`, but also `arping`, `mtr-packet`) loses them.
  The container path is fixed by giving the two uidmap helpers the classic
  setuid bit in the postinst; other cap-based tools are affected.
- Intermittent `podman run` failures with `hostname contains invalid
  characters` have been observed on first container startup in a fresh VM;
  the cause is not yet pinned down. See the top-level `TODO`.