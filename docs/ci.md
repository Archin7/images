# CI/CD

Operator uses GitHub Actions. Workflows live in `.github/workflows/`.

The system deliberately runs at **two trust levels**:

- **Hosted jobs** run on GitHub's `ubuntu-24.04` runners. They do the fast,
  cheap lint and never touch our infrastructure.
- **Self-hosted jobs** build the OS image and boot it for the smoke suite.
  These execute *untrusted code* — a PR, a dependency, a COPR, a Flatpak —
  so they must not run on our own machine. They run inside **disposable
  builder VMs**.

This document covers the self-hosted half, which is the security-sensitive
part. See `docs/update-server.md` for publishing.

## Threat model

A self-hosted runner is a remote-code-execution engine: whatever a job
contains, the runner runs. The goal is that a compromised job **cannot
reach the host or persist**, and that the blast radius is one throwaway VM.

The design targets these attackers:

- A poisoned dependency: an RPM, a Flatpak, a third-party COPR, a Rust
  crate or a submodule.
- A compromised action or tool in the build path.

Pull requests are **never** built on the self-hosted runner (see Workflows
below), so an untrusted contributor's code never reaches it at all.

What a job can and cannot touch:

| Capability | Inside a builder VM |
|------------|---------------------|
| Host filesystem / home / secrets | Never mounted, not visible |
| Host network services | None exposed to the VM |
| Runner-management token | Never present (only a single-use JIT config) |
| `GITHUB_TOKEN` of the job | Present, as normal — scoped to that workflow run |
| Persistence between jobs | None: the VM is destroyed after one job |
| Remote code execution | Only *inside* the VM itself |

The residual attack surface is the hypervisor: a guest escape via KVM,
QEMU, or the virtio devices would reach the host. This is the same boundary
every public cloud relies on; keep the host patched and minimal. The
other residual risk is network egress: the VM uses user-mode networking, so
a job can still reach whatever the host can reach, **including the local
LAN**. Run the CI host on an isolated network, or add egress filtering
(tracked in `TODO`).

## Architecture

```
GitHub  ──job──▶  ci-pool (host)  ──mint JIT──▶  GitHub API
                      │
                      ├─ boot fresh VM ─▶ builder image (read-only)
                      │                     + throwaway qcow2 overlay
                      │                     + JIT config as a system credential
                      │
                      └─ job runs ─▶ VM powers off ─▶ overlay deleted
```

The pieces:

- **Builder image** (`ci/builder/`) — a minimal Fedora 44 image with the
  full build/test toolchain (Rust, the GUI wizard deps, mkosi's runtime,
  qemu + swtpm for the nested smoke VM), the Actions runner agent, and a
  one-shot `operator-ci-runner.service`. It is built with the *repo's own*
  mkosi (`scripts/ci-image`), so the CI tool is dogfooded like the product.
  It is not an Operator OS image.

- **Pool** (`scripts/ci-pool`) — keeps N slots busy. Each slot, forever:
  mint a single-use JIT config, boot a VM that runs exactly one job, let it
  power off, repeat. Multiple slots are independent VMs, so jobs cannot see
  each other.

- **Boot** (`scripts/ci-boot`) — boots one VM. The golden image is opened
  as the backing file of a fresh qcow2 overlay, so the image stays pristine
  and every boot starts clean; the overlay is deleted on exit. KVM with
  `-cpu host` exposes nested virtualization so the smoke suite can boot the
  Operator image inside the builder.

The runner never gets a long-lived secret. The host holds one
runner-management token; for each job it calls GitHub's
`generate-jitconfig` API and gets back a **single-use** config that can run
at most one job and cannot manage runners. That config is injected as a
systemd *system credential* through qemu `fw_cfg` — not a disk, not an
environment variable, not a file the job can read after boot. The guest
service imports it, runs `run.sh --jitconfig`, and the VM powers off. When
it comes back up it is a different VM with nothing carried over.

Nothing *unpacked* is shared between jobs, so a compromised job cannot
poison the toolchain it or the next job runs. The one exception is the
**package cache** (below), which is safe to share precisely because its
contents are signature-verified.

## Shared package cache

A cold job re-downloads every RPM, which is the bulk of a build's network
cost. So the pool shares one directory across VMs, exposed to the guest as
9p and used as mkosi's package cache.

The trust reasoning — this is the whole point of sharing only *one* thing:

- The **package cache** holds downloaded RPMs and repository metadata. dnf
  verifies every RPM's GPG signature and every repo's metadata signature
  before use, against a keyring that lives in the (read-only) image, not
  the cache. A job that corrupts a cached RPM is therefore caught at
  install time, not trusted.
- Everything **unpacked** stays ephemeral: the tools tree, mkosi's
  incremental images, the build workspace and the output all live in the
  VM's throwaway overlay. Those are just files on disk with no signatures,
  so sharing them would be the actual risk — and we don't.

Net effect: a compromised job can waste cache space (a disk-fill nuisance)
but cannot get a poisoned package installed, and cannot affect another
job's toolchain. Set `OPERATOR_CI_CACHE` to a path to place it, or leave it
unset to disable sharing (jobs then build cold). Keep `OPERATOR_CI_SLOTS=1`
while sharing: concurrent writers to one 9p export are not lock-safe.

## Operator runbook

The CI host needs only qemu, KVM and a handful of tools — *not* the Rust or
GUI toolchain, which now lives in the builder image.

```sh
# 1. Verify the host can do this at all.
scripts/setup-ci-runner --check

# 2. Install host deps, create the operator-ci user, install the token,
#    clone the CI checkout from this working copy, and build the builder
#    image (the slow step). Run this from inside a checkout of the repo:
sudo scripts/setup-ci-runner --repo OperatorProject/images \
     --token-file /root/runner-token --enable

# 3. Or drive it by hand, once:
scripts/ci-image                                  # build the builder image
scripts/ci-jit --repo OperatorProject/images \
    --name dev-1 --out /tmp/jit
scripts/ci-boot --jit /tmp/jit                    # one job, then tears down
```

The pool runs as `operator-ci-pool.service`; watch it with
`journalctl -fu operator-ci-pool`. Per-job serial consoles are kept under
`ci/run/<job>/console.log` for post-mortems (the VM itself is gone); the
pool prunes entries older than a week. The runner also does a fail-fast
`api.github.com` check on boot so a broken network is obvious in the log
instead of an opaque job timeout.

Re-running `scripts/setup-ci-runner` refreshes the host checkout in place
and rebuilds the builder image, so it picks up repo changes; untracked
build state (`ci/cache`, `ci/output`) is preserved.

The runner token must be able to manage self-hosted runners: a classic PAT
with `repo` on the target, or a fine-grained token with *Self-hosted
runners: write*. It is stored root:operator-ci, mode 0640, and is the only
GitHub secret on the host.

## Workflows

### `ci.yml` — every PR and push to `main`

- **gate** (hosted) decides whether the build jobs run: it reads the head
  commit message and requires the marker `[ci]`.
- **lint** (hosted) always runs: `rustfmt`, clippy on the pure-Rust apps,
  and shellcheck (`scripts/lint --no-gui`). The GUI wizards need the Fedora
  toolchain, so their clippy runs in the builder VM instead.
- **build** and **build-server** (self-hosted `ci-vm`) run **only on pushes
  to `main`**, and only when the gate passes: they build the image
  **unsigned** (see *Releases and signing*). Pull requests never run on the
  self-hosted runner — they get the hosted lint and nothing else.

Image smoke tests are **not** run in CI: an unsigned image can't boot under
the shipped `systemd.image_policy` (`usr=signed`). Run them by hand (see
*Coverage*).

### `release.yml` — release build (`workflow_dispatch` or `release:`)

Builds the production image and the live installer (`scripts/build-live`)
unsigned on a `ci-vm` runner, then stages the artifacts in the prerelease
store. Signing and release-store write access stay off CI (see *Releases
and signing*). Scheduled publishing and promotion automation are not wired
up yet.

Workflows are hardened: top-level `permissions: contents: read`,
`persist-credentials: false` on checkout, and every third-party action
pinned to a commit SHA. The `ci-vm` label is required so a job can never
land on a non-isolated runner.

## Private repositories

The repo is private, but CI needs no deploy key:

- **Job checkout** uses the `GITHUB_TOKEN` GitHub injects into every run,
  scoped to that run — `actions/checkout` fetches the private repo with it.
- **Submodules** (`vendor/mkosi`, `components/extctl`) are public, so they
  fetch over HTTPS with no credentials (the workflows rewrite the
  `git@github.com:` URLs to HTTPS).
- **The CI host** clones its own checkout from the one you run
  `scripts/setup-ci-runner` in (`--from`, the default), so no key is needed
  either. Pass `--remote URL` to clone from a URL instead.

The only GitHub credential is the runner-management token described above;
it is never baked into a builder VM.

## Releases and signing

CI never signs and never holds a key. Signing is a separate step on the
signing host, exactly as systemd's own OBS pipeline does it
(`vendor/mkosi/mkosi/resources/mkosi-obs/`).

Two signatures, two key sets, both off CI:

- **Secure Boot / verity (the image).** CI builds with the `unsigned`
  profile (`mkosi.profiles/unsigned`): `SecureBoot=no` and `Verity=defer`,
  so the UKI is unsigned and the verity-sig partition is reserved but left
  empty. On the signing host, `scripts/sign-image` signs the UKI (`sbsign`)
  and fills the verity signature (`systemd-repart --join-signature`, with
  the root-hash signature built by `systemd-keyutil`), then rewrites the
  UKI in the image's ESP and emits the signed verity-sig split artifact.
  The keys (`mkosi.key` / `mkosi.crt`, from `scripts/genkey` today) live on
  the signing host and never enter a builder VM.
- **OTA manifest (GPG).** `scripts/release` signs the update manifest
  (`SHA256SUMS.gpg`) with the update key in `updates/gnupg/`. See
  docs/update-server.md for why the key and bucket-write authority are kept
  apart.

So the release path is: CI builds and stages **unsigned** artifacts →
`scripts/sign-image` signs the image → `scripts/release` signs the manifest
and publishes. Both key sets are dev keys today; the production keys await
the ceremony in docs/production-readiness.md.

The `unsigned` profile is a build mode, not a product variant — do not
enable it for a local build you intend to boot.

## Coverage

What CI gates:

- **Lint, always** (hosted, every PR and push): rustfmt, clippy, shellcheck.
- On a `main` push with `[ci]`, on the self-hosted runner: the
  wizard/engine binaries and extctl RPM build (`scripts/setup`), and that
  the **base** and **server** images still build.

What CI does **not** cover:

- **Image smoke tests — now manual.** Build locally (`scripts/build`), boot
  with `scripts/vm`, run the smoke suite with `scripts/test`
  (docs/testing-strategy.md). They left CI because the unsigned build
  can't boot under `usr=signed`.
- **Pull requests** never build on the self-hosted runner — lint only.
- **Desktop-family profiles** (`desktop`, `gnome`, `cosmic`, `shell`) are
  not built; CI builds the base image and `server` only. (The builder
  checkout has no `mkosi.local.conf`, so the base job builds with no
  profile.)
- The **live installer end-to-end** (`scripts/install-test`) is manual.
- **Signing and publishing** — done off CI (`scripts/sign-image`,
  `scripts/release`); no scheduling, promotion, rollback or staged rollout.
- **Hardware-only behaviour** — boot counting end-to-end, real-TPM pcrlock,
  suspend, and interactive GUI flows.
- **Wizard unit tests** (a known gap, docs/testing-strategy.md).
- **Host/network hardening** — egress filtering and a SELinux policy for
  the pool host are not implemented.

## Testing the CI scripts

`scripts/lint` shellchecks the CI scripts, and `tests/test_ci.py` exercises
their argument handling and the generated commands via `--dry-run`. Image
smoke tests are no longer part of CI.

## Remaining work

- **Egress filtering.** User-mode networking still reaches the LAN. Add an
  nftables allowlist (Fedora mirrors, GitHub, ghcr, CORP, Flatpak) keyed on
  the qemu uid, or run the host on an isolated network.
- **Warm tools tree / incremental cache.** Only the package cache is shared
  today; the tools tree is still rebuilt per job. Sharing it safely needs a
  verified/immutable representation or a read-only lower + ephemeral upper
  overlay, since an unpacked tree has no signature to check.
- **Host hardening.** Minimal image / SELinux policy for the pool, and
  periodic golden-image rebuilds so the toolchain tracks Fedora.
