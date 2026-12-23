#!/usr/bin/env bash
# SPDX-License-Identifier: GPL-3.0-or-later
#
# Generate development-only update-signing keys (kept in updates/gnupg,
# gitignored) and stage the GPG public key into the devel profile so the
# guest can verify downloaded updates. Idempotent: re-running keeps the
# existing keys. The PKCS#7 key pair stays local to the signing host:
# systemd-sysupdate 262 verifies GPG only, so nothing PKCS#7 ships in
# the image yet (see updates/sign.py).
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

PKCS7_KEY="$GNUPGHOME/pkcs7.key"
PKCS7_CRT="$GNUPGHOME/pkcs7.crt"
mkdir -p "$GNUPGHOME"
if [ -s "$PKCS7_KEY" ] && [ -s "$PKCS7_CRT" ]; then
    echo "Dev PKCS#7 update-signing key already exists in updates/gnupg/"
else
    openssl req -x509 -newkey rsa:3072 -nodes -days 3650 \
        -subj "/CN=Operator Dev Update Signing/" \
        -addext "basicConstraints=critical,CA:true" \
        -addext "keyUsage=critical,digitalSignature,keyCertSign" \
        -addext "extendedKeyUsage=emailProtection,codeSigning" \
        -keyout "$PKCS7_KEY" -out "$PKCS7_CRT"
    chmod 600 "$PKCS7_KEY"
    chmod 644 "$PKCS7_CRT"
    echo "Generated dev PKCS#7 update-signing key"
fi
