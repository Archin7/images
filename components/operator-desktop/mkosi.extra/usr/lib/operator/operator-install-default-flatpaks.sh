#!/bin/bash
# SPDX-License-Identifier: GPL-3.0-or-later
# Install Operator's default Flatpak apps on first boot. Currently that's
# GNOME Web (Epiphany) as the default browser. System flatpaks live in the
# writable /var/lib/flatpak (the root partition), so unlike an rpm they are
# removable with `flatpak uninstall org.gnome.Epiphany` and updatable with
# `flatpak update` — nothing is baked into the immutable /usr.
#
# Runs in its own transient unit (see operator-default-flatpaks.service) so it
# doesn't delay first boot; the browser just appears once installed.
set -e

flatpak remote-add --system --if-not-exists flathub /usr/share/flatpak/remotes.d/flathub.flatpakrepo
flatpak install --system --noninteractive --assumeyes flathub org.gnome.Epiphany