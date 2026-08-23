// SPDX-License-Identifier: GPL-3.0-or-later

use std::process::Command;

pub fn users_exist() -> bool {
    std::fs::read_dir("/home")
        .map(|dirs| {
            dirs.filter_map(|e| e.ok())
                .filter(|e| e.file_type().map(|t| t.is_dir()).unwrap_or(false))
                .any(|e| e.file_name() != "wizard")
        })
        .unwrap_or(false)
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
