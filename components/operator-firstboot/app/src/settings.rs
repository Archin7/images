// SPDX-License-Identifier: GPL-3.0-or-later

use std::ffi::CString;
use std::fs;
use std::io;
use std::os::unix::fs::symlink;
use std::path::Path;
use std::process::Command;

#[derive(Default, Clone)]
pub struct Settings {
    pub locale: Option<String>,
    pub keymap: Option<String>,
    pub timezone: Option<String>,
    pub hostname: Option<String>,
}

impl Settings {
    pub fn is_complete(&self) -> bool {
        self.locale.is_some()
            && self.keymap.is_some()
            && self.timezone.is_some()
            && self.hostname.is_some()
    }

    pub fn apply(&self) -> io::Result<()> {
        if let Some(locale) = &self.locale {
            set_locale(locale)?;
        }
        if let Some(keymap) = &self.keymap {
            set_keymap(keymap)?;
        }
        if let Some(timezone) = &self.timezone {
            set_timezone(timezone)?;
        }
        if let Some(hostname) = &self.hostname {
            set_hostname(hostname)?;
        }
        Ok(())
    }
}

/// Write a file, first replacing a factory symlink that points into the
/// read-only /usr tree (e.g. /etc/locale.conf).
fn write_replace(path: &str, contents: &str) -> io::Result<()> {
    if let Ok(md) = fs::symlink_metadata(path) {
        if md.file_type().is_symlink() {
            fs::remove_file(path)?;
        }
    }
    fs::write(path, contents)
}

fn set_locale(locale: &str) -> io::Result<()> {
    write_replace("/etc/locale.conf", &format!("LANG={locale}\n"))
}

fn set_keymap(keymap: &str) -> io::Result<()> {
    write_replace("/etc/vconsole.conf", &format!("KEYMAP={keymap}\n"))
}

fn set_timezone(zone: &str) -> io::Result<()> {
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

fn set_hostname(hostname: &str) -> io::Result<()> {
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
    if keymap.is_empty() {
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

pub fn valid_username(username: &str) -> bool {
    let mut chars = username.chars();
    match chars.next() {
        Some(c) if c.is_ascii_lowercase() || c == '_' => {}
        _ => return false,
    }
    username
        .chars()
        .skip(1)
        .all(|c| c.is_ascii_lowercase() || c.is_ascii_digit() || c == '_' || c == '-')
}

/// Usernames that must never be assigned to the admin account, even though
/// they may not exist as a user yet (e.g. `wizard` outside the cosmic
/// profile, or system names that are not in /etc/passwd).
const RESERVED_USERNAMES: &[&str] = &["root", "operator", "wizard"];

/// Is the username already taken — either reserved, an existing account, or
/// an existing /home directory?
pub fn username_taken(username: &str) -> bool {
    if RESERVED_USERNAMES.contains(&username) {
        return true;
    }
    if let Ok(name) = CString::new(username) {
        // Safety: getpwnam reads a NUL-terminated struct from the caller.
        unsafe {
            if !libc::getpwnam(name.as_ptr()).is_null() {
                return true;
            }
        }
    }
    Path::new("/home").join(username).exists()
}

/// Is the username available (valid format and not taken) for the admin user?
pub fn username_available(username: &str) -> bool {
    valid_username(username) && !username_taken(username)
}

/// Human-readable summary of a password's strength, used to gate the admin
/// user form and to print live zxcvbn feedback while typing.
pub struct PasswordInfo {
    /// zxcvbn score, 0-4.
    pub score: u8,
    /// True when the password clears the policy (min length + zxcvbn >= 3).
    pub strong: bool,
    /// Estimated online crack time (rate-limited, 100/hour), humanized.
    pub crack_time: String,
    /// zxcvbn warning + suggestions as plain strings.
    pub feedback: Vec<String>,
}

pub fn password_info(password: &str, user_inputs: &[&str]) -> PasswordInfo {
    let entropy = zxcvbn::zxcvbn(password, user_inputs);
    let score = entropy.score() as u8;
    let mut feedback = Vec::new();
    if let Some(fb) = entropy.feedback() {
        if let Some(warning) = fb.warning() {
            feedback.push(warning.to_string());
        }
        for suggestion in fb.suggestions() {
            feedback.push(suggestion.to_string());
        }
    }
    PasswordInfo {
        score,
        strong: password.chars().count() >= 8 && score >= 3,
        crack_time: entropy
            .crack_times()
            .online_throttling_100_per_hour()
            .to_string(),
        feedback,
    }
}

// --- Candidate lists -------------------------------------------------------

pub fn list_locales() -> Vec<String> {
    if let Ok(out) = Command::new("localectl").arg("list-locales").output() {
        if out.status.success() {
            return String::from_utf8_lossy(&out.stdout)
                .lines()
                .map(str::trim)
                .filter(|s| !s.is_empty())
                .map(str::to_owned)
                .collect();
        }
    }
    let mut list = vec!["C".to_owned(), "POSIX".to_owned()];
    if let Ok(dir) = fs::read_dir("/usr/share/i18n/locales") {
        for e in dir.flatten() {
            let name = e.file_name().to_string_lossy().into_owned();
            if !name.contains('.') {
                list.push(name);
            }
        }
    }
    list.sort();
    list
}

pub fn list_keymaps() -> Vec<String> {
    if let Ok(out) = Command::new("localectl").arg("list-keymaps").output() {
        if out.status.success() {
            return String::from_utf8_lossy(&out.stdout)
                .lines()
                .map(str::trim)
                .filter(|s| !s.is_empty())
                .map(str::to_owned)
                .collect();
        }
    }
    let mut list = Vec::new();
    for dir in ["/usr/lib/kbd/keymaps/xkb", "/usr/lib/kbd/keymaps/legacy"] {
        if let Ok(rd) = fs::read_dir(dir) {
            for e in rd.flatten() {
                if let Some(name) = e.file_name().to_string_lossy().strip_suffix(".map.gz") {
                    list.push(name.to_owned());
                }
            }
        }
    }
    list.sort();
    list.dedup();
    list
}

pub fn list_timezones() -> Vec<String> {
    let mut list = Vec::new();
    walk_zoneinfo(Path::new("/usr/share/zoneinfo"), "", &mut list);
    list.into_iter()
        .map(|z| z.trim_start_matches('/').to_owned())
        .collect()
}

fn walk_zoneinfo(dir: &Path, prefix: &str, out: &mut Vec<String>) {
    let Ok(rd) = fs::read_dir(dir) else {
        return;
    };
    let mut entries: Vec<_> = rd.flatten().collect();
    entries.sort_by_key(|e| e.file_name());
    for e in entries {
        let name = e.file_name().to_string_lossy().into_owned();
        if name == "posix" || name == "right" || name.starts_with('.') {
            continue;
        }
        let full = format!("{prefix}/{name}");
        if e.path().is_dir() {
            walk_zoneinfo(&e.path(), &full, out);
        } else {
            out.push(full);
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn usernames() {
        assert!(valid_username("bob"));
        assert!(valid_username("_service"));
        assert!(valid_username("a-b_1"));
        assert!(!valid_username("Bob"));
        assert!(!valid_username("-lead"));
        assert!(!valid_username("1st"));
        assert!(!valid_username(""));
        assert!(!valid_username("with space"));
    }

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
    fn usernames_taken() {
        // Reserved regardless of whether the account exists.
        assert!(username_taken("wizard"));
        assert!(username_taken("root"));
        assert!(username_taken("operator"));
        // Existing system users are taken.
        assert!(username_taken("nobody"));
        // Unknown names are available.
        assert!(!username_taken("operator-aaaa-1111"));
    }

    #[test]
    fn usernames_available() {
        assert!(username_available("operator-aaaa-1111"));
        assert!(username_available("_zzq-test-admin"));
        assert!(username_available("zzq-test-a-b-1"));
        assert!(!username_available("Bob"));
        assert!(!username_available("wizard"));
        assert!(!username_available("-lead"));
        assert!(!username_available(""));
    }

    #[test]
    fn passwords() {
        assert!(!password_info("", &[]).strong);
        assert!(!password_info("password", &[]).strong); // common, weak
        assert!(password_info("correcthorsebatterystaple", &[]).strong);
        assert!(password_info("r0sebudmaelstrom11/20/91aaaa", &[]).strong);
    }

    #[test]
    fn password_feedback() {
        let info = password_info("password", &[]);
        assert!(info.score <= 2);
        assert!(!info.feedback.is_empty());
        let info = password_info("r0sebudmaelstrom11/20/91aaaa", &[]);
        assert_eq!(info.score, 4);
    }
}
