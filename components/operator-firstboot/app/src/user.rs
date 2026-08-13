// SPDX-License-Identifier: GPL-3.0-or-later

use std::ffi::CString;
use std::fs;
use std::io;
use std::os::unix::fs::PermissionsExt;
use std::path::Path;
use std::process::Command;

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

const CRED_DIR: &str = "/run/credentials/operator-firstboot.service";

/// Create the admin user through the shared operator-create-user helper (which
/// also locks the wizard bootstrap account), then install any SSH authorized
/// keys provided as credentials.
pub fn create_user(plan: &UserPlan) -> io::Result<()> {
    let (status, username) = match plan {
        UserPlan::Plain { username, password } => (
            Command::new("/usr/lib/operator/operator-create-user")
                .arg(username)
                .arg(password)
                .status()?,
            username,
        ),
        UserPlan::Hashed { username, hash } => (
            Command::new("/usr/lib/operator/operator-create-user")
                .arg("--hashed")
                .arg(username)
                .arg(hash)
                .status()?,
            username,
        ),
    };

    if !status.success() {
        return Err(io::Error::new(io::ErrorKind::Other, "operator-create-user failed"));
    }

    if let Some(keys) = read_cred(&format!("ssh.authorized_keys.{username}")) {
        install_ssh_keys(&format!("/home/{username}"), username, &keys)?;
    }

    Ok(())
}

/// Install SSH authorized keys for root from the ssh.authorized_keys.root
/// credential (what systemd-firstboot used to do; root stays passwordless).
pub fn install_root_ssh_keys() -> io::Result<()> {
    let Some(keys) = read_cred("ssh.authorized_keys.root") else {
        return Ok(());
    };
    install_ssh_keys("/root", "root", &keys)
}

fn read_cred(name: &str) -> Option<Vec<u8>> {
    fs::read(Path::new(CRED_DIR).join(name)).ok()
}

fn install_ssh_keys(home: &str, username: &str, keys: &[u8]) -> io::Result<()> {
    let ssh_dir = format!("{home}/.ssh");
    let auth_keys = format!("{ssh_dir}/authorized_keys");

    fs::create_dir_all(&ssh_dir)?;
    fs::set_permissions(&ssh_dir, fs::Permissions::from_mode(0o700))?;
    fs::write(&auth_keys, keys)?;
    fs::set_permissions(&auth_keys, fs::Permissions::from_mode(0o600))?;

    chown(username, &ssh_dir)?;
    chown(username, &auth_keys)
}

fn chown(username: &str, path: &str) -> io::Result<()> {
    unsafe {
        let user =
            CString::new(username).map_err(|_| io::Error::from(io::ErrorKind::InvalidInput))?;
        let passwd = libc::getpwnam(user.as_ptr());
        if passwd.is_null() {
            return Err(io::Error::new(io::ErrorKind::NotFound, "no such user"));
        }
        let path = CString::new(path).map_err(|_| io::Error::from(io::ErrorKind::InvalidInput))?;
        if libc::chown(path.as_ptr(), (*passwd).pw_uid, (*passwd).pw_gid) != 0 {
            return Err(io::Error::last_os_error());
        }
    }
    Ok(())
}
