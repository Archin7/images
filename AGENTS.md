# Agent Instructions

## Rules

- Follow Conventional Commits for commit messages
- Write documentation often in `docs/`!
- If you need a space to write temporary local notes that are **not tracked by Git**, place them in `.agent-notes/`
- Documentation meant to be shared and committed goes in `docs/`
- Human-facing Markdown files should be capped at 80 characters per line - agent-facing should not
- Never do hard git resets unless explicitly asked
- When writing config or code, **ALWAYS TEST IT BEFORE CLAIMING IT WORKS**
- When debugging a problem, always make sure to gather as much telemetry as possible before solving
- Don't use `tail` to truncate the result of a command unless you are also logging it elsewhere (you should do it almost always in `.agent-notes/`)
- If you expect a process (eg `just build`) to have a lot of output, pipe it to a file and tail it. This is for context pollution reasons. **At most, tail the last 100 lines, then if you require any further information look inside the file.**
- **NEVER EVER RUN pkill -f** if you are OpenCode. This is because that will kill your own tool process.

These rules are for maintainability and to prevent future headaches. Following them will help you, as an agent, avoid a headache in the future.

For example, here are some failure cases:

- Running `tail` without logging: you end up having to do it twice since the tail doesn't come with all the informatin
- Not piping significant output to a file: you get compacted early and lose context because the output eats a zillion tokens
- Not gathering telemetry when debugging: you end up running into the same problem over and over, blindly flailing around

**THOSE RULES ARE ABSOLUTELY NON-OPTIONAL. FOLLOW THE RULES.**

## Build
- `just setup` - build the wizard binaries (operator-first-setup, operator-firstboot) and stage them into their component trees
- `just build` - builds the image (`uv run mkosi -B -f`, runs setup first)
- `just vm` - boots via serial console
- `just vnc` - boots with VNC on `:0` using `-vga virtio`
- `just spice` - boots with SPICE display on port 5900
- `just shell` - boot shell in image
- `just run <cmd>` - run a command inside the image
- `just update` - update installed system via sysupdate
- `just clean` - clean build artifacts
- `just clean-setup` - clean just the staged wizard binary
- `just distclean` - clean everything (cache + Rust target dir)
- `just summary` - show config summary
- `just genkey` - generate secure boot keys (dev only; production images use pre-signed Operator key)
- `just burn <dev>` - burn image to USB device
- `just kill-vnc` - kill anything on port 5900
- `just output` - list build outputs (`mkosi.output/`)

## Editing /etc
Entires for new config files MUST be added to `components/operator-core/mkosi.extra/usr/lib/tmpfiles.d/etc.conf` (see @docs/architecture.md for the factory+tmpfiles mechanism). Component overlays live in `components/<name>/mkosi.extra/` and are wired via `Include=` (see @docs/architecture.md).

@docs/architecture.md
