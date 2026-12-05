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
#
# Enumeration is exact and fatal. cryptsetup numbers keyslots and digests with
# the same "  N: ..." shape as tokens, so only the Tokens block counts; and
# `token export` fails both for an absent id and for a token it cannot decode,
# which must not be read as "no such token": that would re-enroll a token on
# every boot and never drop the value token.
token_rows() {
    local dev="$1" dump ids id json flat
    dump="$(cryptsetup luksDump "$dev" 2>&1)" ||
        { echo "cannot read the LUKS header of $dev" >&2; return 1; }
    case "$dump" in
        *"Tokens:"*) ;;
        *) echo "$dev: luksDump output has no Tokens section" >&2; return 1 ;;
    esac
    ids="$(printf '%s\n' "$dump" | awk '
        /^[[:space:]]*Tokens:/ { in_tokens = 1; next }
        in_tokens && /^[^[:space:]]/ { exit }
        in_tokens && match($0, /^[[:space:]]+[0-9]+:/) {
            id = substr($0, RSTART, RLENGTH)
            gsub(/[^0-9]/, "", id)
            print id
        }')" || { echo "$dev: cannot parse the token ids" >&2; return 1; }

    for id in $ids; do
        json="$(cryptsetup token export --token-id "$id" "$dev" 2>&1)" ||
            { echo "$dev: cannot export token $id: $json" >&2; return 1; }
        flat="$(printf '%s' "$json" | tr -d '\n')"
        case "$flat" in
            *'"type"'*) ;;
            *) echo "$dev: token $id exported no type field" >&2; return 1 ;;
        esac
        printf '%s\t%s\t%s\t%s\t%s\n' \
            "$id" \
            "$(printf '%s' "$flat" | sed -n 's/.*"type"[[:space:]]*:[[:space:]]*"\([^"]*\)".*/\1/p')" \
            "$(printf '%s' "$flat" | sed -n 's/.*"keyslots"[[:space:]]*:[[:space:]]*\[[[:space:]]*"\([0-9][0-9]*\)".*/\1/p')" \
            "$(printf '%s' "$flat" | grep -q pcrlock && echo yes || echo no)" \
            "$(printf '%s' "$flat" | grep -q 'systemd-recovery' && echo yes || echo no)"
    done
}

# slot_of DEV KIND: keyslot of the first matching token, empty when absent.
# KIND is tpm2-value, tpm2-pcrlock or recovery. Fails when the token list
# cannot be read; callers must not treat that as "no such token".
slot_of() {
    local dev="$1" want="$2" id type slot pcrlock recovery out="" rows
    rows="$(token_rows "$dev")" || return 1
    while IFS=$'\t' read -r id type slot pcrlock recovery; do
        [ -n "$out" ] && break
        case "$want" in
        tpm2-value) [ "$type" = systemd-tpm2 ] && [ "$pcrlock" = no ] && out="$slot" ;;
        tpm2-pcrlock) [ "$type" = systemd-tpm2 ] && [ "$pcrlock" = yes ] && out="$slot" ;;
        recovery) [ "$recovery" = yes ] && out="$slot" ;;
        esac
    done <<<"$rows"
    printf '%s' "$out"
}

[ -f "$POLICY" ] || die "no pcrlock policy at $POLICY; cannot bind LUKS"

grep -Eq '"pcr"[[:space:]]*:[[:space:]]*11([^0-9]|$)' "$POLICY" ||
    die "the pcrlock policy does not cover PCR 11 (kernel boot); keeping the value tokens (see operator-pcrlock-lock-uki)"

for part in Operator-root Operator-swap; do
    dev="/dev/disk/by-partlabel/$part"
    cryptsetup isLuks "$dev" 2>/dev/null || continue

    pcrlock_slot="$(slot_of "$dev" tpm2-pcrlock)" || die "$part: cannot enumerate the LUKS tokens"
    if [ -z "$pcrlock_slot" ]; then
        note "Enrolling $part into the pcrlock policy..."
        systemd-cryptenroll \
            --unlock-tpm2-device=auto \
            --tpm2-device=auto \
            --tpm2-pcrlock="$POLICY" \
            "$dev"
        pcrlock_slot="$(slot_of "$dev" tpm2-pcrlock)" || die "$part: cannot enumerate the LUKS tokens"
        [ -n "$pcrlock_slot" ] || die "$part has no pcrlock token after enrollment"
    fi
    note "  => $part is bound to the pcrlock policy (keyslot $pcrlock_slot)"

    value_slot="$(slot_of "$dev" tpm2-value)" || die "$part: cannot enumerate the LUKS tokens"
    [ -n "$value_slot" ] || continue

    recovery_slot="$(slot_of "$dev" recovery)" || die "$part: cannot enumerate the LUKS tokens"
    [ -n "$recovery_slot" ] ||
        die "$part has no recovery token yet; keeping the value token (run the first-boot wizard first)"

    note "Removing the value-based token from $part (keyslot $value_slot)..."
    cryptsetup luksKillSlot "$dev" "$value_slot"

    # Killing the value token must not have taken anything else with it, and a
    # second value token must not stay behind (it would still carry the boot).
    left="$(slot_of "$dev" tpm2-value)" || die "$part: cannot enumerate the LUKS tokens"
    [ -z "$left" ] || die "$part still has a value-based token (keyslot $left) after removing $(printf '%s' "$value_slot")"
    recovery_slot="$(slot_of "$dev" recovery)" || die "$part: cannot enumerate the LUKS tokens"
    [ -n "$recovery_slot" ] || die "$part lost its recovery token when the value token was removed"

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
