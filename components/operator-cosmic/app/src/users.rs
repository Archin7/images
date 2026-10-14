// SPDX-License-Identifier: GPL-3.0-or-later

use std::io::Write;
use std::process::{Command, Stdio};

/// Basic username sanity: lowercase start (or `_`), then lowercase/digit/`_`
/// or `-`, at most 32 characters. Mirrors the terminal and GNOME wizards and
/// the provisioning engine (which re-validates authoritatively).
pub fn valid_username(username: &str) -> bool {
    let mut chars = username.chars();
    match chars.next() {
        Some(c) if c.is_ascii_lowercase() || c == '_' => {}
        _ => return false,
    }
    username.len() <= 32
        && chars.all(|c| c.is_ascii_lowercase() || c.is_ascii_digit() || c == '_' || c == '-')
}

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
        // count as real users, or the wizard would always skip. Homed users
        // are visible here via nss-systemd.
        (1000..60000).contains(&uid)
    })
}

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
        let stderr = String::from_utf8_lossy(&output.stderr);
        return Err(stderr.trim().to_string());
    }

    Ok(())
}
