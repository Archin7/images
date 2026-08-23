// SPDX-License-Identifier: GPL-3.0-or-later

//! Admin account creation and SSH key installation.
//!
//! This folds in the old `operator-create-user` shell helper: same useradd
//! flags, same chpasswd behavior, same wizard-account locking — so both
//! wizards and the headless credential path share one implementation.

use std::ffi::{CStr, CString};
use std::fs;
use std::io;
use std::io::Write;
use std::os::unix::fs::{chown, PermissionsExt};
use std::process::{Command, Stdio};

use crate::creds::Creds;

struct Passwd {
    uid: libc::uid_t,
    gid: libc::gid_t,
    home: String,
}

/// Look up a user in the passwd database.
fn lookup(username: &str) -> Option<Passwd> {
    let name = CString::new(username).ok()?;
    // Safety: getpwnam reads a NUL-terminated struct from the caller and
    // returns either NULL or a pointer into static storage.
    unsafe {
        let pw = libc::getpwnam(name.as_ptr());
        if pw.is_null() {
            return None;
        }
        Some(Passwd {
            uid: (*pw).pw_uid,
            gid: (*pw).pw_gid,
            home: CStr::from_ptr((*pw).pw_dir).to_string_lossy().into_owned(),
        })
    }
}

fn user_exists(username: &str) -> bool {
    lookup(username).is_some()
}

/// Create or update the admin account. The password may be plaintext or,
/// with `hashed`, a crypt(3) hash (what `passwd.plaintext-password.*` vs
/// `passwd.hashed-password.*` credentials carry).
pub fn create_user(username: &str, secret: &str, hashed: bool) -> io::Result<()> {
    if !user_exists(username) {
        let status = Command::new("useradd")
            .args(["-U", "-G", "wheel,systemd-journal", "-s", "/bin/bash", "-m"])
            .arg(username)
            .status()?;
        if !status.success() {
            return Err(io::Error::other(format!("useradd failed for '{username}'")));
        }
    }

    let mut cmd = Command::new("chpasswd");
    if hashed {
        cmd.arg("-e");
    }
    let mut child = cmd.stdin(Stdio::piped()).stdout(Stdio::null()).spawn()?;
    child
        .stdin
        .take()
        .expect("stdin was piped")
        .write_all(format!("{username}:{secret}\n").as_bytes())?;
    if !child.wait()?.success() {
        return Err(io::Error::other(format!(
            "chpasswd failed for '{username}'"
        )));
    }

    // The wizard bootstrap account has a well-known password and must not
    // remain a viable login once a real admin user exists.
    if user_exists("wizard") {
        let status = Command::new("passwd").args(["-l", "wizard"]).status()?;
        if !status.success() {
            return Err(io::Error::other("failed to lock the wizard account"));
        }
    }

    Ok(())
}

/// Install `ssh.authorized_keys.<username>` from the credential directory
/// into `<home>/.ssh/authorized_keys`. Returns `Ok(false)` when no such
/// credential exists.
pub fn install_authorized_keys(creds: &Creds, username: &str) -> io::Result<bool> {
    let Some(keys) = creds.get_bytes(&format!("ssh.authorized_keys.{username}")) else {
        return Ok(false);
    };
    let pw = lookup(username).ok_or_else(|| {
        io::Error::new(io::ErrorKind::NotFound, format!("no such user: {username}"))
    })?;

    let ssh_dir = std::path::Path::new(&pw.home).join(".ssh");
    fs::create_dir_all(&ssh_dir)?;
    fs::set_permissions(&ssh_dir, fs::Permissions::from_mode(0o700))?;

    let auth_keys = ssh_dir.join("authorized_keys");
    fs::write(&auth_keys, keys)?;
    fs::set_permissions(&auth_keys, fs::Permissions::from_mode(0o600))?;

    chown(&ssh_dir, Some(pw.uid), Some(pw.gid))?;
    chown(&auth_keys, Some(pw.uid), Some(pw.gid))?;
    Ok(true)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn lookups() {
        assert!(user_exists("root"));
        assert!(!user_exists("operator-no-such-user-424242"));
    }
}
