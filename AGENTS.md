# AGENTS.md

## Build
- `just build` — builds the image via `uv run mkosi -B -f`
- `just distclean` — cleans build artifacts and cache (`uv run mkosi -f clean && rm -rf mkosi.cache/`)
- `just vm` — boots via serial console
- `just vnc` — boots with VNC on `:0` using `-vga virtio`
- `just ssh` — SSH into running VM (mkosi ssh via vsock)

## Editing /etc
Entires for new config files MUST be added to `mkosi.extra/usr/lib/tmpfiles.d/etc.conf` (see @docs/architecture.md for the factory+tmpfiles mechanism).

@docs/architecture.md
