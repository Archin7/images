# Agent Instructions

## Rules

- Follow Conventional Commits for commit messages
- Write documentation often in `docs/`!
- If you need a space to write temporary local notes that are **not tracked by Git**, place them in `.agent-notes/`
- Documentation meant to be shared and committed goes in `docs/`
- When you change or remove anything (config, profile, feature, command),
  mirror it in the docs: update or delete the sections in `docs/` (and
  `TODO`) that describe it. Stale docs are a bug.
- **Docs are a high-level description of the system, not a code/config
  dump.** Write for a competent technical person who does not have the tree
  open: describe what the system does and why, at the level of partitions,
  units, profiles and behaviours — not the literal flags (`NoAuto=1`,
  `Label=_empty`, …) or the full text of files. Never paste samples of code
  or config except one-liners, and use even those very sparingly. If a doc
  reads like a copy of a `.conf`, it is wrong. (The `Makefile` and `tools/`
  are not covered by this; they may show real commands.)
- Human-facing Markdown files should be capped at 80 characters per line - agent-facing should not
- Never do hard git resets unless explicitly asked
- **Use plain POSIX tools** (grep, find, sed, awk, etc.). No ripgrep, no
  fancy/clever tooling. If a plain tool does the job, use it.
- When writing config or code, **ALWAYS TEST IT BEFORE CLAIMING IT WORKS**
- When debugging a problem, always make sure to gather as much telemetry as possible before solving
- When a user reports a symptom, NEVER assume they haven't tried the obvious
  fix, and never offer the obvious fix as your primary answer. The user is
  technically competent and has already tried the simple thing. Before
  answering, run a premortem: "what if the user already did [X] and it still
  doesn't work?" — then diagnose from there (telemetry first), and only
  mention the obvious fix in passing, if at all.
- **Never kill processes by name pattern** (`pkill -f`, `fuser -k`): that kills another worktree's VM, and it can kill your own tool process. Kill the pids the Makefile recorded (`make stop`), or run the target again.

These rules are for maintainability and to prevent future headaches. Following them will help you, as an agent, avoid a headache in the future.

For example, here are some failure cases:

- Not gathering telemetry when debugging: you end up running into the same problem over and over, blindly flailing around

**THOSE RULES ARE ABSOLUTELY NON-OPTIONAL. FOLLOW THE RULES.**

## Build

One entrypoint: the root `Makefile`. `make help` lists the targets; `make
doctor` shows the resolved paths, ports and keys.

- `make build` - build the image (`uv run mkosi -B -f`, runs `setup`
  first). Profiles come from `mkosi.local.conf`; `make build
  PROFILES=desktop,devel` overrides them for one build and lands in mkosi's
  history, so a following `make vm` boots what you built.
- `make setup` - build and stage the Rust binaries (operator-firstboot,
  operator-provision) and the extctl RPM.
- `make live` - build production, stage it as the live payload, then build
  the live installer image (`Operator-Live`). `PAYLOAD=<signed .raw>` reuses
  an existing build instead of rebuilding.
- `make install-test` - boot the live image in a two-disk VM (vda=live,
  vdb=empty target) to test `operator-install`.
- `make vm` / `make vnc` / `make spice` - boot with a serial console,
  VNC or SPICE on this worktree's port (printed on start). SPICE uses
  `remote-viewer spice://127.0.0.1:<port>`; see `docs/known-issues.md`.
  `make vm-no-tpm` boots with no TPM device, so first boot runs the
  passphrase flow; `make test-no-tpm` drives that flow end to end.
- `make ssh` - SSH over vsock via `mkosi ssh`. `SSH_CMD=...` runs one remote
  command; metacharacters are evaluated by the remote shell, never the host.
- `make shell` / `make run RUN_CMD=...` - a shell or one command inside the
  image.
- `make update` - update the installed system via sysupdate, then reboot.
- `make stop` - stop VMs started by this worktree (recorded pids only).
- `make lint`, `make test`, `make summary`, `make output`.
- `make clean` / `make clean-setup` / `make distclean` (`SHARED=yes` also
  drops the shared package cache; the test keys are kept). `clean` also
  removes the build leftovers outside mkosi's output: the VM target disk,
  the live payload staged in the profile tree, and the sysext output trees.
- `make burn DEV=/dev/sdX CONFIRM=yes` - write the image to a block device.
- `make sign KIND=live` - sign a built image on the signing host.
- Updates: `make update-key`, `make serve`, `make sign-updates`,
  `make publish`, `make prerelease`, `make release`.

Recipes are one bash process; make variables hold paths and flags only 
and shell substitution is written `$$( ... )`. Do not add a target that
re-parses a command string supplied by the user.

## Worktrees

The repo is worked on from several checkouts at once, so the tooling is
worktree-aware:

- `.state/` per worktree holds ports, pid files and test disks. Never
  hardcode a port; use what the target prints or `make doctor`.
- The mkosi package cache (`$XDG_CACHE_HOME/operator/mkosi-cache`) is shared
  by every checkout and symlinked into it; `make init` creates it and adopts a
  populated local cache into an empty shared one instead of discarding it.
  Builds take a `flock` in the shared cache, so two worktrees' builds queue
  instead of corrupting it. VMs, tests and editing stay parallel.
  The tools tree is *not* shared: mkosi builds and validates `mkosi.tools`
  itself (a tree without `/etc/resolv.conf` is refused) and rebuilds it when
  stale, so a shared copy makes concurrent builds empty it under each other.
  `make doctor` reports where the cache resolves and whether the tools tree is
  mkosi's own.
- The test signing keypair is shared at
  `$XDG_DATA_HOME/operator/test-keys` and symlinked into each checkout, so an
  image or sysext built anywhere boots and verifies anywhere.
- Kill processes by the pid the Makefile recorded, never by name pattern.

## Editing /etc
Entires for new config files MUST be added to `components/operator-core/mkosi.extra/usr/lib/tmpfiles.d/etc.conf` (see @docs/architecture.md for the factory+tmpfiles mechanism). Component overlays live in `components/<name>/mkosi.extra/` and are wired via `Include=` (see @docs/architecture.md).

@docs/architecture.md
