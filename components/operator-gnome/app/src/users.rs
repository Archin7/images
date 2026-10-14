// SPDX-License-Identifier: GPL-3.0-or-later

//! User detection and creation for the GNOME first-setup wizard.

use std::io::Write;
use std::process::{Command, Stdio};

/// Does the machine already have a real user? Mirrors the cosmic wizard and
/// operator-firstboot: any account with a uid in [1000, 60000) counts.
/// Homed users are visible via nss-systemd even while their home is
/// inactive, so a homed user created by operator-provision counts here too.
pub fn users_exist() -> bool {
    let Ok(output) = Command::new("getent").arg("passwd").output() else {
        return false;
    };
    if !output.status.success() {
        return false;
    }
    String::from_utf8_lossy(&output.stdout).lines().any(|line| {
        let mut fields = line.split(':');
        let _ = fields.next(); // username
        let _ = fields.next(); // password placeholder
        let Ok(uid) = fields.next().unwrap_or("").parse::<u32>() else {
            return false;
        };
        // `nobody` (65534) and systemd dynamic users (>= 61184) must not
        // count, or the wizard would always think a user exists.
        (1000..60000).contains(&uid)
    })
}

/// Create the admin user through the shared provisioning engine. Runs via
/// sudo: the sudoers rule shipped in the operator-gnome component lets the
/// `gnome-initial-setup` user invoke it without a password. The engine
/// creates a systemd-homed user (it detects homed at runtime).
pub fn create_user(username: &str, password: &str) -> Result<(), String> {
    // The password is piped on stdin so it never appears in the process
    // table (the engine reads it from there).
    let mut child = Command::new("sudo")
        .args([
            "/usr/lib/operator/operator-provision",
            "create-user",
            username,
        ])
        .stdin(Stdio::piped())
        .stdout(Stdio::null())
        .stderr(Stdio::piped())
        .spawn()
        .map_err(|e| format!("Failed to run operator-provision: {e}"))?;
    child
        .stdin
        .take()
        .ok_or_else(|| "failed to open operator-provision stdin".to_string())?
        .write_all(password.as_bytes())
        .map_err(|e| format!("Failed to send password: {e}"))?;
    let output = child
        .wait_with_output()
        .map_err(|e| format!("Failed to run operator-provision: {e}"))?;

    if !output.status.success() {
        return Err(String::from_utf8_lossy(&output.stderr).trim().to_string());
    }

    Ok(())
}

/// Basic username sanity: lowercase start (or `_`), then lowercase/digit/_/-,
/// at most 32 characters. Mirrors the terminal wizard and the provisioning
/// engine (which re-validates authoritatively).
pub fn valid_username(username: &str) -> bool {
    let mut chars = username.chars();
    match chars.next() {
        Some(c) if c.is_ascii_lowercase() || c == '_' => {}
        _ => return false,
    }
    username.len() <= 32
        && chars.all(|c| c.is_ascii_lowercase() || c.is_ascii_digit() || c == '_' || c == '-')
}

#[cfg(test)]
mod tests {
    use super::valid_username;

    #[test]
    fn usernames() {
        assert!(valid_username("bob"));
        assert!(valid_username("operator-aaaa-1111"));
        assert!(!valid_username(""));
        assert!(!valid_username("Bob"));
        assert!(valid_username("_underscore"));
        assert!(!valid_username("bob!"));
        assert!(!valid_username("-lead"));
        assert!(!valid_username("a".repeat(33).as_str()));
    }
}
