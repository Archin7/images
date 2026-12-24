#!/bin/bash
# SPDX-License-Identifier: GPL-3.0-or-later
# Describe the UKIs installed on the ESP to systemd-pcrlock so that
# systemd-pcrlock-make-policy can predict PCR 11 ("kernel boot") and bind the
# LUKS volumes to the kernel as well as to the firmware and Secure Boot.
#
# The description has to match the UKI that is actually installed, and it
# describes every UKI in /EFI/Linux as a *variant* of one component. sysupdate
# keeps two UKI instances (InstancesMax=2) while an update is pending, so both
# the running and the newly installed kernel are blessed before the reboot —
# without that the credential copy of the policy on the ESP would not mention
# the new kernel and the initrd could not unlock root after the update.
#
# Regenerated from scratch on every boot: a description left over for a UKI
# that is no longer installed would keep an older kernel unconditionally
# authorised by the policy.
set -euo pipefail

# No TPM2 device: there is no pcrlock policy to describe UKIs for.
if [ ! -e /dev/tpmrm0 ] && [ ! -e /dev/tpm0 ]; then
    echo "No TPM2 device present; skipping UKI description for pcrlock."
    exit 0
fi

PCRLOCK="/usr/lib/systemd/systemd-pcrlock"
ESP_UKI="/boot/EFI/Linux"
DEST="/var/lib/pcrlock.d/650-uki.pcrlock.d"

shopt -s nullglob
ukis=("$ESP_UKI"/*.efi)

rm -rf "$DEST"
mkdir -p "$DEST"

if [ "${#ukis[@]}" -eq 0 ]; then
    echo "No UKI in $ESP_UKI; leaving PCR 11 uncovered." >&2
    exit 0
fi

failed=0
for uki in "${ukis[@]}"; do
    name="$(basename "$uki")"
    if ! "$PCRLOCK" lock-uki "$uki" --pcrlock="$DEST/$name.pcrlock"; then
        echo "Error: could not describe $uki for systemd-pcrlock." >&2
        failed=$((failed + 1))
    fi
done

# A partial set is still useful (the booted UKI is usually described), so only
# fail the unit when nothing could be described at all.
if [ "$failed" -eq "${#ukis[@]}" ]; then
    echo "Error: none of the ${#ukis[@]} installed UKI(s) could be described." >&2
    exit 1
fi

if [ "$failed" -ne 0 ]; then
    echo "Warning: $failed of ${#ukis[@]} installed UKI(s) are not described; their boots stay uncovered." >&2
fi
