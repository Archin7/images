-- SPDX-License-Identifier: GPL-3.0-or-later

-- Default Hyprland + Noctalia configuration for new Operator shell users.
--
-- systemd-homed copies /etc/skel into every new home, so this lands at
-- ~/.config/hypr/hyprland.lua on first login. It is only a starting point:
-- edit it, replace it with your own rice, or delete it and let Hyprland
-- generate its default. Since Hyprland 0.55 the config language is Lua
-- (hyprlang is deprecated).
--
-- Noctalia provides the desktop shell (bar, launcher, notifications, wallpaper,
-- lock screen, idle and screenshots). Its settings live under
-- ~/.config/noctalia/ and ~/.local/state/noctalia/settings.toml. This file
-- holds the compositor settings and keybinds Noctalia expects.

------------------
---- PROGRAMS ----
------------------

local terminal = "foot"
local mainMod = "SUPER"
local ipc = "noctalia msg "

------------------
---- MONITORS ----
------------------

hl.monitor({
    output   = "",
    mode     = "preferred",
    position = "auto",
    scale    = "auto",
})

-------------------
---- AUTOSTART ----
-------------------

hl.on("hyprland.start", function()
    hl.exec_cmd("noctalia")
    hl.exec_cmd("lxpolkit")
end)

-----------------------------
---- PERSISTENT WORKSPACES ---
-----------------------------

-- Keep empty workspaces visible in Noctalia's workspace widget.
for i = 1, 10 do
    hl.workspace_rule({
        workspace = tostring(i),
        persistent = true,
    })
end

-----------------------------
---- ENVIRONMENT VARIABLES ---
-----------------------------

hl.env("XCURSOR_SIZE", "24")
hl.env("HYPRCURSOR_SIZE", "24")

-----------------------
---- LOOK AND FEEL ----
-----------------------

hl.config({
    general = {
        gaps_in     = 5,
        gaps_out    = 10,
        border_size = 2,
        col = {
            active_border   = { colors = { "rgba(33ccffee)", "rgba(00ff99ee)" }, angle = 45 },
            inactive_border = "rgba(595959aa)",
        },
        layout = "dwindle",
    },

    decoration = {
        rounding       = 20,
        rounding_power = 2,
        shadow = {
            enabled      = true,
            range        = 4,
            render_power = 3,
            color        = 0xee1a1a1a,
        },
        blur = {
            enabled  = true,
            xray     = true,
            size     = 3,
            passes   = 2,
            vibrancy = 0.1696,
        },
    },

    misc = {
        disable_hyprland_logo   = true,
        force_default_wallpaper = 0,
        -- Operator does not ship hyprland-guiutils, upstream's optional GUI
        -- dialog helper (screen-share/permission dialogs). Silence the
        -- startup warning; see docs/shell.md.
        disable_hyprland_guiutils_check = true,
    },
})

--------------
---- INPUT ---
--------------

hl.config({
    input = {
        kb_layout   = "us",
        follow_mouse = 1,
        touchpad = {
            natural_scroll = false,
        },
    },
})

-----------------------
---- KEYBINDINGS ------
-----------------------

hl.bind(mainMod .. " + Return", hl.dsp.exec_cmd(terminal))
hl.bind(mainMod .. " + Space",  hl.dsp.exec_cmd(ipc .. "panel-toggle launcher"))
hl.bind(mainMod .. " + D",      hl.dsp.exec_cmd(ipc .. "panel-toggle launcher"))
hl.bind(mainMod .. " + S",      hl.dsp.exec_cmd(ipc .. "panel-toggle control-center"))
hl.bind(mainMod .. " + comma",  hl.dsp.exec_cmd(ipc .. "settings-toggle"))
hl.bind("ALT + Tab",            hl.dsp.exec_cmd(ipc .. "window-switcher hold"))
hl.bind("ALT + SHIFT + Tab",    hl.dsp.exec_cmd(ipc .. "window-switcher hold reverse"))
hl.bind(mainMod .. " + Q",      hl.dsp.window.close())
hl.bind(mainMod .. " + F",      hl.dsp.window.fullscreen({ action = "toggle" }))
hl.bind(mainMod .. " + V",      hl.dsp.window.float({ action = "toggle" }))
hl.bind(mainMod .. " + L",      hl.dsp.exec_cmd(ipc .. "session lock"))
hl.bind(mainMod .. " + P",      hl.dsp.window.pseudo())
hl.bind(mainMod .. " + J",      hl.dsp.layout("togglesplit"))

hl.bind(mainMod .. " + left",  hl.dsp.focus({ direction = "l" }))
hl.bind(mainMod .. " + right", hl.dsp.focus({ direction = "r" }))
hl.bind(mainMod .. " + up",    hl.dsp.focus({ direction = "u" }))
hl.bind(mainMod .. " + down",  hl.dsp.focus({ direction = "d" }))

for i = 1, 10 do
    local key = i % 10
    hl.bind(mainMod .. " + " .. key,         hl.dsp.focus({ workspace = i }))
    hl.bind(mainMod .. " + SHIFT + " .. key, hl.dsp.window.move({ workspace = i }))
end

hl.bind(mainMod .. " + mouse_down", hl.dsp.focus({ workspace = "e+1" }))
hl.bind(mainMod .. " + mouse_up",   hl.dsp.focus({ workspace = "e-1" }))
hl.bind(mainMod .. " + mouse:272",  hl.dsp.window.drag(),   { mouse = true })
hl.bind(mainMod .. " + mouse:273",  hl.dsp.window.resize(), { mouse = true })

hl.bind("Print", hl.dsp.exec_cmd(ipc .. "screenshot-region"))

hl.bind("XF86AudioRaiseVolume", hl.dsp.exec_cmd(ipc .. "volume-up"),   { locked = true, repeating = true })
hl.bind("XF86AudioLowerVolume", hl.dsp.exec_cmd(ipc .. "volume-down"), { locked = true, repeating = true })
hl.bind("XF86AudioMute",        hl.dsp.exec_cmd(ipc .. "volume-mute"), { locked = true, repeating = true })
hl.bind("XF86MonBrightnessUp",  hl.dsp.exec_cmd(ipc .. "brightness-up"),   { locked = true, repeating = true })
hl.bind("XF86MonBrightnessDown",hl.dsp.exec_cmd(ipc .. "brightness-down"), { locked = true, repeating = true })
hl.bind("XF86AudioNext",   hl.dsp.exec_cmd("playerctl next"),       { locked = true })
hl.bind("XF86AudioPlay",   hl.dsp.exec_cmd("playerctl play-pause"), { locked = true })
hl.bind("XF86AudioPrev",   hl.dsp.exec_cmd("playerctl previous"),   { locked = true })

-----------------------
---- WINDOW RULES ----
-----------------------

hl.window_rule({
    match = { class = "dev.noctalia.Noctalia" },
    float = true,
    size  = "monitor_w*0.5625 monitor_h*0.85",
})

-----------------------
---- LAYER RULES -----
-----------------------

hl.layer_rule({
    name  = "noctalia-no-anim",
    match = {
        namespace = "^noctalia-(bar-.+|notification|dock|panel|attached-panel|osd|window-switcher)$",
    },
    no_anim = true,
})

hl.layer_rule({
    name  = "noctalia-blur",
    match = {
        namespace = "^noctalia-(bar-.+|notification|dock|panel|attached-panel|osd|window-switcher)$",
    },
    ignore_alpha = 0.5,
    blur         = true,
    blur_popups  = true,
})

-- Screen capture and virtual-keyboard access for Noctalia, in case Hyprland's
-- permission enforcement is enabled.
hl.permission("^/usr/bin/noctalia$", "screencopy", "allow")
hl.permission("^hl-virtual-keyboard-noctalia$", "keyboard", "allow")
