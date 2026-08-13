// SPDX-License-Identifier: GPL-3.0-or-later

use std::fs;
use std::path::PathBuf;

/// Credentials imported by operator-firstboot.service live here.
pub struct Creds {
    dir: PathBuf,
}

impl Creds {
    pub fn new() -> Self {
        Self {
            dir: PathBuf::from("/run/credentials/operator-firstboot.service"),
        }
    }

    /// Read a credential value, stripping the trailing newline credentials
    /// usually carry.
    pub fn get(&self, name: &str) -> Option<String> {
        fs::read_to_string(self.dir.join(name))
            .ok()
            .map(|s| s.trim_end_matches(['\r', '\n']).to_owned())
    }
}

impl Default for Creds {
    fn default() -> Self {
        Self::new()
    }
}
