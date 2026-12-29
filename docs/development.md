# Development environment

Contributors need one reproducible host environment for the lint and
pure test work in this repository. The pinned Nix flake at the
repository root provides it, so a contributor only needs Nix on a
Linux host; no distro packages, rustup or separate uv install are
needed to start.

## Entering the environment

From the repository root:

```sh
nix develop          # interactive shell with the pinned tools
nix develop --command make lint
nix develop --command uv run pytest --skip-image -q
```

With [direnv](https://direnv.net/) installed, `direnv allow` loads
the same shell automatically on entering the directory (`.envrc` is
a single `use flake` line).

Everything is pinned by `flake.lock`. Update it with
`nix flake update` and commit the result when the pin should move.

## What the shell covers

The shell provides the contributor host surface the Makefile and
test suite use outside the built image:

- Python and uv. The Python is the release `.python-version` names,
  and uv is told to use the shell interpreter rather than download
  one, so the project environment built from `uv.lock` is the same
  everywhere.
- A Rust toolchain with the formatter and clippy components. It is
  current enough for the edition-2024 crate in this repository, and
  nothing is fetched from rustup at shell-entry time: the pinned
  toolchain comes from Nix.
- The lint and test helpers the suites shell out to: shellcheck,
  jq, OpenSSL, GnuPG, git, and the small POSIX/system utilities the
  doctor target and the library helpers probe (file locking,
  socket and partition tools, ssh, the vsock proxy helper, and the
  ESP image tools used by the key tests).
- rpmbuild, so `make setup` can build the extctl RPM the image
  build installs.

Inside the shell, `make lint` runs the full lint (formatter check
and clippy on the three crates, then shellcheck), and
`uv run pytest --skip-image -q` runs the pure helper suites that
need no booted guest.

## Trying Operator with `make demo`

After cloning, `nix develop` and then `make demo` boots the most
recently built image in a throwaway systemd-nspawn container and
gives you a shell in it. If no image exists yet, the demo builds one
first (respecting `PROFILES=`); it rebuilds nothing when an image is
already present, and says so when that image predates the build
inputs. `DEMO_IMAGE=<path>` boots a specific image instead.

The interactive path opens a host terminal window running a login
shell in the guest when a graphical session and a terminal emulator
are available. Without one it uses the current terminal; with no
terminal at all it prints attach instructions and leaves the guest
running for `make demo-stop` to terminate. A closing window, an
exiting shell, or Ctrl-C tears the current invocation's guest down.

Host requirements beyond the Nix shell: the host systemd tools
(`systemd-nspawn`, `machinectl`, `systemd-run`) and root or passwordless
sudo to run them. A window additionally needs a graphical session
(`WAYLAND_DISPLAY` or `DISPLAY`) and a terminal emulator. The flake
itself does not provide the image build or KVM; see the next section.

For headless testing and CI, `DEMO_CMD` runs one command in the
guest, prints its output, tears the guest down and exits with the
guest exit code:

```sh
make demo DEMO_CMD='hostname; id'
```

The demo guest is ephemeral and volatile: no change survives it, and
there is no persistence to promise. It dissects the disk image as a
userspace container, so it is not proof of the boot chain, TPM/LUKS
unlock, or sysupdate; the VM backend owns that coverage. `make
demo-stop` terminates only the demo machine recorded for this
worktree.

## What it deliberately does not cover

The flake is additive: the plain-host flows (`make lint`,
`make test`, `make test BACKEND=nspawn` on a Fedora host) work
exactly as before without Nix. CI keeps its existing host setup
for the same reason.

Three things stay host requirements, because they are properties
of the host rather than of the toolchain:

- The image build. mkosi builds the Fedora image from its own
  tools tree, which the host provides; the shell does not try to
  replace it. Building an image still needs the usual host setup
  (see `README.md` and `docs/architecture.md`). On Ubuntu 24.04
  that includes a host `dnf` binary to bootstrap the Fedora tools
  tree and relaxing `kernel.apparmor_restrict_unprivileged_userns`
  for mkosi's unprivileged sandbox; CI sets both on its ephemeral
  runner.
- The VM test backend needs KVM on the host. The shell can run
  the pure suites and lint, but booting the image under QEMU is a
  host capability.
- The nspawn test backend needs a systemd host: it dissects the
  built image with the host's systemd-nspawn and drives the guest
  through systemd-run. The shell provides the test harness; the
  systemd daemon it talks to is the host's.

Two further host tools are not in the shell because nixpkgs has
no current package providing them: the Secure Boot signing tools
(`sbsign` and friends) needed by the key and update tests. Those
tests skip cleanly when the tools are absent, exactly as they do
on a plain host without them.
