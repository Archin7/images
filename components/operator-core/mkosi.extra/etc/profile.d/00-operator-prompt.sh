# shellcheck shell=bash
# SPDX-License-Identifier: GPL-3.0-or-later

# Operator bash prompt theme. Fedora's bash-color-prompt sets the default
# user@host color to green; presetting PROMPT_COLOR here (00- sorts before
# bash-color-prompt.sh) turns it into Operator orange (#FF6200) instead.

if [ -n "${BASH_VERSION}" ]; then
    export PROMPT_COLOR="38;2;255;98;0"
fi
