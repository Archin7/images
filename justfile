# Operator Justfile — wraps uv run mkosi

M := "uv run mkosi"

set positional-arguments

# Build the first-setup wizard binary and stage it into the cosmic tree
setup:
    #!/bin/bash
    set -euo pipefail
    cd components/operator-cosmic/app
    cargo build --release --locked
    cd -
    install -Dm0755 components/operator-cosmic/app/target/release/operator-first-setup \
        components/operator-cosmic/mkosi.extra/usr/lib/operator/operator-first-setup

# Build the image
build *args: setup
    #!/bin/bash
    set -euo pipefail
    # Generate Secure Boot auto-enrollment .auth files (if key+cert exist)
    AUTO_DIR="components/operator-core/mkosi.extra/usr/lib/operator/auto"
    if [ -f mkosi.key ] && [ -f mkosi.crt ]; then
        mkdir -p "$AUTO_DIR"
        cp mkosi.crt "$AUTO_DIR/../"
        GUID="$(uuidgen)"
        cert-to-efi-sig-list -g "$GUID" mkosi.crt /tmp/operator.esl
        for var in PK KEK db; do
            sbvarsign --key mkosi.key --cert mkosi.crt \
                --output "$AUTO_DIR/${var}.auth" \
                "${var,,}" /tmp/operator.esl
        done
        rm -f /tmp/operator.esl
        echo "Generated Secure Boot auto-enrollment .auth files in $AUTO_DIR"
    else
        echo "WARNING: mkosi.key or mkosi.crt not found — skipping SB auth files."
        echo "Run 'just genkey' first, or Secure Boot auto-enrollment won't work."
        rm -rf "$AUTO_DIR"
    fi
    uv run mkosi -B -f {{ args }}

# Boot in VM (serial console, good over SSH)
vm *args:
    {{ M }} vm {{ args }}

# Boot in VM with VNC display
vnc *args:
    {{ M }} vm --qemu-args='-vnc :0 -vga virtio' {{ args }}

# Boot in VM with SPICE display
spice *args:
    {{ M }} vm --qemu-args='-spice port=5900,disable-ticketing' {{ args }}

# SSH into running VM (vsock)
ssh *args:
    {{ M }} ssh {{ args }}

# Boot shell in image
shell *args:
    {{ M }} -f shell {{ args }}

# Run a command inside the image
run *cmd:
    {{ M }} -f run {{ cmd }}

# Update the installed system via sysupdate
update:
    {{ M }} -B -ff sysupdate -- update --reboot

# Clean build artifacts
clean:
    rm -rf mkosi.output/*.tpmstate
    rm -f components/operator-cosmic/mkosi.extra/usr/lib/operator/operator-first-setup
    {{ M }} -f clean

# Clean just the staged wizard binary (forces rebuild on next just build)
clean-setup:
    rm -f components/operator-cosmic/mkosi.extra/usr/lib/operator/operator-first-setup

# Clean everything (including cache and Rust target dir)
distclean: clean
    rm -rf mkosi.cache/ software/operator-first-setup-cosmic/target/

# Show config summary
summary:
    {{ M }} summary

# Generate secure boot keys
genkey:
    {{ M }} genkey

# Burn image to USB drive
burn dev:
    {{ M }} burn {{ dev }}

# Kill anything on port 5900 (VNC/SPICE)
kill-vnc:
    fuser -k 5900/tcp 2>/dev/null; true

# List build outputs
output:
    ls -la mkosi.output/
