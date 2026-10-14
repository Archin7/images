#!/usr/bin/env bash
# SPDX-License-Identifier: GPL-3.0-or-later
#
# Generate a development-only update-signing keypair (kept in updates/gnupg,
# gitignored) and stage its public key into the devel profile so the guest
# can verify downloaded updates. Idempotent: re-running keeps the existing key.
set -euo pipefail
cd "$(dirname "$0")/.."

GNUPGHOME="$PWD/updates/gnupg"
KEYRING="mkosi.profiles/devel/mkosi.extra/usr/lib/systemd/import-pubring.pgp"

umask 077
mkdir -p "$GNUPGHOME"
chmod 700 "$GNUPGHOME"

if gpg --homedir "$GNUPGHOME" --list-secret-keys --with-colons 2>/dev/null | grep -q '^sec:'; then
    echo "Dev update-signing key already exists in updates/gnupg/"
else
    gpg --homedir "$GNUPGHOME" --batch --pinentry-mode loopback --passphrase '' \
        --quick-generate-key "Operator Dev Update Signing <dev@operatorlinux.com>" rsa2048 sign 0
    echo "Generated dev update-signing key"
fi

KEYID="$(gpg --homedir "$GNUPGHOME" --list-secret-keys --with-colons 2>/dev/null \
    | awk -F: '/^sec:/ {print $5; exit}')"
if [ -z "$KEYID" ]; then
    echo "error: no secret key found in updates/gnupg/ — key generation failed" >&2
    exit 1
fi
echo "Key ID: $KEYID"

mkdir -p "$(dirname "$KEYRING")"
gpg --homedir "$GNUPGHOME" --batch --export "$KEYID" > "$KEYRING"
echo "Staged public keyring at $KEYRING"
