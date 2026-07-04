// SPDX-License-Identifier: GPL-3.0-or-later

use serde::Serialize;
use std::{fs, process::Command};

use zbus::blocking::Connection;

pub const FLAG_FILE: &str = "/var/lib/operator-firstboot-done";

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
        .deserialize::<Vec<(String, String, u32)>>()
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

#[derive(Serialize)]
struct UserRecord {
    #[serde(rename = "userName")]
    user_name: String,
    disposition: String,
    #[serde(rename = "enforcePasswordPolicy")]
    enforce_password_policy: bool,
    #[serde(rename = "memberOf")]
    member_of: Vec<String>,
    secret: UserSecret,
}

#[derive(Serialize)]
struct UserSecret {
    password: Vec<String>,
}

pub fn create_user(username: &str, password: &str) -> Result<(), String> {
    let record = UserRecord {
        user_name: username.to_string(),
        disposition: "regular".to_string(),
        enforce_password_policy: false,
        member_of: vec![
            "sudo".into(),
            "wheel".into(),
            "systemd-journal".into(),
        ],
        secret: UserSecret {
            password: vec![password.to_string()],
        },
    };
    let hashed = hash_password(password)?;

    let record_with_hash = serde_json::json!({
        "userName": &record.user_name,
        "disposition": &record.disposition,
        "enforcePasswordPolicy": record.enforce_password_policy,
        "memberOf": &record.member_of,
        "secret": { "password": &record.secret.password },
        "privileged": { "hashedPassword": [hashed] },
    });
    let json = serde_json::to_string(&record_with_hash)
        .map_err(|e| format!("JSON err: {e}"))?;

    let conn = Connection::system().map_err(|e| format!("D-Bus: {e}"))?;
    conn.call_method(
        Some("org.freedesktop.home1"),
        "/org/freedesktop/home1",
        Some("org.freedesktop.home1.Manager"),
        "CreateHome",
        &(json, 0u64),
    )
    .map_err(|e| format!("CreateHome failed: {e}"))?;

    fs::write(FLAG_FILE, b"").map_err(|e| format!("Flag write: {e}"))?;

    Ok(())
}
