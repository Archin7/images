// SPDX-License-Identifier: GPL-3.0-or-later

//! GTK4/libadwaita first-setup wizard for the GNOME profile.
//!
//! GDM runs this in its initial-setup session (the dynamic
//! `gnome-initial-setup` user, under gnome-shell's mutter compositor) when
//! the machine has no user accounts yet. It collects a username + password
//! and delegates user creation to the shared operator-provision engine (via
//! sudo), which creates a systemd-homed user. On completion the session ends
//! and GDM boots to the login screen.

mod ui;
mod users;

fn main() -> glib::ExitCode {
    // GDM only launches the initial-setup session when no accounts exist,
    // but stay defensive: if a real user already exists there is nothing to
    // do, so exit and let GDM show the login screen.
    if users::users_exist() {
        return glib::ExitCode::SUCCESS;
    }
    ui::run()
}
