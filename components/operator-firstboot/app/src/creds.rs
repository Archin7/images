// SPDX-License-Identifier: GPL-3.0-or-later

//! Credentials imported by the calling unit (operator-firstboot.service,
//! via ImportCredential=). systemd exposes them through the
//! CREDENTIALS_DIRECTORY environment variable; without it (e.g. running
//! the binary by hand) this behaves like an empty set so the wizard
//! prompts for everything.

use std::env;
use std::fs;
use std::path::PathBuf;

pub struct Creds {
    dir: Option<PathBuf>,
}

impl Creds {
    pub fn new() -> Self {
        Self {
            dir: env::var_os("CREDENTIALS_DIRECTORY")
                .filter(|d| !d.is_empty())
                .map(PathBuf::from),
        }
    }

    /// Read a credential value, stripping the trailing newline credentials
    /// usually carry.
    pub fn get(&self, name: &str) -> Option<String> {
        fs::read_to_string(self.dir.as_ref()?.join(name))
            .ok()
            .map(|s| s.trim_end_matches(['\r', '\n']).to_owned())
    }
}

impl Default for Creds {
    fn default() -> Self {
        Self::new()
    }
}
