# shellcheck shell=bash
# SPDX-License-Identifier: GPL-3.0-or-later
#
# Shared helpers for the Operator Makefile. Sourced by recipes, never run
# directly. Every recipe is one bash process (make .ONESHELL), so a `cd` or
# variable set here stays valid for the rest of that recipe.
#
# Paths and small primitives only. Anything that parses user input belongs in
# the recipe that consumes it.

# Builds must not inherit the invoking shell's loader path: a Nix openssl
# there shadows the system one and makes Fedora binaries fail with symbol
# errors ("BIO_new_dgram_sctp, version OPENSSL_3.0.0").
unset LD_LIBRARY_PATH LD_PRELOAD

die() { printf 'error: %s\n' "$*" >&2; exit 1; }
note() { printf '==> %s\n' "$*"; }
warn() { printf 'warning: %s\n' "$*" >&2; }

cd_root() { cd "$(git rev-parse --show-toplevel)" || exit 1; }

state_dir() {
    local d="$PWD/.state"
    mkdir -p "$d"
    printf '%s\n' "$d"
}

cache_root() { printf '%s\n' "${XDG_CACHE_HOME:-$HOME/.cache}/operator"; }
data_root() { printf '%s\n' "${XDG_DATA_HOME:-$HOME/.local/share}/operator"; }

shared_cache() { printf '%s\n' "$(cache_root)/mkosi-cache"; }
shared_tools() { printf '%s\n' "$(cache_root)/mkosi-tools"; }
shared_keys() { printf '%s\n' "$(data_root)/test-keys"; }

# A mkosi tools tree is produced read-only (directories 0555). The write bit on
# a directory is what the kernel requires to rename that directory itself and to
# unlink entries inside it, so adoption has to add it back first. Without this,
# both `mv` and `rm -rf` fail with EACCES halfway through.
make_writable() { chmod -R u+w "$1"; }

# tree_manifest DIR: path, type and size (or link target) of every entry,
# sorted. Comparing two manifests proves a copy is complete without reading
# every byte. Directories carry no size: their on-disk size depends on the
# filesystem's directory layout, not on their contents.
tree_manifest() {
    ( cd "$1" &&
      find . -mindepth 1 -type d -printf '%P\td\t-\t\n'
      find . -mindepth 1 ! -type d -printf '%P\t%y\t%s\t%l\n' ) | LC_ALL=C sort
}

# adopt_dir LOCAL TARGET: TARGET is empty and LOCAL holds the only copy.
# Moves LOCAL into TARGET, or copies it and verifies the copy when the two live
# on different filesystems. Either TARGET ends up complete or LOCAL is left
# untouched and nothing is linked, so a failed adoption never loses a tree.
adopt_dir() {
    local src="$1" dst="$2" tmp
    make_writable "$src" || return 1
    # A leftover link from the broken adoption that put the link inside the
    # tree: point it at TARGET as a real entry or mkosi would see a self-loop.
    if [ -L "$src/$(basename "$dst")" ]; then
        rm -f "$src/$(basename "$dst")"
    fi
    if [ "$(stat -c %d "$src")" = "$(stat -c %d "$dst")" ] && mv -T "$src" "$dst"; then
        return 0
    fi
    note "copying $src into $dst (one-time move across filesystems)"
    tmp="$dst.adopting.$$"
    rm -rf "$tmp" || return 1
    mkdir -p "$tmp" || return 1
    if ! cp -a "$src/." "$tmp/"; then
        rm -rf "$tmp"
        return 1
    fi
    if [ "$(tree_manifest "$src")" != "$(tree_manifest "$tmp")" ]; then
        warn "$src did not copy exactly; discarding the copy"
        rm -rf "$tmp"
        return 1
    fi
    if ! mv -T "$tmp" "$dst"; then
        rm -rf "$tmp"
        return 1
    fi
    rm -rf "$src" || die "adopted $src into $dst but could not remove $src"
}

# link_shared LOCAL TARGET [dir]: make LOCAL a symlink to TARGET.
#
# The mkosi caches are directories, and a dangling link is not a cache: mkosi
# replaces a tools-tree symlink whose target does not exist with a fresh
# directory, so every worktree silently built its own ~2 GB tools tree. Pass
# `dir` to create TARGET before linking, and to adopt a populated LOCAL tree
# into an empty TARGET instead of discarding it. A populated shared tree wins
# over a stale local one. Two different files with the same name are an error.
link_shared() {
    local src="$1" dst="$2" kind="${3:-file}"
    mkdir -p "$(dirname "$dst")"
    if [ "$kind" = dir ]; then
        # Before any link exists, so the link never dangles. mkdir -p accepts an
        # existing populated tree, which the adoption logic below relies on.
        mkdir -p "$dst" || die "cannot create the shared directory $dst"
    fi
    if [ -L "$src" ]; then
        [ "$(readlink -f "$src")" = "$(readlink -f "$dst")" ] && return 0
        # A checkout made under a different XDG root (or before sharing
        # existed) leaves a link here; repoint it rather than dying, or the
        # build would silently keep using the old tree.
        note "$src pointed at $(readlink "$src"); repointing to $dst"
        rm -f "$src"
    elif [ -e "$src" ]; then
        if [ "$kind" = dir ] && [ -d "$src" ]; then
            if [ -n "$(ls -A "$dst")" ]; then
                note "replacing local $src with the populated shared tree $dst"
                make_writable "$src"
                rm -rf "$src" ||
                    die "cannot remove the local tree $src; keeping $dst and making no link"
            else
                adopt_dir "$src" "$dst" ||
                    die "could not adopt $src into $dst; the local tree is intact and no link was made"
            fi
        elif [ -e "$dst" ]; then
            if [ -f "$src" ] && [ -f "$dst" ] && cmp -s "$src" "$dst"; then
                rm -f "$src"
            else
                die "both $src and $dst exist; move one aside and re-run"
            fi
        else
            mv "$src" "$dst"
        fi
    fi
    if [ "$kind" = dir ] && [ ! -d "$dst" ]; then
        mkdir -p "$dst"
    fi
    ln -sfn "$dst" "$src"
}

# is_shared LOCAL TARGET: LOCAL is a symlink that resolves to TARGET.
is_shared() {
    [ -L "$1" ] && [ "$(readlink -f "$1")" = "$(readlink -f "$2")" ]
}

# shared_state LOCAL TARGET: human-readable summary for `make doctor`.
shared_state() {
    if is_shared "$1" "$2"; then
        printf 'shared -> %s' "$(readlink -f "$1")"
    elif [ -L "$1" ]; then
        printf 'MISLINKED -> %s (expected %s)' "$(readlink -f "$1")" "$2"
    elif [ -d "$1" ]; then
        printf 'PRIVATE %s' "$PWD/$1"
    else
        printf 'absent (%s)' "$2"
    fi
}

# The shared test identity. mkosi's own `genkey` hardcodes RSA-2048, which the
# December 2026 NSA advisory classes as legacy-only; the test keys are
# generated at RSA-4096 instead, so the suite exercises the size the fleet will
# use. These are test keys: a production signing key is never generated here.
gen_test_key() {
    umask 077
    OPENSSL_CONF=/dev/null openssl req -new -x509 -newkey rsa:4096 -sha256 \
        -nodes -days 3650 -subj "/CN=Operator test signing/" \
        -addext "basicConstraints=critical,CA:FALSE" \
        -addext "keyUsage=critical,digitalSignature" \
        -addext "extendedKeyUsage=codeSigning" \
        -keyout mkosi.key -out mkosi.crt
    chmod 600 mkosi.key
    chmod 644 mkosi.crt
}

# signing_key_ok CERT: the certificate carries an RSA key of at least 3072 bits.
signing_key_ok() {
    local bits
    [ -s "$1" ] || return 1
    bits="$(openssl x509 -in "$1" -noout -pubkey 2>/dev/null |
        openssl pkey -pubin -noout -text 2>/dev/null |
        awk '/Public-Key:/ { gsub(/[()]/, "", $2); print $2; exit }')"
    [ -n "$bits" ] && [ "$bits" -ge 3072 ]
}

# pcr_signing_key_ok CERT: the certificate carries an RSA-2048 key. That is
# the only PCR key type systemd 262.2 can use for NvPCR initialization:
# tpm2_policy_authorize() verifies the signed policy with a hardcoded
# TPM2_ALG_RSASSA TPMT_SIGNATURE stuffed into a TPM2B_PUBLIC_KEY_RSA buffer
# (256 bytes), so an EC signature fails the scheme check (0x2d2) and an
# RSA-4096 signature (512 bytes) overflows the buffer. RSA-2048 -- the type
# systemd's own ukify examples use -- fits both checks.
pcr_signing_key_ok() {
    local text
    [ -s "$1" ] || return 1
    text="$(openssl x509 -in "$1" -noout -text 2>/dev/null)" || return 1
    case "$text" in
        *"rsaEncryption"*"Public-Key: (2048 bit)"*) ;;
        *) return 1 ;;
    esac
}

gen_test_pcr_key() {
    umask 077
    OPENSSL_CONF=/dev/null openssl req -new -x509 -newkey rsa:2048 -sha256 \
        -nodes -days 3650 -subj "/CN=Operator test PCR signing/" \
        -addext "basicConstraints=critical,CA:FALSE" \
        -addext "keyUsage=critical,digitalSignature" \
        -addext "extendedKeyUsage=codeSigning" \
        -keyout mkosi.pcr.key -out mkosi.pcr.crt
    chmod 600 mkosi.pcr.key
    chmod 644 mkosi.pcr.crt
}

# Shared signing keys: one test identity for every worktree, so images and
# sysexts built anywhere boot and verify anywhere.
init_keys() {
    local keys stamp
    keys="$(shared_keys)"
    mkdir -p "$keys"
    ( # Generation and upgrade touch the same two paths from every worktree,
      # so they take a lock of their own; fd 8 belongs to cache adoption.
        flock -w "${LOCK_TIMEOUT:-3600}" 7 ||
            die "timed out waiting for the shared signing-key lock in $keys"
        if [ ! -f "$keys/mkosi.key" ] || [ ! -f "$keys/mkosi.crt" ]; then
            if [ -f mkosi.key ] && [ -f mkosi.crt ]; then
                note "adopting this checkout's signing keys as the shared set"
                install -m600 mkosi.key "$keys/mkosi.key"
                install -m644 mkosi.crt "$keys/mkosi.crt"
                rm -f mkosi.key mkosi.crt
            else
                note "generating shared test signing keys (RSA-4096) in $keys"
                ( cd "$keys" && gen_test_key ) ||
                    die "generating the shared signing key failed; is openssl working?"
            fi
        fi
        # Keys generated before this check existed are RSA-2048. They are test
        # identities, so upgrade them in place instead of making every worktree
        # fail until someone deletes the shared directory by hand.
        if ! signing_key_ok "$keys/mkosi.crt"; then
            note "upgrading the shared test signing key to RSA-4096 (old key kept aside)"
            stamp="$(date +%Y%m%dT%H%M%S)"
            mv "$keys/mkosi.key" "$keys/mkosi.key.aside-$stamp"
            mv "$keys/mkosi.crt" "$keys/mkosi.crt.aside-$stamp"
            ( cd "$keys" && gen_test_key ) ||
                die "regenerating the shared signing key failed; is openssl working?"
        fi
        if [ ! -f "$keys/mkosi.pcr.key" ] || [ ! -f "$keys/mkosi.pcr.crt" ]; then
            if [ -f mkosi.pcr.key ] && [ -f mkosi.pcr.crt ]; then
                note "adopting this checkout's PCR signing keys as the shared set"
                install -m600 mkosi.pcr.key "$keys/mkosi.pcr.key"
                install -m644 mkosi.pcr.crt "$keys/mkosi.pcr.crt"
            else
                note "generating shared test PCR signing key (RSA-2048) in $keys"
                ( cd "$keys" && gen_test_pcr_key ) ||
                    die "generating the shared test PCR signing key failed; is openssl working?"
            fi
        fi
        if ! pcr_signing_key_ok "$keys/mkosi.pcr.crt"; then
            note "upgrading the shared test PCR signing key to RSA-2048 (old key kept aside)"
            stamp="$(date +%Y%m%dT%H%M%S)"
            mv "$keys/mkosi.pcr.key" "$keys/mkosi.pcr.key.aside-$stamp"
            mv "$keys/mkosi.pcr.crt" "$keys/mkosi.pcr.crt.aside-$stamp"
            ( cd "$keys" && gen_test_pcr_key ) ||
                die "regenerating the shared test PCR signing key failed; is openssl working?"
        fi
    ) 7>"$keys/.lock" || die "could not initialise the shared signing keys in $keys"
    # A local key that differs from the shared one is kept aside, never deleted.
    for f in mkosi.key mkosi.crt mkosi.pcr.key mkosi.pcr.crt; do
        if [ -f "$f" ] && [ ! -L "$f" ] && ! cmp -s "$f" "$keys/$f"; then
            mv "$f" "$f.aside-$(date +%Y%m%dT%H%M%S)"
            note "kept a differing $f aside as $f.aside-*"
        fi
    done
    link_shared mkosi.key "$keys/mkosi.key"
    link_shared mkosi.crt "$keys/mkosi.crt"
    link_shared mkosi.pcr.key "$keys/mkosi.pcr.key"
    link_shared mkosi.pcr.crt "$keys/mkosi.pcr.crt"
}

# lock_init: serialise cache adoption across worktrees for the rest of the
# calling shell, holding fd 8 until init_shared closes it.
#
# Two worktrees first run at once, and adopting a tree moves or deletes
# directories. The lock sits beside the cache rather than inside it: adopting a
# local mkosi.cache replaces that directory, which would take the lock file
# with it. fd 9 belongs to lock_build, which a build takes later.
lock_init() {
    local lock
    lock="$(cache_root)/init.lock"
    mkdir -p "$(cache_root)" || die "cannot create $(cache_root)"
    exec 8>"$lock" || die "cannot open the shared cache init lock ($lock)"
    flock -w "${LOCK_TIMEOUT:-3600}" 8 ||
        die "timed out waiting for the shared cache init lock ($lock)"
}

# uv builds the vendored mkosi from its source tree, and setuptools packages a
# leftover build/ directory along with it. A tree left behind by an older
# checkout therefore installs a mixed module ("'postmarketos' is not a valid
# Distribution"). It is a build artifact; drop it before any uv run.
drop_stale_vendor_build() {
    if [ -d vendor/mkosi/build ]; then
        note "removing stale vendor/mkosi/build (mixed-install trap)"
        rm -rf vendor/mkosi/build
    fi
}

# init_shared: prepare the shared package cache, the keys and per-worktree state.
#
# Returns nonzero when a checkout could not be linked to the shared package
# cache, so the caller can make that fatal instead of silently building and
# keeping a private cache. OPERATOR_ALLOW_PRIVATE_CACHE turns it into a warning.
init_shared() {
    local rc=0
    # Before the adoption lock and before anything runs uv: a stale build tree
    # poisons every uv run in this checkout, including mkosi's own build.
    drop_stale_vendor_build
    mkdir -p "$(shared_cache)" ||
        { warn "cannot create the shared package cache $(shared_cache)"; rc=1; }
    # Check-then-adopt has to be atomic: a worktree that loses the race finds a
    # populated shared cache and drops its own copy instead of swapping it in.
    lock_init
    ( link_shared mkosi.cache "$(shared_cache)" dir ) ||
        { warn "the package cache is private to this worktree"; rc=1; }
    # mkosi owns mkosi.tools: it builds the tree, validates it (a tree without
    # /etc/resolv.conf is refused outright) and rebuilds it when its manifest is
    # stale or -f is passed. A pre-created empty directory defeats that
    # validation, and a directory shared between worktrees lets concurrent mkosi
    # runs (pytest boots `mkosi vm`, which may rebuild) empty it under each
    # other. The tools tree therefore stays per-worktree; the package cache is
    # the part mkosi caches on purpose and is safe to share.
    [ -L mkosi.tools ] && rm -f mkosi.tools
    exec 8>&-
    # Key links are single files and need no lock.
    init_keys
    state_dir >/dev/null
    if [ "$rc" -ne 0 ]; then
        warn "sharing the package cache is what makes worktrees reuse one cache"
        [ -n "${OPERATOR_ALLOW_PRIVATE_CACHE:-}" ] || return 1
        warn "continuing with a private cache because OPERATOR_ALLOW_PRIVATE_CACHE is set"
    fi
    return 0
}

# --- ports -------------------------------------------------------------

wt_seed() { printf '%s' "$PWD" | cksum | cut -d' ' -f1; }

port_in_use() {
    ss -ltnH 2>/dev/null | awk '{ print $4 }' | grep -qE "[:.]$1\$"
}

free_port() {
    local port=$(( 20000 + ($1 % 20000) ))
    for _ in $(seq 1 1000); do
        port_in_use "$port" || { printf '%s\n' "$port"; return 0; }
        port=$(( port + 1 ))
    done
    die "no free TCP port found starting at $(( 20000 + ($1 % 20000) ))"
}

# wt_port NAME: a port recorded per worktree in .state/NAME.port, so two
# checkouts never fight over one. Re-allocates if the recorded port was
# taken by something else in the meantime.
wt_port() {
    local name="$1" file port
    file="$(state_dir)/$name.port"
    if [ -f "$file" ]; then
        port="$(cat "$file")"
        if ! port_in_use "$port"; then
            printf '%s\n' "$port"
            return 0
        fi
        note "recorded $name port $port is busy; allocating another" >&2
    fi
    port="$(free_port "$(( $(wt_seed) + $(printf %s "$name" | cksum | cut -d" " -f1) ))")"
    printf '%s\n' "$port" >"$file"
    printf '%s\n' "$port"
}

# --- build lock --------------------------------------------------------

# The package cache is shared by every worktree, so builds serialise on one
# lock there. VMs, tests and editing stay parallel.
lock_build() {
    local lock
    lock="$(shared_cache)/build.lock"
    mkdir -p "$(dirname "$lock")"
    exec 9>"$lock"
    flock -w "${LOCK_TIMEOUT:-3600}" 9 ||
        die "timed out waiting for the shared build lock ($lock)"
    note "build lock acquired ($lock)"
}

# --- preconditions -----------------------------------------------------

require_cmd() {
    command -v "$1" >/dev/null 2>&1 || die "required command '$1' not found"
}

require_env() {
    local missing=() v
    for v in "$@"; do [ -n "${!v:-}" ] || missing+=("$v"); done
    [ "${#missing[@]}" -eq 0 ] || die "missing environment: ${missing[*]}"
}

require_image() {
    local dir="${1:-mkosi.output}"
    compgen -G "$dir/*.raw" >/dev/null ||
        die "no image in $dir; run 'make build' first"
}

# Boot the image in mkosi.output, so it must be newer than every tracked or
# untracked (non-ignored) file. Testing an image built before the current tree
# reports on code that is not the code under review; make that an error.
require_fresh_image() {
    require_image
    local img stamp newest
    img="$(find mkosi.output -maxdepth 1 -name 'Operator_*_x86-64.raw' -printf '%T@ %p\n' |
        sort -n | tail -1 | cut -d' ' -f2-)"
    [ -n "$img" ] || die "no image in mkosi.output; run 'make build' first"
    # Compare against the build inputs only: editing a test, a doc or the
    # release/test tooling (iso-test, install-test, release, sign-image) does not
    # make the image stale; changing anything mkosi consumes, or a tool the
    # build invokes (build-rpm, build-sysext), does. tools/lib.sh is deliberately
    # excluded: it implements this check itself, so listing it would make every
    # edit here invalidate the image it is about to test.
    newest="$(git ls-files -z -c -o --exclude-standard -- Makefile components initrd-extra \
        mkosi.conf mkosi.bump mkosi.clean mkosi.finalize mkosi.initrd.conf \
        mkosi.postinst.chroot mkosi.postinst.initrd.chroot mkosi.repart \
        mkosi.sysupdate sysexts tools/build-rpm tools/build-sysext |
        xargs -0 stat -c '%Y' 2>/dev/null | sort -n | tail -1)"
    stamp="$(stat -c '%Y' "$img")"
    if [ -n "$newest" ] && [ "$stamp" -lt "$newest" ]; then
        die "$img is older than the build inputs; run 'make build' before 'make test' ($(date -d "@$newest" '+%F %T'))"
    fi
}
# mkosi keys its swtpm state to the output name (<output>.tpmstate) and,
# unlike the .mutable boot copy, never re-creates it when the image is
# rebuilt. A rebuilt image booted against that state inherits the previous
# image's pcrlock NV state, so drop a state directory whose image is newer.
reset_stale_tpmstate() {
    local d img
    shopt -s nullglob
    for d in mkosi.output/*.tpmstate; do
        img="${d%.tpmstate}.raw"
        [ -f "$img" ] || continue
        if [ "$img" -nt "$d" ]; then
            note "dropping stale TPM state $d (its image is newer)"
            rm -rf "$d"
        fi
    done
}

# A checked-out submodule has content; a missing one is an empty directory,
# so probe for a file that only the real tree has.
submodule_ok() {
    case "$1" in
    components/extctl) [ -f components/extctl/app/Cargo.toml ] ;;
    vendor/mkosi) [ -f vendor/mkosi/mkosi/__init__.py ] ;;
    *) return 1 ;;
    esac
}

require_submodules() {
    local missing=() s
    for s in components/extctl vendor/mkosi; do
        submodule_ok "$s" || missing+=("$s")
    done
    [ "${#missing[@]}" -eq 0 ] ||
        die "missing submodules: ${missing[*]}; run: git submodule update --init --recursive"
}

# --- build -------------------------------------------------------------

local_profiles() {
    if [ -f mkosi.local.conf ]; then
        sed -n 's/^Profiles=//p' mkosi.local.conf | tail -n1 | tr -d '[:space:]'
    fi
}

# The devel profile points the OTA transfers at the host's dev server. The
# port is per worktree, so the transfer files are generated from tracked
# templates instead of hardcoding one. It also stages the build's signing
# cert (mkosi.crt) into the devel tree, so only devel images carry it at
# /usr/lib/operator/mkosi.crt; production images ship no signing cert.
# Any stale copy at the old always-on path is dropped first, so it cannot
# leak into a production build.
gen_devel_profile() {
    local profiles="$1" port templates out f
    rm -f components/operator-core/mkosi.extra/usr/lib/operator/mkosi.crt
    case ",$profiles," in
    *,devel,*) ;;
    *) return 0 ;;
    esac
    [ -f mkosi.crt ] || die "mkosi.crt missing; run 'make keys'"
    install -Dm0644 mkosi.crt mkosi.profiles/devel/mkosi.extra/usr/lib/operator/mkosi.crt
    port="$(wt_port update)"
    templates="$PWD/mkosi.profiles/devel/templates"
    out="$PWD/mkosi.profiles/devel/mkosi.extra/usr/lib/sysupdate.d"
    mkdir -p "$out"
    for f in "$templates"/*.transfer; do
        sed "s/@UPDATE_PORT@/$port/g" "$f" >"$out/$(basename "$f")"
    done
    note "devel update server: http://10.0.2.2:$port/ (make serve)"
}

mkosi_build() {
    local profiles="$1" p x
    shift
    local args=()
    [ -z "$profiles" ] && profiles="$(local_profiles)"
    if [ -n "$profiles" ]; then
        IFS=',' read -r -a p <<<"$profiles"
        for x in "${p[@]}"; do [ -n "$x" ] && args+=("--profile=$x"); done
    fi
    [ -n "${OPERATOR_UNSIGNED:-}" ] && args+=("--profile=unsigned")
    [ -n "$profiles" ] ||
        note "no mkosi.local.conf: building the base profile only (cp mkosi.local.conf.example mkosi.local.conf)"
    gen_devel_profile "$profiles"
    uv run mkosi -B -f "${args[@]}" "$@"
}

# mkosi_summary(): `mkosi summary` with the same profile selection as the
# build (`make build PROFILES=...`, else mkosi.local.conf). Passing profiles
# explicitly means the summary cannot silently describe a different image
# than the one that was built: a throwaway profile that is not selected
# really is absent, however the tree looks. gen_devel_profile is not run
# here (summary must not write into the tree).
mkosi_summary() {
    local profiles="$1" p x
    local args=()
    [ -z "$profiles" ] && profiles="$(local_profiles)"
    if [ -n "$profiles" ]; then
        IFS=',' read -r -a p <<<"$profiles"
        for x in "${p[@]}"; do [ -n "$x" ] && args+=("--profile=$x"); done
    fi
    [ -n "${OPERATOR_UNSIGNED:-}" ] && args+=("--profile=unsigned")
    uv run mkosi "${args[@]}" summary
}

# run_recorded NAME CMD...: run a long-lived command (a VM) in its own
# process group and record that group under NAME. Recording the recipe shell
# instead would leave uv/mkosi/qemu/swtpm alive after `make stop`, because
# killing the shell does not signal its children.
run_recorded() {
    local name="$1"
    shift
    local f pid
    f="$(state_dir)/$name.pid"
    # A background command in a non-interactive shell (the make recipe) gets
    # stdin from /dev/null; keep the caller's stdin so the VM's serial console
    # can read keyboard input.
    setsid "$@" 0<&0 &
    pid=$!
    printf '%s\n' "$pid" >"$f"
    # Ctrl-C has to take the group down too: the VM is in its own session and
    # no longer receives the terminal's signal.
    trap 'kill -TERM -- "-$pid" 2>/dev/null || true; rm -f "$f"' EXIT INT TERM
    wait "$pid" || true
}

stop_pids() {
    local f pid stopped=0
    shopt -s nullglob
    for f in "$(state_dir)"/*.pid; do
        pid="$(cat "$f" 2>/dev/null || true)"
        if [ -n "$pid" ] && kill -0 "$pid" 2>/dev/null; then
            # The recorded pid leads its own process group (see
            # run_recorded), so signal the group: qemu and swtpm are children
            # of mkosi, not of this shell.
            kill -TERM -- "-$pid" 2>/dev/null || kill -TERM "$pid" 2>/dev/null || true
            for _ in $(seq 1 100); do
                kill -0 "$pid" 2>/dev/null || break
                sleep 0.1
            done
            if kill -0 "$pid" 2>/dev/null; then
                kill -KILL -- "-$pid" 2>/dev/null || kill -KILL "$pid" 2>/dev/null || true
            fi
            note "stopped pid $pid ($(basename "$f" .pid))"
            stopped=1
        fi
        rm -f "$f"
    done
    [ "$stopped" -eq 1 ] || note "nothing running in this worktree"
}
