// SPDX-License-Identifier: GPL-3.0-or-later

use std::process::Command;

use zbus::{blocking::Connection, zvariant::OwnedObjectPath};

pub fn users_exist() -> bool {
    let Ok(conn) = Connection::system() else {
        return false;
    };
    let Ok(reply) = conn.call_method(
        Some("org.freedesktop.home1"),
        "/org/freedesktop/home1",
        Some("org.freedesktop.home1.Manager"),
        "ListHomes",
        &(),
    ) else {
        return false;
    };
    reply
        .body()
        .deserialize::<Vec<(String, u32, String, u32, String, String, String, OwnedObjectPath)>>()
        .map(|v| !v.is_empty())
        .unwrap_or(false)
}

fn hash_password(password: &str) -> Result<String, String> {
    let output = Command::new("openssl")
        .args(["passwd", "-6", password])
        .output()
        .map_err(|e| format!("Failed to run openssl passwd: {e}"))?;
    if !output.status.success() {
        return Err(String::from_utf8_lossy(&output.stderr).trim().to_string());
    }
    Ok(String::from_utf8_lossy(&output.stdout).trim().to_string())
}

pub fn create_user(username: &str, password: &str) -> Result<(), String> {
    let hashed = hash_password(password)?;

    let json = serde_json::json!({
        "userName": username,
        "disposition": "regular",
        "enforcePasswordPolicy": false,
        "memberOf": ["sudo", "wheel", "systemd-journal"],
        "secret": { "password": [password] },
        "privileged": { "hashedPassword": [hashed] },
    });
    let json = serde_json::to_string(&json)
        .map_err(|e| format!("JSON err: {e}"))?;

    let conn = Connection::system().map_err(|e| format!("D-Bus: {e}"))?;
    conn.call_method(
        Some("org.freedesktop.home1"),
        "/org/freedesktop/home1",
        Some("org.freedesktop.home1.Manager"),
        "CreateHome",
        &json,
    )
    .map_err(|e| format!("CreateHome failed: {e}"))?;

    Ok(())
}
