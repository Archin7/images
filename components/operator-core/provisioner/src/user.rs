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
use std::os::unix::fs::{chown, OpenOptionsExt, PermissionsExt};
use std::process::{Command, Stdio};

use crate::creds::Creds;

/// Usernames the admin account must never take, even though they may not
/// exist as a user yet. Mirrors the terminal wizard's list.
const RESERVED_USERNAMES: &[&str] = &["root", "operator"];

/// A safe UNIX username: a lowercase letter or `_` first, then
/// lowercase/digit/`_`/`-`, at most 32 characters. Rejecting a leading `-`
/// also prevents `useradd` option injection. This is the engine's own
/// authority: the wizards validate too, but this is the privilege boundary.
pub fn valid_username(username: &str) -> bool {
    let mut chars = username.chars();
    match chars.next() {
        Some(c) if c.is_ascii_lowercase() || c == '_' => {}
        _ => return false,
    }
    username.len() <= 32
        && chars.all(|c| c.is_ascii_lowercase() || c.is_ascii_digit() || c == '_' || c == '-')
}

/// Format-check a username and reject the reserved system names.
pub fn validate_username(username: &str) -> io::Result<()> {
    if !valid_username(username) {
        return Err(io::Error::new(
            io::ErrorKind::InvalidInput,
            format!("invalid username: '{username}'"),
        ));
    }
    if RESERVED_USERNAMES.contains(&username) {
        return Err(io::Error::new(
            io::ErrorKind::InvalidInput,
            format!("reserved username: '{username}'"),
        ));
    }
    Ok(())
}

/// Reject secrets that would break the line-oriented backends. `chpasswd`
/// reads `user:password` lines, so a newline would inject a second record.
fn validate_secret(secret: &str) -> io::Result<()> {
    if secret.contains(['\n', '\r', '\0']) {
        return Err(io::Error::new(
            io::ErrorKind::InvalidInput,
            "password must not contain control characters",
        ));
    }
    Ok(())
}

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
/// The plaintext goes in on stdin, never on the process table.
fn hash_password(plaintext: &str) -> io::Result<String> {
    let mut child = Command::new("openssl")
        .args(["passwd", "-6", "-stdin"])
        .stdin(Stdio::piped())
        .stdout(Stdio::piped())
        .stderr(Stdio::piped())
        .spawn()?;
    child
        .stdin
        .take()
        .expect("stdin was piped")
        .write_all(plaintext.as_bytes())?;
    let output = child.wait_with_output()?;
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

/// Create a systemd-homed user from a plaintext password. The record shape
/// mirrors the old cosmic wizard's CreateHome call; JSON is built with `jq`
/// (present in the image) so passwords can't break escaping, and the D-Bus
/// call goes through `busctl` (systemd) to keep the crate dependency-free
/// beyond libc. The caller has already established that the user does not
/// exist and that a plaintext password is available.
fn create_homed_user(username: &str, secret: &str) -> io::Result<()> {
    let hash = hash_password(secret)?;

    // The secret goes in on stdin (`--rawfile p /dev/stdin`) so it never
    // appears in jq's argv. Only the derived hash stays on argv.
    let mut jq = Command::new("jq")
        .args([
            "-nc",
            "--arg",
            "u",
            username,
            "--arg",
            "h",
            &hash,
            "--rawfile",
            "p",
            "/dev/stdin",
            "{userName:$u,disposition:\"regular\",enforcePasswordPolicy:false,memberOf:[\"sudo\",\"wheel\",\"systemd-journal\"],secret:{password:[$p]},privileged:{hashedPassword:[$h]}}",
        ])
        .stdin(Stdio::piped())
        .stdout(Stdio::piped())
        .stderr(Stdio::piped())
        .spawn()?;
    jq.stdin
        .take()
        .expect("stdin was piped")
        .write_all(secret.as_bytes())?;
    let json = jq.wait_with_output()?;
    if !json.status.success() {
        return Err(io::Error::other(format!(
            "jq record build failed: {}",
            String::from_utf8_lossy(&json.stderr).trim()
        )));
    }
    let record = String::from_utf8_lossy(&json.stdout).trim().to_string();

    // busctl has no way to read a method argument from a file, so the JSON
    // record (which embeds the plaintext password) is still passed as an
    // argument here. This hop runs as root at first boot, before any human
    // user exists; a proper fix would speak D-Bus directly (sd-bus) instead
    // of shelling out.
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
    // SSH keys right after.
    activate_homed_home_with_password(username, secret)?;

    // Make the new user visible to GDM's initial-setup check immediately
    // (the interactive wizard path runs while GDM is already up).
    cache_accounts_user(username)?;
    Ok(())
}

/// Activate a homed home with its plaintext password. Used right after
/// CreateHome (which leaves the home inactive) so the freshly created home
/// stays mounted for the engine to install SSH keys.
fn activate_homed_home_with_password(username: &str, password: &str) -> io::Result<()> {
    let mut jq = Command::new("jq")
        .args(["-nc", "--rawfile", "p", "/dev/stdin", "{password:[$p]}"])
        .stdin(Stdio::piped())
        .stdout(Stdio::piped())
        .stderr(Stdio::piped())
        .spawn()?;
    jq.stdin
        .take()
        .expect("stdin was piped")
        .write_all(password.as_bytes())?;
    let json = jq.wait_with_output()?;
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

/// The account backend to use, chosen from the runtime environment.
#[derive(Debug, PartialEq, Eq)]
enum Backend {
    Homed,
    Classic,
}

/// Decide how (or whether) to create the account without touching the
/// system. Provisioning is one-shot: an account that already exists is never
/// modified (a re-run or a stale credential must not reset a password), and
/// a hashed credential cannot create a systemd-homed user because there is
/// no plaintext to derive the per-user LUKS key from.
fn plan_backend(username: &str, hashed: bool, exists: bool, homed: bool) -> io::Result<Backend> {
    validate_username(username)?;
    if exists {
        return Err(io::Error::new(
            io::ErrorKind::AlreadyExists,
            format!("user '{username}' already exists; refusing to modify it"),
        ));
    }
    if homed {
        if hashed {
            return Err(io::Error::new(
                io::ErrorKind::InvalidInput,
                "hashed-password credentials cannot create a systemd-homed user; \
                 provide a plaintext password",
            ));
        }
        return Ok(Backend::Homed);
    }
    Ok(Backend::Classic)
}

/// Create the admin account. Never modifies an account that already exists.
/// The password may be plaintext or, with `hashed`, a crypt(3) hash (what
/// `passwd.plaintext-password.*` vs `passwd.hashed-password.*` credentials
/// carry); the backend is selected by whether systemd-homed is running.
pub fn create_user(username: &str, secret: &str, hashed: bool) -> io::Result<()> {
    validate_secret(secret)?;
    match plan_backend(username, hashed, user_exists(username), homed_active())? {
        Backend::Homed => create_homed_user(username, secret),
        Backend::Classic => create_classic_user(username, secret, hashed),
    }
}

/// Create a classic passwd user (`useradd` + `chpasswd`). The caller has
/// already established that the user does not exist.
fn create_classic_user(username: &str, secret: &str, hashed: bool) -> io::Result<()> {
    let status = Command::new("useradd")
        .args([
            "-U",
            "-G",
            "wheel,systemd-journal",
            "-s",
            "/bin/bash",
            "-m",
            "--",
        ])
        .arg(username)
        .status()?;
    if !status.success() {
        return Err(io::Error::other(format!("useradd failed for '{username}'")));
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
    // Format-check only: unlike create_user this legitimately targets root.
    if !valid_username(username) {
        return Err(io::Error::new(
            io::ErrorKind::InvalidInput,
            format!("invalid username: '{username}'"),
        ));
    }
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

    // The home is user-writable, so never follow a symlink planted there
    // (a `.ssh`/`authorized_keys` symlink could redirect root's write).
    let ssh_dir = std::path::Path::new(&pw.home).join(".ssh");
    match fs::symlink_metadata(&ssh_dir) {
        Ok(md) if md.file_type().is_symlink() => {
            return Err(io::Error::other(format!(
                "refusing to write through symlinked {}",
                ssh_dir.display()
            )));
        }
        Ok(md) if !md.is_dir() => {
            return Err(io::Error::other(format!(
                "{} is not a directory",
                ssh_dir.display()
            )));
        }
        Ok(_) => {}
        Err(_) => fs::create_dir_all(&ssh_dir)?,
    }
    fs::set_permissions(&ssh_dir, fs::Permissions::from_mode(0o700))?;

    let auth_keys = ssh_dir.join("authorized_keys");
    let mut file = fs::OpenOptions::new()
        .write(true)
        .create(true)
        .truncate(true)
        .mode(0o600)
        .custom_flags(libc::O_NOFOLLOW)
        .open(&auth_keys)?;
    file.write_all(&keys)?;
    drop(file);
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

    #[test]
    fn usernames() {
        assert!(valid_username("bob"));
        assert!(valid_username("_svc"));
        assert!(valid_username("a-b_1"));
        assert!(!valid_username("Bob"));
        assert!(!valid_username("-lead"));
        assert!(!valid_username("1st"));
        assert!(!valid_username(""));
        assert!(!valid_username("with space"));
        assert!(!valid_username("a".repeat(33).as_str()));
        assert!(validate_username("bob").is_ok());
        // Reserved names are rejected by the engine regardless of the UI.
        assert!(validate_username("root").is_err());
        assert!(validate_username("operator").is_err());
    }

    #[test]
    fn plan_backend_is_one_shot() {
        // New user, homed, plaintext -> homed backend.
        assert_eq!(
            plan_backend("bob", false, false, true).unwrap(),
            Backend::Homed
        );
        // New user, classic, plaintext or hashed -> classic backend.
        assert_eq!(
            plan_backend("bob", false, false, false).unwrap(),
            Backend::Classic
        );
        assert_eq!(
            plan_backend("bob", true, false, false).unwrap(),
            Backend::Classic
        );
        // An existing account is never modified, on either backend.
        assert!(plan_backend("bob", false, true, false).is_err());
        assert!(plan_backend("bob", false, true, true).is_err());
        // A hashed credential cannot create a systemd-homed user.
        assert!(plan_backend("bob", true, false, true).is_err());
        // Reserved / invalid names are rejected before anything else.
        assert!(plan_backend("root", false, false, true).is_err());
        assert!(plan_backend("Bob", false, false, false).is_err());
    }

    #[test]
    fn secrets() {
        assert!(validate_secret("hunter2").is_ok());
        // A colon is fine: chpasswd splits on the first one.
        assert!(validate_secret("a:b").is_ok());
        // A newline would inject a second chpasswd record.
        assert!(validate_secret("x\nroot:new").is_err());
        assert!(validate_secret("x\r").is_err());
        assert!(validate_secret("x\0y").is_err());
    }
}
