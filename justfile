# Operator Justfile — wraps uv run mkosi

M := "uv run mkosi"

set positional-arguments

# Build the wizard binaries and stage them into their component trees
setup:
    #!/bin/bash
    set -euo pipefail
    cd components/operator-cosmic/app
    cargo build --release --locked
    cd -
    install -Dm0755 components/operator-cosmic/app/target/release/operator-first-setup \
        components/operator-cosmic/mkosi.extra/usr/lib/operator/operator-first-setup
    cd components/operator-firstboot/app
    cargo build --release --locked
    cd -
    install -Dm0755 components/operator-firstboot/app/target/release/operator-firstboot \
        components/operator-firstboot/mkosi.extra/usr/lib/operator/operator-firstboot
    # Convert the wordmark to BMP for the UKI boot splash (systemd-stub only renders BMP).
    python3 scripts/gen-splash-bmp.py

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

# Update the installed system via sysupdate (host-side, `mkosi sysupdate`)
update:
    {{ M }} -B -ff sysupdate -- update --reboot

# Generate a dev update-signing keypair and stage its public key into the
# devel profile (run once; re-running keeps the existing key)
gen-update-key:
    ./updates/genkey.sh

# Sign the update-artifact manifest (SHA256SUMS + SHA256SUMS.gpg)
sign-updates *args:
    ./updates/sign.py {{ args }}

# Serve the built update artifacts over HTTP for dev OTA testing (VM reaches
# the host at http://10.0.2.2:8081/)
serve-updates *args:
    ./updates/serve.py {{ args }}

# Run sysupdate inside the guest VM (OTA: pull and install a new version)
update-vm *args:
    {{ M }} ssh systemd-sysupdate update {{ args }}

# Clean build artifacts
clean:
    rm -rf mkosi.output/*.tpmstate
    rm -f components/operator-cosmic/mkosi.extra/usr/lib/operator/operator-first-setup
    rm -f components/operator-firstboot/mkosi.extra/usr/lib/operator/operator-firstboot
    {{ M }} -f clean

# Clean just the staged wizard binaries (forces rebuild on next just build)
clean-setup:
    rm -f components/operator-cosmic/mkosi.extra/usr/lib/operator/operator-first-setup
    rm -f components/operator-firstboot/mkosi.extra/usr/lib/operator/operator-firstboot

# Clean everything (including cache and Rust target dirs)
distclean: clean
    rm -rf mkosi.cache/ components/operator-cosmic/app/target/ components/operator-firstboot/app/target/

# Show config summary
summary:
    {{ M }} summary

# Run the test suite. Image smoke tests boot the built image in a VM
# (run `just build` first).
test *args:
    uv run pytest --run-image {{ args }}

# Lint all code: rustfmt + clippy on the Rust wizards, shellcheck on the
# shell scripts.
lint:
    #!/bin/bash
    set -euo pipefail
    for app in components/operator-firstboot/app components/operator-cosmic/app; do
        (cd "$app" && cargo fmt --check && cargo clippy --all-features --locked -- -D warnings)
    done
    uv run shellcheck -S warning \
        mkosi.bump mkosi.clean mkosi.postinst.initrd.chroot mkosi.finalize \
        mkosi.postinst.chroot \
        updates/genkey.sh \
        components/operator-core/mkosi.extra/usr/lib/operator/operator-create-user \
        components/operator-cosmic/mkosi.extra/usr/lib/operator/operator-greeter-wrapper \
        components/operator-cosmic/mkosi.extra/usr/bin/operator-luks-recovery-enroll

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
