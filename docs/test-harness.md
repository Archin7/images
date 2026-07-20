# Automated install-test harness

End-to-end test of `operator-install`: boots the live image, installs
to a target disk, reboots into the installed system, and verifies
login works.

## Usage

```bash
# Terminal 1
tmux new-session -s test-vm "just test-install"

# Terminal 2 (after VM starts)
just vnc-install
```

## How it works

### Boot control

vdb (target disk) gets `bootindex=0` in QEMU — the highest firmware
boot priority. vda (live image) gets `bootindex=1` from mkosi.

On the first boot, vdb is empty (no ESP) so OVMF falls through to vda.
After install, vdb has an ESP with systemd-boot and UKIs, so OVMF
boots the installed system on the next boot.

### VNC interaction

`just vnc-install` sends keystrokes via `vncdo`:

1. Down + Enter — selects the "Live System" entry from systemd-boot
   (second entry, boots with `root=tmpfs` for installer use)

### Serial console interaction

After the Live entry boots, `tmux send-keys` drives the serial console
(hvc0) to:

1. Log in as root (password `oper` from SMBIOS credential)
2. Run `operator-install --root-password-hashed ... /dev/vdb`
3. Confirm with `YES`
4. Press Enter to reboot

### Verification

After reboot, the script tests root login and saves a screenshot
to `/tmp/vnc-post-install.png`.

## Limitations

- The serial console login uses the SMBIOS-injected root password
  (`oper`). This only works in the QEMU test VM, not on production
  hardware.
- VNC screenshot capture may fail after QEMU machine reset (a
  vncdotool limitation).
- The live image (vda) provides a fallback root when the installed
  system's root can't unlock, masking PCR binding issues. To test
  purely the installed boot, boot with only the target disk.

## Security

The test harness is designed for development and CI. It uses a known
root password injected via SMBIOS credentials. Production images should
not have SMBIOS credentials and should use TPM2 PCR binding for
measured boot.
