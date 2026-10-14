// SPDX-License-Identifier: GPL-3.0-or-later

//! Delegation layer over the shared provisioning engine.
//!
//! Everything that mutates the system goes through
//! `/usr/lib/operator/operator-provision` so there is exactly one
//! implementation of account creation, settings application, and SSH key
//! installation (see components/operator-core/provisioner). This wizard
//! only collects and validates values in its TUI.

use std::io;
use std::io::Write;
use std::process::{Command, Stdio};

use crate::settings::Settings;

const ENGINE: &str = "/usr/lib/operator/operator-provision";

pub enum UserPlan {
    Plain { username: String, password: String },
    Hashed { username: String, hash: String },
}

impl UserPlan {
    pub fn username(&self) -> &str {
        match self {
            UserPlan::Plain { username, .. } | UserPlan::Hashed { username, .. } => username,
        }
    }
}

fn engine(args: &[&str]) -> io::Result<()> {
    let status = Command::new(ENGINE).args(args).status()?;
    if !status.success() {
        return Err(io::Error::other(format!(
            "operator-provision {} failed",
            args.first().unwrap_or(&"")
        )));
    }
    Ok(())
}

/// Like `engine`, but feeds `secret` to the child on stdin so the password
/// never appears in the process table.
fn engine_with_secret(args: &[&str], secret: &str) -> io::Result<()> {
    let mut child = Command::new(ENGINE)
        .args(args)
        .stdin(Stdio::piped())
        .spawn()?;
    child
        .stdin
        .take()
        .expect("stdin was piped")
        .write_all(secret.as_bytes())?;
    let status = child.wait()?;
    if !status.success() {
        return Err(io::Error::other(format!(
            "operator-provision {} failed",
            args.first().unwrap_or(&"")
        )));
    }
    Ok(())
}

/// Headless credential-driven provisioning: the engine applies locale,
/// keymap, timezone, hostname, the admin user, and any authorized_keys
/// credentials itself.
pub fn provision_headless() -> io::Result<()> {
    engine(&["run"])
}

/// Apply the settings the wizard collected through the engine.
pub fn apply_settings(settings: &Settings) -> io::Result<()> {
    let mut args: Vec<&str> = vec!["apply-settings"];
    if let Some(locale) = &settings.locale {
        args.extend(["--locale", locale]);
    }
    if let Some(keymap) = &settings.keymap {
        args.extend(["--keymap", keymap]);
    }
    if let Some(timezone) = &settings.timezone {
        args.extend(["--timezone", timezone]);
    }
    if let Some(hostname) = &settings.hostname {
        args.extend(["--hostname", hostname]);
    }
    engine(&args)
}

/// Create the admin user through the engine. The secret is piped on stdin.
pub fn create_user(plan: &UserPlan) -> io::Result<()> {
    match plan {
        UserPlan::Plain { username, password } => {
            engine_with_secret(&["create-user", username], password)
        }
        UserPlan::Hashed { username, hash } => {
            engine_with_secret(&["create-user", "--hashed", username], hash)
        }
    }
}

/// Install the admin user's `ssh.authorized_keys.<username>` credential, if
/// one was provided. Mirrors the headless engine run, which installs it too.
pub fn install_authorized_keys(username: &str) -> io::Result<()> {
    engine(&["install-ssh-keys", username])
}

/// Install root's authorized_keys from the ssh.authorized_keys.root
/// credential, if one was provided (root stays passwordless otherwise).
pub fn install_root_ssh_keys() -> io::Result<()> {
    engine(&["install-ssh-keys", "root"])
}
