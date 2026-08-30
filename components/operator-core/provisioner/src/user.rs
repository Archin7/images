// SPDX-License-Identifier: GPL-3.0-or-later

//! Admin account creation and SSH key installation.
//!
//! The engine folds in the old `operator-create-user` shell helper and picks
//! the account backend at runtime: on desktop-family profiles systemd-homed
//! is running (see the operator-desktop preset) and users are created as
//! homed users via `org.freedesktop.home1`; everywhere else it falls back to
//! classic `useradd`/`chpasswd`. Both wizards and the headless credential
//! path share this one implementation.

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

/// Look up a user in the passwd database. Homed users are visible here via
/// nss-systemd even while their home is inactive, so idempotency checks and
/// SSH-key targets work for both backends.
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

/// Is systemd-homed running? The engine's backend selection ("homed if it
/// exists, classic otherwise") is keyed on this. systemd-homed is enabled
/// only on desktop-family profiles (see 05-operator-desktop.preset /
/// 10-operator-core.preset), so the homed path never fires on server.
fn homed_active() -> bool {
    let Ok(output) = Command::new("systemctl")
        .args(["is-active", "systemd-homed"])
        .output()
    else {
        return false;
    };
    output.status.success() && String::from_utf8_lossy(&output.stdout).trim() == "active"
}

fn run_ok(cmd: &str, args: &[&str]) -> io::Result<()> {
    let output = Command::new(cmd).args(args).output()?;
    if output.status.success() {
        Ok(())
    } else {
        Err(io::Error::other(format!(
            "{cmd} failed: {}",
            String::from_utf8_lossy(&output.stderr).trim()
        )))
    }
}

/// sha512-crypt hash for a plaintext password (homed's hashedPassword slot).
fn hash_password(plaintext: &str) -> io::Result<String> {
    let output = Command::new("openssl")
        .args(["passwd", "-6", plaintext])
        .output()?;
    if !output.status.success() {
        return Err(io::Error::other(format!(
            "openssl passwd failed: {}",
            String::from_utf8_lossy(&output.stderr).trim()
        )));
    }
    Ok(String::from_utf8_lossy(&output.stdout).trim().to_string())
}

/// Register a homed user with accountsservice (`Accounts.CacheUser`) so
/// GDM's `ListCachedUsers` — and therefore its `wants_initial_setup` check —
/// sees it. Homed users are not in /etc/passwd, and accountsservice does not
/// auto-cache them, so without this GDM keeps launching initial-setup even
/// after a real admin user exists. The cache persists in
/// /var/lib/AccountsService/users/ and the call is idempotent.
fn cache_accounts_user(username: &str) -> io::Result<()> {
    run_ok(
        "busctl",
        &[
            "call",
            "org.freedesktop.Accounts",
            "/org/freedesktop/Accounts",
            "org.freedesktop.Accounts",
            "CacheUser",
            "s",
            username,
        ],
    )
}

/// Create a homed user. `secret` is the plaintext password (or, with
/// `hashed`, a crypt(3) hash); the record shape mirrors the old cosmic
/// wizard's CreateHome call. JSON is built with `jq` (present in the image)
/// so passwords can't break escaping; the D-Bus call goes through `busctl`
/// (systemd) to keep the crate dependency-free beyond libc.
fn create_homed_user(username: &str, secret: &str, hashed: bool) -> io::Result<()> {
    if user_exists(username) {
        cache_accounts_user(username)?;
        return Ok(());
    }
    let hash = if hashed {
        secret.to_string()
    } else {
        hash_password(secret)?
    };

    let json = Command::new("jq")
        .args([
            "-nc",
            "--arg",
            "u",
            username,
            "--arg",
            "p",
            secret,
            "--arg",
            "h",
            &hash,
            "{userName:$u,disposition:\"regular\",enforcePasswordPolicy:false,memberOf:[\"sudo\",\"wheel\",\"systemd-journal\"],secret:{password:[$p]},privileged:{hashedPassword:[$h]}}",
        ])
        .output()?;
    if !json.status.success() {
        return Err(io::Error::other(format!(
            "jq record build failed: {}",
            String::from_utf8_lossy(&json.stderr).trim()
        )));
    }
    let record = String::from_utf8_lossy(&json.stdout).trim().to_string();

    run_ok(
        "busctl",
        &[
            "call",
            "org.freedesktop.home1",
            "/org/freedesktop/home1",
            "org.freedesktop.home1.Manager",
            "CreateHome",
            "s",
            &record,
        ],
    )?;

    // CreateHome leaves the home inactive (it activates then deactivates to
    // store the LUKS key token). Keep it mounted so the engine can install
    // SSH keys right after — requires the plaintext password, which we only
    // have when the caller passed plaintext.
    if !hashed {
        activate_homed_home_with_password(username, secret)?;
    }

    // Make the new user visible to GDM's initial-setup check immediately
    // (the interactive wizard path runs while GDM is already up).
    cache_accounts_user(username)?;
    Ok(())
}

/// Activate a homed home with its plaintext password. Used right after
/// CreateHome (which leaves the home inactive) so the freshly created home
/// stays mounted for the engine to install SSH keys.
fn activate_homed_home_with_password(username: &str, password: &str) -> io::Result<()> {
    let json = Command::new("jq")
        .args(["-nc", "--arg", "p", password, "{password:[$p]}"])
        .output()?;
    if !json.status.success() {
        return Err(io::Error::other(format!(
            "jq secret build failed: {}",
            String::from_utf8_lossy(&json.stderr).trim()
        )));
    }
    let secret = String::from_utf8_lossy(&json.stdout).trim().to_string();
    run_ok(
        "busctl",
        &[
            "call",
            "org.freedesktop.home1",
            "/org/freedesktop/home1",
            "org.freedesktop.home1.Manager",
            "ActivateHome",
            "ss",
            username,
            &secret,
        ],
    )
}

/// Best-effort activation of an existing homed home without a password,
/// hoping the LUKS key token homed stored at creation time suffices (used on
/// re-runs where the home went back to sleep).
fn activate_homed_home(username: &str) -> io::Result<()> {
    run_ok(
        "busctl",
        &[
            "call",
            "org.freedesktop.home1",
            "/org/freedesktop/home1",
            "org.freedesktop.home1.Manager",
            "ActivateHome",
            "ss",
            username,
            "{}",
        ],
    )
}

/// Create or update the admin account. The password may be plaintext or,
/// with `hashed`, a crypt(3) hash (what `passwd.plaintext-password.*` vs
/// `passwd.hashed-password.*` credentials carry). Backend is selected by
/// whether systemd-homed is running.
pub fn create_user(username: &str, secret: &str, hashed: bool) -> io::Result<()> {
    if homed_active() {
        return create_homed_user(username, secret, hashed);
    }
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

    // A homed home only exists as a directory once activated. create-user
    // leaves a freshly created home active; on a re-run the home may be
    // asleep, so try to wake it (empty secret — works if homed's stored key
    // token can unlock it).
    if homed_active() && !std::path::Path::new(&pw.home).is_dir() {
        activate_homed_home(username)?;
    }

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
