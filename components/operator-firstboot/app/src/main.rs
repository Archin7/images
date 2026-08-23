// SPDX-License-Identifier: GPL-3.0-or-later

mod creds;
mod recovery;
mod settings;
mod tui;
mod user;

use std::fs;
use std::process::ExitCode;

use user::UserPlan;

fn main() -> ExitCode {
    // Skip entirely if a real (non-wizard) user already exists in /home.
    if has_real_user() {
        return ExitCode::SUCCESS;
    }

    let creds = creds::Creds::new();

    // Apply every step systemd-firstboot used to handle, minus the root
    // password: locale, keymap, timezone, hostname. Values that don't
    // validate are ignored so the wizard can prompt for them instead.
    let mut settings = settings::Settings::default();
    if let Some(v) = creds.get("firstboot.locale") {
        if settings::valid_locale(&v) {
            settings.locale = Some(v);
        }
    }
    if let Some(v) = creds.get("firstboot.keymap") {
        if settings::valid_keymap(&v) {
            settings.keymap = Some(v);
        }
    }
    if let Some(v) = creds.get("firstboot.timezone") {
        if settings::valid_timezone(&v) {
            settings.timezone = Some(v);
        }
    }
    if let Some(v) = creds.get("firstboot.hostname") {
        if settings::valid_hostname(&v) {
            settings.hostname = Some(v);
        }
    }

    // Admin user, provisionable or not.
    let mut user: Option<UserPlan> = None;
    if let Some(username) = creds.get("firstboot.username") {
        if let Some(hash) = creds.get(&format!("passwd.hashed-password.{username}")) {
            user = Some(UserPlan::Hashed { username, hash });
        } else if let Some(password) = creds.get(&format!("passwd.plaintext-password.{username}")) {
            user = Some(UserPlan::Plain { username, password });
        } else {
            eprintln!("operator-firstboot: no password credential for '{username}'");
            return ExitCode::FAILURE;
        }
    }

    // Fully provisioned by credentials: hand everything to the shared
    // engine in one go. Someone provisioned the machine headlessly, so
    // there is no one watching the wizard — enroll the recovery key anyway
    // and print it on the console.
    if settings.is_complete() && user.is_some() {
        if let Err(e) = user::provision_headless() {
            eprintln!("operator-firstboot: {e}");
            return ExitCode::FAILURE;
        }
        print_recovery_key();
        return ExitCode::SUCCESS;
    }

    // Interactive path — fullscreen dialog for whatever isn't provisioned.
    if let Err(e) = tui::run(&mut settings, &mut user) {
        eprintln!("operator-firstboot: {e}");
        return ExitCode::FAILURE;
    }

    if let Err(e) = user::apply_settings(&settings) {
        eprintln!("operator-firstboot: failed to apply settings: {e}");
        return ExitCode::FAILURE;
    }

    if let Some(plan) = &user {
        if let Err(e) = user::create_user(plan) {
            eprintln!("operator-firstboot: failed to create user: {e}");
            return ExitCode::FAILURE;
        }
    }

    // Root stays passwordless and locked; honor SSH keys for it if a
    // credential was provided (what systemd-firstboot used to do).
    if let Err(e) = user::install_root_ssh_keys() {
        eprintln!("operator-firstboot: failed to install root SSH keys: {e}");
        return ExitCode::FAILURE;
    }

    ExitCode::SUCCESS
}

/// Enroll a recovery key if needed and tell the console operator about it.
fn print_recovery_key() {
    if !recovery::recovery_required() {
        return;
    }
    match recovery::enroll() {
        Ok(key) => {
            println!(
                "\nA recovery key was enrolled for this disk.\n\
                 Store it safely — it unlocks the disk if the TPM fails.\n\
                 {key}\n"
            );
        }
        Err(e) => {
            eprintln!("operator-firstboot: recovery key enrollment failed: {e}");
        }
    }
}

/// Does /home contain a real (non-wizard) user? Mirrors operator-greeter-wrapper
/// so the two wizards never fight.
fn has_real_user() -> bool {
    let Ok(dir) = fs::read_dir("/home") else {
        return false;
    };
    dir.flatten().any(|e| {
        e.file_type().map(|t| t.is_dir()).unwrap_or(false)
            && e.file_name().to_string_lossy() != "wizard"
    })
}
