# SPDX-License-Identifier: GPL-3.0-or-later
#
# Contributor dev environment: the host toolchains `make lint`, the
# pure pytest suites and `make setup` need, pinned by flake.lock.
# Deliberately covers lint/test tooling only. The mkosi image build
# (Fedora tools tree), the KVM/QEMU VM backend and the systemd host
# the nspawn backend talks to stay host requirements; see
# docs/development.md.
{
  description = "Operator contributor dev environment (lint + pure test suites)";

  inputs = {
    nixpkgs.url = "github:NixOS/nixpkgs/nixos-unstable";
  };

  outputs =
    { nixpkgs, ... }:
    let
      systems = [
        "x86_64-linux"
        "aarch64-linux"
      ];
      forAllSystems = nixpkgs.lib.genAttrs systems;
    in
    {
      formatter = forAllSystems (system: nixpkgs.legacyPackages.${system}.nixfmt);

      devShells = forAllSystems (
        system:
        let
          pkgs = nixpkgs.legacyPackages.${system};
        in
        {
          default = pkgs.mkShell {
            packages = [
              # Python: uv drives the project venv from uv.lock; python314
              # matches .python-version (3.14) so uv never downloads a
              # CPython of its own (see shellHook).
              pkgs.uv
              pkgs.python314

              # Rust: compiler, cargo, rustfmt and clippy from one pinned
              # release; current enough for the edition-2024 crate
              # (extctl). gcc/pkg-config cover the C build scripts and
              # cc-based dependencies in the crate graphs.
              pkgs.rustc
              pkgs.cargo
              pkgs.rustfmt
              pkgs.clippy
              pkgs.gcc
              pkgs.pkg-config

              # `make lint` shellcheck step and the pure test suites
              # (tools/lib.sh key helpers, signing/publish helpers).
              pkgs.shellcheck
              pkgs.jq
              pkgs.openssl
              pkgs.gnupg

              # `make doctor` and tools/lib.sh host surface.
              pkgs.git
              pkgs.util-linux # flock, sfdisk
              pkgs.iproute2 # ss
              pkgs.openssh # ssh used by the VM backend
              pkgs.socat # mkosi vsock proxy (preferred when present)
              pkgs.mtools # mdir/mcopy/mmd for the ESP key test

              # `make setup` / `make rpm`: the extctl RPM via rpmbuild.
              pkgs.rpm
            ];

            shellHook = "export UV_PYTHON_PREFERENCE=only-system; echo 'Operator dev shell (lint + pure suites). See docs/development.md.'";
          };
        }
      );
    };
}
