// SPDX-License-Identifier: GPL-3.0-or-later

//! systemd credential access.
//!
//! Credentials imported by a unit via `ImportCredential=` land in the
//! directory named by `$CREDENTIALS_DIRECTORY`. The environment is inherited
//! by child processes, so an engine spawned from e.g. operator-firstboot
//! sees that unit's credentials too — this is what lets the wizards wrap
//! the engine without re-plumbing credentials themselves.

use std::env;
use std::fs;
use std::path::PathBuf;

pub struct Creds {
    dir: PathBuf,
}

impl Creds {
    /// Locate the credentials directory. Returns `None` when the process was
    /// not started (directly or transitively) from a unit importing
    /// credentials.
    pub fn from_env() -> Option<Self> {
        env::var_os("CREDENTIALS_DIRECTORY")
            .filter(|d| !d.is_empty())
            .map(PathBuf::from)
            .map(|dir| Self { dir })
    }

    /// Read a credential value, stripping the trailing newline credentials
    /// usually carry.
    pub fn get(&self, name: &str) -> Option<String> {
        fs::read_to_string(self.dir.join(name))
            .ok()
            .map(|s| s.trim_end_matches(['\r', '\n']).to_owned())
    }

    /// Read raw credential bytes (`ssh.authorized_keys.*` must not be
    /// trimmed).
    pub fn get_bytes(&self, name: &str) -> Option<Vec<u8>> {
        fs::read(self.dir.join(name)).ok()
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::fs;

    fn temp_dir(tag: &str) -> PathBuf {
        let dir =
            std::env::temp_dir().join(format!("op-provision-test-{tag}-{}", std::process::id()));
        let _ = fs::remove_dir_all(&dir);
        fs::create_dir_all(&dir).unwrap();
        dir
    }

    #[test]
    fn reads_and_trims() {
        let dir = temp_dir("trim");
        fs::write(dir.join("plain"), "hunter2\n").unwrap();
        fs::write(dir.join("raw"), "ssh-ed25519 AAAB\n".as_bytes()).unwrap();

        let creds = Creds { dir };
        assert_eq!(creds.get("plain").as_deref(), Some("hunter2"));
        assert_eq!(creds.get("missing"), None);
        assert_eq!(
            creds.get_bytes("raw").as_deref(),
            Some(b"ssh-ed25519 AAAB\n".as_slice())
        );
    }

    #[test]
    fn missing_dir_is_none_from_env() {
        // The test process has no CREDENTIALS_DIRECTORY.
        std::env::remove_var("CREDENTIALS_DIRECTORY");
        assert!(Creds::from_env().is_none());
    }
}
