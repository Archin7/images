#!/bin/bash
# SPDX-License-Identifier: GPL-3.0-or-later
# Activate Operator's default Flatpak apps on first boot from the bundles
# baked into the signed /usr image (see mkosi.postinst.chroot) — fully
# offline, so the browser is present before any network is configured. System
# flatpaks live in the writable /var/lib/flatpak (the root partition), so they
# are removable with `flatpak uninstall org.gnome.Epiphany` and updatable with
# `flatpak update`.
set -e

flatpak remote-add --system --if-not-exists flathub /usr/share/flatpak/remotes.d/flathub.flatpakrepo
flatpak install --system --noninteractive --assumeyes /usr/share/operator/org.gnome.Platform.flatpak
flatpak install --system --noninteractive --assumeyes /usr/share/operator/org.freedesktop.Platform.GL.default.flatpak
flatpak install --system --noninteractive --assumeyes /usr/share/operator/org.gnome.Epiphany.flatpak

# Bundle installs record a generated origin (e.g. epiphany-origin) pointing at
# the now-gone temporary bundle repo. Re-point each such origin at the real
# Flathub (URL + GPG key) so `flatpak update` finds newer versions.
for origin in $(flatpak list --system --columns=origin 2>/dev/null | sort -u); do
    if [[ -z "$origin" || "$origin" == "flathub" ]]; then
        continue
    fi
    flatpak remote-delete --system --force "$origin"
    flatpak remote-add --system "$origin" /usr/share/flatpak/remotes.d/flathub.flatpakrepo
done