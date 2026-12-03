// SPDX-License-Identifier: GPL-3.0-or-later

//! System settings (locale, keymap, timezone, hostname).
//!
//! Validation and application live here so every consumer (credential-driven
//! first boot and the interactive wizard) agrees on what a valid value is and
//! how it reaches /etc.

use std::fs;
use std::io;
use std::os::unix::fs::symlink;
use std::path::Path;

/// Write a file, first replacing a factory symlink that points into the
/// read-only /usr tree (e.g. /etc/locale.conf). See docs/architecture.md
/// for the factory mechanism.
fn write_replace(path: &str, contents: &str) -> io::Result<()> {
    if let Ok(md) = fs::symlink_metadata(path) {
        if md.file_type().is_symlink() {
            fs::remove_file(path)?;
        }
    }
    fs::write(path, contents)
}

pub fn set_locale(locale: &str) -> io::Result<()> {
    write_replace("/etc/locale.conf", &format!("LANG={locale}\n"))
}

pub fn set_keymap(keymap: &str) -> io::Result<()> {
    write_replace("/etc/vconsole.conf", &format!("KEYMAP={keymap}\n"))
}

pub fn set_timezone(zone: &str) -> io::Result<()> {
    let target = format!("/usr/share/zoneinfo/{zone}");
    if !Path::new(&target).is_file() {
        return Err(io::Error::new(
            io::ErrorKind::InvalidInput,
            format!("unknown timezone: {zone}"),
        ));
    }
    let _ = fs::remove_file("/etc/localtime");
    symlink(target, "/etc/localtime")
}

pub fn set_hostname(hostname: &str) -> io::Result<()> {
    write_replace("/etc/hostname", &format!("{hostname}\n"))
}

// --- Validation ------------------------------------------------------------

pub fn valid_locale(locale: &str) -> bool {
    if locale.is_empty() || locale.len() > 128 {
        return false;
    }
    if locale == "C" || locale == "POSIX" {
        return true;
    }
    if !locale
        .chars()
        .all(|c| c.is_ascii_alphanumeric() || matches!(c, '_' | '.' | '-' | '@'))
    {
        return false;
    }
    // en_US.UTF-8 -> the glibc source lives in /usr/share/i18n/locales/en_US
    let base = locale.split('.').next().unwrap_or(locale);
    Path::new("/usr/share/i18n/locales").join(base).is_file()
}

pub fn valid_keymap(keymap: &str) -> bool {
    if keymap.is_empty() || keymap.len() > 64 {
        return false;
    }
    // Constrain the character set like the sibling validators: without this
    // a value containing '/', whitespace or control characters would be
    // probed as a path and then written verbatim to /etc/vconsole.conf.
    if !keymap
        .chars()
        .all(|c| c.is_ascii_alphanumeric() || matches!(c, '_' | '-'))
    {
        return false;
    }
    for dir in ["/usr/lib/kbd/keymaps/xkb", "/usr/lib/kbd/keymaps/legacy"] {
        if Path::new(dir).join(format!("{keymap}.map.gz")).is_file() {
            return true;
        }
    }
    false
}

pub fn valid_timezone(zone: &str) -> bool {
    !zone.is_empty()
        && zone.split('/').all(|p| {
            !p.is_empty()
                && p.chars()
                    .all(|c| c.is_ascii_alphanumeric() || matches!(c, '_' | '-' | '+'))
        })
        && Path::new("/usr/share/zoneinfo").join(zone).is_file()
}

pub fn valid_hostname(hostname: &str) -> bool {
    !hostname.is_empty()
        && hostname.len() <= 253
        && hostname.split('.').all(|label| {
            !label.is_empty()
                && label.len() <= 63
                && label
                    .chars()
                    .next()
                    .is_some_and(|c| c.is_ascii_alphanumeric())
                && label
                    .chars()
                    .last()
                    .is_some_and(|c| c.is_ascii_alphanumeric())
                && label.chars().all(|c| c.is_ascii_alphanumeric() || c == '-')
        })
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn hostnames() {
        assert!(valid_hostname("operator-aaaa-1111"));
        assert!(valid_hostname("foo.bar.example"));
        assert!(!valid_hostname("-lead"));
        assert!(!valid_hostname("trail-"));
        assert!(!valid_hostname("under_score"));
        assert!(!valid_hostname(""));
        assert!(!valid_hostname("a..b"));
    }

    #[test]
    fn timezones() {
        assert!(valid_timezone("UTC"));
        assert!(valid_timezone("America/New_York"));
        assert!(valid_timezone("Europe/Berlin"));
        assert!(!valid_timezone("not/a/zone"));
        assert!(!valid_timezone("../etc/passwd"));
        assert!(!valid_timezone(""));
    }

    #[test]
    fn locales() {
        assert!(valid_locale("C"));
        assert!(valid_locale("POSIX"));
        assert!(!valid_locale("../../etc/passwd"));
        assert!(!valid_locale(""));
    }

    #[test]
    fn keymaps_reject_bad_charset() {
        // Rejected before the existence probe, regardless of the host tree.
        assert!(!valid_keymap("../etc/passwd"));
        assert!(!valid_keymap("us intl"));
        assert!(!valid_keymap(""));
    }
}
