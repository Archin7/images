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
  reads like a copy of a `.conf`, it is wrong. (The build recipes in
  `scripts/` are not covered by this; `scripts` may show real commands.)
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
- Don't use `tail` to truncate the result of a command unless you are also logging it elsewhere (you should do it almost always in `.agent-notes/`)
- If you expect a process (eg `scripts/build`) to have a lot of output, pipe it to a file and tail it. This is for context pollution reasons. **At most, tail the last 100 lines, then if you require any further information look inside the file.**
- **NEVER EVER RUN pkill -f** if you are OpenCode. This is because that will kill your own tool process.

These rules are for maintainability and to prevent future headaches. Following them will help you, as an agent, avoid a headache in the future.

For example, here are some failure cases:

- Running `tail` without logging: you end up having to do it twice since the tail doesn't come with all the informatin
- Not piping significant output to a file: you get compacted early and lose context because the output eats a zillion tokens
- Not gathering telemetry when debugging: you end up running into the same problem over and over, blindly flailing around

**THOSE RULES ARE ABSOLUTELY NON-OPTIONAL. FOLLOW THE RULES.**

## Build
- **Submodules** - this repo uses git submodules (`vendor/mkosi`,
  `components/extctl`). After a fresh clone run
  `git submodule update --init --recursive`; never commit a submodule's
  internal changes here - update the pinned commit in the submodule instead.
  `vendor/mkosi` is pinned to our own fork
  (`git@github.com:OperatorProject/op-mkosi.git`): local mkosi changes go
  onto that fork's `main` (rebase upstream onto `operator` if the fork has
  diverged), then bump the submodule pin here.
- `scripts/setup` - build the wizard/engine binaries (operator-first-setup,
  operator-firstboot, operator-provision) and stage them into their
  component trees; also build the extctl RPM and stage it into
  `mkosi.packages/`
- `scripts/build-rpm` - build the extctl RPM from the `components/extctl`
  submodule and stage it into `mkosi.packages/` for image install
- `scripts/build` - builds the image (`uv run mkosi -B -f`, runs setup first)
- `scripts/build-live` - builds the production image, stages it as the live
  image's payload, then builds the live installer image (`Operator-Live`)
- `scripts/install-test` - boots the live image in a two-disk VM (vda=live,
  vdb=empty target) to test `operator-install`
- `scripts/vm` - boots via serial console
- `scripts/vnc` - boots with VNC on `:0` using `-vga virtio`
- `scripts/spice` - boots with SPICE display on port 5900
- `scripts/shell` - boot shell in image
- `scripts/run <cmd>` - run a command inside the image
- `scripts/update` - update installed system via sysupdate
- `scripts/ssh` - SSH into the running VM (vsock) via `mkosi ssh`. Pass the
  remote command as one quoted argument (metacharacters are evaluated by the
  remote shell, never the host).
- `scripts/clean` - clean build artifacts
- `scripts/clean-setup` - clean just the staged wizard binaries
- `scripts/distclean` - clean everything (cache + Rust target dir)
- `scripts/summary` - show config summary
- `scripts/genkey` - generate secure boot keys (dev only; production images use pre-signed Operator key)
- `scripts/burn <dev>` - burn image to USB device
- `scripts/kill-vnc` - kill anything on port 5900
- `scripts/output` - list build outputs (`mkosi.output/`)

Note: there is NO task runner. Recipes are plain bash scripts in `scripts/`;
args always flow through `"$@"` so nothing is ever re-parsed by a second
shell. Do not reintroduce a runner.

## Editing /etc
Entires for new config files MUST be added to `components/operator-core/mkosi.extra/usr/lib/tmpfiles.d/etc.conf` (see @docs/architecture.md for the factory+tmpfiles mechanism). Component overlays live in `components/<name>/mkosi.extra/` and are wired via `Include=` (see @docs/architecture.md).

@docs/architecture.md
