// SPDX-License-Identifier: GPL-3.0-or-later

mod creds;
mod recovery;
mod settings;
mod tui;
mod user;

use std::process::{Command, ExitCode};

use user::UserPlan;

fn main() -> ExitCode {
    // Skip entirely if a real user already exists.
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
        // The headless engine run installs the admin's authorized_keys
        // credential; the interactive path must do the same.
        if let Err(e) = user::install_authorized_keys(plan.username()) {
            eprintln!("operator-firstboot: failed to install admin SSH keys: {e}");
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

/// Enroll a recovery key on every volume that lacks one and tell the console
/// operator about it.
fn print_recovery_key() {
    for part in recovery::missing() {
        match recovery::enroll(part) {
            Ok(key) => {
                println!(
                    "\nA recovery key was enrolled for {part}.\n\
                     Store it safely: it unlocks that volume if the TPM fails.\n\
                     {key}\n"
                );
            }
            Err(e) => {
                eprintln!("operator-firstboot: recovery key enrollment failed: {e}");
            }
        }
    }
}

/// Does the system have a real user? Used to decide whether first boot still
/// needs to run. Asks the system via NSS (`getent passwd`), which
/// merges `/etc/passwd` with any `systemd-nspawn --bind-user` records served
/// from `/run/host/userdb/` — a user bound in from the host therefore counts
/// as already provisioned. Homed users are visible here via nss-systemd too.
///
/// Only accounts in the "real user" uid range count: `nobody` (65534) and
/// systemd dynamic users (>= 61184) must not, or the wizard would always
/// skip.
fn has_real_user() -> bool {
    let Ok(out) = Command::new("getent").arg("passwd").output() else {
        return false;
    };
    if !out.status.success() {
        return false;
    }
    String::from_utf8_lossy(&out.stdout).lines().any(real_user)
}

fn real_user(line: &str) -> bool {
    let mut fields = line.split(':');
    let _ = fields.next(); // username
    let _ = fields.next(); // password placeholder
    let Ok(uid) = fields.next().unwrap_or("").parse::<u32>() else {
        return false;
    };
    (1000..60000).contains(&uid)
}

#[cfg(test)]
mod tests {
    use super::real_user;

    #[test]
    fn real_user_range() {
        assert!(real_user("bob:x:1000:1000::/home/bob:/bin/bash"));
        assert!(real_user("alice:x:59999:1000::/home/alice:/bin/bash"));
        // nobody and systemd dynamic users are not real users.
        assert!(!real_user("nobody:x:65534:65534::/:/usr/sbin/nologin"));
        assert!(!real_user(
            "operator-test-sysuser:x:61184:986::/:/usr/bin/nologin"
        ));
        assert!(!real_user("systemd-coredump:x:992:992::/:/sbin/nologin"));
        assert!(!real_user("garbage"));
    }
}
