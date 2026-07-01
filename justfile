# Operator Justfile — wraps uv run mkosi

M := "uv run mkosi"

set positional-arguments := true

# Build the image
build *args:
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
    {{M}} -f clean

# Clean everything (including cache)
distclean:
    {{M}} -f clean
    rm -rf mkosi.cache/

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
