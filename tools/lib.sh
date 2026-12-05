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
    if [ -L "$src" ]; then
        [ "$(readlink -f "$src")" = "$(readlink -f "$dst")" ] && return 0
        # A checkout made under a different XDG root (or before sharing
        # existed) leaves a link here; repoint it rather than dying, or the
        # build would silently keep using the old tree.
        note "$src pointed at $(readlink "$src"); repointing to $dst"
        rm -f "$src"
    elif [ -e "$src" ]; then
        if [ "$kind" = dir ] && [ -d "$src" ]; then
            if [ -d "$dst" ] && [ -n "$(ls -A "$dst")" ]; then
                note "replacing local $src with the populated shared tree $dst"
                rm -rf "$src"
            else
                [ -d "$dst" ] && rmdir "$dst"
                mv "$src" "$dst"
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

# Shared signing keys: one test identity for every worktree, so images and
# sysexts built anywhere boot and verify anywhere.
init_keys() {
    local keys
    keys="$(shared_keys)"
    mkdir -p "$keys"
    if [ ! -f "$keys/mkosi.key" ] || [ ! -f "$keys/mkosi.crt" ]; then
        if [ -f mkosi.key ] && [ -f mkosi.crt ]; then
            note "adopting this checkout's signing keys as the shared set"
            install -m600 mkosi.key "$keys/mkosi.key"
            install -m644 mkosi.crt "$keys/mkosi.crt"
            rm -f mkosi.key mkosi.crt
        else
            note "generating shared test signing keys in $keys"
            ( cd "$keys" && uv run mkosi genkey ) ||
                die "mkosi genkey failed; is openssl working on this host?"
        fi
    fi
    # A local key that differs from the shared one is kept aside, never deleted.
    for f in mkosi.key mkosi.crt; do
        if [ -f "$f" ] && [ ! -L "$f" ] && ! cmp -s "$f" "$keys/$f"; then
            mv "$f" "$f.aside-$(date +%Y%m%dT%H%M%S)"
            note "kept a differing $f aside as $f.aside-*"
        fi
    done
    link_shared mkosi.key "$keys/mkosi.key"
    link_shared mkosi.crt "$keys/mkosi.crt"
}

init_shared() {
    mkdir -p "$(shared_cache)"
    if ! ( link_shared mkosi.cache "$(shared_cache)" dir ); then note "package cache stays local (cannot share)"; fi
    if ! ( link_shared mkosi.tools "$(shared_tools)" dir ); then note "tools tree stays local (cannot share)"; fi
    init_keys
    state_dir >/dev/null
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
    compgen -G "mkosi.output/*.raw" >/dev/null ||
        die "no image in mkosi.output; run 'make build' first"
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
    # Compare against the build inputs only: editing a test or a doc does not
    # make the image stale, changing anything mkosi consumes does.
    newest="$(git ls-files -z -c -o --exclude-standard -- Makefile components \
        mkosi.conf mkosi.bump mkosi.clean mkosi.finalize mkosi.initrd.conf \
        mkosi.postinst.chroot mkosi.postinst.initrd.chroot mkosi.repart \
        mkosi.sysupdate tools sysexts |
        xargs -0 stat -c '%Y' 2>/dev/null | sort -n | tail -1)"
    stamp="$(stat -c '%Y' "$img")"
    if [ -n "$newest" ] && [ "$stamp" -lt "$newest" ]; then
        die "$img is older than the build inputs; run 'make build' before 'make test' ($(date -d "@$newest" '+%F %T'))"
    fi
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
# templates instead of hardcoding one.
gen_devel_profile() {
    local profiles="$1" port templates out f
    case ",$profiles," in
    *,devel,*) ;;
    *) return 0 ;;
    esac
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

ship_cert() {
    [ -f mkosi.crt ] || die "mkosi.crt missing; run 'make keys'"
    install -Dm0644 mkosi.crt components/operator-core/mkosi.extra/usr/lib/operator/mkosi.crt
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
    setsid "$@" &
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
