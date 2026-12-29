# SPDX-License-Identifier: GPL-3.0-or-later
#
# Operator image build system: one entrypoint for building, booting, testing
# and releasing. Recipes are bash (one shell per recipe); shared helpers are
# in tools/lib.sh.
#
# Deliberate rules, so this never becomes a quoting puzzle:
#   - variables hold paths and flags only, never shell fragments
#   - anything with spaces is expanded inside double quotes at the point of use
#   - shell command substitution is written $$( ... ), never $( ... )
#   - one target per operation; no target takes a re-parsed command string
#   - destructive targets refuse unless their inputs are explicit

SHELL := /bin/bash
.SHELLFLAGS := -eu -o pipefail -c
.ONESHELL:
.RECIPEPREFIX := >
.DEFAULT_GOAL := help
MAKEFLAGS += --no-builtin-rules --no-builtin-variables

ROOT := $(patsubst %/,%,$(dir $(abspath $(lastword $(MAKEFILE_LIST)))))
LIB := $(ROOT)/tools/lib.sh

# Knobs. Quote them at use sites.
PROFILES ?=
PAYLOAD ?=
RUN_CMD ?=
SSH_CMD ?=
DEV ?=
CONFIRM ?=
SHARED ?=
PORT ?=
KIND ?=
VERSION ?=
CHANNEL ?=
ISO ?=
DIR ?= mkosi.output
# Build into a separate directory. test-update uses this so the second build
# cannot prune the image and TPM state of the VM it is running against.
OUTPUT_DIR ?=
BACKEND ?= vm
DEMO_IMAGE ?=
DEMO_CMD ?=
# Strict test mode: runtime capability skips (missing devel keyring,
# non-desktop image, missing host tools) fail instead of skipping.
# Backend skips (--skip-image, nspawn vm_only) still skip. STRICT=0
# allows a local production-image run whose missing devel keyring is
# expected; see docs/testing-strategy.md.
STRICT ?= 1

.PHONY: help init keys doctor setup rpm build live iso iso-test sysext lint test \
          vm vm-no-tpm vnc spice shell run ssh update summary output stop demo demo-stop \
          clean clean-setup distclean serve update-key sign-updates \
          publish prerelease sign release install-test burn check test-update test-bootcount test-no-tpm test-image

help:
> @printf '%s\n' \
>   'Operator image build system' \
>   '' \
>   '  make init            prepare shared caches, keys and per-worktree state' \
>   '  make doctor          show the resolved paths, ports, keys and tool versions' \
>   '  make keys            ensure the shared test signing keys exist' \
>   '' \
>   '  make setup           build and stage the Rust binaries, stage the extctl RPM' \
>   '  make build           build the image (PROFILES=a,b overrides mkosi.local.conf)' \
>   '  make live            build production then the live installer (PAYLOAD=... to reuse)' \
>   '  make iso             build the live installer as a CD/DVD ISO 9660 medium' \
>   '  make iso-test        boot that ISO from a virtual CD-ROM (OVMF)' \
>   '  make sysext          build the sysext images in sysexts/' \
>   '  make rpm             build the extctl RPM only' \
>   '  make lint            rustfmt, clippy and shellcheck' \
>   '  make test            image smoke tests + OTA upgrade (needs a build)' \
>   '  make test-image      image smoke tests only, no OTA (BACKEND=vm|nspawn)' \
>   '  make test-update     end-to-end OTA upgrade only (boots, builds v2, upgrades)' \
>   '  make test-bootcount  end-to-end systemd-boot boot counting only (needs a build)' \
>   '  make test-no-tpm     no-TPM passphrase first-boot flow only (needs a build)' \
>   '' \
>   '  make vm              boot the image with a serial console' \
>   '  make vm-no-tpm       boot with no TPM device (passphrase first boot)' \
>   '  make vnc             boot with VNC on this worktree port' \
>   '  make spice           boot with SPICE on this worktree port' \
>   '  make ssh SSH_CMD=..  shell or command over vsock in the running VM' \
>   '  make shell           interactive shell inside the image' \
>   '  make run RUN_CMD=..  run a command inside the image' \
>   '  make update          sysupdate inside the VM, then reboot' \
>   '  make stop            stop VMs started from this worktree' \
>   '  make demo            ephemeral nspawn demo: shell in the built image (DEMO_IMAGE=.., DEMO_CMD=..)' \
>   '  make demo-stop       stop the demo machine from this worktree' \
>   '' \
>   '  make summary         resolved mkosi configuration' \
>   '  make output          list build outputs' \
>   '  make clean           clean build artifacts (keeps the shared cache)' \
>   '  make clean-setup     drop the staged Rust binaries' \
>   '  make distclean       clean + Rust targets + outputs (SHARED=yes also drops the cache)' \
>   '' \
>   '  make serve           dev update server on this worktree port' \
>   '  make update-key      generate the dev update manifest key' \
>   '  make sign-updates    sign the manifest in DIR (default mkosi.output)' \
>   '  make publish         publish signed artifacts (UPDATE_S3_*)' \
>   '  make prerelease      publish unsigned artifacts to staging (PRERELEASE_S3_*)' \
>   '  make sign KIND=..    sign a built image with the shared key' \
>   '  make release         fetch staged, sign, publish (UPDATE_S3_*)' \
>   '' \
>   '  make install-test    two-disk VM: live image + empty target' \
>   '  make burn DEV=.. CONFIRM=yes' \
>   '                       write the image to a block device'

init:
> @. "$(LIB)"
> cd_root
> init_shared || die "shared caches unavailable (see above); set OPERATOR_ALLOW_PRIVATE_CACHE=1 to build with a private tools tree"

keys: init
> @. "$(LIB)"
> cd_root
> note "shared test keys: $$(shared_keys)"
> ls -l mkosi.key mkosi.crt mkosi.pcr.key mkosi.pcr.crt

doctor:
> @. "$(LIB)"
> cd_root
> init_shared || true
> printf 'worktree:    %s\n' "$$PWD"
> printf 'state:       %s\n' "$$(state_dir)"
> printf 'cache:       %s\n' "$$(shared_state mkosi.cache "$$(shared_cache)")"
> if [ -L mkosi.tools ]; then printf 'tools tree:  MISLINKED -> %s (mkosi owns it; run make init)\n' "$$(readlink -f mkosi.tools)"; elif [ -d mkosi.tools ]; then printf 'tools tree:  per-worktree (mkosi-owned, not shared)\n'; else printf 'tools tree:  none yet (mkosi creates it on build)\n'; fi
> profiles="$$(local_profiles)"
> [ -n "$$profiles" ] || profiles="(none: base only)"
> printf 'profiles:    %s\n' "$$profiles"
> printf 'vnc port:    %s\n' "$$(wt_port vnc)"
> printf 'spice port:  %s\n' "$$(wt_port spice)"
> printf 'update port: %s\n' "$$(wt_port update)"
> for c in uv cargo flock ss sfdisk; do
>     printf '%-12s %s\n' "$$c:" "$$(command -v "$$c" || echo MISSING)"
> done
> if compgen -G 'mkosi.output/*.raw' >/dev/null; then
>     printf 'image:       built\n'
> else
>     printf 'image:       none (run make build)\n'
> fi
> for s in components/extctl vendor/mkosi; do
>     if submodule_ok "$$s"; then printf 'submodule:   %s ok\n' "$$s"; else printf 'submodule:   %s MISSING (git submodule update --init --recursive)\n' "$$s"; fi
> done
> if is_shared mkosi.cache "$$(shared_cache)"; then
>     printf 'sharing:     ok (package cache; the tools tree stays per-worktree)\n'
> else
>     printf 'sharing:     BROKEN: the package cache is private; see docs/architecture.md\n' >&2
>     exit 1
> fi

setup:
> @. "$(LIB)"
> cd_root
> require_submodules
> drop_stale_vendor_build
> note "building operator-provision"
> cargo build --release --locked --manifest-path components/operator-core/provisioner/Cargo.toml
> install -Dm0755 components/operator-core/provisioner/target/release/operator-provision \
>     components/operator-core/mkosi.extra/usr/lib/operator/operator-provision
> note "building operator-firstboot"
> cargo build --release --locked --manifest-path components/operator-firstboot/app/Cargo.toml
> install -Dm0755 components/operator-firstboot/app/target/release/operator-firstboot \
>     components/operator-firstboot/mkosi.extra/usr/lib/operator/operator-firstboot
> note "generating the boot splash bitmap"
> uv run python tools/gen-splash-bmp.py
> $(MAKE) --no-print-directory rpm

rpm:
> @. "$(LIB)"
> cd_root
> require_submodules
> "$(ROOT)/tools/build-rpm"

build: init setup
> @. "$(LIB)"
> cd_root
> require_submodules
> lock_build
> note "building image (profiles: $(if $(PROFILES),$(PROFILES),from mkosi.local.conf))"
> mkosi_build "$(PROFILES)" $(if $(OUTPUT_DIR),--output-directory="$(OUTPUT_DIR)")

live: init
> @. "$(LIB)"
> cd_root
> require_submodules
> "$(ROOT)/tools/build-live" $(if $(PAYLOAD),--payload "$(PAYLOAD)")

iso: init
> @. "$(LIB)"
> cd_root
> require_submodules
> "$(ROOT)/tools/build-iso" $(if $(PAYLOAD),--payload "$(PAYLOAD)")

iso-test: init
> @. "$(LIB)"
> cd_root
> "$(ROOT)/tools/iso-test" $(if $(ISO),--iso "$(ISO)")

sysext: init
> @. "$(LIB)"
> cd_root
> "$(ROOT)/tools/build-sysext"

lint:
> @. "$(LIB)"
> cd_root
> require_submodules
> drop_stale_vendor_build
> require_cmd cargo
> for app in components/operator-core/provisioner components/operator-firstboot/app components/extctl/app; do
>     note "lint $$app"
>     ( cd "$$app" && cargo fmt --check && cargo clippy --all-features --locked -- -D warnings )
> done
> note "shellcheck"
> uv run shellcheck -S warning \
>     mkosi.bump mkosi.clean mkosi.postinst.initrd.chroot mkosi.finalize \
>     mkosi.postinst.chroot tools/lib.sh tools/demo tools/build-live tools/install-test \
>     tools/build-iso tools/iso-test \
>     tools/build-rpm tools/build-sysext tools/release tools/sign-image \
>     updates/genkey.sh \
>     components/operator-desktop/mkosi.extra/usr/lib/operator/operator-install-default-flatpaks.sh \
>     components/operator-security/mkosi.extra/usr/lib/operator/operator-pcrlock-enroll.sh \
	components/operator-security/mkosi.extra/usr/lib/operator/operator-pcrlock-lock-uki.sh \
>     initrd-extra/usr/lib/operator/operator-disk-passphrase.sh \
>     mkosi.profiles/live/mkosi.extra/usr/bin/operator-install \
>     mkosi.profiles/live/mkosi.extra/usr/bin/operator-live-setup

test: init
> @. "$(LIB)"
> cd_root
> require_fresh_image
> OPERATOR_TEST_STRICT="$(STRICT)" OPERATOR_TEST_BACKEND="$(BACKEND)" OPERATOR_TEST_UPDATE_PROFILES="$(PROFILES)" uv run pytest --durations=10

test-image: init
> @. "$(LIB)"
> cd_root
> require_fresh_image
> note "Image smoke tests only (backend $(BACKEND); VM-only tests skip under nspawn)"
> OPERATOR_TEST_STRICT="$(STRICT)" OPERATOR_TEST_BACKEND="$(BACKEND)" uv run pytest tests/test_image.py

test-update: init
> @. "$(LIB)"
> cd_root
> require_image
> note "OTA upgrade test: boots the built image, builds the next version, upgrades in the guest"
> OPERATOR_TEST_STRICT="$(STRICT)" OPERATOR_TEST_UPDATE_PROFILES="$(PROFILES)" uv run pytest tests/test_update.py

test-bootcount: init
> @. "$(LIB)"
> cd_root
> require_image "$(if $(OUTPUT_DIR),$(OUTPUT_DIR),mkosi.output)"
> note "Boot-counting test: boots the built image through systemd-boot repeatedly"
> OPERATOR_TEST_STRICT="$(STRICT)" OPERATOR_BOOTCOUNT_IMAGE_DIR="$(if $(OUTPUT_DIR),$(OUTPUT_DIR),$(ROOT)/mkosi.output)" uv run pytest tests/test_boot_counting.py

test-no-tpm: init
> @. "$(LIB)"
> cd_root
> require_image "$(if $(OUTPUT_DIR),$(OUTPUT_DIR),mkosi.output)"
> note "No-TPM test: boots the built image with --tpm=no through the passphrase first-boot flow"
> OPERATOR_TEST_STRICT="$(STRICT)" OPERATOR_TEST_NO_TPM=1 OPERATOR_NOTPM_IMAGE_DIR="$(if $(OUTPUT_DIR),$(OUTPUT_DIR),$(ROOT)/mkosi.output)" uv run pytest tests/test_no_tpm.py
# The pre-merge ritual: what has to pass before a branch is called done.
check: lint test
vm: init
> @. "$(LIB)"
> cd_root
> require_image
> reset_stale_tpmstate
> run_recorded vm uv run mkosi vm

vm-no-tpm: init
> @. "$(LIB)"
> cd_root
> require_image
> note "booting with no TPM device: first boot asks for a disk encryption passphrase"
> run_recorded vm-no-tpm uv run mkosi vm --tpm=no
vnc: init
> @. "$(LIB)"
> cd_root
> require_image
> reset_stale_tpmstate
> port="$$(wt_port vnc)"
> note "VNC on 127.0.0.1:$$port (viewer: vncviewer 127.0.0.1:$$port)"
> run_recorded vnc uv run mkosi vm --qemu-args="-vnc 127.0.0.1:$$port -vga virtio"

spice: init
> @. "$(LIB)"
> cd_root
> require_image
> reset_stale_tpmstate
> port="$$(wt_port spice)"
> note "SPICE on 127.0.0.1:$$port (viewer: remote-viewer spice://127.0.0.1:$$port)"
> run_recorded spice uv run mkosi vm --console=headless --qemu-args="-spice addr=127.0.0.1,port=$$port,disable-ticketing=on -device virtio-vga -device virtio-serial-pci -chardev spicevmc,id=vdagent,name=vdagent -device virtserialport,chardev=vdagent,name=com.redhat.spice.0"

shell: init
> @. "$(LIB)"
> cd_root
> require_image
> uv run mkosi -f shell

run: init
> @. "$(LIB)"
> cd_root
> [ -n "$(RUN_CMD)" ] || die "set RUN_CMD, e.g. make run RUN_CMD='systemctl status'"
> require_image
> uv run mkosi -f shell -- sh -c "$(RUN_CMD)"

ssh: init
> @. "$(LIB)"
> cd_root
> pidfile="$$(state_dir)/vm.pid"
> [ -f "$$pidfile" ] || pidfile="$$(state_dir)/vnc.pid"
> [ -f "$$pidfile" ] || pidfile="$$(state_dir)/spice.pid"
> [ -f "$$pidfile" ] || pidfile="$$(state_dir)/vm-no-tpm.pid"
> [ -f "$$pidfile" ] || die "no VM started by this worktree; run make vm, make vnc, make spice or make vm-no-tpm"
> kill -0 "$$(cat "$$pidfile")" 2>/dev/null || die "the recorded VM is not running; run make vm (or vnc/spice/vm-no-tpm)"
> if [ -n "$(SSH_CMD)" ]; then
>     uv run mkosi ssh -- sh -c "$(SSH_CMD)"
> else
>     uv run mkosi ssh
> fi

demo:
> @. "$(LIB)"
> cd_root
> DEMO_IMAGE="$(DEMO_IMAGE)" DEMO_CMD="$(DEMO_CMD)" PROFILES="$(PROFILES)" OUTPUT_DIR="$(OUTPUT_DIR)" "$(ROOT)/tools/demo"

demo-stop:
> @. "$(LIB)"
> cd_root
> "$(ROOT)/tools/demo" stop

update: init
> @. "$(LIB)"
> cd_root
> uv run mkosi -B -ff sysupdate -- update --reboot

summary: init
> @. "$(LIB)"
> cd_root
> require_submodules
> mkosi_summary "$(PROFILES)"

output:
> @. "$(LIB)"
> cd_root
> [ -d mkosi.output ] || die "no build outputs yet; run make build"
> ls -la mkosi.output/

stop:
> @. "$(LIB)"
> cd_root
> stop_pids

clean-setup:
> @. "$(LIB)"
> cd_root
> rm -f components/operator-core/mkosi.extra/usr/lib/operator/operator-provision
> rm -f components/operator-firstboot/mkosi.extra/usr/lib/operator/operator-firstboot
> rm -f components/operator-core/mkosi.extra/usr/lib/operator/mkosi.crt \
>     mkosi.profiles/devel/mkosi.extra/usr/lib/operator/mkosi.crt

clean: clean-setup
> @. "$(LIB)"
> cd_root
> # Build leftovers that mkosi clean does not know about. All of these are
> # gitignored build artifacts, never source or user data:
> #   .test-target-*.raw    VM target disk, 40G sparse (tools/install-test)
> #   live payload          a whole production image staged in the profile tree
> #   sysexts/mkosi.output  sysext build trees and images
> #   .state/no-tpm-test    staged no-TPM test disks (tests/test_no_tpm.py)
> rm -f .test-target-*.raw
> rm -f mkosi.profiles/live/mkosi.extra/usr/install/operator.raw \
>     mkosi.profiles/live/mkosi.extra/usr/install/operator.raw.sha256
> rm -rf sysexts/mkosi.output mkosi.output/*.tpmstate mkosi.packages .state/no-tpm-test
> if submodule_ok vendor/mkosi; then
>     uv run mkosi -f clean
> else
>     note "vendor/mkosi is not checked out; removing mkosi.output directly"
>     rm -rf mkosi.output
> fi

distclean: clean
> @. "$(LIB)"
> cd_root
> rm -rf mkosi.output \
>     components/operator-core/provisioner/target \
>     components/operator-firstboot/app/target \
>     components/extctl/app/target components/extctl/dist \
>     .state
> if [ "$(SHARED)" = "yes" ]; then
>     note "dropping the shared package cache (keys are kept)"
>     rm -rf "$$(shared_cache)"
> else
>     note "shared cache kept; rerun with SHARED=yes to drop $$(shared_cache)"
> fi

serve: init
> @. "$(LIB)"
> cd_root
> require_image
> port="$(if $(PORT),$(PORT))"
> [ -n "$$port" ] || port="$$(wt_port update)"
> note "serving $(DIR) on http://127.0.0.1:$$port/ (VM: http://10.0.2.2:$$port/)"
> uv run python updates/serve.py --dir "$(DIR)" --port "$$port"

update-key:
> @. "$(LIB)"
> cd_root
> ./updates/genkey.sh

sign-updates:
> @. "$(LIB)"
> cd_root
> uv run python updates/sign.py --dir "$(DIR)"

publish:
> @. "$(LIB)"
> cd_root
> require_env UPDATE_S3_BUCKET
> uv run --group publish python updates/publish.py --dir "$(DIR)" $(if $(CHANNEL),--channel "$(CHANNEL)")

prerelease:
> @. "$(LIB)"
> cd_root
> require_env PRERELEASE_S3_BUCKET
> uv run --group publish python updates/publish.py --unsigned \
>     --env-prefix PRERELEASE_S3_ --dir "$(DIR)" $(if $(CHANNEL),--channel "$(CHANNEL)")

sign: init
> @. "$(LIB)"
> cd_root
> "$(ROOT)/tools/sign-image" $(if $(KEY),--key "$(KEY)") $(if $(CERT),--cert "$(CERT)") \
>     $(if $(PCR_KEY),--pcr-key "$(PCR_KEY)") $(if $(PCR_CERT),--pcr-cert "$(PCR_CERT)") \
>     $(if $(KIND),--kind "$(KIND)") $(if $(CHECK),--check) $(if $(VERIFY),--verify) "$(VERSION)"

release:
> @. "$(LIB)"
> cd_root
> require_env UPDATE_S3_BUCKET
> "$(ROOT)/tools/release" "$(VERSION)"

install-test: init
> @. "$(LIB)"
> cd_root
> require_submodules
> "$(ROOT)/tools/install-test"

burn: init
> @. "$(LIB)"
> cd_root
> [ -n "$(DEV)" ] || die "set DEV, e.g. make burn DEV=/dev/sdX CONFIRM=yes"
> [ "$(CONFIRM)" = "yes" ] || die "refusing to write to $(DEV) without CONFIRM=yes"
> [ -b "$(DEV)" ] || die "$(DEV) is not a block device"
> require_image
> lsblk -o NAME,SIZE,MODEL "$(DEV)"
> note "writing the newest image in mkosi.output to $(DEV)"
> uv run mkosi burn "$(DEV)"
