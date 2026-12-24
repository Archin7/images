#!/bin/bash
# SPDX-License-Identifier: GPL-3.0-or-later
#
# No-TPM first-boot passphrase setup, run from the initrd before
# systemd-repart creates the Operator-root / Operator-swap LUKS volumes.
#
# With a TPM2 device present this script does nothing and the normal
# Encrypt=tpm2 repart flow applies. Without one, repart would fail to
# seal the volumes and the boot would drop to emergency mode, so instead
# the user chooses the disk encryption passphrase here -- before either
# volume exists -- and repart is told (via /run drop-ins under the
# repart root) to create both volumes with that passphrase as a plain
# password keyslot (Encrypt=key-file). The same passphrase unlocks root
# and swap; there is no hibernation/resume-from-swap design anywhere in
# Operator, and systemd-cryptsetup's password cache (--keyname=cryptsetup)
# makes the initrd prompt appear only once.
#
# Provisioning: supply the credential operator.disk-passphrase (the same
# profile as the firstboot.* credentials) to skip the prompt entirely.
# The passphrase is left in /run/operator/disk-passphrase (0600) for
# repart to read; /run is tmpfs and nothing persists it to disk -- the
# LUKS headers carry the keyslot, and the first-boot wizard enrolls a
# recovery key from there.
set -uo pipefail

note() { echo "operator-disk-passphrase: $*"; }

# A TPM2 device is present: the stock repart flow seals the volumes to
# it and no passphrase is ever wanted at this stage.
if [ -e /dev/tpmrm0 ] || [ -e /dev/tpm0 ]; then
    note "TPM2 device present; leaving Encrypt=tpm2 enrolment to systemd-repart."
    exit 0
fi

# Where systemd-repart looks for drop-ins depends on how the initrd rooted
# itself (/sysusr when /usr is mounted there, else /sysroot), and where each
# candidate's /run points varies, so a single guessed path is not reliable.
# The drop-ins below are written to every candidate /run tree (best effort:
# a candidate that is not mounted or is read-only is skipped), while the key
# file itself is read by the repart process in the initrd root at its
# absolute host path.
ROOTS="/run /sysusr/run /sysroot/run"
PXDIR=/run/operator
PXFILE=$PXDIR/disk-passphrase

# Volumes already exist and no factory reset is pending: they were
# created (by whatever mechanism) on an earlier boot and the normal
# initrd unlock path applies. Reparting now would be a no-op for the
# encryption settings anyway (Encrypt= only takes effect on creation).
root_exists() { [ -e /dev/disk/by-partlabel/Operator-root ]; }

factory_pending() {
    grep -q "systemd\.factory_reset" /proc/cmdline 2>/dev/null && return 0
    for f in /sys/firmware/efi/efivars/FactoryResetRequest-*; do
        [ -e "$f" ] && return 0
    done
    systemctl is-active --quiet factory-reset-now.target 2>/dev/null && return 0
    return 1
}

# Read the provisioning credential when one was supplied. It is the
# passphrase the volumes are created with below; unlocking is left to
# systemd-cryptsetup itself, which imports it as cryptsetup.passphrase
# (see the systemd-cryptsetup@.service.d drop-in), so no prompt appears
# on creation, on later boots, or on a factory-reset boot.
pw=""
if [ -n "${CREDENTIALS_DIRECTORY:-}" ] && [ -f "$CREDENTIALS_DIRECTORY/operator.disk-passphrase" ]; then
    pw="$(cat "$CREDENTIALS_DIRECTORY/operator.disk-passphrase")"
    if [ -n "$pw" ]; then
        note "Using disk encryption passphrase from the operator.disk-passphrase credential."
    fi
fi

if root_exists && ! factory_pending; then
    note "Operator volumes already exist; nothing to set up."
    exit 0
fi

if root_exists; then
    note "Factory reset pending on a machine without TPM2; volumes will be recreated."
fi

if [ -z "$pw" ]; then
    while true; do
        p1="$(systemd-ask-password --keyname=cryptsetup --echo=no --timeout=0 \
            "This machine has no TPM2 device. Choose a disk encryption passphrase (it will unlock root and swap on every boot):")" || exit 1
        if [ "${#p1}" -lt 8 ]; then
            echo "operator-disk-passphrase: passphrase too short (minimum 8 characters), try again." >&2
            continue
        fi
        p2="$(systemd-ask-password --echo=no --timeout=0 \
            "Repeat the disk encryption passphrase:")" || exit 1
        if [ "$p1" = "$p2" ]; then
            pw=$p1
            break
        fi
        echo "operator-disk-passphrase: passphrases do not match, try again." >&2
    done
    unset p1 p2
fi

umask 077
mkdir -p "$PXDIR"
printf '%s' "$pw" > "$PXFILE"
chmod 600 "$PXFILE"
unset pw

written=0
for r in $ROOTS; do
    mkdir -p "$r/repart.d/30-swap.conf.d" "$r/repart.d/40-root.conf.d" 2>/dev/null || continue
    for conf in 30-swap 40-root; do
        if cat > "$r/repart.d/$conf.conf.d/10-operator-no-tpm.conf" <<EOF
# Operator: no TPM2 device on this machine. Create the volume with the
# user-chosen passphrase instead of sealing it to a TPM that is not
# there. Written by operator-disk-passphrase.service before repart runs;
# /run is volatile, so this only affects creation on this boot.
[Partition]
Encrypt=key-file
KeyFile=$PXFILE
EOF
        then
            written=$((written + 1))
        fi
    done
done

# Fail the boot loudly rather than letting repart try Encrypt=tpm2 with no
# TPM and drop to emergency mode with no explanation.
if [ "$written" -eq 0 ]; then
    echo "operator-disk-passphrase: could not write repart drop-ins under any of: $ROOTS" >&2
    exit 1
fi
note "Disk encryption passphrase set ($written repart drop-in(s) written); root and swap will be created with it."
