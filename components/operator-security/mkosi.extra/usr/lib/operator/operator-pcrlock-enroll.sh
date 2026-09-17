#!/bin/bash
# SPDX-License-Identifier: GPL-3.0-or-later
# Re-bind the LUKS root/swap volumes to the systemd-pcrlock policy generated
# by systemd-pcrlock-make-policy.service. pcrlock binds a volume to an
# authorised *set* of PCR states (TPM2 PolicyAuthorizeNV) rather than one
# fixed value, so a kernel or firmware update no longer bricks the disk.
#
# The policy is systemd-pcrlock's default output, /var/lib/systemd/pcrlock.json.
# --unlock-tpm2-device=auto authorises the change with the value-based token
# systemd-repart created at partition time; that token is left in place as a
# fallback. Runs once, on first boot (see the unit's conditions).
set -euo pipefail

POLICY="/var/lib/systemd/pcrlock.json"

if [ ! -f "$POLICY" ]; then
    echo "Error: no pcrlock policy at $POLICY; cannot re-bind LUKS." >&2
    exit 1
fi

for part in Operator-root Operator-swap; do
    if cryptsetup isLuks "/dev/disk/by-partlabel/$part" 2>/dev/null; then
        echo "Re-enrolling $part with TPM pcrlock policy..."
        systemd-cryptenroll \
            --unlock-tpm2-device=auto \
            --tpm2-device=auto \
            --tpm2-pcrlock="$POLICY" \
            "/dev/disk/by-partlabel/$part"
    fi
done

touch /var/lib/.pcrlock-enrolled
