// SPDX-License-Identifier: GPL-3.0-or-later

use std::process::Command;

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
    let output = Command::new("sudo")
        .args([
            "/usr/lib/operator/operator-provision",
            "create-user",
            username,
            password,
        ])
        .output()
        .map_err(|e| format!("Failed to run operator-provision: {e}"))?;

    if !output.status.success() {
        let stderr = String::from_utf8_lossy(&output.stderr);
        return Err(stderr.trim().to_string());
    }

    Ok(())
}
