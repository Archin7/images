// SPDX-License-Identifier: GPL-3.0-or-later

use crate::creds::Creds;
use crate::{settings, user};

/// Headless first boot: apply everything that was provisioned via systemd
/// credentials and nothing else. Missing pieces are simply skipped so the
/// interactive wizards can fill them in later; a username without a
/// password credential is an error because it can only be a provisioning
/// mistake.
pub fn run_headless() -> Result<(), String> {
    let creds = Creds::from_env().ok_or_else(|| {
        "CREDENTIALS_DIRECTORY not set — start from a unit with ImportCredential=\
         or wrap operator-firstboot"
            .to_string()
    })?;

    // Locale/keymap/timezone/hostname: invalid values are ignored so the
    // wizard prompts for them instead (same semantics as systemd-firstboot).
    let locale = creds
        .get("firstboot.locale")
        .filter(|v| settings::valid_locale(v));
    let keymap = creds
        .get("firstboot.keymap")
        .filter(|v| settings::valid_keymap(v));
    let timezone = creds
        .get("firstboot.timezone")
        .filter(|v| settings::valid_timezone(v));
    let hostname = creds
        .get("firstboot.hostname")
        .filter(|v| settings::valid_hostname(v));

    if let Some(l) = &locale {
        settings::set_locale(l).map_err(|e| e.to_string())?;
    }
    if let Some(k) = &keymap {
        settings::set_keymap(k).map_err(|e| e.to_string())?;
    }
    if let Some(tz) = &timezone {
        settings::set_timezone(tz).map_err(|e| e.to_string())?;
    }
    if let Some(h) = &hostname {
        settings::set_hostname(h).map_err(|e| e.to_string())?;
    }

    if let Some(username) = creds.get("firstboot.username") {
        // Validate before the username is used to build credential paths
        // (and before it reaches useradd/homed).
        user::validate_username(&username).map_err(|e| e.to_string())?;
        let hashed = match (
            creds.get(&format!("passwd.hashed-password.{username}")),
            creds.get(&format!("passwd.plaintext-password.{username}")),
        ) {
            (Some(hash), _) => (hash, true),
            (_, Some(pw)) => (pw, false),
            (None, None) => {
                return Err(format!("no password credential for '{username}'"));
            }
        };
        user::create_user(&username, &hashed.0, hashed.1).map_err(|e| e.to_string())?;
        user::install_authorized_keys(&creds, &username).map_err(|e| e.to_string())?;
    }

    user::install_authorized_keys(&creds, "root").map_err(|e| e.to_string())?;
    Ok(())
}
