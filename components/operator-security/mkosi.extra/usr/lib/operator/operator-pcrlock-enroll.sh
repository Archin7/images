#!/bin/bash
# SPDX-License-Identifier: GPL-3.0-or-later
#
# Bind LUKS root/swap to the systemd-pcrlock policy and drop the value-based
# token systemd-repart created for the first boot.
#
# pcrlock authorises an *authorised set* of PCR states (TPM2 PolicyAuthorizeNV)
# instead of one fixed value, so a kernel/firmware update does not brick the
# disk while PCR 11 (the kernel/UKI measurement) is still part of the policy.
#
# The token systemd-repart creates has an empty PCR policy and libcryptsetup
# tries it first, so while it exists the pcrlock token is never consulted and
# PCR 11 protects nothing. It is therefore removed once the pcrlock token is
# proven to carry the boot.
#
# Idempotent across boots: the pcrlock token is enrolled only when missing, the
# value token is dropped only when a pcrlock token, a recovery token and a
# policy covering PCR 11 are all present, and the marker is written only after
# that. A failure leaves the machine bootable (the value token is kept or
# restored) and the unit retries on the next boot.
set -euo pipefail

POLICY="/var/lib/systemd/pcrlock.json"
MARKER="/var/lib/.pcrlock-enrolled"

note() { echo "$*"; }
die() {
    echo "Error: $*" >&2
    exit 1
}

# token_rows DEV: one flattened row per LUKS token,
#   id <TAB> type <TAB> keyslot <TAB> pcrlock(yes/no) <TAB> recovery(yes/no)
token_rows() {
    local dev="$1" id json flat
    for id in $(cryptsetup luksDump "$dev" 2>&1 | sed -n 's/^[[:space:]]*\([0-9][0-9]*\):.*/\1/p'); do
        json="$(cryptsetup token export --token-id "$id" "$dev" 2>/dev/null || true)"
        [ -n "$json" ] || continue
        flat="$(printf '%s' "$json" | tr -d '\n')"
        printf '%s\t%s\t%s\t%s\t%s\n' \
            "$id" \
            "$(printf '%s' "$flat" | sed -n 's/.*"type"[[:space:]]*:[[:space:]]*"\([^"]*\)".*/\1/p')" \
            "$(printf '%s' "$flat" | sed -n 's/.*"keyslots"[[:space:]]*:[[:space:]]*\[[[:space:]]*"\([0-9][0-9]*\)".*/\1/p')" \
            "$(printf '%s' "$flat" | grep -q pcrlock && echo yes || echo no)" \
            "$(printf '%s' "$flat" | grep -q 'systemd-recovery' && echo yes || echo no)"
    done
}

# slot_of DEV KIND: keyslot of the first matching token, empty when absent.
# KIND is tpm2-value, tpm2-pcrlock or recovery.
slot_of() {
    local dev="$1" want="$2" id type slot pcrlock recovery out=""
    while IFS=$'\t' read -r id type slot pcrlock recovery; do
        [ -n "$out" ] && break
        case "$want" in
        tpm2-value) [ "$type" = systemd-tpm2 ] && [ "$pcrlock" = no ] && out="$slot" ;;
        tpm2-pcrlock) [ "$type" = systemd-tpm2 ] && [ "$pcrlock" = yes ] && out="$slot" ;;
        recovery) [ "$recovery" = yes ] && out="$slot" ;;
        esac
    done <<<"$(token_rows "$dev")"
    printf '%s' "$out"
}

[ -f "$POLICY" ] || die "no pcrlock policy at $POLICY; cannot bind LUKS"

grep -Eq '"pcr"[[:space:]]*:[[:space:]]*11([^0-9]|$)' "$POLICY" ||
    die "the pcrlock policy does not cover PCR 11 (kernel boot); keeping the value tokens (see operator-pcrlock-lock-uki)"

for part in Operator-root Operator-swap; do
    dev="/dev/disk/by-partlabel/$part"
    cryptsetup isLuks "$dev" 2>/dev/null || continue

    pcrlock_slot="$(slot_of "$dev" tpm2-pcrlock)"
    if [ -z "$pcrlock_slot" ]; then
        note "Enrolling $part into the pcrlock policy..."
        systemd-cryptenroll \
            --unlock-tpm2-device=auto \
            --tpm2-device=auto \
            --tpm2-pcrlock="$POLICY" \
            "$dev"
        pcrlock_slot="$(slot_of "$dev" tpm2-pcrlock)"
        [ -n "$pcrlock_slot" ] || die "$part has no pcrlock token after enrollment"
    fi
    note "  => $part is bound to the pcrlock policy (keyslot $pcrlock_slot)"

    value_slot="$(slot_of "$dev" tpm2-value)"
    [ -n "$value_slot" ] || continue

    recovery_slot="$(slot_of "$dev" recovery)"
    [ -n "$recovery_slot" ] ||
        die "$part has no recovery token yet; keeping the value token (run the first-boot wizard first)"

    note "Removing the value-based token from $part (keyslot $value_slot)..."
    cryptsetup luksKillSlot "$dev" "$value_slot"

    # Prove the volume still opens from tokens alone. If it does not, put a
    # value token back so the machine stays bootable and fail loudly.
    if ! cryptsetup open --test-passphrase --token-only "$dev" </dev/null >/dev/null 2>&1; then
        note "  !! $part no longer unlocks from its TPM tokens; restoring a value token"
        systemd-cryptenroll --tpm2-device=auto "$dev" || true
        die "$part: the pcrlock token did not unlock after the value token was removed"
    fi
    note "  => $part unlocks through the pcrlock token only"
done

touch "$MARKER"
