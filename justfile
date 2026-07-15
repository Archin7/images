# Operator Justfile — wraps uv run mkosi

M := "uv run mkosi"

set positional-arguments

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
    #!/bin/bash
    set -euo pipefail
    # Generate Secure Boot auto-enrollment .auth files (if key+cert exist)
    AUTO_DIR="mkosi.extra/usr/lib/operator/auto"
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

# Boot live image with an empty target disk for installer testing.
# After exiting the VM, inspect the target disk with:
# sfdisk -l .test-target-*.raw
test-install *args:
    #!/bin/bash
    set -euo pipefail
    TARGET=".test-target-$(date +%Y%m%dT%H%M%S).raw"
    truncate -s 20G "$TARGET"
    echo "Target disk: $TARGET"
    echo "Inside the VM, run: operator-install /dev/vdb"
    echo "After VM exits, inspect with: sfdisk -l $TARGET"
    echo
    {{ M }} vm \
        --vsock=never \
        --qemu-args="-drive if=none,id=target,file=$(realpath \"$TARGET\"),format=raw,discard=unmap" \
        --qemu-args="-device virtio-blk-pci,drive=target" \
        --qemu-args="-vnc :0 -vga virtio" \
        {{ args }}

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

# Remove installer test target disks
clean-test:
    rm -f .test-target-*.raw

# Clean build artifacts
clean:
    rm -rf mkosi.output/*.tpmstate
    rm -f mkosi.profiles/cosmic/mkosi.extra/usr/lib/operator/operator-first-setup
    {{ M }} -f clean

# Clean just the staged setup binary (forces rebuild on next just build)
clean-setup:
    rm -f mkosi.profiles/cosmic/mkosi.extra/usr/lib/operator/operator-first-setup

# Clean everything (including cache and Rust target dir)
distclean: clean
    rm -rf mkosi.cache/ software/operator-first-setup/target/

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
