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
# vdb gets bootindex=0 (highest priority) so that:
#   - First boot: vdb is empty, OVMF falls through to vda (live image)
#   - After install + reboot: vdb has an ESP, OVMF boots the installed system
# Runs inside a tmux session so 'just vnc-install' can drive the serial console.
# To auto-install: run 'just vnc-install' after this starts.
test-install *args:
    #!/bin/bash
    set -euo pipefail
    TARGET=".test-target-$(date +%Y%m%dT%H%M%S).raw"
    truncate -s 20G "$TARGET"
    echo "Target disk: $TARGET"
    echo "$TARGET" > .test-target-name
    echo "Run 'just vnc-install' in another terminal to auto-install."
    echo
    {{ M }} vm \
        --qemu-args="-drive if=none,id=target,file=$(realpath \"$TARGET\"),format=raw,discard=unmap" \
        --qemu-args="-device virtio-blk-pci,drive=target,bootindex=0" \
        --qemu-args="-vnc :0 -vga virtio" \
        {{ args }}

# Connect to a running test-install VM and run the installer.
# Requires test-install to be running in a tmux session named 'test-vm'.
#   tmux new-session -s test-vm "just test-install"
#
# Boot ordering: vdb has bootindex=0, so on first boot OVMF falls through
# to vda (vdb is empty), and after the reboot OVMF boots vdb's new ESP.
vnc-install:
    #!/bin/bash
    set -euo pipefail
    TMUX_SESSION="test-vm"
    if ! tmux has-session -t "$TMUX_SESSION" 2>/dev/null; then
        echo "Error: tmux session '$TMUX_SESSION' not found."
        echo "Start test-install first:"
        echo "  tmux new-session -s '$TMUX_SESSION' 'just test-install'"
        exit 1
    fi
    echo "Waiting for VNC server on :0..."
    for i in $(seq 1 60); do
        if vncdo -s :0 capture /tmp/vnc-start.png 2>/dev/null; then
            echo "Connected."
            break
        fi
        sleep 2
    done
    echo "==> Navigating systemd-boot menu (second entry)..."
    vncdo -s :0 key down
    vncdo -s :0 key enter
    echo "==> Waiting for system to boot (30s)..."
    sleep 30
    echo "==> Logging in via serial console and running installer..."
    tmux send-keys -t "$TMUX_SESSION" root     Enter
    sleep 1
    tmux send-keys -t "$TMUX_SESSION" oper     Enter
    sleep 2
    HASH='$6$EfFxJBLnKewbFMK.$Juvih5CFNHBrAG0A0PL1cXm.aD9qV9YJpQWbnpgLh4kLs4iRiFSZQbayevToI6t8xcOx2TnyM/symMuUnqHmt1'
    tmux send-keys -t "$TMUX_SESSION" "operator-install --root-password-hashed '$HASH' /dev/vdb"  Enter
    sleep 3
    tmux send-keys -t "$TMUX_SESSION" YES      Enter
    echo "==> Waiting for systemd-repart + password setup (up to 30s)..."
    sleep 30
    tmux send-keys -t "$TMUX_SESSION" ""       Enter
    echo "==> Waiting for reboot (40s)..."
    sleep 40
    echo "==> Testing root login (password 'oper' set by SMBIOS credential)..."
    tmux send-keys -t "$TMUX_SESSION" root   Enter
    sleep 1
    tmux send-keys -t "$TMUX_SESSION" oper Enter
    sleep 2
    tmux send-keys -t "$TMUX_SESSION" "echo LOGIN_OK" Enter
    sleep 2
    echo "==> Capturing post-install screenshot..."
    vncdo -s :0 capture /tmp/vnc-post-install.png 2>&1 || true
    echo "Screenshot saved to /tmp/vnc-post-install.png"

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
