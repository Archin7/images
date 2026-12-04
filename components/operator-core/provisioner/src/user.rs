// SPDX-License-Identifier: GPL-3.0-or-later

//! Admin account creation and SSH key installation.
//!
//! The engine folds in the old `operator-create-user` shell helper and picks
//! the account backend at runtime: on desktop-family profiles systemd-homed
//! is running (see the operator-desktop preset) and users are created as
//! homed users via `org.freedesktop.home1`; everywhere else it falls back to
//! classic `useradd`/`chpasswd`. The wizard and credential-driven first boot
//! share this one implementation.

use std::ffi::{CStr, CString};
use std::fs;
use std::io;
use std::io::Write;
use std::os::raw::{c_char, c_int, c_ulong, c_void};
use std::os::unix::fs::{chown, OpenOptionsExt, PermissionsExt};
use std::process::{Command, Stdio};
use std::ptr;

use crate::creds::Creds;

/// Usernames the admin account must never take, even though they may not
/// exist as a user yet. Mirrors the terminal wizard's list.
const RESERVED_USERNAMES: &[&str] = &["root", "operator"];

/// A safe UNIX username: a lowercase letter or `_` first, then
/// lowercase/digit/`_`/`-`, at most 32 characters. Rejecting a leading `-`
/// also prevents `useradd` option injection. This is the engine's own
/// authority: the wizard validates too, but this is the privilege boundary.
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
/// 10-operator-core.preset); elsewhere the classic path is used.
fn homed_active() -> bool {
    let Ok(output) = Command::new("systemctl")
        .args(["is-active", "systemd-homed"])
        .output()
    else {
        return false;
    };
    output.status.success() && String::from_utf8_lossy(&output.stdout).trim() == "active"
}

/// The two D-Bus services the engine drives. The engine speaks D-Bus
/// directly (via zbus) instead of shelling out to `busctl`, so the secret
/// never appears in any process's argv.
#[zbus::proxy(
    interface = "org.freedesktop.home1.Manager",
    default_service = "org.freedesktop.home1",
    default_path = "/org/freedesktop/home1",
    gen_blocking = true
)]
trait Home1Manager {
    fn create_home(&self, user_record: &str) -> zbus::Result<()>;
    fn activate_home(&self, user_name: &str, secret: &str) -> zbus::Result<()>;
}

#[zbus::proxy(
    interface = "org.freedesktop.Accounts",
    default_service = "org.freedesktop.Accounts",
    default_path = "/org/freedesktop/Accounts",
    gen_blocking = true
)]
trait Accounts {
    // CacheUser returns the user's object path; we only care that it succeeded.
    fn cache_user(&self, user_name: &str) -> zbus::Result<zbus::zvariant::OwnedObjectPath>;
}

fn system_connection() -> io::Result<zbus::blocking::Connection> {
    zbus::blocking::Connection::system().map_err(io::Error::other)
}

/// A systemd-homed JSON user record for a new admin account, serialized with
/// serde_json so the password can't break escaping.
#[derive(serde::Serialize)]
struct HomedRecord<'a> {
    #[serde(rename = "userName")]
    user_name: &'a str,
    disposition: &'a str,
    #[serde(rename = "enforcePasswordPolicy")]
    enforce_password_policy: bool,
    #[serde(rename = "memberOf")]
    member_of: [&'a str; 3],
    secret: Secret<'a>,
    privileged: Privileged<'a>,
}

#[derive(serde::Serialize)]
struct Secret<'a> {
    password: [&'a str; 1],
}

#[derive(serde::Serialize)]
struct Privileged<'a> {
    #[serde(rename = "hashedPassword")]
    hashed_password: [&'a str; 1],
}

/// libxcrypt's yescrypt prefix: the scheme Fedora's own account tooling
/// produces (`ENCRYPT_METHOD YESCRYPT` in login.defs), so a verifier written
/// here is as strong as any other local password. homed verifies it through
/// the same libxcrypt, which understands `$y$` natively.
const PASSWORD_HASH_PREFIX: &str = "$y$";

#[link(name = "crypt")]
extern "C" {
    /// Generate a salt with the default cost for `prefix`. Returns a malloc'd
    /// string (free with libc::free); with a NULL `rbytes` libxcrypt fills the
    /// salt itself from the kernel CSPRNG.
    fn crypt_gensalt_ra(
        prefix: *const c_char,
        count: c_ulong,
        rbytes: *const c_char,
        nrbytes: c_int,
    ) -> *mut c_char;

    /// crypt(3) into a scratch buffer libxcrypt allocates and grows (`*data`).
    /// Returns a pointer into that buffer, or NULL with errno set.
    fn crypt_ra(
        phrase: *const c_char,
        setting: *const c_char,
        data: *mut *mut c_void,
        size: *mut c_int,
    ) -> *mut c_char;
}

/// Run crypt(3) with an explicit setting (a salt, or a complete hash to
/// verify against) and copy the result out of libxcrypt's buffer.
fn crypt_phrase(phrase: &str, setting: &CStr) -> io::Result<String> {
    let phrase = CString::new(phrase).map_err(|_| {
        io::Error::new(io::ErrorKind::InvalidInput, "password must not contain NUL")
    })?;
    let mut data: *mut c_void = ptr::null_mut();
    let mut size: c_int = 0;

    // Safety: both arguments are valid NUL-terminated strings for the duration
    // of the call, and libxcrypt owns *data, growing it as needed.
    let result = unsafe {
        let out = crypt_ra(phrase.as_ptr(), setting.as_ptr(), &mut data, &mut size);
        if out.is_null() {
            Err(io::Error::last_os_error())
        } else {
            Ok(CStr::from_ptr(out).to_string_lossy().into_owned())
        }
    };

    // crypt_ra allocates through malloc; release the scratch buffer.
    unsafe { libc::free(data) };
    result
}

/// A yescrypt hash for a plaintext password (homed's hashedPassword slot).
/// The plaintext never leaves this process: no subprocess, no argv.
fn hash_password(plaintext: &str) -> io::Result<String> {
    let prefix = CString::new(PASSWORD_HASH_PREFIX).expect("prefix contains no NUL");

    // Safety: crypt_gensalt_ra reads a NUL-terminated prefix and writes the
    // result to a malloc'd string, which is freed after copying.
    let salt = unsafe {
        let p = crypt_gensalt_ra(prefix.as_ptr(), 0, ptr::null(), 0);
        if p.is_null() {
            return Err(io::Error::last_os_error());
        }
        let salt = CStr::from_ptr(p).to_owned();
        libc::free(p as *mut c_void);
        salt
    };

    let hash = crypt_phrase(plaintext, &salt)?;
    if !hash.starts_with(PASSWORD_HASH_PREFIX) {
        return Err(io::Error::other(format!(
            "libxcrypt produced an unexpected hash scheme: {hash}"
        )));
    }
    Ok(hash)
}

/// Register a homed user with accountsservice (`Accounts.CacheUser`) so
/// account UIs and greeters see it. Homed users are not in /etc/passwd, and
/// accountsservice does not auto-cache them. The cache persists in
/// /var/lib/AccountsService/users/ and the call is idempotent.
fn cache_accounts_user(username: &str) -> io::Result<()> {
    let conn = system_connection()?;
    let accounts = AccountsProxyBlocking::new(&conn).map_err(io::Error::other)?;
    accounts
        .cache_user(username)
        .map(|_| ())
        .map_err(io::Error::other)
}

/// Create a systemd-homed user from a plaintext password. The caller has
/// already established that the user does not exist and that a plaintext
/// password is available.
fn create_homed_user(username: &str, secret: &str) -> io::Result<()> {
    let hash = hash_password(secret)?;
    let record = HomedRecord {
        user_name: username,
        disposition: "regular",
        enforce_password_policy: false,
        member_of: ["sudo", "wheel", "systemd-journal"],
        secret: Secret { password: [secret] },
        privileged: Privileged {
            hashed_password: [hash.as_str()],
        },
    };
    let record = serde_json::to_string(&record).map_err(io::Error::other)?;

    let conn = system_connection()?;
    let homed = Home1ManagerProxyBlocking::new(&conn).map_err(io::Error::other)?;
    homed.create_home(&record).map_err(io::Error::other)?;

    // CreateHome leaves the home inactive (it activates then deactivates to
    // store the LUKS key token). Keep it mounted so the engine can install
    // SSH keys right after.
    let act_secret = serde_json::json!({ "password": [secret] }).to_string();
    homed
        .activate_home(username, &act_secret)
        .map_err(io::Error::other)?;

    // Make the new user visible to account UIs immediately.
    cache_accounts_user(username)?;
    Ok(())
}

/// Best-effort activation of an existing homed home without a password,
/// hoping the LUKS key token homed stored at creation time suffices (used
/// when the home went back to sleep before SSH keys are installed).
fn activate_homed_home(username: &str) -> io::Result<()> {
    let conn = system_connection()?;
    let homed = Home1ManagerProxyBlocking::new(&conn).map_err(io::Error::other)?;
    homed
        .activate_home(username, "{}")
        .map_err(io::Error::other)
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

    #[test]
    fn password_hash_is_yescrypt() {
        let hash = hash_password("correct horse battery staple").unwrap();
        // Fedora's own account tooling produces yescrypt; a homed verifier must
        // not be a weaker scheme, and its cost has to be libxcrypt's default
        // rather than a library accident.
        assert!(hash.starts_with("$y$"), "unexpected hash scheme: {hash}");

        // A fresh salt per call.
        let again = hash_password("correct horse battery staple").unwrap();
        assert_ne!(hash, again, "salt is not random");

        // Verify through the same libxcrypt entry point homed uses.
        let setting = CString::new(hash.as_str()).unwrap();
        assert_eq!(
            crypt_phrase("correct horse battery staple", &setting).unwrap(),
            hash
        );
        assert_ne!(
            crypt_phrase("correct horse battery stapl", &setting).unwrap(),
            hash
        );

        // yescrypt uses the whole password: no bcrypt-style 72-byte truncation.
        let long = "a".repeat(200);
        let long_hash = hash_password(&long).unwrap();
        let long_setting = CString::new(long_hash.as_str()).unwrap();
        assert_eq!(crypt_phrase(&long, &long_setting).unwrap(), long_hash);
        let almost = format!("{}b", "a".repeat(199));
        assert_ne!(crypt_phrase(&almost, &long_setting).unwrap(), long_hash);
    }
}
