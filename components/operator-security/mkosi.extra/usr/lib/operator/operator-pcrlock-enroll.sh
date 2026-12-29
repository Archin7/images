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

# No TPM2 device (volumes created with a passphrase instead): nothing to
# bind and no value token to drop. Exit quietly without writing the marker,
# so a machine that gains a TPM later still enrolls normally.
if [ ! -e /dev/tpmrm0 ] && [ ! -e /dev/tpm0 ]; then
    note "No TPM2 device present; skipping pcrlock enrollment."
    exit 0
fi

# token_rows DEV: one flattened row per LUKS token,
#   id <TAB> type <TAB> keyslot <TAB> pcrlock(yes/no) <TAB> recovery(yes/no)
#
# Enumeration is exact and fatal. cryptsetup numbers keyslots and digests with
# the same "  N: ..." shape as tokens, so only the Tokens block counts; and
# `token export` fails both for an absent id and for a token it cannot decode,
# which must not be read as "no such token": that would re-enroll a token on
# every boot and never drop the value token.
token_rows() {
    local dev="$1" out err ids id json flat
    err="$(mktemp)" || { echo "cannot create a temporary file" >&2; return 1; }
    if ! out="$(cryptsetup luksDump "$dev" 2>"$err")"; then
        cat "$err" >&2
        rm -f "$err"
        echo "cannot read the LUKS header of $dev" >&2
        return 1
    fi
    # cryptsetup 2.8 splits luksDump: the header and the token id list go to
    # stdout, the per-token detail lines to stderr. Merging the streams with
    # 2>&1 interleaves them (stdout is block-buffered) and the Tokens block
    # then stops after the first token; concatenating stdout then stderr keeps
    # it contiguous (measured: 2>&1 found token 0 only, this order found all
    # three).
    out="$out
$(cat "$err")"
    rm -f "$err"
    case "$out" in
        *"Tokens:"*) ;;
        *) echo "$dev: luksDump output has no Tokens section" >&2; return 1 ;;
    esac
    ids="$(printf '%s\n' "$out" | awk '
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
        printf '%s|%s|%s|%s|%s\n' \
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
    while IFS='|' read -r id type slot pcrlock recovery; do
        [ -n "$out" ] && break
        [ -n "$slot" ] || continue
        case "$want" in
        tpm2-value) [ "$type" = systemd-tpm2 ] && [ "$pcrlock" = no ] && out="$slot" ;;
        tpm2-pcrlock) [ "$type" = systemd-tpm2 ] && [ "$pcrlock" = yes ] && out="$slot" ;;
        recovery) [ "$recovery" = yes ] && out="$slot" ;;
        esac
    done <<<"$rows"
    printf '%s' "$out"
}

# id_of DEV KIND: token id of the first matching token, empty when absent.
# KIND is tpm2-value, tpm2-pcrlock or recovery.
id_of() {
    local dev="$1" want="$2" id type slot pcrlock recovery out="" rows
    rows="$(token_rows "$dev")" || return 1
    while IFS='|' read -r id type slot pcrlock recovery; do
        [ -n "$out" ] && break
        [ -n "$slot" ] || continue
        case "$want" in
        tpm2-value) [ "$type" = systemd-tpm2 ] && [ "$pcrlock" = no ] && out="$id" ;;
        tpm2-pcrlock) [ "$type" = systemd-tpm2 ] && [ "$pcrlock" = yes ] && out="$id" ;;
        recovery) [ "$recovery" = yes ] && out="$id" ;;
        esac
    done <<<"$rows"
    printf '%s' "$out"
}

[ -f "$POLICY" ] || die "no pcrlock policy at $POLICY; cannot bind LUKS"

grep -Eq '"pcr"[[:space:]]*:[[:space:]]*11([^0-9]|$)' "$POLICY" ||
    die "the pcrlock policy does not cover PCR 11 (kernel boot); keeping the value tokens (see operator-pcrlock-lock-uki)"

for part in Operator-root Operator-swap; do
    dev="/dev/disk/by-partlabel/$part"
    [ -e "$dev" ] || continue
    cryptsetup isLuks "$dev" 2>/dev/null ||
        die "$part: $dev exists but is not a LUKS volume; refusing to mark enrollment complete"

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

    # Prove the binding before touching the value token. The policy is only
    # valid at the initrd phase, so a runtime unseal cannot be the proof:
    # PolicyAuthorizeNV refuses with EREMCHG once the boot has advanced PCR 11
    # (measured). The token must carry the pcrlock NV policy and a real policy
    # hash; the value token's hash is 64 zeroes. The next boot proves the
    # unlock.
    pcrlock_id="$(id_of "$dev" tpm2-pcrlock)" || die "$part: cannot enumerate the LUKS tokens"
    pcrlock_json="$(cryptsetup token export --token-id "$pcrlock_id" "$dev" 2>&1)" ||
        die "$part: cannot export the pcrlock token"
    case "$pcrlock_json" in
        *'"tpm2_pcrlock_nv":"'*|*'"pcrlock":"'*) ;;
        *) die "$part: the pcrlock token carries no NV policy" ;;
    esac
    # `tpm2-policy-hash` is a string on older systemd and a list of hashes
    # on current ones (measured: a two-entry list on the systemd 262
    # guest). Extract every hash value either way; an absent field, an
    # empty list, or nothing but the 64-zeroes value-token hash fails.
    flat_json="$(printf '%s' "$pcrlock_json" | tr -d ' \n')"
    policy_hashes="$(printf '%s' "$flat_json" |
        sed -n 's/.*"tpm2-policy-hash":\(\[[^]]*\]\|"[^"]*"\).*/\1/p' |
        tr -d '[]",')"
    case "$policy_hashes" in
        *[!0]*) ;;
        *) die "$part: the pcrlock token has an empty policy hash" ;;
    esac
    note "  => $part is bound to the pcrlock policy (keyslot $pcrlock_slot)"

    value_id="$(id_of "$dev" tpm2-value)" || die "$part: cannot enumerate the LUKS tokens"
    [ -n "$value_id" ] || continue

    recovery_slot="$(slot_of "$dev" recovery)" || die "$part: cannot enumerate the LUKS tokens"
    [ -n "$recovery_slot" ] ||
        die "$part has no recovery token yet; keeping the value token (run the first-boot wizard first)"

    # Remove the token, not the keyslot: the keyslot then has no token that
    # unlocks it automatically, and killing it would also destroy the sealed
    # copy of the volume key. The recovery token stays as the fallback.
    note "Removing the value-based token from $part (token $value_id)..."
    cryptsetup token remove --token-id "$value_id" "$dev"

    left="$(id_of "$dev" tpm2-value)" || die "$part: cannot enumerate the LUKS tokens"
    [ -z "$left" ] || die "$part still has a value-based token (token $left)"
    pcrlock_left="$(id_of "$dev" tpm2-pcrlock)" || die "$part: cannot enumerate the LUKS tokens"
    [ -n "$pcrlock_left" ] || die "$part lost its pcrlock token when the value token was removed"
    recovery_slot="$(slot_of "$dev" recovery)" || die "$part: cannot enumerate the LUKS tokens"
    [ -n "$recovery_slot" ] || die "$part lost its recovery token when the value token was removed"
    note "  => $part has no value-based token; the pcrlock token carries the next boot"
done

touch "$MARKER"
