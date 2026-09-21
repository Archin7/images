# CI/CD

Operator uses GitHub Actions. The workflows live in `.github/workflows/`.

## Workflows

### `ci.yml` — every PR and push to `main`

Three jobs:

- **gate** — runs on GitHub-hosted `ubuntu-24.04` and decides whether the
  heavy jobs run at all. It reads the head commit message (for both pushes
  and PRs) and enables them only when it contains the marker `[ci]`.
- **lint** — runs on GitHub-hosted `ubuntu-24.04`, so it always runs and
  gives fast feedback. Runs `scripts/lint --no-gui`: `rustfmt` on every Rust
  app, `clippy` on the pure-Rust apps (provisioner, firstboot, extctl), and
  `shellcheck`. It deliberately skips clippy on the desktop wizards (cosmic,
  gnome) because those need the Fedora GUI toolchain to compile
  (GTK4 >= 4.18, libadwaita >= 1.9, libcosmic) which hosted runners lack.
- **build-and-smoke** — runs on the self-hosted Fedora runner (labels
  `self-hosted,linux,x64,kvm,fedora`) **only when the gate passes**. Runs the
  full `scripts/lint`, `scripts/setup`, `scripts/build`, then boots the image
  in a VM and runs the pytest smoke suite (`scripts/test`,
  `docs/testing-strategy.md`). A second job repeats this with the `server`
  profile pinned.

So ordinary commits pay for the hosted lint only; add `[ci]` to the commit
message to get the build and smoke tests.

Fork PRs get the hosted jobs but never run on the self-hosted runner
(arbitrary code execution); those jobs are gated to same-repo PRs and
main-branch pushes.

### `release.yml` — release build (`workflow_dispatch` or commit marker)

Builds the production image and the live installer (`scripts/build-live`) on
the self-hosted runner. It runs on manual dispatch, or on a push to `main`
whose commit message contains either `release:` or `[release]`; other pushes
are ignored.

After the build it stages the unsigned artifacts in the prerelease store
(repo variables `PRERELEASE_S3_*`; the step is skipped until those are
configured). CI never holds the signing key or write access to the release
store.

### Publishing (CD)

A release is two steps (`docs/update-server.md`): CI stages an unsigned build
to the `PRERELEASE_S3_*` store, then `scripts/release` runs on the signing
host to fetch it, sign the manifest locally, and publish to the
`UPDATE_S3_*` release store. The production signing key awaits the key
ceremony (`docs/production-readiness.md`, P0); today it uses the dev key.
Scheduled publishing and promotion automation are not wired up yet.

## The self-hosted runner

The image build and the VM smoke tests need a Fedora machine that matches the
build toolchain **and** has `/dev/kvm` (GitHub-hosted runners have neither
the Fedora GUI deps nor, reliably, KVM).

### Requirements

- Fedora 44 (same release as the image)
- x86-64 with nested virtualization enabled (`/dev/kvm`)
- ~60 GB free disk (mkosi cache + output + Rust target dirs)
- The packages in `scripts/setup-ci-runner`

### Provisioning

```sh
scripts/setup-ci-runner                        # install deps + /dev/kvm access
scripts/setup-ci-runner --check                # verify prerequisites
```

Then register the runner (requires a runner token from
Settings → Actions → Runners → New self-hosted runner):

```sh
scripts/setup-ci-runner --register \
    https://github.com/OperatorProject/images <runner-token>
```

This downloads the actions-runner, registers it with the labels
`self-hosted,linux,x64,kvm,fedora` under a dedicated `operator-ci` user, and
installs it as a systemd service.

Alternatively register manually per GitHub's instructions, as long as the
runner carries the four labels above and has `uv` on `PATH` (install via
`https://astral.sh/uv/install.sh`).

### Notes for the runner host

- The smoke tests share one ephemeral VM boot per job and rely on
  `mkosi vm`'s build history. The workflow clears `.mkosi-private` before
  building so a job always boots exactly the image it built. `mkosi.cache`
  and `mkosi.output` are kept so incremental builds stay fast.
- Jobs are serialized per-workflow via `concurrency`; the runner itself
  queues additional jobs.
- Submodules (`vendor/mkosi`, `components/extctl`) are public and are fetched
  over HTTPS (`git config url."https://github.com/".insteadOf
  "git@github.com:"`).
- If the runner goes offline, `build-and-smoke` stays queued (a required
  status check will block PRs until a runner picks the job up).