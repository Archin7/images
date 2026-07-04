# Operator Justfile — wraps uv run mkosi

M := "uv run mkosi"

set positional-arguments := true

# Build and stage the first-setup wizard binary (skips if already built)
setup:
    #!/bin/sh
    if [ ! -x mkosi.profiles/cosmic/mkosi.extra/usr/lib/operator/operator-first-setup ]; then
        cargo build --release --manifest-path software/operator-first-setup/Cargo.toml
        cp -v software/operator-first-setup/target/release/operator-first-setup \
            mkosi.profiles/cosmic/mkosi.extra/usr/lib/operator/operator-first-setup
    fi

# Build the image
build *args: setup
    {{M}} -B -f {{ args }}

# Boot in VM (serial console, good over SSH)
vm *args:
    {{M}} vm {{ args }}

# Boot in VM with VNC display
vnc *args:
    {{M}} vm --qemu-args='-vnc :0 -vga virtio' {{ args }}

# Boot in VM with SPICE display
spice *args:
    {{M}} vm --qemu-args='-spice port=5900,disable-ticketing' {{ args }}

# SSH into running VM (vsock)
ssh *args:
    {{M}} ssh {{ args }}

# Boot shell in image
shell *args:
    {{M}} -f shell {{ args }}

# Run a command inside the image
run *cmd:
    {{M}} -f run {{ cmd }}

# Update the installed system via sysupdate
update:
    {{M}} -B -ff sysupdate -- update --reboot

# Clean build artifacts
clean:
    rm -rf mkosi.output/*.tpmstate
    rm -f mkosi.profiles/cosmic/mkosi.extra/usr/lib/operator/operator-first-setup
    {{M}} -f clean

# Clean just the staged setup binary (forces rebuild on next just build)
clean-setup:
    rm -f mkosi.profiles/cosmic/mkosi.extra/usr/lib/operator/operator-first-setup

# Clean everything (including cache and Rust target dir)
distclean: clean
    rm -rf mkosi.cache/ software/operator-first-setup/target/

# Show config summary
summary:
    {{M}} summary

# Generate secure boot keys
genkey:
    {{M}} genkey

# Burn image to USB drive
burn dev:
    {{M}} burn {{ dev }}

# Kill anything on port 5900 (VNC/SPICE)
kill-vnc:
    fuser -k 5900/tcp 2>/dev/null; true

# List build outputs
output:
    ls -la mkosi.output/
