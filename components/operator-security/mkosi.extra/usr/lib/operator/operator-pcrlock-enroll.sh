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
# fallback. The unit retries until the marker file exists, so a transient
# failure does not leave the volumes bound only to the value-based token.
set -euo pipefail

POLICY="/var/lib/systemd/pcrlock.json"

if [ ! -f "$POLICY" ]; then
    echo "Error: no pcrlock policy at $POLICY; cannot re-bind LUKS." >&2
    exit 1
fi

for part in Operator-root Operator-swap; do
    dev="/dev/disk/by-partlabel/$part"
    if cryptsetup isLuks "$dev" 2>/dev/null; then
        echo "Re-enrolling $part with TPM pcrlock policy..."
        systemd-cryptenroll \
            --unlock-tpm2-device=auto \
            --tpm2-device=auto \
            --tpm2-pcrlock="$POLICY" \
            "$dev"
        # Never claim success on faith: the marker (and therefore the
        # "already done" state) must mean the policy token is really there.
        # Capture first so `grep -q` closing the pipe early cannot trip
        # pipefail.
        # cryptsetup writes luksDump output to stderr (true since 2.8), so
        # capture it there — a plain `$(...)` sees an empty string and the
        # success check would fail even when the token is bound.
        dump="$(cryptsetup luksDump "$dev" 2>&1)"
        if ! grep -Eq 'tpm2-pcrlock:[[:space:]]+true' <<<"$dump"; then
            echo "Error: $part has no pcrlock-bound token after enrollment." >&2
            exit 1
        fi
        echo "  => $part is bound to the pcrlock policy"
    fi
done

touch /var/lib/.pcrlock-enrolled
